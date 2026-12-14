"""Per-firmware Sparrow2 profiles (``raven/s2/profiles/<id>.json``).

A profile holds every firmware-specific address the analog path touches:

* ``ap``          AP (Cortex-M7) function addresses the hook calls, plus the do_system_init slot.
                  Compiled into the hook (``header``).
* ``cp``          CP (Cortex-M7) constants: the fusion image's ITCM window and entry, the stock
                  idle park it branches from, the mailbox/output/diag/stack pages, the DMA ring
                  window and the MPU regions that map it. Compiled into the CP image and the
                  hook (``cp_header``), and into the CP linker script (``cp_linker_script``).
* ``lk``          Little Kernel tbb bytes used to stage images without jumping.
* ``l1c_band4``   Volatile L1C ITCM patch that widens band 4 to 5470.5-5969.5 MHz (applied from LK).
* ``l1c_runtime`` L1C DTCM data addresses, sent to the running hook with CMD_SET_CFG (``cfg_blob``).
* ``fingerprint`` What bringup checks before writing anything.

``status`` is ``upstream`` (OpenDJI's numbers), ``ported`` (found by us on our unit),
``bringup`` (runs on the bench but a known blocker still stops a stable picture) or
``unported`` (bringup refuses).

CLI (used by s2build.py):
    python -m raven_analog.profiles list
    python -m raven_analog.profiles complete <id>     exit 0 if the hook can be built
    python -m raven_analog.profiles header <id>       print profile_gen.h
    python -m raven_analog.profiles cp-header <id>    print rk_cp_gen.h
    python -m raven_analog.profiles cp-ld <id>        print rk_cp_fusion.ld
    python -m raven_analog.profiles load-header <id>  print rk_load_gen.h (on-device loader data)
    python -m raven_analog.profiles cfg <id>          print the CMD_SET_CFG blob as hex
"""
from __future__ import annotations

import json
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

PROFILE_DIR = Path(__file__).resolve().parents[2] / "s2" / "profiles"
CP_LD_TEMPLATE = Path(__file__).resolve().parents[2] / "s2" / "rk_cp_fusion.ld.in"

AP_SYMBOLS = ("omc_init", "ap_log", "kal_task_create", "vtask_delay", "xtask_get_tick",
              "dev_find_name", "dev_open_id", "dev_read", "dev_write")
# Every CP constant the image, the hook and the loader use. ``ring_base`` + ``ring_length``
# is the window rk_cp_serve accepts; ``mpu_r13_*`` / ``mpu_r14_*`` are the full RBAR words
# (base | VALID | region) and RASR words (RASR 0 = region disabled).
CP_VALUES = ("entry", "global_entry", "idle_global", "idle_branch_at", "idle_stock", "idle_park",
             "idle_branch",
             "mailbox", "output", "diag", "mpu_dump", "stack", "stack_length",
             "itcm_origin", "itcm_length", "ring_base", "ring_length",
             "mpu_r13_rbar", "mpu_r13_rasr", "mpu_r14_rbar", "mpu_r14_rasr")
RK_CFG_MAGIC = 0x46434B52  # "RKCF"
LAYOUTS = {"n3": 1, "g3": 2}


def _h(v) -> int | None:
    if v is None:
        return None
    if isinstance(v, int):
        return v
    return int(str(v), 0)


