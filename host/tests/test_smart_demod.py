"""Raven SmartDemod (s2/demods/fm_quad/rk_smart_demod.h) host reference & SINAD/click sweep tests.

Compares Raven's exact baseline IQ16 discriminator (quad_phase.S / quad_phase.inc) against
three C5VRX-inspired causal fixed-point candidates (nonlinear phase-error limiter, upstream
phase-domain click suppressor, clz-based confidence tracker, and combined) on identical
synthetic 15.36 MS/s FM-modulated PAL/NTSC IQ streams."""
import ctypes
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
QUAD = ROOT / "s2" / "demods" / "fm_quad"
FS = 15_360_000.0


@pytest.fixture(scope="module")
def sd_lib(tmp_path_factory):
    d = tmp_path_factory.mktemp("smartdemod")
    angle_c = d / "quad_angle.c"
    with angle_c.open("w", encoding="utf-8") as f:
        subprocess.run([sys.executable, str(QUAD / "gen_angle.py")], stdout=f, check=True)
    shim_c = d / "shim.c"
    shim_c.write_text(
        '#include "rk_smart_demod.h"\n'
        'extern const uint8_t quad_angle[];\n'
        'void sd_run(const uint32_t *iq16, uint8_t *fm, uint32_t n, int mode,\n'
        '            struct rk_smartdemod_state *st, int do_reset) {\n'
        '    if (do_reset) rk_smartdemod_reset(st);\n'
        '    rk_smartdemod_run(iq16, fm, n, st, quad_angle, mode);\n'
        '}\n'
        'uint32_t sd_state_size(void) { return (uint32_t)sizeof(struct rk_smartdemod_state); }\n',
        encoding="utf-8",
    )
    dll = d / ("sd.dll" if sys.platform == "win32" else "sd.so")
    r = subprocess.run(
        [sys.executable, "-m", "ziglang", "cc", "-shared", "-O2", "-Wall", "-Wextra", "-Werror",
         f"-I{QUAD}", str(shim_c), str(angle_c), "-o", str(dll)],
        capture_output=True, text=True,
    )
    if r.returncode and "No module named ziglang" in r.stderr:
        pytest.skip("ziglang not installed")
    assert r.returncode == 0, r.stderr
    lib = ctypes.CDLL(str(dll))
    lib.sd_state_size.restype = ctypes.c_uint32
    return lib


def _pack_iq16(z: np.ndarray, scale: float = 8000.0) -> np.ndarray:
    i16 = np.clip(np.round(z.real * scale), -32767, 32767).astype(np.int16)
    q16 = np.clip(np.round(z.imag * scale), -32767, 32767).astype(np.int16)
    return i16.astype(np.uint16).astype(np.uint32) | (q16.astype(np.uint16).astype(np.uint32) << 16)


def _run_mode(lib, iq_u32: np.ndarray, mode: int, chunks=None) -> np.ndarray:
    n = len(iq_u32)
    out = np.zeros(n, dtype=np.uint8)
    st = (ctypes.c_uint8 * lib.sd_state_size())()
    if chunks is None:
        lib.sd_run(iq_u32.ctypes.data_as(ctypes.c_void_p),
                   out.ctypes.data_as(ctypes.c_void_p),
                   ctypes.c_uint32(n), ctypes.c_int(mode), st, ctypes.c_int(1))
    else:
        pos = 0
        first = 1
        ci = 0
        while pos < n:
            c = min(chunks[ci % len(chunks)], n - pos)
            ci += 1
            lib.sd_run(iq_u32[pos:].ctypes.data_as(ctypes.c_void_p),
                       out[pos:].ctypes.data_as(ctypes.c_void_p),
                       ctypes.c_uint32(c), ctypes.c_int(mode), st, ctypes.c_int(first))
            first = 0
            pos += c
    return out.view(np.int8)


def _synth_fm_iq(n: int, cn_db: float, f_luma: float = 250_000.0, f_chroma: float = 4_433_618.75,
                 df_luma: float = 2_200_000.0, df_chroma: float = 700_000.0,
                 f_off: float = 0.0, seed: int = 42, fade_null: bool = False) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    t = np.arange(n, dtype=np.float64) / FS
    # Instantaneous frequency in Hz (luma tone + colour subcarrier + carrier offset)
    bb = df_luma * np.sin(2.0 * np.pi * f_luma * t) + df_chroma * np.sin(2.0 * np.pi * f_chroma * t)
    inst_f = f_off + bb
    phi = np.cumsum(2.0 * np.pi * inst_f / FS)
    amp = np.ones(n, dtype=np.float64)
    if fade_null:
        # Deep Rayleigh-like multipath dips to stress carrier-null click suppression
        env = 0.55 + 0.45 * np.cos(2.0 * np.pi * 1200.0 * t)
        amp = np.clip(env, 0.12, 1.0)
    sig = amp * np.exp(1j * phi)
    sig_pow = np.mean(np.abs(sig) ** 2)
    noise_pow = sig_pow / (10.0 ** (cn_db / 10.0))
    sigma = np.sqrt(noise_pow / 2.0)
    noise = sigma * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return _pack_iq16(sig + noise, scale=6000.0), bb


