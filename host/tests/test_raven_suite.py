"""Automated host regression suite for Raven (QuadFusion on the CP, G3 1600).

Tests:
1. QuadFusion kernels (`s2/demods/fm_quad/quad.c`, IQ8X4 records):
   - `quad8_stride_from_*`, `quad8_layout_matches` (accepts IQ8X4, rejects IQ16 words, dead and
     duplicated chains), the fusion gain over the best single chain, the bias correction, the
     ring wrap, and (qemu-arm) the Thumb-2 `quad8_iq(_avg)` == the scalar model, bit for bit
   - the CP Fusion pipeline (`s2/rk_cp_pipe.h`) == the serial path (Linux)
2. CVBS Decoder (`device/rk_cvbs_demod.c`):
   - PAL & NTSC synthetic FM-CVBS lock (`hsync_count`, `vsync_count`, `frames_completed`, `out_h`)
   - False-V-sync single-pulse disturbance rejection (0.5H broad-pulse train validation)
3. Profile & S2 build invariants (`host/raven_analog/profiles.py`, `s2build.py`):
   - `g3_1600` 60-byte `cfg_blob()` packing, the release hook fits its ITCM slot
   - both profiles carry complete CP constants; the G3 CP header matches the constants the CP
     image used to hardcode (so the G3 image is unchanged); both CP images build in profile
"""
from __future__ import annotations

import ctypes
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
S2_QUAD = ROOT / "s2" / "demods" / "fm_quad"
DEVICE = ROOT / "device"
OPENDJI = ROOT / "third_party" / "opendji" / "sdr"
TEST_DATA = Path(__file__).resolve().parent / "data"
QUAD8_REF = TEST_DATA / "quad8_ref.c"


def _compile_quad_lib(tmp: Path) -> ctypes.CDLL:
    angle_c = tmp / "quad_angle.c"
    with angle_c.open("w", encoding="utf-8") as f:
        subprocess.run([sys.executable, str(S2_QUAD / "gen_angle.py")], stdout=f, check=True)
    # The serial CP Fusion path: the CP's combine (quad8_iq_ring), then the AP's phase
    ring_c = tmp / "quad8_fm_ring.c"
    ring_c.write_text(
        """
#include <stdint.h>
#include "quad.h"
uint8_t quad8_phase_ref(uint32_t cur, uint32_t prev);

uint64_t quad8_fm_ring(struct quad_state *state, const uint32_t *ring, unsigned ring_n,
                       unsigned *position, uint8_t *fm, unsigned samples, unsigned stride)
{
    static uint32_t iq[QUAD_BLOCK];
    uint64_t power = 0;
    for (unsigned done = 0; done < samples;) {
        unsigned count = samples - done;
        if (count > QUAD_BLOCK) count = QUAD_BLOCK;
        uint32_t previous = state->previous;
        power += quad8_iq_ring(state, ring, ring_n, position, iq, count, stride);
        for (unsigned k = 0; k < count; k++) {
            fm[done + k] = quad8_phase_ref(iq[k], previous);
            previous = iq[k];
        }
        done += count;
    }
    return power;
}
""",
        encoding="utf-8",
    )
    out_dll = tmp / "quad_host.dll"
    subprocess.run(
        [
            sys.executable, "-m", "ziglang", "cc",
            "-shared", "-O2", "-DQUAD8_BIAS_TUNABLE", f"-I{S2_QUAD}",
            "-o", str(out_dll),
            str(S2_QUAD / "quad.c"), str(angle_c), str(ring_c), str(QUAD8_REF),
        ],
        check=True,
    )
    return ctypes.CDLL(str(out_dll))


class QuadState(ctypes.Structure):
    _fields_ = [("previous", ctypes.c_uint32), ("weights", ctypes.c_uint32 * 4),
                ("noise", ctypes.c_uint32 * 4), ("offset", ctypes.c_uint32 * 4),
                ("held", ctypes.c_uint32), ("level", ctypes.c_uint32)]   # all of quad.h: the C writes them


@pytest.fixture(scope="module")
def quad_lib():
    with tempfile.TemporaryDirectory(prefix="rk_test_quad_", ignore_cleanup_errors=True) as td:
        lib = _compile_quad_lib(Path(td))
        u32p = ctypes.POINTER(ctypes.c_uint32)
        lib.quad8_weights.argtypes = [ctypes.POINTER(QuadState), u32p, ctypes.c_uint, ctypes.c_uint]
        lib.quad8_weights.restype = ctypes.c_uint32
        lib.quad8_fm_ring.argtypes = [
            ctypes.POINTER(QuadState), u32p, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint, ctypes.c_uint,
        ]
        lib.quad8_fm_ring.restype = ctypes.c_uint64
        lib.quad8_layout_matches.argtypes = [u32p, ctypes.c_uint]
        lib.quad8_layout_matches.restype = ctypes.c_int
        lib.quad8_stride_from_rate.argtypes = [ctypes.c_uint32, ctypes.c_uint]
        lib.quad8_stride_from_rate.restype = ctypes.c_uint
        lib.quad8_stride_from_cycles.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32]
        lib.quad8_stride_from_cycles.restype = ctypes.c_uint
        yield lib


def _pack_iq(i_arr: np.ndarray, q_arr: np.ndarray) -> np.ndarray:
    return (i_arr.astype(np.int16).astype(np.uint16).astype(np.uint32) |
            (q_arr.astype(np.int16).astype(np.uint16).astype(np.uint32) << 16))


def _u32p(a: np.ndarray):
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_uint32))


def _iq8_records(chains: np.ndarray, dup: bool = False, floor: bool = False) -> np.ndarray:
    """chains: complex (n, 4) already in int8 units -> uint32 ring of IQ8X4 records.
    floor=True rounds down, as the dump engine's >> 4 does."""
    n = chains.shape[0]
    q = np.floor if floor else np.round
    by = np.empty((n, 8), dtype=np.int8)
    by[:, 0::2] = np.clip(q(chains.real), -128, 127).astype(np.int8)
    by[:, 1::2] = np.clip(q(chains.imag), -128, 127).astype(np.int8)
    rec = by.view(np.uint32).reshape(n, 2)
    if dup:
        rec = np.concatenate([rec, rec], axis=1)
    return np.ascontiguousarray(rec).reshape(-1)


def _fm_scene(n: int, amps, noise: float, seed: int = 1):
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    step = 0.35 * np.sin(2 * np.pi * t / 97.0) + 0.1 * np.sin(2 * np.pi * t / 13.0)
    phi = np.cumsum(step)
    offsets = rng.uniform(-np.pi, np.pi, 4)
    clean = np.stack([amps[a] * np.exp(1j * (phi + offsets[a])) for a in range(4)], axis=1)
    noisy = clean + noise * (rng.standard_normal((n, 4)) + 1j * rng.standard_normal((n, 4)))
    return noisy, step


def _fm_error(fm: np.ndarray, step: np.ndarray, skip: int = 64) -> float:
    got = fm.view(np.int8).astype(np.float64)[skip:]
    want = step[skip:] * 127.0 / np.pi
    err = (got - want + 128.0) % 256.0 - 128.0
    return float(np.mean(err * err))


def test_quad8_stride_from_rate_and_cycles(quad_lib):
    assert quad_lib.quad8_stride_from_rate(15360 * 8, 1) == 2
    assert quad_lib.quad8_stride_from_rate(15360 * 16 * 2, 2) == 4
    # IQ16 quad (16 B compact) reads as a duplicated IQ8X4 record; the layout check splits them
    assert quad_lib.quad8_stride_from_rate(15360 * 4, 1) == 0
    assert quad_lib.quad8_stride_from_rate(15360 * 64, 1) == 0
    assert quad_lib.quad8_stride_from_rate(15360 * 8 * 4, 4) == 0
    cpt = 620000
    assert quad_lib.quad8_stride_from_cycles(15360 * 8, cpt, cpt) == 2
    assert quad_lib.quad8_stride_from_cycles(15360 * 16, cpt, cpt) == 4
    assert quad_lib.quad8_stride_from_cycles(15360 * 8, 0, cpt) == 0


def test_quad8_layout_matches_iq8x4_and_rejects_iq16_words(quad_lib):
    n = 65
    chains, _ = _fm_scene(n, [40, 30, 25, 12], noise=6.0, seed=3)
    good = _iq8_records(chains)
    assert quad_lib.quad8_layout_matches(_u32p(good), 2) == 1
    good_dup = _iq8_records(chains, dup=True)
    assert quad_lib.quad8_layout_matches(_u32p(good_dup), 4) == 1
    # bw=5: 16 B = two consecutive samples (upstream tinkerglass), not a duplicate: accepted
    chains2, _ = _fm_scene(2 * n, [40, 30, 25, 12], noise=6.0, seed=5)
    assert quad_lib.quad8_layout_matches(_u32p(_iq8_records(chains2)), 4) == 1
    # a duplicated ring read as compact is rejected
    assert quad_lib.quad8_layout_matches(_u32p(good_dup), 2) == 0
    # dual IQ16 (two I/Q words per instant, the same 8 B) at operating levels: high bytes small
    for amp in (300.0, 2000.0):
        rng = np.random.default_rng(int(amp))
        i_v = rng.normal(0, amp, (n, 2)); q_v = rng.normal(0, amp, (n, 2))
        dual = np.ascontiguousarray(_pack_iq(np.clip(i_v, -32768, 32767), np.clip(q_v, -32768, 32767))).reshape(-1)
        assert quad_lib.quad8_layout_matches(_u32p(dual), 2) == 0
    # two chains identical (a mask that feeds one RXDFE twice)
    same = chains.copy(); same[:, 2] = same[:, 1]
    assert quad_lib.quad8_layout_matches(_u32p(_iq8_records(same)), 2) == 0
    # unequal antennas, as on our unit (2026-12-11: ~15.5 / 3.2 / 3.2 / 0.5 mean |byte|): accepted
    weak = chains.copy(); weak[:, 0] *= 0.2; weak[:, 1] *= 0.2; weak[:, 2] *= 0.03
    assert quad_lib.quad8_layout_matches(_u32p(_iq8_records(weak)), 2) == 1
    # antennas that stand still near zero, up to three of them: accepted. Stuck further off: not
    for still in ([0], [3], [0, 2], [0, 1, 2], [1, 2, 3]):
        for level in (0, 1 - 1j, -1 - 1j):
            quiet = chains.copy(); quiet[:, still] = level
            assert quad_lib.quad8_layout_matches(_u32p(_iq8_records(quiet)), 2) == 1, (still, level)
    stuck = chains.copy(); stuck[:, 3] = 40
    assert quad_lib.quad8_layout_matches(_u32p(_iq8_records(stuck)), 2) == 0
    # one antenna of dual IQ16 silent: the other still gives the format away
    for amp in (30.0, 300.0, 2000.0):
        rng = np.random.default_rng(int(amp))
        i_v = rng.normal(0, amp, (n, 2)); q_v = rng.normal(0, amp, (n, 2))
        i_v[:, 0] = q_v[:, 0] = 0
        dual = np.ascontiguousarray(_pack_iq(i_v, q_v)).reshape(-1)
        assert quad_lib.quad8_layout_matches(_u32p(dual), 2) == 0, amp
    assert quad_lib.quad8_layout_matches(_u32p(np.zeros(n * 2, dtype=np.uint32)), 2) == 0