@dataclass
class Profile:
    id: str
    data: dict
    path: Path

    @property
    def label(self) -> str:
        return self.data.get("label", self.id)

    @property
    def status(self) -> str:
        return self.data.get("status", "unported")

    @property
    def product(self) -> str:
        return self.data.get("product", "")

    def ap(self, name: str) -> int | None:
        return _h(self.data.get("ap", {}).get(name))

    def cp(self, name: str) -> int | None:
        return _h(self.data.get("cp", {}).get(name))

    def missing(self, part: str) -> list[str]:
        """Names of required values that are still null in one part of the profile."""
        d = self.data
        miss: list[str] = []
        if part == "ap":
            for k in ("omc_slot",) + AP_SYMBOLS:
                if d.get("ap", {}).get(k) is None:
                    miss.append(f"ap.{k}")
        elif part == "cp":
            for k in CP_VALUES:
                if d.get("cp", {}).get(k) is None:
                    miss.append(f"cp.{k}")
        elif part == "fingerprint":
            for k in ("omc_check_addr", "omc_expect_word"):
                if d.get("fingerprint", {}).get(k) is None:
                    miss.append(f"fingerprint.{k}")
        elif part == "lk":
            lk = d.get("lk", {})
            for k in ("tbb_ap_byte", "tbb_ap_noj", "tbb_boot_bytes", "tbb_boot_value"):
                if lk.get(k) is None:
                    miss.append(f"lk.{k}")
        elif part == "band4":
            b = d.get("l1c_band4", {})
            for k in ("check_addr", "check_value", "patches"):
                if b.get(k) is None:
                    miss.append(f"l1c_band4.{k}")
        elif part == "runtime":
            r = d.get("l1c_runtime", {})
            for k in ("layout", "dump_base_ptr", "rxdfe_dump_ctl", "rf_cur_nf", "slots", "stock"):
                if r.get(k) is None:
                    miss.append(f"l1c_runtime.{k}")
        return miss

    def can_build_hook(self) -> bool:
        return not self.missing("ap")

    def can_build_cp(self) -> bool:
        return not self.missing("cp")

    def can_bringup(self) -> list[str]:
        """Everything bringup needs (band 4 is optional: without it only 5725-5874 MHz tune)."""
        return self.missing("ap") + self.missing("fingerprint") + self.missing("lk")

    # ---- outputs -------------------------------------------------------------------------
    def header(self) -> str:
        if not self.can_build_hook():
            raise ValueError(f"profile {self.id} is missing: {', '.join(self.missing('ap'))}")
        lines = [
            "/* Generated by raven_analog.profiles from s2/profiles/%s.json - do not edit */" % self.id,
            "#pragma once",
            '#define RK_PROFILE_ID "%s"' % self.id[:31],
        ]
        for k in AP_SYMBOLS:
            v = self.ap(k)
            if not v & 1:
                raise ValueError(f"ap.{k}=0x{v:x} is not a Thumb address (bit0 must be 1)")
            lines.append(f"#define RK_AP_{k.upper():<18} 0x{v:08x}u")
        for k in ("bulk_write", "pool_get", "req_release"):
            v = self.ap(k)
            if v is not None:
                if not v & 1:
                    raise ValueError(f"ap.{k}=0x{v:x} is not a Thumb address (bit0 must be 1)")
                lines.append(f"#define RK_AP_{k.upper():<18} 0x{v:08x}u")
            else:
                lines.append(f"#define RK_AP_{k.upper():<18} 0x00000000u")
        sh = self.data.get("search_hold") or {}
        sh_addr = _h(sh.get("branch_addr")) or 0
        sh_stock = _h(sh.get("stock_word")) or 0
        sh_hold = _h(sh.get("hold_word")) or 0
        sh_addr2 = _h(sh.get("branch2_addr")) or 0
        sh_stock2 = _h(sh.get("stock2_word")) or 0
        sh_hold2 = _h(sh.get("hold2_word")) or 0
        sh_chain = int(sh.get("rxdfe_tick_chain", 0))
        if sh_addr and (sh_addr & 3):
            raise ValueError(f"search_hold.branch_addr=0x{sh_addr:x} is not 4-byte aligned")
        if sh_addr2 and (sh_addr2 & 3):
            raise ValueError(f"search_hold.branch2_addr=0x{sh_addr2:x} is not 4-byte aligned")
        lines.extend([
            f"#define RK_SEARCH_BR         0x{sh_addr:08x}u",
            f"#define RK_SEARCH_STOCK      0x{sh_stock:08x}u",
            f"#define RK_SEARCH_HOLD       0x{sh_hold:08x}u",
            f"#define RK_SEARCH_BR2        0x{sh_addr2:08x}u",
            f"#define RK_SEARCH_STOCK2     0x{sh_stock2:08x}u",
            f"#define RK_SEARCH_HOLD2      0x{sh_hold2:08x}u",
            f"#define RK_SEARCH_TICK_CHAIN {sh_chain}u",
        ])
        # Fast gain: the RF bus, the L1 core's per-chain gain words, the band table pointer
        # and how many chains are clocked. The five gain-control tables are profile data for
        # the daemon/port notes; the hook's fast path only needs the words + table.
        g = self.data.get("gain") or {}
        g_bus = _h(g.get("fast_bus")) or 0
        g_go = _h(g.get("fast_bus_go")) or (0x52100000 if g_bus else 0)
        g_word = _h(g.get("fast_gain_word")) or 0
        g_ptr = _h(g.get("fast_table_ptr")) or 0
        g_min = _h(g.get("fast_table_min")) or 0
        g_max = _h(g.get("fast_table_max")) or 0
        g_chains = int(g.get("chains", 0) or 0)
        g_base = _h(g.get("table_base")) or 0
        g_count = int(g.get("table_count", 0) or 0)
        g_stride = _h(g.get("table_stride")) or 0
        g_a = _h(g.get("stock_a")) or 0
        g_b = [_h(x) or 0 for x in (g.get("stock_b") or [])]
        if g_chains and not 1 <= g_chains <= 4:
            raise ValueError(f"gain.chains={g_chains} is not 1..4")
        if g_chains and (g_bus & 3 or g_word & 3 or g_ptr & 3):
            raise ValueError(f"profile {self.id}: gain fast addresses are not 4-byte aligned")
        lines.extend([
            f"#define RK_GAIN_BUS          0x{g_bus:08x}u",
            f"#define RK_GAIN_GO           0x{g_go:08x}u",
            f"#define RK_GAIN_WORD         0x{g_word:08x}u",
            f"#define RK_GAIN_TABLE_PTR    0x{g_ptr:08x}u",
            f"#define RK_GAIN_TABLE_MIN    0x{g_min:08x}u",
            f"#define RK_GAIN_TABLE_MAX    0x{g_max:08x}u",
            f"#define RK_GAIN_CHAINS       {g_chains}u",
            f"#define RK_GAIN_TABLE_BASE   0x{g_base:08x}u",
            f"#define RK_GAIN_TABLE_COUNT  {g_count}u",
            f"#define RK_GAIN_TABLE_STRIDE 0x{g_stride:08x}u",
            f"#define RK_GAIN_STOCK_A      0x{g_a:08x}u",
        ])
        for i, b in enumerate(g_b):
            lines.append(f"#define RK_GAIN_STOCK_B{i}      0x{b:08x}u")
        return "\n".join(lines) + "\n"

    # ---- CP -------------------------------------------------------------------------------
    def _cp(self, name: str) -> int:
        v = self.cp(name)
        if v is None:
            raise ValueError(f"profile {self.id} is missing: cp.{name}")
        return v

    def ring_header(self) -> str:
        """rk_ring_gen.h: the AP-side DMA ring and USB output window.

        Both builds include it, so the hook and the CP agree on the window. G3 keeps the
        values rk_m7_cache.h used to hardcode; the N3 quiet window is
        0x73340000..0x733bffff, which fits four whole 1 ms subframes (0x78000) plus the
        32 KiB USB output block buffer (0x8000).
        """
        r = self.data.get("ap_ring") or {}
        base = int(str(r.get("base", "0x732f0000")), 0)
        length = int(str(r.get("length", "0xb4000")), 0)
        out = int(str(r.get("out_base", "0x733a4000")), 0)
        out_len = int(str(r.get("out_length", "0x10000")), 0)
        if base + length != out or out + out_len > 0x733c0000:
            raise ValueError(f"profile {self.id}: ap_ring does not fit the quiet window")
        return "\n".join([
            "/* Generated by raven_analog.profiles from s2/profiles/%s.json - do not edit */" % self.id,
            "#pragma once",
            f"#define RK_RING_BASE 0x{base:08x}u",
            f"#define RK_RING_LEN  0x{length:08x}u",
            f"#define RK_OUT_BASE  0x{out:08x}u",
            f"#define RK_OUT_LEN   0x{out_len:08x}u",
        ]) + "\n"

    def cp_header(self) -> str:
        """rk_cp_gen.h: every CP constant the image, the hook and the loader use.

        Values are spelled like the constants rk_cp_fusion.h used to hardcode (``0x...u``), so
        the G3 build is unchanged; ``RK_CP_MPU_R15_*`` is derived from the stack page and size.
        """
        miss = self.missing("cp")
        if miss:
            raise ValueError(f"profile {self.id} is missing: {', '.join(miss)}")
        entry = self._cp("entry")
        itcm_origin, itcm_length = self._cp("itcm_origin"), self._cp("itcm_length")
        stack, stack_length = self._cp("stack"), self._cp("stack_length")
        ring_lo, ring_len = self._cp("ring_base"), self._cp("ring_length")
        # The 4-aligned word the branch is written to. It equals idle_global on the G3 (the
        # `wfi` itself is aligned); on the N3 the `wfi` is at 0x...3bc6 and the branch goes to
        # the following `b.n` at 0x...3bc8, because LK `mw` only writes aligned words.
        branch_at = self.cp("idle_branch_at")
        if branch_at is None:
            branch_at = self._cp("idle_global")
        if entry != itcm_origin:
            raise ValueError(f"cp.entry 0x{entry:x} != cp.itcm_origin 0x{itcm_origin:x}")
        for what, v in (("cp.entry", entry), ("cp.stack", stack), ("cp.ring_base", ring_lo),
                        ("cp.stack_length", stack_length), ("cp.ring_length", ring_len)):
            if v & 3 or not v:
                raise ValueError(f"{what} 0x{v:x} is not a nonzero multiple of 4")
        if stack_length & (stack_length - 1):
            raise ValueError(f"cp.stack_length 0x{stack_length:x} is not a power of two")
        # region 15: XN, full access, TEX 1 C 1 B 1 (WB, RW-allocate), SIZE from stack_length
        r15_rasr = (0x10000000 | 0x03000000 | 0x00080000 | 0x00020000 | 0x00010000
                    | ((stack_length.bit_length() - 2) << 1) | 1)
        lines = [
            "/* Generated by raven_analog.profiles from s2/profiles/%s.json - do not edit */" % self.id,
            "#pragma once",
            '#define RK_CP_PROFILE_ID "%s"' % self.id[:31],
            f"#define RK_CP_ENTRY 0x{entry:08x}u",
            f"#define RK_CP_GLOBAL_ENTRY 0x{self._cp('global_entry'):08x}u",
            f"#define RK_CP_IDLE_GLOBAL 0x{self._cp('idle_global'):08x}u",
            f"#define RK_CP_IDLE_BRANCH_AT 0x{branch_at:08x}u",
            f"#define RK_CP_IDLE_STOCK 0x{self._cp('idle_stock'):08x}u",
            f"#define RK_CP_IDLE_BRANCH 0x{self._cp('idle_branch'):08x}u",
            f"#define RK_CP_IDLE_PARK 0x{self._cp('idle_park'):08x}u",
            f"#define RK_CP_MAILBOX 0x{self._cp('mailbox'):08x}u",
            f"#define RK_CP_DIAG 0x{self._cp('diag'):08x}u",
            f"#define RK_CP_MPU_DUMP 0x{self._cp('mpu_dump'):08x}u",
            f"#define RK_CP_OUTPUT 0x{self._cp('output'):08x}u",
            f"#define RK_CP_STACK 0x{stack:08x}u",
            f"#define RK_CP_STACK_LENGTH 0x{stack_length:08x}u",
            f"#define RK_CP_ITCM_ORIGIN 0x{itcm_origin:08x}u",
            f"#define RK_CP_ITCM_LENGTH 0x{itcm_length:08x}u",
            f"#define RK_CP_RING_BASE 0x{ring_lo:08x}u",
            f"#define RK_CP_RING_END 0x{ring_lo + ring_len:08x}u",
            f"#define RK_CP_MPU_R13_RBAR 0x{self._cp('mpu_r13_rbar'):08x}u",
            f"#define RK_CP_MPU_R13_RASR 0x{self._cp('mpu_r13_rasr'):08x}u",
            f"#define RK_CP_MPU_R14_RBAR 0x{self._cp('mpu_r14_rbar'):08x}u",
            f"#define RK_CP_MPU_R14_RASR 0x{self._cp('mpu_r14_rasr'):08x}u",
            f"#define RK_CP_MPU_R15_RBAR 0x{stack | 0x1f:08x}u",
            f"#define RK_CP_MPU_R15_RASR 0x{r15_rasr:08x}u",
        ]
        return "\n".join(lines) + "\n"

    def cp_linker_script(self) -> str:
        """The CP image's linker script: the template with this profile's MEMORY block.

        A generated whole script (not an INCLUDE or --defsym) because `zig cc`, the fallback
        toolchain, passes neither -L nor --defsym to lld.
        """
        miss = self.missing("cp")
        if miss:
            raise ValueError(f"profile {self.id} is missing: {', '.join(miss)}")
        out = CP_LD_TEMPLATE.read_text(encoding="utf-8")
        for key, val in (("@PROFILE@", self.id),
                         ("@ITCM_ORIGIN@", f"0x{self._cp('itcm_origin'):x}"),
                         ("@ITCM_LENGTH@", f"0x{self._cp('itcm_length'):x}"),
                         ("@RAM_ORIGIN@", f"0x{self._cp('stack'):x}"),
                         ("@RAM_LENGTH@", f"0x{self._cp('stack_length'):x}")):
            out = out.replace(key, val)
        return out

    def cfg_blob(self) -> bytes:
        """struct rk_cfg (15 x u32 = 60 bytes) for CMD_SET_CFG; must match rk_s2_hook.c."""
        miss = self.missing("runtime")
        if miss:
            raise ValueError(f"profile {self.id} is missing: {', '.join(miss)}")
        r = self.data["l1c_runtime"]
        slots = [_h(x) for x in r["slots"]] + [0] * (5 - len(r["slots"]))
        stock = [_h(x) for x in r["stock"]] + [0] * (5 - len(r["stock"]))
        return struct.pack("<15I", RK_CFG_MAGIC, LAYOUTS[r["layout"]], _h(r["dump_base_ptr"]),
                           _h(r["rxdfe_dump_ctl"]), _h(r["rf_cur_nf"]), *slots[:5], *stock[:5])

    def band4_stock(self) -> list[tuple[int, int]]:
        """Words every patch site must hold before the band-4 patch is written (may be empty)."""
        s = self.data.get("l1c_band4", {}).get("stock") or []
        return [(_h(a), _h(v)) for a, v in s]

    def band4_patches(self) -> list[tuple[int, int]]:
        p = self.data.get("l1c_band4", {}).get("patches") or []
        return [(_h(a), _h(v)) for a, v in p]

    def load_header(self) -> str:
        """rk_load_gen.h: the on-device loader's per-firmware data.

        Everything sparrow_load.h used to hardcode for the G3: the hook/CP image names, the
        CMD_SET_CFG blob (``cfg_blob``), the band-4 patch (stock word checked, then our word
        written), the Little Kernel tbb bytes, and the do_system_init slot plus its stock word.
        The committed ``s2/rk_load_gen.h`` is ``g3_1600`` (the default), byte-for-byte what this
        emits for that profile; the standalone and tryout builds generate the target profile's
        copy into the mod's ``receiver/s2`` so the viewer embeds the right profile's values.
        """
        for part in ("ap", "fingerprint", "lk", "runtime"):
            miss = self.missing(part)
            if miss:
                raise ValueError(f"profile {self.id} is missing: {', '.join(miss)}")
        omc_slot = _h(self.data["ap"]["omc_slot"])
        omc_word = self.ap("omc_init")
        if omc_slot is None or omc_slot & 3:
            raise ValueError(f"profile {self.id}: ap.omc_slot 0x{omc_slot or 0:x} is not 4-byte aligned")
        lk = self.data["lk"]
        lk_ap = _h(lk["tbb_ap_byte"])
        lk_ap_val = _h(lk["tbb_ap_noj"])
        boot = [_h(x) for x in lk["tbb_boot_bytes"]]
        boot_val = _h(lk["tbb_boot_value"])
        cfg = self.cfg_blob()
        stock = dict(self.band4_stock())
        band = []
        for addr, ours in self.band4_patches():
            if addr not in stock:
                raise ValueError(f"profile {self.id}: band-4 patch 0x{addr:x} has no stock word")
            band.append((addr, stock[addr], ours))
        lines = [
            "/* Generated by raven_analog.profiles from s2/profiles/%s.json - do not edit */" % self.id,
            "#pragma once",
            '#define RK_LOAD_PROFILE_ID    "%s"' % self.id[:31],
            '#define RK_LOAD_HOOK_IMAGE    "rk_s2_hook_%s_fm_quad.bin"' % self.id,
            '#define RK_LOAD_CP_IMAGE      "rk_cp_fusion_%s.bin"' % self.id,
            f"#define RK_LOAD_OMC_SLOT      0x{omc_slot:08x}u",
            f"#define RK_LOAD_OMC_WORD      0x{omc_word:08x}u",
            f"#define RK_LOAD_LK_AP         0x{lk_ap:08x}u",
            f"#define RK_LOAD_LK_AP_VAL     0x{lk_ap_val:02x}u",
            f"#define RK_LOAD_LK_BOOT_VAL   0x{boot_val:02x}u",
            f"#define RK_LOAD_LK_BOOT_COUNT {len(boot)}u",
            "#define RK_LOAD_LK_BOOT       { %s }" % ", ".join(f"0x{b:08x}u" for b in boot),
            f"#define RK_LOAD_CFG_LEN       {len(cfg)}u",
            "#define RK_LOAD_CFG           { %s }" % ", ".join(f"0x{c:02x}" for c in cfg),
            f"#define RK_LOAD_BAND4_COUNT   {len(band)}u",
            "#define RK_LOAD_BAND4         { %s }"
            % ", ".join("{ 0x%08xu, 0x%08xu, 0x%08xu }" % t for t in band),
        ]
        return "\n".join(lines) + "\n"