def _sinad_and_chroma(fm_s8: np.ndarray, f_luma: float, f_chroma: float) -> tuple[float, float, int]:
    # Discard initial 64-sample transient; compute windowed FFT power at luma & chroma bins
    x = fm_s8[64:].astype(np.float64)
    m = len(x)
    w = np.hanning(m)
    spec = np.abs(np.fft.rfft(x * w)) ** 2
    freqs = np.fft.rfftfreq(m, 1.0 / FS)

    def band_snr(fc: float, bw: float) -> float:
        sig_mask = np.abs(freqs - fc) <= 25_000.0
        band_mask = (np.abs(freqs - fc) <= bw) & (~sig_mask) & (freqs > 20_000.0)
        p_sig = float(np.sum(spec[sig_mask]))
        p_noise = float(np.sum(spec[band_mask])) + 1e-12
        return 10.0 * np.log10(p_sig / p_noise)

    luma_sinad = band_snr(f_luma, 1_500_000.0)
    chroma_snr = band_snr(f_chroma, 600_000.0)
    clicks = int(np.sum(np.abs(fm_s8[64:].astype(np.int32)) >= 108))
    return luma_sinad, chroma_snr, clicks


def test_smartdemod_streaming_chunk_invariance(sd_lib):
    """All 8 SmartDemod modes must produce bit-identical output across arbitrary block boundaries."""
    iq, _ = _synth_fm_iq(4096, cn_db=10.0, f_off=600_000.0, fade_null=True, seed=7)
    splits = [1, 3, 7, 13, 31, 64, 129, 257, 513]
    for mode in (0, 1, 2, 3, 4, 5, 6, 7):
        whole = _run_mode(sd_lib, iq, mode)
        chunked = _run_mode(sd_lib, iq, mode, chunks=splits)
        assert np.array_equal(whole, chunked), f"mode {mode} broke across chunk boundaries"


def test_smartdemod_clean_signal_transparency(sd_lib):
    """On clean strong PAL/NTSC signals (including +1 MHz carrier offset), lossless SmartDemod
    candidates (1..6) must preserve luma SINAD and colour subcarrier SNR within 0.15 dB."""
    for f_chroma in (4_433_618.75, 3_579_545.45):
        iq, _ = _synth_fm_iq(32768, cn_db=28.0, f_chroma=f_chroma, f_off=1_000_000.0, seed=11)
        base_l, base_c, _ = _sinad_and_chroma(_run_mode(sd_lib, iq, 0), 250_000.0, f_chroma)
        for mode in (1, 2, 3, 4, 5, 6):
            l_db, c_db, _ = _sinad_and_chroma(_run_mode(sd_lib, iq, mode), 250_000.0, f_chroma)
            assert l_db >= base_l - 0.15, f"mode {mode} degraded clean luma SINAD ({l_db:.2f} vs {base_l:.2f})"
            assert c_db >= base_c - 0.15, f"mode {mode} degraded clean chroma SNR ({c_db:.2f} vs {base_c:.2f})"
        # Static pre-FM FIR (mode 7) preserves luma (> base_l - 0.5 dB) while attenuating wide-offset chroma
        l7_db, c7_db, _ = _sinad_and_chroma(_run_mode(sd_lib, iq, 7), 250_000.0, f_chroma)
        assert l7_db >= base_l - 0.5, f"chan_imp degraded clean luma too much ({l7_db:.2f} vs {base_l:.2f})"
        assert c7_db > 15.0, f"chan_imp collapsed clean chroma ({c7_db:.2f} dB)"