def test_quad8_layout_accepts_the_n3_dead_low_pair(quad_lib):
    """Stock N3 0900 / two-chain fallback: ant_mask 0x0f gives IQ8X4 with chains 0/1 exactly
    zero (stock clocks only RXDFE2/3). The gate accepts that as two live chains, the kernel
    gives the dead pair zero weight, and a chain stuck away from zero is still refused."""
    n = 1024
    chains, _ = _fm_scene(n, [0.0, 0.0, 30.0, 25.0], noise=6.0, seed=7)
    chains[:, 0] = 0.0
    chains[:, 1] = 0.0
    rec = _iq8_records(chains)
    assert quad_lib.quad8_layout_matches(_u32p(rec), 2) == 1

    # A constant DC could hide a real signal.
    bad = chains.copy()
    bad[:, 0] = 5.0
    assert quad_lib.quad8_layout_matches(_u32p(_iq8_records(bad)), 2) == 0

    # ...and the weight estimator must not let the dead pair win the reference through bias.
    st = QuadState()
    quad_lib.quad8_weights(ctypes.byref(st), _u32p(rec), n, 2)
    assert st.weights[0] == 0 and st.weights[1] == 0
    assert st.weights[2] != 0 or st.weights[3] != 0


def test_an_antenna_that_stands_still_gets_no_weight(quad_lib):
    """A constant is coherent with nothing but itself, and won the reference: weight 1 against 0.02 for
    the three antennas with the picture."""
    n = 1024
    for amps in ([30.0, 25.0, 20.0, 12.0], [6.0, 5.0, 4.0, 3.0]):
        chains, _ = _fm_scene(n, amps, noise=1.0, seed=4)
        for level in (0, 1 - 1j, -1 - 1j):
            for flicker in (0, 48, 80):               # now and then a step, the first probe included
                chains[:, 0] = level
                if flicker:
                    chains[16::flicker * 5, 0] = 2
                st = QuadState()
                for _ in range(3):
                    quad_lib.quad8_weights(ctypes.byref(st), _u32p(_iq8_records(chains)), n, 2)
                assert st.weights[0] == 0 and st.weights[1] != 0, (amps, level, flicker)
    # all four still: whatever was in use stays usable
    chains[:] = 1 - 1j
    quad_lib.quad8_weights(ctypes.byref(st), _u32p(_iq8_records(chains)), n, 2)
    assert any(st.weights)


def test_quad8_fusion_beats_the_best_single_chain(quad_lib):
    """Coherent IQ8X4 fusion (estimator + the scalar model of the Thumb-2 kernel) against the
    same path fed with only the strongest chain. Expected: ~10*log10(sum SNR / best SNR)."""
    n = 16384
    amps = [24.0, 20.0, 16.0, 8.0]
    chains, step = _fm_scene(n, amps, noise=10.0, seed=11)

    def run(ch):
        rec = _iq8_records(ch)
        st = QuadState()
        pos = ctypes.c_uint(0)
        fm = np.zeros(n, dtype=np.uint8)
        quad_lib.quad8_fm_ring(ctypes.byref(st), _u32p(rec), n, ctypes.byref(pos),
                            fm.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)), n, 2)
        assert pos.value == 0
        return _fm_error(fm, step)

    fused = run(chains)
    single = chains.copy()
    single[:, 1:] = 0.4 * (np.random.default_rng(5).standard_normal((n, 3)) +
                           1j * np.random.default_rng(6).standard_normal((n, 3)))
    best = run(single)
    gain_db = 10 * math.log10(best / fused)
    print(f"quad8 fusion gain {gain_db:.2f} dB (expected ~{10*math.log10(sum(a*a for a in amps)/amps[0]**2):.2f})")
    assert gain_db > 1.5, (best, fused, gain_db)


def test_quad8_bias_correction_helps_floor_quantised_weak_signal(quad_lib):
    """The dump engine rounds down (bytes ~0.47 LSB low). On a weak, floor-quantised scene the
    bias correction (quad8_bias_q8) lowers the FM error; off it must not crash or change shape."""
    n = 16384
    chains, step = _fm_scene(n, [3.0, 2.5, 2.0, 1.5], noise=0.6, seed=21)
    rec = _iq8_records(chains, floor=True)
    bias = ctypes.c_int32.in_dll(quad_lib, "quad8_bias_q8")
    errs = {}
    try:
        for b in (0, 120):
            bias.value = b
            st = QuadState()
            pos = ctypes.c_uint(0)
            fm = np.zeros(n, dtype=np.uint8)
            quad_lib.quad8_fm_ring(ctypes.byref(st), _u32p(rec), n, ctypes.byref(pos),
                                fm.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)), n, 2)
            errs[b] = _fm_error(fm, step)
    finally:
        bias.value = 120
    print(f"floor-quantised weak FM error: bias off {errs[0]:.2f}, on {errs[120]:.2f}")
    assert errs[120] < errs[0], errs


def test_quad8_ring_wraps_and_carries_state_across_calls(quad_lib):
    """A start 700 samples before the ring's end: one pass, or calls cut where the pass cuts its
    blocks (the ring's end, then QUAD_BLOCK), give the same FM and level, and end where they began."""
    n = 4096
    chains, _ = _fm_scene(n, [30, 22, 18, 9], noise=5.0, seed=9)
    for dup in (False, True):
        rec = _iq8_records(chains, dup)
        stride = 4 if dup else 2
        out = []
        for cuts in ((n,), (700, 324, 1024, 1024, 1024)):
            st = QuadState()
            pos = ctypes.c_uint(n - 700)
            fm = np.zeros(n, dtype=np.uint8)
            pw, done = 0, 0
            for take in cuts:
                pw += quad_lib.quad8_fm_ring(ctypes.byref(st), _u32p(rec), n, ctypes.byref(pos),
                                             fm[done:].ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                                             take, stride)
                done += take
            out.append((pos.value, pw, fm.tobytes(), list(st.weights)))
        assert out[0] == out[1]
        assert out[0][0] == n - 700 and out[0][1] > 0
        assert len(set(out[0][2])) > 16      # a real FM signal, not a constant


def test_quad8_kernel_matches_on_arm(tmp_path):
    """Thumb-2 quad8_iq(_avg) and the two phase steps under qemu-arm == the scalar model."""
    import shutil
    qemu = shutil.which("qemu-arm-static") or shutil.which("qemu-arm")
    if not qemu:
        pytest.skip("qemu-arm not installed")
    try:
        import ziglang  # noqa: F401
    except ImportError:
        pytest.skip("ziglang not installed")
    angle = tmp_path / "angle.c"
    with angle.open("w") as f:
        subprocess.run([sys.executable, str(S2_QUAD / "gen_angle.py")], stdout=f, check=True)
    # The kernel is plain ARMv7E-M Thumb-2 (DSP); retarget the directive so a Linux binary links.
    assembly = [tmp_path / name for name in ("quad_fm.S", "quad_phase.S", "quad_phase_carry.S")]
    for asm in assembly:
        asm.write_text((S2_QUAD / asm.name).read_text().replace(".cpu cortex-m7", ".cpu cortex-a7"))
    exe = tmp_path / "quad8_check"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", "arm-linux-musleabihf",
                    "-mcpu=cortex_a7", "-mthumb", "-O2", "-static", "-DQUAD8_REF_ONLY", "-DQUAD8_BIAS_TUNABLE",
                    f"-I{S2_QUAD}", "-o", str(exe), str(TEST_DATA / "quad8_arm_check.c"),
                    str(QUAD8_REF), str(S2_QUAD / "quad.c"), *map(str, assembly), str(angle)], check=True)
    out = subprocess.run([qemu, str(exe)], capture_output=True, text=True, timeout=300)
    assert out.returncode == 0 and out.stdout.strip().endswith("bad=0"), out.stdout[-2000:]


def test_cp_pipe_matches_the_serial_path(tmp_path):
    """CP Fusion pipeline (s2/rk_cp_pipe.h): a thread plays the CP (rk_cp_serve), the AP pushes
    chunks and takes the phase of the chunk before while the CP combines the next one, draining at
    each block's end. FM and level equal the serial path bit for bit; so does a queue filled ahead;
    a stop with a job in flight, a restart and a refused job."""
    if sys.platform != "linux":
        pytest.skip("needs Linux (MAP_32BIT, pthreads)")
    try:
        import ziglang  # noqa: F401
    except ImportError:
        pytest.skip("ziglang not installed")
    angle = tmp_path / "angle.c"
    with angle.open("w") as f:
        subprocess.run([sys.executable, str(S2_QUAD / "gen_angle.py")], stdout=f, check=True)
    exe = tmp_path / "cp_pipe_check"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", "x86_64-linux-gnu", "-O2", "-Wall",
                    "-Wextra", "-Werror", "-DQUAD8_BIAS_TUNABLE", f"-I{S2_QUAD}", f"-I{ROOT / 's2'}",
                    "-o", str(exe), str(TEST_DATA / "cp_pipe_check.c"), str(S2_QUAD / "quad.c"),
                    str(QUAD8_REF), str(angle), "-lpthread"], check=True)
    for _ in range(3):   # thread timing differs run to run
        out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0 and out.stdout.strip().endswith("bad=0"), out.stdout[-2000:]


def _compile_cvbs_lib(tmp: Path) -> ctypes.CDLL:
    out_dll = tmp / "cvbs_host.dll"
    subprocess.run(
        [
            sys.executable, "-m", "ziglang", "cc",
            "-shared", "-O2", f"-I{OPENDJI}", f"-I{DEVICE}",
            "-o", str(out_dll),
            str(DEVICE / "rk_cvbs_demod.c"),
        ],
        check=True,
    )
    lib = ctypes.CDLL(str(out_dll))
    return lib


def _gen_synthetic_cvbs_fm_s8(fs: int, pal: bool, n_fields: int, inject_fake_vsync: bool = False) -> np.ndarray:
    """Generate synthetic FM_S8 (int8 phase diff, 127 codes/pi) for PAL or NTSC with 0.5H broad pulses."""
    line_hz = 15625.0 if pal else 15734.2657
    lines_per_field = 312 if pal else 262
    nom = fs / line_hz
    total_s = int(round(nom * lines_per_field * n_fields))
    baseband = np.full(total_s, 0.35, dtype=np.float64)  # mid-grey active video

    def set_us(start_s: int, dur_us: float, val: float) -> None:
        n = int(round(dur_us * 1e-6 * fs))
        e = min(total_s, start_s + n)
        if start_s < total_s and e > start_s:
            baseband[start_s:e] = val

    for f in range(n_fields):
        f0 = int(round(f * lines_per_field * nom))
        for ln in range(lines_per_field):
            ls = f0 + int(round(ln * nom))
            if ln < 3:
                # Broad V-sync train: 6 broad pulses at 0.5H spacing (27 us low, 4.7 us blank)
                for sub in (0.0, 0.5):
                    ps = ls + int(round(sub * nom))
                    set_us(ps, 27.0, 0.0)
                    set_us(ps + int(round(27.0 * 1e-6 * fs)), 4.7, 0.28)
            else:
                set_us(ls, 4.7, 0.0)       # H-sync
                set_us(ls + int(round(4.7e-6 * fs)), 5.0, 0.28)  # back porch
                set_us(ls + int(round(12.0e-6 * fs)), 40.0, 0.90 if (ln % 2 == 0) else 0.55)
        if inject_fake_vsync and f == 2:
            # Inject an isolated 18 us false V-sync plateau in the middle of field 2
            fake_s = f0 + int(round(120 * nom)) + int(round(15.0e-6 * fs))
            set_us(fake_s, 18.0, 0.0)

    # Map baseband [0.0..1.0] -> FM deviation [-1.8 MHz .. +1.8 MHz]
    freq_hz = (baseband - 0.5) * 3.6e6
    dphi = 2.0 * math.pi * freq_hz / fs
    codes = np.clip(np.round(dphi * (127.0 / math.pi)), -127, 127).astype(np.int8)
    return codes


