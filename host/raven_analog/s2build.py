"""Build the Sparrow2 images for QuadFusion (default profile g3_1600, Goggles 3 fw 01.00.1600).

    python -m raven_analog.s2build hook                 build/rk_s2_hook_g3_1600_fm_quad.bin (AP hook)
    python -m raven_analog.s2build cp-fusion            build/rk_cp_fusion_g3_1600.bin (CP image)
    python -m raven_analog.s2build cp-fusion --profile n3_0900   build/rk_cp_fusion_n3_0900.bin

Both images take their addresses from s2/profiles/<id>.json (see raven_analog.profiles): the hook
gets profile_gen.h (AP symbols) and rk_cp_gen.h (CP constants), the CP image gets rk_cp_gen.h and
the linker script rk_cp_fusion.ld (ITCM window, stack page), all generated into the build
directory.

Toolchain: $CC (clang + lld), else clang on PATH, else Zig from pip (`pip install ziglang`), so
a plain Windows/Linux/macOS Python is enough. The ELF -> .bin step and the checks are done here
in Python, so llvm-objcopy / llvm-nm are not needed either. Undefined symbols (a call into libc,
say) already fail at link time: there is nothing to link against.
"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from . import profiles

ROOT = Path(__file__).resolve().parents[2]
S2 = ROOT / "s2"
QUAD = S2 / "demods" / "fm_quad"
BUILD = ROOT / "build"
PROFILE = "g3_1600"
HOOK_ITCM = (0x00051000, 24 * 1024)    # rk_s2_hook.ld HOOK_ITCM
ENTRY = 0x00051000                     # rk_omc_hook, the address bringup writes (| 1) into the slot
# the release hook: QuadFusion on the CP, shared USB scratch, TX pool, fast gain
HOOK_DEFINES = ["RK_QUAD_IQ8X4", "RK_G3_SHARED_SCRATCH", "RK_USB_TX_POOL", "RK_NO_LEGACY_STREAMS",
                "RK_FAST_GAIN", "RK_CP_FUSION"]


def toolchain() -> tuple[list[str], list[str]]:
    """(compiler argv prefix, target flags)."""
    cc = os.environ.get("CC") or shutil.which("clang")
    if cc:
        return [cc], ["--target=thumbv7em-none-eabi", "-mcpu=cortex-m7", "-fuse-ld=lld"]
    try:
        import ziglang  # noqa: F401
    except ImportError:
        raise SystemExit("no clang found and Zig is not installed: pip install ziglang") from None
    return [sys.executable, "-m", "ziglang", "cc"], ["-target", "thumb-freestanding-eabi", "-mcpu=cortex_m7"]


# ---- minimal ELF32 little-endian reader (all the build needs) ----------------------------------

class Elf:
    def __init__(self, data: bytes):
        if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
            raise ValueError("not an ELF32 little-endian file")
        self.d = data
        (_, _, _, self.entry, phoff, shoff, _, _, phentsize, phnum, shentsize, shnum,
         shstrndx) = struct.unpack_from("<HHIIIIIHHHHHH", data, 16)
        self.ph = [struct.unpack_from("<IIIIIIII", data, phoff + i * phentsize) for i in range(phnum)]
        sh = [struct.unpack_from("<IIIIIIIIII", data, shoff + i * shentsize) for i in range(shnum)]
        names = sh[shstrndx]   # sections: name -> (name, type, flags, addr, offset, size, ...)
        self.sections = {self._str(names[4], s[0]): s for s in sh}

    def _str(self, off: int, idx: int) -> str:
        end = self.d.index(b"\0", off + idx)
        return self.d[off + idx:end].decode()

    def section_size(self, name: str) -> int:
        s = self.sections.get(name)
        return s[5] if s else 0

    def binary(self) -> bytes:
        """What `objcopy -O binary` writes: every allocated section with file bytes (SHF_ALLOC,
        not SHT_NOBITS) at its address, gaps zero-filled."""
        secs = [v for v in self.sections.values() if v[2] & 2 and v[1] != 8 and v[5]]
        base = min(v[3] for v in secs)
        out = bytearray(max(v[3] + v[5] for v in secs) - base)
        for v in secs:
            out[v[3] - base:v[3] - base + v[5]] = self.d[v[4]:v[4] + v[5]]
        return bytes(out)


# ---- build --------------------------------------------------------------------------------------

def build(profile: str | None = None, verbose: bool = True, out: Path | None = None,
          defines: list[str] | None = None) -> Path:
    """The AP hook. profile: s2/profiles/<id>.json (default g3_1600).
    defines: extra -D flags on top of HOOK_DEFINES (tests)."""
    prof = profiles.load(profile or PROFILE)
    BUILD.mkdir(parents=True, exist_ok=True)
    cc, target = toolchain()
    flags = HOOK_DEFINES + [d for d in defines or [] if d.split("=")[0] not in HOOK_DEFINES]
    with tempfile.TemporaryDirectory(prefix="rk_s2_") as tmp:
        t = Path(tmp)
        (t / "profile_gen.h").write_text(prof.header(), newline="\n")
        (t / "rk_ring_gen.h").write_text(prof.ring_header(), newline="\n")
        (t / "rk_cp_gen.h").write_text(prof.cp_header(), newline="\n")
        (t / "demod_gen.h").write_text(f'#include "{(QUAD / "demod.c").as_posix()}"\n', newline="\n")
        angle = t / "quad_angle.c"
        with angle.open("w") as generated:
            subprocess.run([sys.executable, str(QUAD / "gen_angle.py")], stdout=generated, check=True)
        elf_path = t / "hook.elf"
        cmd = [*cc, *target, "-mthumb", "-Os", "-ffreestanding", "-fno-builtin", "-nostdlib",
               "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections",
               "-Wall", "-Wextra", "-Werror=implicit-function-declaration",
               *[f"-D{d}" for d in flags],
               f"-I{t}", f"-I{S2}", f"-I{QUAD}", "-T", str(S2 / "rk_s2_hook.ld"), "-Wl,-e,rk_omc_hook",
               "-o", str(elf_path), str(S2 / "rk_s2_hook.c"), str(QUAD / "quad.c"), str(angle),
               str(QUAD / "quad_phase.S"), str(QUAD / "quad_phase_carry.S")]
        if verbose:
            print(" ".join(cmd))
        subprocess.run(cmd, check=True)
        elf_bytes = elf_path.read_bytes()
    elf = Elf(elf_bytes)

    errors = []
    if elf.section_size(".data"):
        errors.append(f".data is {elf.section_size('.data')} B: writable globals would land in "
                      "read-only ITCM (make tables static const)")
    if elf.entry & ~1 != ENTRY:     # e_entry = rk_omc_hook (-e); Thumb bit set
        errors.append(f"entry rk_omc_hook at 0x{elf.entry & ~1:x}, expected 0x{ENTRY:x}")
    binary = elf.binary()
    if len(binary) > HOOK_ITCM[1]:
        errors.append(f"{len(binary)} B does not fit the {HOOK_ITCM[1]} B ITCM slot")
    if errors:
        raise SystemExit("build rejected:\n  " + "\n  ".join(errors))

    out = out or BUILD / f"rk_s2_hook_{prof.id}_fm_quad.bin"
    out.write_bytes(binary)
    out.with_suffix(".elf").write_bytes(elf_bytes)
    print(f"built {out} ({len(binary)} B of {HOOK_ITCM[1]}, entry 0x{ENTRY:x}, profile {prof.id})")
    return out


def build_cp_fusion(profile: str | None = None, out: Path | None = None) -> Path:
    """The CP image (QuadFusion's combining). The loader owns mailbox initialization before CP boot.
    The ITCM window, entry and stack page come from the profile (rk_cp_fusion.ld, rk_cp_gen.h)."""
    prof = profiles.load(profile or PROFILE)
    entry = prof.cp("entry")
    itcm_length = prof.cp("itcm_length")
    BUILD.mkdir(parents=True, exist_ok=True)
    cc, target = toolchain()
    out = out or BUILD / f"rk_cp_fusion_{prof.id}.bin"
    elf_path = out.with_suffix(".elf")
    with tempfile.TemporaryDirectory(prefix="rk_cp_") as tmp:
        t = Path(tmp)
        (t / "rk_cp_gen.h").write_text(prof.cp_header(), newline="\n")
        (t / "rk_cp_fusion.ld").write_text(prof.cp_linker_script(), newline="\n")
        subprocess.run([*cc, *target, "-mthumb", "-Os", "-ffreestanding", "-fno-builtin",
                        "-nostdlib", "-Wall", "-Wextra", "-DRK_QUAD_FUSION_ONLY",
                        f"-I{t}", f"-I{S2}", f"-I{QUAD}",
                        "-T", str(t / "rk_cp_fusion.ld"), "-Wl,-e,rk_cp_idle",
                        "-o", str(elf_path),
                        str(S2 / "rk_cp_fusion.c"), str(QUAD / "quad.c"), str(QUAD / "quad_fm.S")],
                       check=True)
    elf = Elf(elf_path.read_bytes())
    binary = elf.binary()
    if (elf.entry & ~1 != entry or elf.section_size(".data") or len(binary) > itcm_length):
        raise SystemExit(f"CP image rejected: entry 0x{elf.entry & ~1:x} (want 0x{entry:x}), "
                         f".data {elf.section_size('.data')} B, image {len(binary)} B "
                         f"(window 0x{itcm_length:x})")
    out.write_bytes(binary)
    print(f"built {out} ({len(binary)} B of {itcm_length}, entry 0x{entry:x}, profile {prof.id})")
    return out


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="raven_analog.s2build", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["hook", "cp-fusion"])
    ap.add_argument("--profile", default=PROFILE,
                    help=f"s2/profiles/<id>.json (default {PROFILE})")
    ap.add_argument("-o", "--out", type=Path, help="output .bin (default build/<name>.bin)")
    a = ap.parse_args(argv)
    if a.what == "hook":
        build(profile=a.profile, out=a.out)
    else:
        build_cp_fusion(profile=a.profile, out=a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