def load(pid: str) -> Profile:
    path = PROFILE_DIR / f"{pid}.json"
    if not path.is_file():
        raise FileNotFoundError(f"no profile {pid} in {PROFILE_DIR}")
    return Profile(pid, json.loads(path.read_text()), path)


def all_profiles() -> list[Profile]:
    return [load(p.stem) for p in sorted(PROFILE_DIR.glob("*.json"))]


def save(profile: Profile) -> None:
    profile.path.write_text(json.dumps(profile.data, indent=2) + "\n")


def pick_for_device(product: str, incremental: str | None) -> Profile | None:
    """Profile whose product and build match the connected goggles (exact build only)."""
    for p in all_profiles():
        if p.product != product:
            continue
        want = p.data.get("fingerprint", {}).get("ro_build_incremental")
        if want and incremental and str(want) == str(incremental):
            return p
    return None


def _main(argv: list[str]) -> int:
    if len(argv) < 1:
        print(__doc__)
        return 2
    cmd = argv[0]
    if cmd == "list":
        for p in all_profiles():
            need = p.can_bringup()
            print(f"{p.id:10} {p.status:9} {'ready' if not need else 'missing ' + str(len(need))}  {p.label}")
        return 0
    p = load(argv[1])
    if cmd == "complete":
        return 0 if p.can_build_hook() else 1
    if cmd == "header":
        sys.stdout.write(p.header())
        return 0
    if cmd == "cp-header":
        sys.stdout.write(p.cp_header())
        return 0
    if cmd == "cp-ld":
        sys.stdout.write(p.cp_linker_script())
        return 0
    if cmd == "load-header":
        sys.stdout.write(p.load_header())
        return 0
    if cmd == "cfg":
        print(p.cfg_blob().hex())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
