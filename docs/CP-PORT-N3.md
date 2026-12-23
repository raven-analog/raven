# CP-Fusion N3 port (Sparrow2 CP, Cortex-M7, `za530_lite` / fw 0900)

Prepared offline from the plaintext images in
`/home/lenny/Projekt/opendji-archive/artifacts/sparrow2-plaintext/` and the
OpenDJI findings tree. No device access. Raven tree was read only
(`/tmp/opencode/raven-n3`, AGPL-3.0); nothing there was modified.

**Verdict in one line:** the G3 entry **`0x6e500` is still free on N3** (the N3
image ends at `0x69714` and the ITCM is read-only to the CP, so no BSS/stack can
live there). Only the **idle/park/branch** triple moves. The AP pages
(`0x611ff000` mailbox, `0x611f0000` output, `0x611fe000` stack) are free. The
one real N3 change is the **ring window** used by MPU regions 13/14
(`0x73340000..0x733bffff`, not G3's `0x732f0000..0x733a3fff`).

Confidence legend: **[V]** verified from the image bytes / a decoder,
**[I]** inferred from the findings or same-die reasoning, **[U]** unknown,
must be measured on the die.

> **Bench correction 2026-12-13 (measured, fw 0900):** the branch word must be
> written to the **4-aligned `b.n` at `0x70003bc8`**, not to the `wfi` at
> `0x70003bc6`. LK's `mw` only writes 4-aligned words and silently refuses the
> unaligned address, so the original “park then branch at 0x3bc6” was a no-op and
> the CP never ran Raven's image. The whole 32-bit `b.w 0x7006e500` fits in the
> single aligned word at `0x3bc8`; the CP falls through `wfi` into it, so the N3
> needs no park step. Encoding is PC+4 relative: **`0xbc9af06a`**. The profile
> now carries `cp.idle_branch_at` for this. See `docs/N3-PORT.md`
> “Bench bringup 2026-12-13”.

> Correction to the brief: `431,892 B = 0x69714`, not `0x696D4`
> (`0x696D4 = 431,828`). So `0x6e500` is `0x4DEC` (19,948 B) above the image
> end, not `0x4E2C`. Everything else in the brief checks out.

---

## 1. Image layout

### 1.1 `cp_bllk.bin` — CP base image

| Property | Value | Evidence | Conf |
|---|---|---|---|
| File size | `431,892 B = 0x69714` | `os.stat` / Python `len()` | V |
| Load address | global `0x70000000`, CP-local `0x00000000` (ITCM) | vector table at file offset 0: `SP=0x20068300` (local DTCM), `reset=0x5d9` (local ITCM `0x5d8`); reset handler at `0x5d8` sets MSP from `[0]`; `SystemInit` at `0x34a4` writes `VTOR(0xe000ed08)=0`; findings `sparrow2-firmware-map.md` §1/§2 (CP load `0x70000000`, ITCM alias of local 0) | V |
| End of loaded image | `0x69714` | last byte at `0x69713`; the last `0x114 B` (`0x69600..0x69714`) are a data table (`0x696c0: ff01 0101 …`), i.e. `.data`/`.rodata` load image, not code | V |
| Zero-filled tail? | **No** | only 2 trailing zero bytes; file ends on data (`41 01 00 00`) | V |
| BSS location | RAM `0x20000000…`, stack top `0x20068300` | vector table `SP`; ITCM region 0 is **read-only** (see §1.3), so no writable BSS/stack in ITCM | V |
| Idle task | task table record at `0x68498`: name `"Idle"` (`0x6917c`), stack `0x200`, entry `0x3bc0` | 4-byte record `{…, 0x6917c, 0x200, 0x00003bc1, …}`; `strings` shows `Idle`, `os_sysd`, `Timer0_Int`, … at `0x69174..` | V |
| Idle park | `0x3bc6` (`wfi`), `0x3bc8` (`b 0x3bc6`); word `0xe7fdbf30` | unique `wfi` (`bf30`) in the whole image; disasm `3bc6: wfi; 3bc8: b.n 0x3bc6`; task entry `0x3bc0` = `movs r0,#11; bl 0x1a1c; wfi; b .` | V |
| Global idle address | `0x70003bc6` | load base `0x70000000` + `0x3bc6` | V |

The idle function is `Idle`'s entry, not a driver helper: `0x3bc0` is a task
entry in the stock task table (stack `0x200 = 512 B`, which is exactly the
"idle stack too small" condition Raven documents for G3). Branching out of it
abandons no lock — the only setup (`bl 0x1a1c`, a sleep/PM tick) runs *before*
the `wfi` at `0x3bc6` and is therefore still executed.

### 1.2 `cp_seg1.bin` — CP2 overlay

| Property | Value | Evidence | Conf |
|---|---|---|---|
| File size | `8,888 B = 0x22B8` | `len()` | V |
| Load address | `0x73078000` (global), not ITCM | findings `sparrow2-firmware-map.md` §1/§2 (`cp CP2` `0x73078000`); no vector table (starts `2d e9 f3 4f` = `push {r4-r11,lr}`); pool literals are self-consistent with base `0x73078000` (`0x73078444→0x200000e7`, `0x73079190→0x00066e36` = call into base-image code at `0x66e36`) | V/I |
| End | `0x7307A2B8` | `0x73078000 + 0x22B8`; fits inside `CPIOT` (`0x73000000..0x7307ffff`) | V |
| Zero tail? | No | last 32 B end on data (`…2840 0000 a5eb6159`) | V |
| Relation to `0x6e500` | none | overlay runs from `0x73078000`; it calls the base image but does not occupy the ITCM tail | V |

### 1.3 Stock CP MPU on N3 (decoded from `cp_bllk.bin`)

The MPU init is at `0x33ac` (string `mpu_driver.c` at `0x25a00`); the region
setter is `0x259cc` (`RNR=0xe000ed98`, `RBAR=+4`, `RASR=+8`). The literals are
at `0x3488..0x34a0`. Decoded RASR (ARMv7-M: B=16, C=17, S=18, TEX=21:19,
AP=26:24, XN=28, SRD=15:8, SIZE=5:1):

| R | Base | Size | RASR (final, ENABLE=1) | Meaning |
|---|---|---|---|---|
| 0 | `0x00000000` | 512 KiB | `0x07020025` | **RO** (AP=7), TEX0 C1 B0 (WT), exec — ITCM |
| 1 | `0x20000000` | 1 MiB | `0x03060027` | RW, shareable WT, exec — DTCM |
| 2 | `0x60200000` | 512 KiB | `0x03060025` | RW, shareable WT |
| 3 | `0x40000000` | 512 MiB | `0x03060039` | RW, shareable WT |
| 4 | `0x61000000` | 2 MiB | `0x03060029` | RW, shareable WT (non-cacheable), exec — shared SRAM |
| 5 | `0x71200000` | 1 MiB | `0x0306e027` | RW shareable WT, SRD `0xe0` |
| 6 | `0x73000000` | 4 MiB | `0x0306002b` | RW, shareable WT — ring aperture |
| 7 | — | — | `0` | disabled |
| 8 | `0x62000000` | 1 MiB | `0x07020027` | RO, WT |
| 9–15 | — | — | reset `0` | **free** (never configured) |

(The setter ORs `#1` into every RASR; the literals at `0x3488..0x34a0` are the
pre-OR values, so `|1` is applied above. Note R4 differs from G3: G3's AP/CP
shared SRAM was `0x13080029` — TEX1 C0 B0 = normal non-cacheable, XN=1 — while
N3 is `0x03060029` — TEX0 C1 B0 S1 = shareable WT, XN=0. Both are **uncached**
on a Cortex-M7, which is what the mailbox needs.)

**Region 0 is read-only to the CP** — this is the decisive fact for §2: the CP
cannot write ITCM, so no BSS, stack, or stock buffer can live above the image.

The same init (at `0x3432`) invalidates the D-cache by set/way (`DCISW` at
`0xe000ef60`, geometry from `CCSIDR`) and then sets `CCR.DC` (bit 16) at
`0xe000ed14`. So the stock N3 CP boots with the D-cache **on**, and Raven's
region 13/14/15 caching strategy needs no extra enable. [V]

---

## 2. Is `0x6e500..0x70000` free on N3?

**Yes.** Six independent checks:

1. The image ends at `0x69714`; `0x6e500` is `0x4DEC` above it. [V]
2. **No code reference** into `0x69714..0x70000`: the reliable `LDR [pc]`-pool
   scan (`m7-dcache.md` §2.1 method) finds zero literals there; no `bl`/`b`
   targets there. The single apparent hit (`0x69650: ldr r4,[pc,#584] @
   (0x6989c)`) is the disassembler misreading the data table at
   `0x69600..0x69714` (the "instruction" decodes to `vrhadd.u8` etc.). [V]
3. ITCM region 0 is **read-only** (`RASR 0x07020025`, AP=7), so no writable
   BSS/stack/buffer can exist there. BSS lives in RAM at `0x20000000` (SP
   `0x20068300`). [V]
4. The only second segment (CP2 overlay) loads at `0x73078000`, not ITCM. [V]
5. There is exactly **one** `wfi` in the image (the `Idle` park at `0x3bc6`);
   no other idle/boot loop or scratch buffer is parked in the ITCM tail. [V]
6. G3 (same Sparrow2 die) uses `0x6e500..0x70000` successfully, so its ITCM is
   at least `0x70000`; N3 is the same die. [I]

Residual risk: the physical ITCM top is not software-visible, so "ITCM ≥
`0x70000` on N3" is inferred, not measured. It is self-checking, though: the
G3 loader copies the image with LK `mc` and then **reads every 32-byte word
back** (`sparrow_load.h`), so an unmapped window aborts the load instead of
running garbage. [V/I]

---

## 3. Free ITCM window and maximum image size

The image is dense: the largest zero run ≥32 B inside `cp_bllk.bin` is only
**46 B** (at `0x6867f`); no gap is usable for code. Therefore the window must
sit **above** the image end.

| Window | Free bytes to `0x70000` | Notes |
|---|---|---|
| `0x69714..0x70000` | `0x68EC` (26,860 B) | full free ITCM above the image [I] |
| `0x69800..0x70000` | `0x6800` (26,624 B) | 4-byte-aligned alternative entry, max headroom |
| **`0x6e500..0x70000`** | **`0x1b00` (6,912 B)** | **recommended: same as G3, entry unchanged** [I] |

If the ITCM really is the 512 KiB that region 0 maps, the ceiling could be
`0x80000` (→ `0x11B00` at `0x6e500`), but that is **[U]** — do not rely on it.

Raven's fusion image is asserted to fit `0x1b00` and to have no `.data`
(`s2build.py` rejects `entry != 0x6e500`, any `.data`, or `len > 0x1b00`). The
N3 fusion image uses the four-lane kernel, same as G3; the two-chain zero-weight
path is only a stock/fallback fast path in the kernel, not a separate smaller
two-lane image, so verify the image fits `0x1b00` on each build. If a future build
exceeds it, move the entry down to `0x69800` and raise the `.ld` length to `0x6800`.

---

## 4. AP-side pages (`0x611f0000`, `0x611fe000`, `0x611ff000`)

All three are inside the AP's 2 MiB region `0x61000000..0x611fffff`, which the
OpenDJI N3 map describes as *"IPC + USBHEAP + 1 MiB free LK-SRAM
(`0x61100000..0x611fffff`; hook `.bss` @ `0x61180000`)"*
(`rxdfe-and-iq-streaming.md` §1, `m7-dcache.md` §2.2). Evidence they are free:

| Page | Use | Evidence | Conf |
|---|---|---|---|
| `0x611f0000` + 32 KiB | CP output slots (8 × `QUAD_BLOCK*4` = 8 × 4 KiB) | in the free 1 MiB; AP hook `.bss` is `0x61180000..0x611bffff` (256 KiB), far below | I |
| `0x611fe000` + 4 KiB | CP private stack page | same; stack top `0x611ff000` = mailbox base, so the page never overlaps the mailbox | I |
| `0x611ff000` + 4 KiB | mailbox (56 B) + diag (`+0x40`) + MPU dump (`+0x100`) | same; all offsets < `0x611ff190` | I |

Cross-checks:
- **No stock reference** to `0x611f0000..0x61200000` in `cp_bllk`, `ap_bllk`,
  or `l1c_bllk`: the `LDR [pc]`-pool scan returns 0 for that range in all three.
  The CP's 118 literals in `0x61000000..0x61200000` are all at the bottom
  (`0x61000000`, `0x61000400`, `0x61000800`, `0x6100095c`, … `0x610009ae`) —
  the IPC area, not `0x611f`. [V]
- Raw byte hits for `0x611f` in `ap_bllk`/`l1c_bllk` (`0x611ff641`,
  `0x611ff884`, …) are **instruction bytes**, not pointers: they decode as
  `movw r1,#0x1e1f` (`f641 611f`) and `strb.w r6,[r4,#0x11f]` (`f884 611f`). [V]
- CP side: stock region 4 (`0x61000000`, 2 MiB, RW shareable WT) and Raven's
  region 12 (`0x61180000`, 512 KiB, non-cacheable) both cover these pages;
  region 15 (`0x611fe000`, 4 KiB, WB) covers the stack. Same as G3. [V/I]

So **no alternative pages are needed** on N3; the G3 addresses are free.
(Caveat: "free LK-SRAM" is inferred from the AP MPU map and the live-verified
hook `.bss`; it was not re-measured for CP use on N3. The `cp_itcm.txt` dump
already samples this page, see §7.)

---

## 5. Port delta table (G3 fw 1600 → N3 fw 0900)

| Constant | G3 value | N3 value | Change | Conf |
|---|---|---|---|---|
| `RK_CP_ENTRY` | `0x0006e500` | `0x0006e500` | none | I (safe, §2) |
| `RK_CP_GLOBAL_ENTRY` | `0x7006e500` | `0x7006e500` | none | I |
| `RK_CP_IDLE_GLOBAL` | `0x70004118` | **`0x70003bc6`** | yes | V |
| `RK_CP_IDLE_STOCK` | `0xe7fdbf30` | `0xe7fdbf30` | none (same word) | V |
| `RK_CP_IDLE_PARK` | `0xe7fde7fe` | `0xe7fde7fe` | none (`b .; b .` is position-free) | V |
| `RK_CP_IDLE_BRANCH` | `0xb9f2f06a` | **`0xbc9bf06a`** | yes | V |
| `RK_CP_MAILBOX` | `0x611ff000` | `0x611ff000` | none | I |
| `RK_CP_OUTPUT` | `0x611f0000` | `0x611f0000` | none | I |
| `RK_CP_DIAG` / `RK_CP_MPU_DUMP` | `0x611ff040` / `0x611ff100` | same | none | I |
| stack page (`RAM` origin) | `0x611fe000`, `0x1000` | `0x611fe000`, `0x1000` | none | I |
| ITCM origin / length | `0x6e500`, `0x1b00` | `0x6e500`, `0x1b00` | none | I |
| CP MPU R13 | `0x732f0000`, 64 KiB, WT non-shareable (`0x1302001f`) | **`0x73300000`, 1 MiB, WT non-shareable, SRD `0xc3` (`0x1302c327`)** — maps `0x73340000..0x733bffff` | yes | I |
| CP MPU R14 | `0x73300000`, 1 MiB, SRD `0xc0` (`0x1302c027`) | **disabled** (R13 now covers the window) | yes | I |
| CP MPU R15 | `0x611fe000`, 4 KiB, WB (`0x130b0017`) | same | none | V/I |
| ring bounds (`rk_cp_serve`) | `0x732f0000..0x733a4000` | **`0x73340000..0x733c0000`** | yes | I |

Notes on the MPU values:
- `0x1302c327` = XN, AP=3 (RW), TEX0 C1 B0 S0 (WT, non-shareable), 1 MiB,
  SRD `0xC3` (disable subregions 0,1 = `0x73300000..0x7333ffff` and 6,7 =
  `0x733c0000..0x733fffff`). Enabled subregions 2–5 are exactly the quiet
  window `0x73340000..0x733bffff`. The base is 1 MiB-aligned, so this is legal.
- Disabled subregions fall through to stock region 6 (`0x73000000`, 4 MiB,
  shareable WT), exactly as G3's R14 did.
- `0x73340000..0x733bffff` is the only 512 KiB in the N3 `0x73xxxxxx`
  aperture that no stock image addresses (`m7-dcache.md` §2.2: above the
  `0x73340000` L1C list terminator / `im read` bound, below CP `0x733c6000`
  and DSP `0x733e0000`). [I]

AP-side note (not a CP constant): the G3 AP hook adds AP region 14 over
`0x611f0000` (write-through) to make the phase step fast (`CP-FUSION.md` root
cause #5). The N3 AP hook needs the same region over the output slots; the AP
MPU R4 cache attribute on N3 is **[U]** (see §7).

---

## 6. Diffs (text only, NOT applied)

### 6.1 `s2/rk_cp_fusion.h`

```diff
--- a/s2/rk_cp_fusion.h
+++ b/s2/rk_cp_fusion.h
@@ -7,10 +7,14 @@
  * The mailbox and output stay outside Raven's AP BSS and USB pool. */
 #define RK_CP_ENTRY 0x0006e500u
 #define RK_CP_GLOBAL_ENTRY 0x7006e500u
-#define RK_CP_IDLE_GLOBAL 0x70004118u
+/* N3 0900 (za530_lite): stock cp_bllk.bin is 431,892 B = 0x69714 and ends at
+ * 0x69714; the Idle task's `wfi; b .` (0xe7fdbf30) is at file offset 0x3bc6 ->
+ * global 0x70003bc6. 0x6e500..0x70000 is free ITCM (region 0 is read-only, and
+ * nothing in the image references above 0x69714). */
+#define RK_CP_IDLE_GLOBAL 0x70003bc6u
 #define RK_CP_IDLE_STOCK 0xe7fdbf30u
-#define RK_CP_IDLE_BRANCH 0xb9f2f06au
-#define RK_CP_IDLE_PARK 0xe7fde7feu   /* 0x4118 `b .`, 0x411a stock `b 0x4118`: the CP parks on 0x4118 */
+#define RK_CP_IDLE_BRANCH 0xbc9bf06au   /* b.w 0x6e500 from 0x3bc6 (G3: 0xb9f2f06a from 0x4118) */
+#define RK_CP_IDLE_PARK 0xe7fde7feu     /* 0x3bc6 `b .`, 0x3bc8 stock `b 0x3bc6`: the CP parks on 0x3bc6 */
 #define RK_CP_READY 0x52434631u
 #define RK_CP_MAILBOX 0x611ff000u
 /* bench counters in the mailbox page, past the job (rk_analogd cp-status reads 32 words):
```

### 6.2 `s2/rk_cp_fusion.ld`

No functional change: the fusion image origin/size and the private stack page
are both valid on N3. Comment only, so the N3 evidence is recorded where the
window is chosen:

```diff
--- a/s2/rk_cp_fusion.ld
+++ b/s2/rk_cp_fusion.ld
@@ -1,5 +1,8 @@
 ENTRY(rk_cp_idle)
 MEMORY {
+    /* N3 0900: stock cp_bllk.bin ends at 0x69714. This window (0x6e500..0x70000)
+     * is above the image and is free ITCM (region 0 is read-only to the CP).
+     * Same window as G3 fw 1600; the loader readback confirms it on the die. */
     ITCM (rx) : ORIGIN = 0x6e500, LENGTH = 0x1b00
     RAM (rw) : ORIGIN = 0x611fe000, LENGTH = 0x1000
 }
```

### 6.3 Bonus — `s2/rk_cp_fusion.c` (ring + MPU 13/14; outside the requested .h/.ld diff)

Required for the N3 ring; the `.h`/`.ld` diff above is not enough on its own.

```diff
--- a/s2/rk_cp_fusion.c
+++ b/s2/rk_cp_fusion.c
@@ -62,14 +62,11 @@
         "str r3, [r2, #4]\n"
         "ldr r3, =0x13080025\n"      /* XN, full access, TEX 1 C 0 B 0, 512 KiB, enabled */
         "str r3, [r2, #8]\n"
-        "ldr r3, =0x732f001d\n"      /* 0x732f0000 | VALID | region 13 */
+        "ldr r3, =0x7330001d\n"      /* 0x73300000 | VALID | region 13 (N3 quiet window) */
         "str r3, [r2, #4]\n"
-        "ldr r3, =0x1302001f\n"      /* XN, full access, TEX 0 C 1 B 0 (WT), S 0, 64 KiB, enabled */
-        "str r3, [r2, #8]\n"
-        "ldr r3, =0x7330001e\n"      /* 0x73300000 | VALID | region 14 */
-        "str r3, [r2, #4]\n"
-        "ldr r3, =0x1302c027\n"      /* XN, full access, WT, S 0, SRD 0xc0, 1 MiB, enabled */
+        "ldr r3, =0x1302c327\n"      /* XN, full access, WT, S 0, SRD 0xc3, 1 MiB, enabled */
         "str r3, [r2, #8]\n"
+        /* region 14: unused on N3 (region 13 already covers 0x73340000..0x733bffff) */
         "ldr r3, =0x611fe01f\n"      /* 0x611fe000 | VALID | region 15 */
         "str r3, [r2, #4]\n"
         "ldr r3, =0x130b0017\n"      /* XN, full access, TEX 1 C 1 B 1 (WB, RW-allocate), S 0, 4 KiB, enabled */
@@ -145,7 +142,7 @@
             continue;
         }
         uint32_t c0 = CP_REG(0xe0001004u);
-        rk_cp_serve(job, &fusion, 0x732f0000u, 0x733a4000u);
+        rk_cp_serve(job, &fusion, 0x73340000u, 0x733c0000u);
         uint32_t cycles = CP_REG(0xe0001004u) - c0;
         diag[RK_CP_D_CP_CYCLES] = cycles;
         if (cycles > diag[RK_CP_D_CP_CYCLES_MAX]) diag[RK_CP_D_CP_CYCLES_MAX] = cycles;
```

---

## 7. What must be measured on the die

Ordered by risk. The first two are the only ones that can invalidate the port;
the rest tune it.

1. **ITCM window is really mapped (5 min, offline-safe).** After `mc
   <buf> 0x7006e500 <n>`, read back `0x7006e500..0x70070000` — the stock loader
   already does this per 32-byte word and aborts on mismatch. Also `dw
   0x7006fff0 4` to confirm the top of the window. If the readback fails, fall
   back to entry `0x69800` / length `0x6800`.
2. **Idle context + two-step patch.** Dump `0x70003bc6` before/after the park
   (`0xe7fde7fe`) and after the branch (`0xbc9bf06a`); confirm the CP is
   spinning at `0x3bc6` when the branch lands, and that the `Idle` task's
   `bl 0x1a1c` (PM/sleep tick) has already run. Confirm the CP leaves the
   `Idle` task and does not return to the scheduler (expected).
3. **Mailbox handshake.** Run one 1024-sample job and read `cp-status`:
   `ready/request/done/error`, `RK_CP_D_CP_CYCLES` / `_MIN` / `_MAX`,
   `RK_CP_D_JOBS`, and the AP's `RK_CP_D_WAIT_MAX`. This proves the CP sees the
   AP's `request` (region 12 non-cacheable) and the AP sees `done`/output
   (invalidate). Also confirm no stock CP/AP task writes `0x611ff000`.
4. **CP cycle budget.** G3 is 28–36k cycles / 1024 samples. N3 uses the
   four-lane kernel (same MAC count as G3; the zero-weight two-chain fast path is
   only a stock/fallback path, not a smaller two-lane kernel) with a possibly
   different CP clock; measure `RK_CP_D_CP_CYCLES` and derive cycles/sample and
   the minimum core clock for 15.36 MSPS. (The CP core clock is not yet measured;
   the AP is ~622 MHz.)
5. **Cache attributes.** `cp-status` already dumps the CP MPU + `CCR`
   (`RK_CP_MPU_DUMP`, word 2 = `CCR`). Confirm `CCR.DC` (bit 16) is set (the
   init at `0x3432` sets it), regions 12/13/15 are as in §5, and that reading
   the ring twice is faster the second time (R13 caching). Confirm the stack
   page is WB (the IQ8X4 `ldr r11,[sp]` path). Then re-run
   `quiet_window_probe.py`-style check that `0x73340000..0x733bffff` is quiet
   while the CP reads it.
6. **AP region 4 attribute on N3.** Read the AP MPU R4 `RASR` (G3 was
   `0x13080029`, normal non-cacheable). If N3 made it cacheable, keep the
   hook's invalidate/clean around the mailbox and add AP region 14 (WT) over
   the output slots for the fast phase step.

---

## Appendix — method and reproducibility

- Disassembly: `arm-none-eabi-objdump -D -b binary -m arm -M force-thumb
  --adjust-vma=0 cp_bllk.bin` (and `--adjust-vma=0x73078000` for `cp_seg1`).
- Branch encoding: independent Thumb-2 B.W (T4) encoder, cross-checked with
  Capstone 5.0.7:
  - `0x3bc6 → 0x6e500` = `0xbc9bf06a` (`b.w #0x6e500`) [V]
  - `0x4118 → 0x6e500` = `0xb9f2f06a` (reproduces G3) [V]
- Literal-pool scan: parse every `LDR Rd,[pc,#imm]`, read the target word, keep
  values in the range of interest (the `m7-dcache.md` §2.1 "pool" method).
  Avoids the false positives a raw byte scan produces (confirmed on the
  `0x611f` and `0x6989c` hits).
- Work files (disassembly, scripts) are under `/tmp/opencode/track-b/work/`.
- Sources: `cp_bllk.bin`, `cp_seg1.bin` (plaintext N3 0900);
  `findings/sdr/sparrow2-firmware-map.md`, `sparrow2-architecture.md`,
  `m7-dcache.md`, `rxdfe-and-iq-streaming.md`, `third-party-sdr.md`,
  `findings/FINDINGS_LOG.md`; Raven `s2/rk_cp_fusion.{h,c,ld}`,
  `s2/rk_cp_pipe.h`, `tinkerglass/twotoz_analog/sparrow_load.h`,
  `docs/CP-FUSION.md`, `docs/CP-LANES.md`, `s2/profiles/g3_1600.json`.