def _feed_setup(lib) -> None:
    lib.fm_cvbs_init.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int]
    lib.rk_cvbs_stream_begin.argtypes = [ctypes.c_void_p]
    lib.rk_cvbs_stream_synced.restype = ctypes.c_int
    lib.rk_cvbs_feed.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32,
                                 ctypes.c_int, ctypes.c_uint32]
    lib.rk_cvbs_feed.restype = ctypes.c_int
    lib.rk_cvbs_feed_flush.argtypes = [ctypes.c_void_p]


def _feed_all(lib, demod, raw: np.ndarray, chunk: int) -> int:
    """Feed raw (uint8 FM_S8, kept alive by the caller) in blocks of chunk samples, as the daemon
    does: the decoder reads the blocks where they lie. Returns fields completed."""
    fields = 0
    for off in range(0, len(raw), chunk):
        blk = raw[off:off + chunk]
        fields += lib.rk_cvbs_feed(demod, blk.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)), len(blk),
                                   1 if off == 0 else 0, 0)
    lib.rk_cvbs_feed_flush(demod)
    return fields


def test_cvbs_decoder_pal_ntsc_and_false_vsync_rejection():
    with tempfile.TemporaryDirectory(prefix="rk_test_cvbs_", ignore_cleanup_errors=True) as td:
        lib = _compile_cvbs_lib(Path(td))
        # Allocate generous opaque buffer for fm_cvbs_demod_t
        demod_buf = (ctypes.c_uint8 * (1024 * 1024))()
        _feed_setup(lib)
        fs = 15360000
        for pal in (False, True):
            ctypes.memset(demod_buf, 0, len(demod_buf))
            lib.fm_cvbs_init(demod_buf, fs, 0)
            fm = _gen_synthetic_cvbs_fm_s8(fs, pal=pal, n_fields=5, inject_fake_vsync=True).view(np.uint8)
            fields = _feed_all(lib, demod_buf, fm, 32736)
            assert fields >= 2, f"Expected >=2 locked fields for {'PAL' if pal else 'NTSC'}, got {fields}"
            assert lib.rk_cvbs_stream_synced() == 1