def test_smartdemod_paired_impulse_and_edge_preservation(sd_lib):
    """Paired opposite-sign phase-impulse canceller must suppress doublets (including +/-pi wraps)
    even with high DC carrier offset while leaving sharp 1-sample square-wave video steps crisp."""
    for kick in (0.72, 0.88):
        n = 4096
        # Carrier at +1.5 MHz (~25 FM_S8 codes) with a sharp sync-like square step at n//2..3*n//4
        inst_f = np.full(n, 1_500_000.0, dtype=np.float64)
        inst_f[n // 2:3 * n // 4] = -1_800_000.0  # -3.3 MHz instantaneous video step (~55 codes)
        phi = np.cumsum(2.0 * np.pi * inst_f / FS)
        rng = np.random.default_rng(123)
        spike_pos = np.arange(300, n // 2 - 100, 120)
        for idx in spike_pos:
            phi[idx] -= kick * np.pi
        z = np.exp(1j * phi) + 0.01 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
        iq = _pack_iq16(z, scale=6000.0)

        base = _run_mode(sd_lib, iq, 0).astype(np.int32)
        pair = _run_mode(sd_lib, iq, 5).astype(np.int32)
        smart = _run_mode(sd_lib, iq, 6).astype(np.int32)

        base_outliers = int(np.sum(np.abs(base[100:n // 2 - 20] - 25) >= 60))
        pair_outliers = int(np.sum(np.abs(pair[100:n // 2 - 20] - 25) >= 60))
        smart_outliers = int(np.sum(np.abs(smart[100:n // 2 - 20] - 25) >= 60))
        assert base_outliers >= 2 * len(spike_pos) - 2
        assert pair_outliers == 0, f"pair_imp left outliers for kick={kick}*pi ({pair_outliers} vs {base_outliers})"
        assert smart_outliers == 0, f"smart left outliers for kick={kick}*pi ({smart_outliers})"

        # Verify sharp video transition settles cleanly with correct steady levels
        assert abs(float(np.mean(pair[n // 2 + 16:3 * n // 4 - 16])) - (-30.0)) < 2.0
        assert abs(float(np.mean(smart[n // 2 + 16:3 * n // 4 - 16])) - (-30.0)) < 2.0


def test_smartdemod_weak_signal_and_click_sweep(sd_lib):
    """Compare baseline vs all SmartDemod candidates across threshold C/N (6..12 dB) + multipath dips.
    Smart (conf-gated IQ + pair_imp + combined) must beat combined on multipath SINAD & chroma."""
    names = {0: "baseline", 1: "nl_track", 2: "click", 3: "conf", 4: "combined",
             5: "pair_imp", 6: "smart", 7: "chan_imp"}
    for cn_db in (6.0, 8.0, 10.0, 12.0):
        iq, _ = _synth_fm_iq(32768, cn_db=cn_db, fade_null=(cn_db <= 8.0), seed=int(cn_db * 10))
        res = {}
        for mode in (0, 1, 2, 3, 4, 5, 6, 7):
            res[mode] = _sinad_and_chroma(_run_mode(sd_lib, iq, mode), 250_000.0, 4_433_618.75)
        print(f"\nC/N={cn_db:4.1f} dB:")
        for mode in (0, 1, 2, 3, 4, 5, 6, 7):
            l_db, c_db, clk = res[mode]
            print(f"  {names[mode]:8s}: luma_SINAD={l_db:5.2f} dB  chroma_SNR={c_db:5.2f} dB  clicks={clk}")
        if cn_db <= 8.0:
            # At threshold with multipath nulls, click/combined/smart must eliminate extreme clicks
            assert res[2][2] < res[0][2], f"click mode did not reduce clicks at {cn_db} dB"
            assert res[4][2] < res[0][2], f"combined mode did not reduce clicks at {cn_db} dB"
            assert res[6][2] < res[0][2], f"smart mode did not reduce clicks at {cn_db} dB"
            assert res[5][2] < res[0][2], f"pair_imp mode did not reduce clicks at {cn_db} dB"
            assert res[4][0] >= res[0][0] - 0.1, f"combined degraded threshold luma SINAD at {cn_db} dB"
            # Full SmartDemod (mode 6) should outperform combined (mode 4) in multipath threshold fade
            assert res[6][0] > res[4][0], f"smart did not beat combined luma SINAD at {cn_db} dB"
            assert res[6][1] > res[4][1], f"smart did not beat combined chroma SNR at {cn_db} dB"


def test_smartdemod_host_throughput(sd_lib):
    """Sanity benchmark confirming all candidates sustain >15.36 MS/s real-time budget easily."""
    import time
    iq, _ = _synth_fm_iq(65536, cn_db=8.0, fade_null=True, seed=55)
    iq_big = np.tile(iq, 16)  # 1,048,576 samples
    n = len(iq_big)
    out = np.zeros(n, dtype=np.uint8)
    st = (ctypes.c_uint8 * sd_lib.sd_state_size())()
    for mode, name in ((0, "baseline"), (4, "combined"), (5, "pair_imp"), (6, "smart")):
        t0 = time.perf_counter()
        sd_lib.sd_run(iq_big.ctypes.data_as(ctypes.c_void_p), out.ctypes.data_as(ctypes.c_void_p),
                      ctypes.c_uint32(n), ctypes.c_int(mode), st, ctypes.c_int(1))
        dt = time.perf_counter() - t0
        msps = n / dt / 1e6
        print(f"throughput {name:8s}: {msps:6.1f} MS/s ({dt * 1e3:5.2f} ms / 1M samples)")
        assert msps > 20.0, f"{name} too slow on host ({msps:.1f} MS/s)"