def test_cvbs_publishes_only_completed_active_scanlines(tmp_path):
    shim = tmp_path / "scanline.c"
    shim.write_text(
        '#include "rk_cvbs_demod.c"\n'
        "static unsigned received, last_row;\n"
        "static void on_line(const struct rk_cvbs_line *l) { ++received; last_row = l->row; }\n"
        "int check_lines(void) {\n"
        "    static fm_cvbs_demod_t d;\n"
        "    fm_cvbs_init(&d, 15360000, 0);\n"
        "    rk_cvbs_stream_begin(&d);\n"
        "    rk_cvbs_set_line_sink(on_line);\n"
        "    d.detected_std = CVBS_STD_NTSC;\n"
        "    d.cur_line = 26;\n"
        "    /* #18 raw video: drawn on the flywheel before a V-sync */\n"
        "    rk_line_begin_at(&d, 960);\n"
        "    if (received != 1 || last_row != 7) return 5;\n"
        "    received = 0;\n"
        "    g_st.synced = 1;\n"
        "    rk_line_begin_at(&d, 960);\n"
        "    if (received != 1 || last_row != 7) return 2;\n"
        "    d.cur_line = 18;   /* before the first active line: not published */\n"
        "    rk_line_begin_at(&d, 960);\n"
        "    if (received != 1) return 6;\n"
        "    rk_line_begin_at(&d, 40);   /* too short to be a line */\n"
        "    if (received != 1) return 7;\n"
        "    d.detected_std = CVBS_STD_PAL;\n"
        "    d.cur_line = 22 + 287;\n"
        "    rk_line_begin_at(&d, 983);\n"
        "    if (received != 2 || last_row != 287) return 3;\n"
        "    d.cur_line = 22 + 288;   /* past the last active line */\n"
        "    rk_line_begin_at(&d, 983);\n"
        "    if (received != 2) return 8;\n"
        "    /* without a sink the row is still drawn, as packed limited-range YUV */\n"
        "    rk_cvbs_set_line_sink(0);\n"
        "    for (int x = 0; x < CVBS_OUT_W; x++) d.fb[286 * CVBS_OUT_W + x] = 0xffffffffu;\n"
        "    d.cur_line = 22 + 286;\n"
        "    rk_line_begin_at(&d, 983);\n"
        "    for (int x = 0; x < CVBS_OUT_W; x++) {\n"
        "        uint32_t p = d.fb[286 * CVBS_OUT_W + x];\n"
        "        if (p >> 24 || (p & 255u) < 16u || (p & 255u) > 235u) return 4;\n"
        "    }\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    lib_path = tmp_path / "scanline.dll"
    subprocess.run(
        [
            sys.executable, "-m", "ziglang", "cc", "-shared", "-O2", f"-I{DEVICE}", f"-I{OPENDJI}",
            "-o", str(lib_path), str(shim),
        ],
        check=True,
    )
    assert ctypes.CDLL(str(lib_path)).check_lines() == 0


def test_cvbs_noisy_vsync_pair_and_vbi_skip_commit(tmp_path):
    shim = tmp_path / "noisy_vsync.c"
    shim.write_text(
        '#include "rk_cvbs_demod.c"\n'
        "int check_vbi_skip_commit(void) {\n"
        "    static fm_cvbs_demod_t d;\n"
        "    fm_cvbs_init(&d, 15360000, 0);\n"
        "    rk_cvbs_stream_begin(&d);\n"
        "    g_st.synced = 1;\n"
        "    d.detected_std = CVBS_STD_PAL;\n"
        "    d.nom_line_samples = 15360000.0f / 15625.0f;\n"
        "    d.hsync_locked = 1;\n"
        "    d.sync_thr_locked = -0.25f;\n"
        "    g_st.vs_at = g_st.pos - 311u * 256u;\n"
        "    g_st.rendered_lines = 240;\n"
        "    rk_cvbs_skip(&d, (uint32_t)(5.0f * d.nom_line_samples));\n"
        "    if (d.frames_completed != 1 || !rk_cvbs_last_rendered()) return 1;\n"
        "    if (!d.hsync_locked) return 2;\n"
        "    /* A mostly empty skipped field must still hold the previous frame. */\n"
        "    g_st.vs_at = g_st.pos - 300u * 256u;\n"
        "    g_st.rendered_lines = 10;\n"
        "    rk_cvbs_skip(&d, (uint32_t)(20.0f * d.nom_line_samples));\n"
        "    if (rk_cvbs_last_rendered()) return 3;\n"
        "    if (d.hsync_locked) return 4;\n"
        "    return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    lib_path = tmp_path / "noisy_vsync.dll"
    subprocess.run(
        [
            sys.executable, "-m", "ziglang", "cc", "-shared", "-O2", f"-I{DEVICE}", f"-I{OPENDJI}",
            "-o", str(lib_path), str(shim),
        ],
        check=True,
    )
    lib = ctypes.CDLL(str(lib_path))
    assert lib.check_vbi_skip_commit() == 0

    # Interrupt every 27 us broad pulse at 16.5 us with a 4 us noise burst so sync_int never reaches 32-40 us,
    # while keeping 0.5H broad-pulse pairs >=13.5 us intact and injecting an isolated 18 us mid-field glitch.
    _feed_setup(lib)
    fs = 15360000
    demod_buf = (ctypes.c_uint8 * (1024 * 1024))()
    for pal in (False, True):
        fm = _gen_synthetic_cvbs_fm_s8(fs, pal=pal, n_fields=5, inject_fake_vsync=True).copy()
        line_hz = 15625.0 if pal else 15734.2657
        lines_per_field = 312 if pal else 262
        nom = fs / line_hz
        spike_code = np.int8(60)
        for f in range(5):
            f0 = int(round(f * lines_per_field * nom))
            for ln in range(3):
                ls = f0 + int(round(ln * nom))
                for sub in (0.0, 0.5):
                    ps = ls + int(round(sub * nom)) + int(round(16.5e-6 * fs))
                    pe = ps + int(round(4.0e-6 * fs))
                    fm[ps:pe] = spike_code
        ctypes.memset(demod_buf, 0, len(demod_buf))
        lib.fm_cvbs_init(demod_buf, fs, 0)
        raw = fm.view(np.uint8)
        fields = _feed_all(lib, demod_buf, raw, 32736)
        assert lib.rk_cvbs_stream_synced() == 1, f"Noisy V-sync failed to lock for {'PAL' if pal else 'NTSC'}"
        assert fields >= 3, f"Expected >=3 fields under noisy V-sync for {'PAL' if pal else 'NTSC'}, got {fields}"


def test_profiles_gain_sites():
    """The gain profile facts: the RF bus, the L1 core's per-chain gain words, the band table
    pointer and the five gain-control tables. N3 has its own addresses; its stock firmware
    clocks two chains and gain.chains stays 0 (hook fast-gain disabled/untested on the
    four-chain loader path); the stock words are the same as G3's."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles

    g3 = profiles.load("g3_1600").data["gain"]
    n3 = profiles.load("n3_0900").data["gain"]
    for g in (g3, n3):
        for k in ("fast_bus", "fast_gain_word", "fast_table_ptr", "chains",
                  "table_base", "table_count", "table_stride", "stock_a", "stock_b"):
            assert g.get(k) is not None, k
        assert int(str(g["fast_bus"]), 0) % 4 == 0
        assert int(str(g["fast_gain_word"]), 0) % 4 == 0
        assert int(str(g["fast_table_ptr"]), 0) % 4 == 0
        assert int(str(g["table_stride"]), 0) == 0x13C
        assert int(g["table_count"]) == 5
        assert len(g["stock_b"]) == 5

    assert int(str(g3["fast_gain_word"]), 0) == 0x7126C028
    assert int(str(g3["fast_table_ptr"]), 0) == 0x7126C0E0
    assert int(g3["chains"]) == 4
    assert int(str(g3["table_base"]), 0) == 0x71277468

    assert int(str(n3["fast_gain_word"]), 0) == 0x71273D4C
    assert int(str(n3["fast_table_ptr"]), 0) == 0x71273D84
    assert int(n3["chains"]) == 0   # hook fast-gain disabled/untested on N3 four-chain path
    assert int(str(n3["gain_state"]), 0) == 0x7124C4F4
    assert int(str(n3["table_base"]), 0) == 0x7127DA2C
    assert int(str(n3["stock_a"]), 0) == 0x0AEC1900
    assert [int(str(x), 0) for x in n3["stock_b"]] == \
           [0x06121E2D, 0x06121E2D, 0x06121E2D, 0x06121E28, 0x06121E2D]


def test_profile_header_emits_gain():
    """profile_gen.h carries the fast-gain addresses and chain count, so the hook has no
    firmware constant for them."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles

    def macros(h):
        out = {}
        for line in h.splitlines():
            f = line.split()
            if len(f) == 3 and f[0] == "#define":
                v = f[2].rstrip("u")
                if v.startswith("0x"):
                    out[f[1]] = int(v, 16)
                elif v.isdigit():
                    out[f[1]] = int(v)
        return out

    n3 = macros(profiles.load("n3_0900").header())
    assert n3["RK_GAIN_BUS"] == 0x52008800
    assert n3["RK_GAIN_GO"] == 0x52100000
    assert n3["RK_GAIN_WORD"] == 0x71273D4C
    assert n3["RK_GAIN_TABLE_PTR"] == 0x71273D84
    assert n3["RK_GAIN_CHAINS"] == 0
    assert n3["RK_GAIN_TABLE_BASE"] == 0x7127DA2C
    assert n3["RK_GAIN_STOCK_A"] == 0x0AEC1900
    assert n3["RK_GAIN_STOCK_B0"] == 0x06121E2D
    assert n3["RK_GAIN_STOCK_B3"] == 0x06121E28

    g3 = macros(profiles.load("g3_1600").header())
    assert g3["RK_GAIN_BUS"] == 0x52008800
    assert g3["RK_GAIN_GO"] == 0x52100000
    assert g3["RK_GAIN_WORD"] == 0x7126C028
    assert g3["RK_GAIN_CHAINS"] == 4


def test_profiles_search_hold_sites():
    """search_hold is a profile fact: the L1C2 branch site, its guarded stock word, the hold
    word and which RXDFE is the gate/tick reference (all four chains tick with the N3 loader
    patch; RXDFE2 stays the reference). The N3 site (0x73029d70) was found live on fw 0900
    and is a different instruction from the G3 tbb entry."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles

    g3 = profiles.load("g3_1600")
    n3 = profiles.load("n3_0900")
    for p in (g3, n3):
        sh = p.data.get("search_hold") or {}
        for k in ("branch_addr", "stock_word", "hold_word", "rxdfe_tick_chain"):
            assert sh.get(k) is not None, (p.id, k)
        assert int(str(sh["branch_addr"]), 0) % 4 == 0, p.id

    assert (int(str(g3.data["search_hold"]["branch_addr"]), 0),
            int(str(g3.data["search_hold"]["stock_word"]), 0),
            int(str(g3.data["search_hold"]["hold_word"]), 0),
            int(g3.data["search_hold"]["rxdfe_tick_chain"])) == \
           (0x7302A690, 0xE027E146, 0xE11AE11B, 0)
    # N3: case-2 entry patched to `b.n 0x73029e54; nop` (keep the RX window open); RXDFE2 is
    # the gate/tick reference (all four chains tick with the loader patch); case-3 entry
    # (0x73029de4) also patched to `b.n 0x73029e54; movs r0,#0xba` so L1C's strong-signal
    # sync-detect callback (state 2 -> 3) cannot close the RX window.
    assert (int(str(n3.data["search_hold"]["branch_addr"]), 0),
            int(str(n3.data["search_hold"]["stock_word"]), 0),
            int(str(n3.data["search_hold"]["hold_word"]), 0),
            int(str(n3.data["search_hold"]["branch2_addr"]), 0),
            int(str(n3.data["search_hold"]["stock2_word"]), 0),
            int(str(n3.data["search_hold"]["hold2_word"]), 0),
            int(n3.data["search_hold"]["rxdfe_tick_chain"])) == \
           (0x73029D70, 0x0F01F1BB, 0xBF00E070,
            0x73029DE4, 0x20BAE06D, 0x20BAE036, 2)


def test_profile_header_emits_search_hold():
    """profile_gen.h carries the search-hold site so the hook has no firmware constant; a
    profile without the section emits 0, which makes CMD_SEARCH_HOLD answer ST_BAD_CFG."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles

    def macros(h):
        out = {}
        for line in h.splitlines():
            f = line.split()
            if len(f) == 3 and f[0] == "#define":
                v = f[2].rstrip("u")
                if v.startswith("0x"):
                    out[f[1]] = int(v, 16)
                elif v.isdigit():
                    out[f[1]] = int(v)
        return out

    n3 = macros(profiles.load("n3_0900").header())
    assert n3["RK_SEARCH_BR"] == 0x73029D70
    assert n3["RK_SEARCH_STOCK"] == 0x0F01F1BB
    assert n3["RK_SEARCH_HOLD"] == 0xBF00E070
    assert n3["RK_SEARCH_BR2"] == 0x73029DE4
    assert n3["RK_SEARCH_STOCK2"] == 0x20BAE06D
    assert n3["RK_SEARCH_HOLD2"] == 0x20BAE036
    assert n3["RK_SEARCH_TICK_CHAIN"] == 2
    # The hold word must be `b.n 0x73029e54; nop` (halfwords 0xe070, 0xbf00).
    assert n3["RK_SEARCH_HOLD"] & 0xFFFF == 0xE070
    assert n3["RK_SEARCH_HOLD"] >> 16 == 0xBF00
    assert n3["RK_SEARCH_BR"] % 4 == 0
    # The case-3 hold word must be `b.n 0x73029e54; movs r0, #0xba` (halfwords 0xe036, 0x20ba).
    assert n3["RK_SEARCH_HOLD2"] & 0xFFFF == 0xE036
    assert n3["RK_SEARCH_HOLD2"] >> 16 == 0x20BA
    assert n3["RK_SEARCH_BR2"] % 4 == 0

    n3_ring = macros(profiles.load("n3_0900").ring_header())
    assert n3_ring["RK_RING_BASE"] == 0x73340000
    assert n3_ring["RK_RING_LEN"] == 0x78000
    assert n3_ring["RK_OUT_BASE"] == 0x733B8000
    assert n3_ring["RK_OUT_LEN"] == 0x8000

    g3 = macros(profiles.load("g3_1600").header())
    assert g3["RK_SEARCH_BR"] == 0x7302A690
    assert g3["RK_SEARCH_STOCK"] == 0xE027E146
    assert g3["RK_SEARCH_HOLD"] == 0xE11AE11B
    assert g3["RK_SEARCH_BR2"] == 0
    assert g3["RK_SEARCH_STOCK2"] == 0
    assert g3["RK_SEARCH_HOLD2"] == 0
    assert g3["RK_SEARCH_TICK_CHAIN"] == 0


def test_profiles_cfg_blob_60_bytes():
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles
    p = profiles.load("g3_1600")
    assert p.can_build_hook()
    assert len(p.cfg_blob()) == 60

    # N3: LAYOUT_N3 = 1, three scan slots and the rest zero-padded to the 5-word ABI.
    n3 = profiles.load("n3_0900")
    blob = n3.cfg_blob()
    assert len(blob) == 60
    assert int.from_bytes(blob[0:4], "little") == 0x46434B52   # "RKCF"
    assert int.from_bytes(blob[4:8], "little") == 1            # LAYOUT_N3
    slots = [int.from_bytes(blob[20 + 4 * i:24 + 4 * i], "little") for i in range(5)]
    assert slots[:3] == [0x7125331C, 0x71253324, 0x71253328]
    assert slots[3:] == [0, 0]
    stock = [int.from_bytes(blob[40 + 4 * i:44 + 4 * i], "little") for i in range(5)]
    assert stock[:3] == [0x00050402, 0x0A000200, 0x00010856]
    assert stock[3:] == [0, 0]


def _cp_macros(header: str) -> dict[str, int]:
    macros: dict[str, int] = {}
    for line in header.splitlines():
        f = line.split()
        if len(f) == 3 and f[0] == "#define" and f[1].startswith("RK_CP_") and f[2].startswith("0x"):
            macros[f[1]] = int(f[2].rstrip("u"), 0)
    return macros


# The CP constants s2/rk_cp_fusion.h hardcoded for G3 1600 before the profile port. The generated
# header must reproduce every one of them, or the G3 image would change.
G3_CP_FROZEN = {
    "RK_CP_ENTRY": 0x0006e500,
    "RK_CP_GLOBAL_ENTRY": 0x7006e500,
    "RK_CP_IDLE_GLOBAL": 0x70004118,
    "RK_CP_IDLE_BRANCH_AT": 0x70004118,
    "RK_CP_IDLE_STOCK": 0xe7fdbf30,
    "RK_CP_IDLE_BRANCH": 0xb9f2f06a,
    "RK_CP_IDLE_PARK": 0xe7fde7fe,
    "RK_CP_MAILBOX": 0x611ff000,
    "RK_CP_DIAG": 0x611ff040,
    "RK_CP_MPU_DUMP": 0x611ff100,
    "RK_CP_OUTPUT": 0x611f0000,
}
G3_CP_MPU_FROZEN = {
    "RK_CP_MPU_R13_RBAR": 0x732f001d,   # 0x732f0000 | VALID | region 13
    "RK_CP_MPU_R13_RASR": 0x1302001f,   # WT, S 0, 64 KiB
    "RK_CP_MPU_R14_RBAR": 0x7330001e,   # 0x73300000 | VALID | region 14
    "RK_CP_MPU_R14_RASR": 0x1302c027,   # WT, S 0, SRD 0xc0, 1 MiB
    "RK_CP_MPU_R15_RBAR": 0x611fe01f,   # 0x611fe000 | VALID | region 15
    "RK_CP_MPU_R15_RASR": 0x130b0017,   # WB, 4 KiB
}


def _thumb_b_w(here: int, target: int) -> int:
    """Thumb-2 32-bit `b.w` encoding (PC+4 relative), for the CP idle branch checks."""
    off = target - (here + 4)
    s = (off >> 24) & 1
    i1 = (off >> 23) & 1
    i2 = (off >> 22) & 1
    imm10 = (off >> 12) & 0x3FF
    imm11 = (off >> 1) & 0x7FF
    j1 = 1 ^ (i1 ^ s)
    j2 = 1 ^ (i2 ^ s)
    return (((0x8000 | (j1 << 13) | (1 << 12) | (j2 << 11) | imm11) << 16)
            | (0xF000 | (s << 10) | imm10))


def test_cp_idle_branch_encodes_the_profile_entry():
    """RK_CP_IDLE_BRANCH must be the `b.w` from RK_CP_IDLE_BRANCH_AT to RK_CP_ENTRY, and the
    branch site must be 4-aligned (LK `mw` only writes aligned words). On the N3 the site is
    the `b.n` at 0x...3bc8, not the `wfi` at 0x...3bc6."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles

    for pid in ("g3_1600", "n3_0900"):
        m = _cp_macros(profiles.load(pid).cp_header())
        assert m["RK_CP_IDLE_BRANCH_AT"] % 4 == 0, pid
        assert m["RK_CP_IDLE_BRANCH"] == _thumb_b_w(m["RK_CP_IDLE_BRANCH_AT"],
                                                   m["RK_CP_ENTRY"]), pid
    # The two firmware need different sites: the G3 idle word is aligned, the N3 is not.
    g3 = _cp_macros(profiles.load("g3_1600").cp_header())
    n3 = _cp_macros(profiles.load("n3_0900").cp_header())
    assert g3["RK_CP_IDLE_BRANCH_AT"] == g3["RK_CP_IDLE_GLOBAL"]
    assert n3["RK_CP_IDLE_BRANCH_AT"] == n3["RK_CP_IDLE_GLOBAL"] + 2


def test_profiles_cp_constants_complete():
    """Both profiles fill every CP value the image, hook and loader use (schema check)."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles

    required = ("RK_CP_ENTRY", "RK_CP_GLOBAL_ENTRY", "RK_CP_IDLE_GLOBAL", "RK_CP_IDLE_BRANCH_AT",
                "RK_CP_IDLE_STOCK",
                "RK_CP_IDLE_BRANCH", "RK_CP_IDLE_PARK", "RK_CP_MAILBOX", "RK_CP_DIAG",
                "RK_CP_MPU_DUMP", "RK_CP_OUTPUT", "RK_CP_STACK", "RK_CP_STACK_LENGTH",
                "RK_CP_ITCM_ORIGIN", "RK_CP_ITCM_LENGTH", "RK_CP_RING_BASE", "RK_CP_RING_END",
                "RK_CP_MPU_R13_RBAR", "RK_CP_MPU_R13_RASR", "RK_CP_MPU_R14_RBAR",
                "RK_CP_MPU_R14_RASR", "RK_CP_MPU_R15_RBAR", "RK_CP_MPU_R15_RASR")
    for pid in ("g3_1600", "n3_0900"):
        p = profiles.load(pid)
        assert p.can_build_cp(), (pid, p.missing("cp"))
        m = _cp_macros(p.cp_header())
        assert not set(required) - set(m), (pid, sorted(set(required) - set(m)))
        assert m["RK_CP_ENTRY"] == m["RK_CP_ITCM_ORIGIN"], pid
        assert m["RK_CP_RING_END"] > m["RK_CP_RING_BASE"], pid
        assert m["RK_CP_STACK_LENGTH"] == 0x1000, pid
        ld = p.cp_linker_script()
        assert (f"ITCM (rx) : ORIGIN = 0x{m['RK_CP_ITCM_ORIGIN']:x}, "
                f"LENGTH = 0x{m['RK_CP_ITCM_LENGTH']:x}") in ld, pid
        assert f"RAM (rw) : ORIGIN = 0x{m['RK_CP_STACK']:x}, LENGTH = 0x1000" in ld, pid
        assert "@" not in ld, pid      # every placeholder was filled

    n3 = _cp_macros(profiles.load("n3_0900").cp_header())
    assert n3["RK_CP_ENTRY"] == 0x0006e500 and n3["RK_CP_ITCM_LENGTH"] == 0x1b00
    assert n3["RK_CP_IDLE_GLOBAL"] == 0x70003bc6      # stock `wfi; b` (docs/CP-PORT-N3.md §5)
    assert n3["RK_CP_IDLE_BRANCH_AT"] == 0x70003bc8   # the 4-aligned `b.n`, not the `wfi`
    assert n3["RK_CP_IDLE_STOCK"] == 0x0000e7fd       # stock word at the branch site
    assert n3["RK_CP_IDLE_BRANCH"] == 0xbc9af06a      # b.w 0x6e500 from 0x3bc8 (PC+4)
    assert n3["RK_CP_IDLE_PARK"] == 0xe7fde7fe
    assert n3["RK_CP_RING_BASE"] == 0x73340000 and n3["RK_CP_RING_END"] == 0x733c0000
    assert n3["RK_CP_MPU_R13_RBAR"] == 0x7330001d and n3["RK_CP_MPU_R13_RASR"] == 0x1302c327
    assert n3["RK_CP_MPU_R14_RBAR"] == 0x7330001e and n3["RK_CP_MPU_R14_RASR"] == 0
    for k in ("RK_CP_MAILBOX", "RK_CP_OUTPUT", "RK_CP_DIAG", "RK_CP_MPU_DUMP"):
        assert n3[k] == G3_CP_FROZEN[k], k     # the AP pages do not move
    assert n3["RK_CP_STACK"] == 0x611fe000 and n3["RK_CP_STACK_LENGTH"] == 0x1000


def test_g3_cp_header_matches_frozen_constants():
    """The generated CP header reproduces the old hardcoded G3 constants exactly, and the
    checked-in defaults (s2/rk_cp_gen.h, s2/rk_cp_fusion.ld) are not stale."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles

    p = profiles.load("g3_1600")
    m = _cp_macros(p.cp_header())
    for k, v in {**G3_CP_FROZEN, **G3_CP_MPU_FROZEN}.items():
        assert m[k] == v, (k, hex(m[k]), hex(v))
    assert (ROOT / "s2" / "rk_cp_gen.h").read_text(encoding="utf-8") == p.cp_header()
    assert (ROOT / "s2" / "rk_cp_fusion.ld").read_text(encoding="utf-8") == p.cp_linker_script()
    # the on-device loader header, too: s2/rk_load_gen.h is the g3_1600 default
    assert (ROOT / "s2" / "rk_load_gen.h").read_text(encoding="utf-8") == p.load_header()


def test_load_header_is_profile_data_only():
    """The on-device loader header is built from the profile JSON: the G3 CMD_SET_CFG blob equals
    cfg_blob(), the image names name the profile, and the N3 header differs from the G3 one."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles

    g3 = profiles.load("g3_1600")
    h = g3.load_header()
    assert '"rk_s2_hook_g3_1600_fm_quad.bin"' in h and '"rk_cp_fusion_g3_1600.bin"' in h
    # the generated CFG bytes are exactly the CMD_SET_CFG blob
    cfg = ", ".join(f"0x{b:02x}" for b in g3.cfg_blob())
    assert "{ %s }" % cfg in h
    n3 = profiles.load("n3_0900").load_header()
    assert "n3_0900" in n3 and n3 != h
    assert "0x00000890u" in n3 and "0x00000898u" in h   # the N3 and G3 do_system_init slots differ


def test_cp_fusion_builds_for_each_profile(tmp_path):
    """`cp-fusion --profile <id>` links each profile's image into its own ITCM window."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import profiles, s2build

    images = {}
    for pid in ("g3_1600", "n3_0900"):
        p = profiles.load(pid)
        out = tmp_path / f"cp_{pid}.bin"
        assert s2build.main(["cp-fusion", "--profile", pid, "-o", str(out)]) == 0
        assert 0 < out.stat().st_size <= p.cp("itcm_length")
        images[pid] = out.read_bytes()
    assert images["g3_1600"] != images["n3_0900"]     # the profile really changes the image


def test_stream_ring_resume_and_signal_fence(tmp_path):
    shim = tmp_path / "stream_math.c"
    shim.write_text(
        '#include "rk_stream_math.h"\n'
        "uint32_t wraps(uint32_t old, uint32_t next, uint32_t size, uint32_t elapsed) {\n"
        "    return rk_stream_wraps(old, next, size, elapsed);\n"
        "}\n"
        "int level_away(uint32_t *reference, uint32_t level, uint32_t drop) {\n"
        "    return rk_stream_level_away(reference, level, drop);\n"
        "}\n",
        encoding="utf-8",
    )
    dll = tmp_path / "stream_math.dll"
    subprocess.run(
        [
            sys.executable, "-m", "ziglang", "cc", "-shared", "-O2", f"-I{ROOT / 's2'}",
            "-o", str(dll), str(shim),
        ],
        check=True,
    )
    lib = ctypes.CDLL(str(dll))
    lib.wraps.argtypes = [ctypes.c_uint32] * 4
    lib.wraps.restype = ctypes.c_uint32
    lib.level_away.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32, ctypes.c_uint32]
    lib.level_away.restype = ctypes.c_int

    for size in (30720, 61440, 122880):
        for old in (0, size // 2, size - 8192):
            for elapsed in (0, 15360, size, size + 15360, 3 * size + 15360):
                wraps, next_cursor = divmod(old + elapsed, size)
                assert lib.wraps(old, next_cursor, size, elapsed) == wraps
                assert lib.wraps(old, next_cursor, size, elapsed + size // 4) == wraps

    reference = ctypes.c_uint32(0)
    assert lib.level_away(ctypes.byref(reference), 210, 40) == 0
    assert reference.value == 210 << 9
    # A short RX-away window is still rejected, with a slow decay in the estimate.
    for _ in range(32):
        assert lib.level_away(ctypes.byref(reference), 100, 40) == 1
    assert 200 << 9 < reference.value < 210 << 9
    # Once the lower level persists, the same input must eventually be accepted.
    for accepted_after in range(1024):
        if not lib.level_away(ctypes.byref(reference), 100, 40):
            break
    else:
        pytest.fail("signal fence never recovered at the new level")
    assert accepted_after > 100
    assert lib.level_away(ctypes.byref(reference), 210, 40) == 0
    assert lib.level_away(ctypes.byref(reference), 100, 0) == 0


def test_shared_canvas_keeps_a_pinned_frame_writable_only_by_its_reader(tmp_path):
    shim = tmp_path / "canvas.c"
    shim.write_text(
        '#include "rk_canvas.h"\n'
        "_Static_assert(sizeof(struct rk_canvas_frame) == (16 + 640 * 360) * 4, \"OSDR ABI\");\n"
        "static struct rk_canvas_shared shared;\n"
        "static uint32_t reserved[RK_CANVAS_SLOTS];\n"
        "int publish_and_hold(void) {\n"
        "    if (rk_canvas_pin(&shared)) return 1;\n"
        "    unsigned one = rk_canvas_reserve(&shared, reserved);\n"
        "    shared.frames[one - 1].hdr.seq = 1;\n"
        "    rk_canvas_publish(&shared, one);\n"
        "    rk_canvas_release_slot(reserved, one);\n"
        "    struct rk_nv12_frame *held = rk_canvas_pin(&shared);\n"
        "    if (!held || held->hdr.seq != 1) return 2;\n"
        "    for (unsigned seq = 2; seq <= 8; ++seq) {\n"
        "        unsigned slot = rk_canvas_reserve(&shared, reserved);\n"
        "        if (!slot || slot == one || slot == shared.front) return 3;\n"
        "        shared.frames[slot - 1].hdr.seq = seq;\n"
        "        rk_canvas_publish(&shared, slot);\n"
        "        rk_canvas_release_slot(reserved, slot);\n"
        "    }\n"
        "    if (held->hdr.seq != 1) return 4;\n"
        "    rk_canvas_unpin(&shared);\n"
        "    struct rk_nv12_frame *latest = rk_canvas_pin(&shared);\n"
        "    return latest && latest->hdr.seq == 8 ? 0 : 5;\n"
        "}\n",
        encoding="utf-8",
    )
    lib_path = tmp_path / "canvas.dll"
    subprocess.run(
        [
            sys.executable, "-m", "ziglang", "cc", "-shared", "-O2", f"-I{ROOT / 's2'}",
            "-o", str(lib_path), str(shim),
        ],
        check=True,
    )
    assert ctypes.CDLL(str(lib_path)).publish_and_hold() == 0


def test_analog_conf_and_scan_results_parsing():
    sample = (
        "# band ch freq_mhz nf_hex rms est_dbm hit\n"
        "A 1 5865 0x0a77 120.00 -88 0\n"
        "R 5 5806 0x0a3c 412.50 -60 1\n"
        "F 4 5800 0x0a36 695.25 -52 1\n"
        "E 8 5945 0x0ac7 190.00 -80 0\n"
    )
    # Compile a tiny host shim against tinkerglass/twotoz_analog/analog_conf.h
    with tempfile.TemporaryDirectory(prefix="rk_test_conf_", ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        shim = tmp / "conf_shim.c"
        shim.write_text(
            '#include "analog_conf.h"\n'
            "int parse_and_check(const char *scan_txt, int *out_freq0, int *out_hits, int *out_freq1) {\n"
            "  rk_scan_list_t sc;\n"
            "  int n = rk_scan_parse(&sc, scan_txt);\n"
            "  if (n != 4) return -1;\n"
            "  *out_freq0 = sc.e[0].freq;\n"
            "  *out_hits = sc.hits;\n"
            "  *out_freq1 = sc.e[1].freq;\n"
            "  rk_conf_t c;\n"
            "  rk_conf_parse(&c, \"band=F\\nchannel=3\\nfreq_mhz=5800\\nlocked=1\\nrf_assist=0\\nstd=pal\\nscan_all=1\\n\");\n"
            "  if (c.band != 3 || c.channel != 3 || c.freq != 5800 || !c.locked || !c.rf_assist /* RF mode is gone: always on */ || c.std != 2 || !c.scan_all) return -2;\n"
            "  if (c.aspect != 0) return -10;\n"
            "  rk_conf_parse(&c, \"aspect=4:3\\r\\n\");\n"
            "  if (c.aspect != 1) return -11;\n"
            "  rk_conf_parse(&c, \"aspect=16:9\\n\");\n"
            "  if (c.aspect != 2) return -12;\n"
            "  rk_conf_parse(&c, \"aspect=4:30\\n\");\n"
            "  if (c.aspect != 0) return -13;\n"
            "  if (c.topbar != 1) return -3;   /* no topbar=/osd_mode= line: Auto */\n"
            "  rk_conf_parse(&c, \"band=R\\ntopbar=on\\n\");\n"
            "  if (c.topbar != 2) return -4;\n"
            "  rk_conf_parse(&c, \"topbar=off\\n\");\n"
            "  if (c.topbar != 0) return -5;\n"
            "  /* scan-progress.txt (U3 scan screen): the same rows under a progress line */\n"
            "  if (rk_scan_parse(&sc, \"# progress=2/39\\n# band ch freq_mhz nf_hex rms est_dbm hit\\nA 1 5865 0x0a77 5.44 -87 0\\nA 2 5845 0x0a63 89.52 -62 1\\n\") != 2) return -6;\n"
            "  if (sc.e[0].freq != 5845 || !sc.e[0].hit) return -7;\n"
            "  /* hit 2 = video (line sync found): first, even when a carrier is stronger */\n"
            "  if (rk_scan_parse(&sc, \"R 4 5769 0x0a17 96.00 -62 1\\nR 5 5806 0x0a3c 31.92 -71 2\\nR 6 5843 0x0a61 8.40 -83 0\\n\") != 3) return -8;\n"
            "  if (sc.e[0].freq != 5806 || sc.e[0].hit != 2 || sc.e[1].freq != 5769 || sc.hits != 2) return -9;\n"
            "  return 0;\n"
            "}\n",
            encoding="utf-8",
        )
        dll = tmp / "conf_shim.dll"
        subprocess.run(
            [
                sys.executable, "-m", "ziglang", "cc",
                "-shared", "-O2", f"-I{ROOT / 'tinkerglass' / 'twotoz_analog'}",
                "-o", str(dll), str(shim),
            ],
            check=True,
        )
        lib = ctypes.CDLL(str(dll))
        f0, hits, f1 = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        rc = lib.parse_and_check(sample.encode("utf-8"), ctypes.byref(f0), ctypes.byref(hits), ctypes.byref(f1))
        assert rc == 0
        assert hits.value == 2
        # Strongest hit F4 5800 must sort first, then hit R5 5806
        assert f0.value == 5800
        assert f1.value == 5806


def test_s2_block_sizes_and_latency_bins(tmp_path):
    src = tmp_path / "s2_transport.c"
    src.write_text(r'''
#include <assert.h>
#include "rk_bench.h"
#include "rk_demod_mode.h"

int main(void)
{
    assert(!rk_fm_block_mode(0x7fffu, 1));
    assert(!rk_fm_block_mode(RK_FM_CAP_SHORT_BLOCK, 0));
    assert(rk_fm_block_bytes(RK_FM_ASYNC_USB_FLAG) - 32u == 32736u);
    uint32_t mode = rk_fm_block_mode(RK_FM_CAP_SHORT_BLOCK, 1);
    assert(rk_fm_block_bytes(mode | RK_FM_IQ8X4_FLAG | RK_FM_DMA_HALVES_FLAG) - 32u == 16352u);
    assert(rk_bench_latency_bin(127999u) == 127u && rk_bench_latency_bin(128000u) == 128u);
    return 0;
}
''', encoding="utf-8")
    exe = tmp_path / "s2_transport"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2",
                    f"-I{ROOT / 's2'}", "-o", str(exe), str(src)], check=True)
    subprocess.run([str(exe)], check=True)


def test_cvbs_color_polarity_and_gap(tmp_path):
    shim = tmp_path / "polarity.c"
    shim.write_text(r"""
#include "rk_cvbs_demod.c"
static fm_cvbs_demod_t demod;
static unsigned rows, colors;
static void line_sink(const struct rk_cvbs_line *l) {
    ++rows;
    colors += l->color_locked;
}
void reset(int invert, int pal) {
    rows = colors = 0;
    fm_cvbs_init(&demod, 15360000, 1);
    demod.invert_fm = invert;
    demod.force_std = demod.detected_std = pal ? CVBS_STD_PAL : CVBS_STD_NTSC;
    demod.nom_line_samples = pal ? 983.04f : 15360000.0f / 15734.2657f;
    rk_cvbs_stream_begin(&demod);
    rk_cvbs_set_line_sink(line_sink);
}
int consume(const uint8_t *p, unsigned n, unsigned gap) { return rk_cvbs_feed(&demod, p, n, 0, gap); }
void flush(void) { rk_cvbs_feed_flush(&demod); }
unsigned get_hsync(void) { return demod.hsync_count; }
unsigned get_vsync(void) { return demod.vsync_count; }
unsigned get_rows(void) { return rows; }
unsigned get_colors(void) { return colors; }
const unsigned *get_fb(void) { return demod.fb; }
""", encoding="utf-8")
    dll = tmp_path / "polarity.dll"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-shared", "-O2",
                    f"-I{DEVICE}", f"-I{OPENDJI}", str(shim), "-o", str(dll)], check=True)
    lib = ctypes.CDLL(str(dll))
    lib.consume.argtypes = [ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint, ctypes.c_uint]
    lib.get_fb.restype = ctypes.POINTER(ctypes.c_uint32)

    fs, n_fields = 15360000, 6
    for pal in (False, True):
        lines = 312 if pal else 262
        nominal = fs / (15625.0 if pal else 15734.2657)
        fsc = 4433618.75 if pal else 3579545.45
        samples = _gen_synthetic_cvbs_fm_s8(fs, pal, n_fields, True).astype(np.float64)
        for field in range(n_fields):
            field_start = round(field * lines * nominal)
            for line in range(3, lines):
                start = field_start + round(line * nominal)
                phase = -0.9 if pal and line % 2 else 0.9
                for a, b, amplitude, offset in ((5.2, 8.0, 12, 0), (14.0, 48.0, 9, phase)):
                    n = np.arange(round(a * 1e-6 * fs), round(b * 1e-6 * fs))
                    # a camera's subcarrier runs on: the colour killer compares burst phases
                    samples[start + n] += amplitude * np.cos(2 * np.pi * fsc * (start + n) / fs + offset)

        result = []
        for invert in (0, 1):
            lib.reset(invert, pal)
            signal = np.round(-samples if invert else samples).astype(np.int8).view(np.uint8)
            fields = 0
            for off in range(0, len(signal), 60000):
                gap = 800 if off == 480000 else 0   # a known gap: the line count runs on
                data = signal[off + gap:off + 60000]
                for blk in (data[:14023], data[14023:30003], data[30003:]):   # uneven blocks
                    fields += lib.consume(blk.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)), len(blk), gap)
                    gap = 0
            lib.flush()
            stats = fields, lib.get_hsync(), lib.get_vsync(), lib.get_rows(), lib.get_colors()
            assert fields >= 4 and stats[-1] > 1000
            pixels = np.ctypeslib.as_array(lib.get_fb(), shape=(640 * (288 if pal else 240),))
            result.append((stats, pixels.view(np.uint8).copy()))
        # the FM sign is undone before anything else: the same picture, bit for bit
        assert result[1][0] == result[0][0]
        assert np.array_equal(result[1][1], result[0][1])


def test_release_hook_fits_and_reuses_usb_scratch(tmp_path):
    """The release hook (QuadFusion on the CP, G3 1600) fits the 24 KiB ITCM slot less the
    128 B header and reuses the USB scratch (no separate 64 KiB staging area)."""
    sys.path.insert(0, str(ROOT / "host"))
    from raven_analog import s2build

    hook = s2build.build(verbose=False, out=tmp_path / "hook.bin")
    assert hook.stat().st_size <= 24576 - 128, hook.stat().st_size
    elf = s2build.Elf(hook.with_suffix(".elf").read_bytes())
    assert 0 < elf.section_size(".bss") < 8 * 1024


def test_shared_canvas_reservations_exclude_front_reader_and_other_producer(tmp_path):
    source = tmp_path / "slots.c"
    source.write_text(r'''
#include <assert.h>
#include "rk_canvas.h"
static struct rk_canvas_shared shared;
int main(void)
{
    uint32_t reserved[RK_CANVAS_SLOTS] = {0};
    for (unsigned front = 0; front <= RK_CANVAS_SLOTS; front++) {
        for (unsigned reader = 0; reader <= RK_CANVAS_SLOTS; reader++) {
            shared.front = front;
            shared.reader = reader;
            unsigned taken[RK_CANVAS_SLOTS] = {0};
            unsigned n = 0, slot;
            while ((slot = rk_canvas_reserve(&shared, reserved)) != 0u) {
                assert(slot != front && slot != reader);
                assert(n < RK_CANVAS_SLOTS && reserved[slot - 1u] == 1u);
                taken[n++] = slot;
            }
            assert(n == RK_CANVAS_SLOTS - (front != 0u) - (reader && reader != front));
            if (n) {
                /* A composed frame becomes the front before the producer releases
                 * its reservation. The viewer can pin it between those two events. */
                rk_canvas_publish(&shared, taken[0]);
                assert(rk_canvas_pin(&shared) != 0);
                rk_canvas_release_slot(reserved, taken[0]);
                assert(rk_canvas_reserve(&shared, reserved) != taken[0]);
                /* Clear every slot between simulated UI handovers. */
            }
            for (unsigned i = 1; i <= RK_CANVAS_SLOTS; i++)
                rk_canvas_release_slot(reserved, i);
        }
    }
    /* Phase B: the decoder holds its previous field (the source of missing rows). The hold
     * survives the main thread's release of the handed-over reservation, and only drop_hold
     * frees the slot. */
    shared.front = shared.reader = 0;
    unsigned held = rk_canvas_reserve(&shared, reserved);
    assert(held);
    rk_canvas_hold_slot(reserved, held);
    rk_canvas_release_slot(reserved, held);
    assert(reserved[held - 1u] == RK_CANVAS_HOLD);
    for (unsigned i = 0; i < RK_CANVAS_SLOTS - 1u; i++) assert(rk_canvas_reserve(&shared, reserved) != held);
    assert(!rk_canvas_reserve(&shared, reserved));
    rk_canvas_drop_hold(reserved, held);
    assert(rk_canvas_reserve(&shared, reserved) == held);
    for (unsigned i = 1; i <= RK_CANVAS_SLOTS; i++) rk_canvas_release_slot(reserved, i);
    struct rk_canvas_header header = {0};
    rk_canvas_set_rx_us(&header, UINT64_C(0x100000123));
    assert(!rk_canvas_rx_us(&header)); /* never interpret a legacy header */
    header.reserved[RK_CANVAS_FIELD_META] = RK_CANVAS_FIELD_TAG;
    assert(rk_canvas_rx_us(&header) == UINT64_C(0x100000123));
    rk_canvas_video0_bench(&shared, 6000, 5000);
    rk_canvas_video0_bench(&shared, 6000, 8100);
    assert(shared.rx_to_video0_hist[2] == 1u && shared.rx_to_video0_max_us == 2100u);
    struct rk_video0_timing *t = &shared.video0_timing[RK_VIDEO0_RETURN];
    rk_video0_timing_add(t, 6000, 5000);
    rk_video0_timing_add(t, 0, 7000);
    assert(t->count == 0u);
    rk_video0_timing_add(t, 5000, 7000);
    rk_video0_timing_add(t, 5000, 6000);
    assert(t->count == 2u && t->sum_us == 3000u && t->max_us == 2000u);
    const unsigned heights[] = {240u, 288u, 360u};
    for (unsigned i = 0u; i < 3u; i++) {
        assert(rk_canvas_valid_height(heights[i]));
        for (unsigned step = 1u; step <= 2u; step++) {
            unsigned src = heights[i] / step;
            unsigned dst = RK_CANVAS_HEIGHT / step;
            assert(rk_scale_row_start(0u, src, dst) == 0u);
            assert(rk_scale_row_start(src, src, dst) == dst);
            for (unsigned row = 0; row < src; row++) {
                unsigned lo = rk_scale_row_start(row, src, dst);
                unsigned hi = rk_scale_row_start(row + 1u, src, dst);
                assert(lo < hi && hi <= dst);
                for (unsigned y = lo; y < hi; y++) assert(y * src / dst == row);
            }
        }
    }
    assert(!rk_canvas_valid_height(0u) && !rk_canvas_valid_height(361u));
    return 0;
}
''', encoding="utf-8")
    exe = tmp_path / "slots"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG",   # keep the asserts
                    f"-I{ROOT / 's2'}", str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)


def test_aircraft_priority_rows_map_to_original_dji_indices(tmp_path):
    source = tmp_path / "aircraft.c"
    source.write_text(r'''
#include <assert.h>
#include "aircraft_order.h"

int main(void)
{
    const struct rk_aircraft_order no_rows = {0, -1, -1};
    assert(rk_aircraft_analog_row(&no_rows) == -1);
    for (int n = 2; n <= 32; n++) {
        for (int o4 = -2; o4 < n; o4++) {
            for (int pro = -2; pro < n; pro++) {
                struct rk_aircraft_order order = {n, o4, pro};
                if (o4 < 0 || pro < 0 || o4 == pro) {
                    assert(rk_aircraft_analog_row(&order) == n);
                    for (int row = 0; row < n; row++)
                        assert(rk_aircraft_stock_row(&order, row) == row);
                    continue;
                }
                assert(rk_aircraft_analog_row(&order) == 2);
                assert(rk_aircraft_stock_row(&order, 0) == pro);
                assert(rk_aircraft_stock_row(&order, 1) == o4);
                assert(rk_aircraft_stock_row(&order, 2) == -1);
                int previous = -1;
                for (int row = 0; row <= n; row++) {
                    if (row == 2) continue;
                    int stock = rk_aircraft_stock_row(&order, row);
                    assert(stock >= 0 && stock < n);
                    assert(rk_aircraft_view_row(&order, stock) == row);
                    if (row >= 3) {
                        assert(stock > previous && stock != o4 && stock != pro);
                        previous = stock;
                    }
                }
            }
        }
    }
    return 0;
}
''', encoding="utf-8")
    exe = tmp_path / "aircraft"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2",
                    f"-I{ROOT / 'tinkerglass' / 'twotoz_analog' / 'native_ui'}", str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)


def test_beam_stripe_queue_and_scanout_deadlines(tmp_path):
    source = tmp_path / "beam.c"
    source.write_text(r'''
#include <assert.h>
#include "rk_canvas.h"

int main(void)
{
    struct rk_beam_ring ring = {0};
    ring.read = ring.write = UINT32_MAX - 2u;
    assert(!rk_beam_peek(&ring));
    for (unsigned i = 0; i < RK_BEAM_SLOTS; i++) {
        struct rk_beam_stripe *stripe = rk_beam_reserve(&ring);
        assert(stripe);
        stripe->field = i + 1u;
        assert(i || !rk_beam_peek(&ring));
        rk_beam_submit(&ring);
    }
    const struct rk_beam_stripe *pinned = rk_beam_peek(&ring);
    assert(pinned->field == 1u && !rk_beam_reserve(&ring));
    assert(pinned->field == 1u && ring.overflow == 1u);
    for (unsigned i = 0; i < RK_BEAM_SLOTS; i++) {
        assert(rk_beam_peek(&ring)->field == i + 1u);
        rk_beam_consume(&ring);
    }
    assert(!rk_beam_peek(&ring));

    struct rk_beam_clock clock = {100000u, 16683u, 1144u, 16u};
    assert(rk_beam_clock_matches(&clock, 240u));
    assert(!rk_beam_clock_matches(&clock, 288u));
    assert(!rk_beam_clock_matches(&clock, 360u));
    assert(rk_beam_target_window(&clock, 112000u, 0u, 36u, RK_BEAM_MIN_LEAD_US, RK_BEAM_MAX_START_LEAD_US) == 116683u);
    assert(!rk_beam_can_write_lead(&clock, 116683u, 99999u, 0u, 36u, RK_BEAM_MIN_LEAD_US));
    assert(!rk_beam_can_write_lead(&clock, 116683u, 101900u, 1030u, 1070u, RK_BEAM_MIN_LEAD_US));
    assert(!rk_beam_can_write_lead(&clock, 116683u, 116000u, 0u, 36u, RK_BEAM_MIN_LEAD_US));
    assert(rk_beam_can_write_lead(&clock, 116683u, 121000u, 400u, 440u, RK_BEAM_MIN_LEAD_US));
    assert(!rk_beam_can_write_lead(&clock, 133366u, 134000u, 400u, 440u, RK_BEAM_MIN_LEAD_US));

    clock.period_us = 10000u;
    assert(!rk_beam_clock_matches(&clock, 240u));
    assert(!rk_beam_clock_matches(&clock, 288u));
    clock.period_us = 20000u;
    assert(rk_beam_clock_matches(&clock, 288u));
    return 0;
}
''', encoding="utf-8")
    exe = tmp_path / "beam"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2",
                    f"-I{ROOT / 's2'}", str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)


def test_beam_panel_timing_factorization_skew_and_camera_rate(tmp_path):
    source = tmp_path / "beam_timing.c"
    source.write_text(r'''
#include <assert.h>
#include "rk_canvas.h"

int main(void)
{
    /* 1. Integer (h, v) panel timing factorization for NTSC (59.94 Hz) and PAL (50 Hz) */
    uint32_t h = 0, v = 0;
    assert(rk_beam_choose_timing_mode(240u, 16683333u, 1825, 1200u, 0, &h, &v));
    assert(v >= RK_BEAM_V_MIN && v <= RK_BEAM_V_MAX && h > RK_BEAM_PANEL_W + 164u);
    double want_ntsc_px = 16683.333 * 237.6 * (1.0 + 18.25e-6) * (1.0 + 12.0e-6 + 2.0e-6);
    double got_ntsc_px = (double)h * (double)v;
    assert(got_ntsc_px >= want_ntsc_px);
    assert((got_ntsc_px / want_ntsc_px - 1.0) < 12.0e-6);

    uint32_t hp = 0, vp = 0;
    assert(rk_beam_choose_timing_mode(288u, 20000000u, -2250, 800u, 0, &hp, &vp));
    assert(vp >= RK_BEAM_V_MIN && vp <= RK_BEAM_V_MAX && hp > RK_BEAM_PANEL_W + 164u);
    double want_pal_px = 20000.0 * 237.6 * (1.0 - 22.50e-6) * (1.0 + 8.0e-6 + 2.0e-6);
    double got_pal_px = (double)hp * (double)vp;
    assert(got_pal_px >= want_pal_px);
    assert((got_pal_px / want_pal_px - 1.0) < 12.0e-6);
    assert(!rk_beam_choose_timing_mode(360u, 16683333u, 0, 0, 0, &h, &v));

    /* 2. Minimum-delay-per-second clock skew estimator across USB jitter & sample gap */
    struct rk_beam_skew sk;
    rk_beam_skew_init(&sk, 0);
    const double true_skew = 18.5e-6; /* panel monotonic clock +18.5 ppm faster than radio */
    const double blk_us = 32736.0 * 1000000.0 / 15360000.0;
    double radio_t = 0.0;
    uint32_t lcg = 1234567u;
    for (unsigned i = 0; i < 6500; i++) {
        if (i == 3000) {
            /* Mid-stream sample gap must bank prior slope without corrupting skew */
            rk_beam_skew_gap(&sk);
            radio_t += 50000.0;
        }
        radio_t += blk_us;
        lcg = lcg * 1664525u + 1013904223u;
        /* Ensure near-zero minimum jitter occurs several times per second */
        double jitter_us = ((i % 47u) == 0u) ? 5.0 : (double)((lcg >> 16) % 850u);
        double rx_us = 500000.0 + radio_t * (1.0 + true_skew) + jitter_us;
        rk_beam_skew_add(&sk, blk_us, rx_us);
    }
    int32_t est_x100 = rk_beam_skew_ppm_x100(&sk);
    assert(est_x100 >= 1650 && est_x100 <= 2050);

    /* 3. Two-field camera rate & warm-up estimator across 0.5H interlaced alternation */
    struct rk_beam_rate rt;
    rk_beam_rate_reset(&rt);
    const uint32_t fs = 15360000u;
    const double line_pal = (double)fs / 15625.0;
    double origin = 1000.0;
    uint32_t field_ns = 0, warm_x100 = 0;
    int got_rate = 0;
    for (unsigned f = 0; f < 70; f++) {
        /* Inject one wild sync outlier on field 25; interquartile trimmed mean must reject it */
        double reported = (f == 25u) ? (origin + 45.0) : origin;
        if (rk_beam_rate_add_field(&rt, reported, 1, fs, &field_ns, &warm_x100))
            got_rate = 1;
        /* Odd/even 312 vs 313 lines (sum of 2 fields = 625.0 lines) + mild thermal slowdown */
        double lines = (f & 1u) ? 313.0 : 312.0;
        origin += lines * line_pal + 0.04 * (double)f * 0.01;
    }
    assert(got_rate);
    assert(field_ns >= 19999800u && field_ns <= 20001000u);
    assert(warm_x100 <= RK_BEAM_MAX_WARM_PPM_X100);
    return 0;
}
''', encoding="utf-8")
    exe = tmp_path / "beam_timing"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2",
                    f"-I{ROOT / 's2'}", str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)


def test_beam_pacer_recovers_from_single_late_stripes_and_bounds_resyncs(tmp_path):
    source = tmp_path / "beam_pacer.c"
    source.write_text(r'''
#include <assert.h>
#include "rk_canvas.h"

int main(void)
{
    const uint32_t T = 16683u;
    struct rk_beam_clock clock = {100000u, T, 1144u, 16u};
    struct rk_beam_pacer p;
    rk_beam_pacer_init(&p);

    /* 1. Initial 30 fields straddling the VSync wrap seam (~100 us late .. +80 us ahead):
     *    unwrapping around `last` must compute a clean phase_shift_us landing at AIM (1600 us)! */
    uint64_t row0_off = rk_beam_row_time(&clock, 0u, 0u);
    for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&p);
        int64_t jitter = (f == 5u) ? 350 : ((int64_t)(f % 5u) * 20 - 40); /* around 0 seam */
        uint64_t scan_t = clock.edge_us + (uint64_t)f * T + row0_off;
        uint64_t ready_t = (uint64_t)((int64_t)scan_t - jitter);
        rk_beam_pacer_observe_row(&p, &clock, 0u, ready_t);
        int done = rk_beam_pacer_finish_field(&p, T);
        assert(done == (f + 1u == RK_BEAM_WINDOW_FIELDS));
    }
    assert(!p.phase_aligned && p.need_phase_sync && !p.fallback_whole);

    /* Apply the computed VSync phase shift to clock.edge_us and verify post-shift lead == ~1600 us! */
    clock.edge_us += p.phase_shift_us;
    rk_beam_pacer_mark_synced(&p);
    assert(p.phase_aligned && p.syncs_used == 1u);

    /* 2. Run 3 windows of 30 fields where TWO fields per window suffer heavy OS stalls (-400 us late!).
     *    Because `least[2]` (3rd-worst) is healthy (~1600 us), ZERO re-syncs or fallbacks may occur! */
    for (unsigned w = 0; w < 3u; w++) {
        for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
            rk_beam_pacer_begin_field(&p);
            uint64_t scan_t = clock.edge_us + (uint64_t)(w * 30u + f + 1u) * T + row0_off;
            if (f == 7u || f == 19u) {
                /* Single late stripe / field stall! */
                rk_beam_pacer_observe_row(&p, &clock, 0u, scan_t + 400u);
                rk_beam_pacer_note_late_field(&p, -400);
            } else {
                rk_beam_pacer_observe_row(&p, &clock, 0u, scan_t - 1600u);
            }
            rk_beam_pacer_finish_field(&p, T);
        }
        assert(p.phase_aligned && !p.need_phase_sync && !p.fallback_whole);
        assert(p.bad_windows == 0u && p.syncs_used == 1u);
        assert(p.last_third_lead >= 1500 && p.last_third_lead <= 1700);
    }

    /* 3. Sustained drift across 3 consecutive 30-field windows must request re-syncs up to
     *    RK_BEAM_MAX_PANEL_SYNCS (3), and only THEN enter fallback_whole (which resets on new signal). */
    while (!p.fallback_whole) {
        for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
            rk_beam_pacer_begin_field(&p);
            rk_beam_pacer_note_late_field(&p, -200);
            rk_beam_pacer_finish_field(&p, T);
        }
        if (p.need_phase_sync)
            rk_beam_pacer_mark_synced(&p);
    }
    assert(p.syncs_used == RK_BEAM_MAX_PANEL_SYNCS);
    assert(p.fallback_whole == 1u);

    rk_beam_pacer_reset_signal(&p);
    assert(!p.fallback_whole && p.syncs_used == 0u && !p.phase_aligned);
    return 0;
}
''', encoding="utf-8")
    exe = tmp_path / "beam_pacer"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2",
                    f"-I{ROOT / 's2'}", str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)



def test_usb_tx_pool_swaps_only_with_all_five_requests_held(tmp_path):
    """s2/rk_usb_pool.h against a model of the fw-1600 f_bulk write pool (docs/USB-TX-POOL.md).
    32-bit target: the driver keeps 32-bit pointers in its request and pool structs."""
    source = tmp_path / "pool.c"
    source.write_text(r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#define ST_OK 0u
#define ST_FORBIDDEN 0xe0000001u
#define ST_NO_LOCK 0xe0000003u
#define ST_BAD_CFG 0xe0000011u
#define RK_USB_POOL_HOST_TEST
static void *pool_get(void *pool, uint32_t ticks);
static void req_release(void *req);
#define RK_USB_POOL_GET(pool, ticks) pool_get(pool, ticks)
#define RK_USB_REQ_RELEASE(req) req_release(req)
static uint8_t g_usb_pool[5][32768] __attribute__((aligned(32)));
static uint32_t g_attr_ours = 0x13000001u, g_attr_stock = 0x13000001u;
static uint32_t rk_mpu_attr(uint32_t a)
{
    return a - (uint32_t)(uintptr_t)g_usb_pool < sizeof(g_usb_pool) ? g_attr_ours : g_attr_stock;
}
#include "rk_usb_pool.h"

/* request object: 8 B header, handle h (data, off, cap, len, ...), stock data at h + 0x34 */
static uint32_t objs[5][(0x3c + 2048) / 4];
static uint32_t *reqs[5];
static int free_[5], in_flight = -1, gets, releases;
static uint32_t ops[4] = {0, 0, 0, RK_AP_BULK_WRITE};
static struct { uint32_t pad[7]; uint32_t ops; uint8_t rest[0xb4 - 0x20]; uint32_t wrap; } bulk;
static uint32_t wrap[16];

static void *pool_get(void *pool, uint32_t ticks)
{
    (void)ticks;
    assert(pool == (uint8_t *)wrap + 4);
    for (int i = 0; i < 5; i++)
        if (free_[i] && i != in_flight) { free_[i] = 0; gets++; return reqs[i]; }
    return NULL;
}

static void req_release(void *req)
{
    for (int i = 0; i < 5; i++) if (reqs[i] == req) { assert(!free_[i]); free_[i] = 1; releases++; return; }
    assert(0);
}

static void reset(void)
{
    for (int i = 0; i < 5; i++) {
        reqs[i] = objs[i] + 2;
        reqs[i][0] = (uint32_t)(uintptr_t)reqs[i] + 0x34u;
        reqs[i][2] = 2048u;
        free_[i] = 1;
    }
    in_flight = -1; gets = releases = 0;
}

static void *dev(void) { return (uint8_t *)&bulk + 0x1c; }

static void all_stock(void)
{
    for (int i = 0; i < 5; i++)
        assert(reqs[i][0] == (uint32_t)(uintptr_t)reqs[i] + 0x34u && reqs[i][2] == 2048u && free_[i]);
}

int main(void)
{
    uint32_t out[4];
    bulk.ops = (uint32_t)(uintptr_t)ops;
    bulk.wrap = (uint32_t)(uintptr_t)wrap;
    wrap[1 + 0x14 / 4] = (uint32_t)(uintptr_t)reqs;
    wrap[1 + 0x18 / 4] = 5u;
    reset();

    /* larger buffers: every request now copies into its own 32 KiB buffer */
    assert(rk_usb_pool_set(dev(), 32768u, out) == ST_OK);
    assert(out[0] == 32768u && out[1] == 5u && gets == 5 && releases == 5);
    for (int i = 0; i < 5; i++) {
        uint32_t d = reqs[i][0] - (uint32_t)(uintptr_t)g_usb_pool;
        assert(d < sizeof(g_usb_pool) && d % 32768u == 0 && reqs[i][2] == 32768u && free_[i]);
        for (int j = 0; j < i; j++) assert(reqs[i][0] != reqs[j][0]);
    }
    /* resize while already swapped, then back to the inline stock buffers */
    assert(rk_usb_pool_set(dev(), 8192u, out) == ST_OK && out[0] == 8192u);
    assert(rk_usb_pool_set(dev(), 0u, out) == ST_OK && out[0] == 2048u);
    all_stock();

    /* one request still IN_FLIGHT: nothing changes, the four held go back */
    reset(); in_flight = 2;
    assert(rk_usb_pool_set(dev(), 32768u, out) == ST_NO_LOCK);
    assert(gets == 4 && releases == 4 && out[1] == 0u);
    in_flight = -1; all_stock();

    /* sizes outside the reserved window or not whole packets */
    reset();
    assert(rk_usb_pool_set(dev(), 65536u, out) == ST_BAD_CFG);
    assert(rk_usb_pool_set(dev(), 1000u, out) == ST_BAD_CFG);
    assert(gets == 0); all_stock();

    /* a request that points somewhere we don't know: refuse, change nothing */
    reset(); reqs[3][0] = 0x12345678u;
    assert(rk_usb_pool_set(dev(), 16384u, out) == ST_FORBIDDEN && gets == releases);
    reqs[3][0] = (uint32_t)(uintptr_t)reqs[3] + 0x34u; all_stock();

    /* different memory type than the stock pool (e.g. write-back cached): refuse */
    reset(); g_attr_ours = 0x13030001u;
    assert(rk_usb_pool_set(dev(), 32768u, out) == ST_FORBIDDEN && gets == 0);
    assert(rk_usb_pool_set(dev(), 0u, out) == ST_OK);   /* restoring is always allowed */
    g_attr_ours = g_attr_stock;

    /* not the fw-1600 bulk driver or not a five-request pool */
    reset(); ops[3] = 0x1234u;
    assert(rk_usb_pool_set(dev(), 32768u, out) == ST_FORBIDDEN && gets == 0);
    ops[3] = RK_AP_BULK_WRITE; wrap[1 + 0x18 / 4] = 4u;
    assert(rk_usb_pool_set(dev(), 32768u, out) == ST_FORBIDDEN && gets == 0);
    all_stock();
    return 0;
}
''', encoding="utf-8")
    exe = tmp_path / ("pool.exe" if sys.platform == "win32" else "pool")
    target = "x86-windows-gnu" if sys.platform == "win32" else "x86-linux-musl"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", target, "-O2",
                    f"-I{ROOT / 's2'}", str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True)
