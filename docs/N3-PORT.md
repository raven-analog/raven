# Goggles N3 port notes (`zv300`, fw `01.00.0900`)

**Status: live 60 FPS continuous VIDEO0 bringup (2026-12-13; four-chain live verification 2026-12-17).**
On Goggles N3 (`e3t_zv300`, fw `01.00.0900`, build `29024`, `za530_lite`), the hook + CP fusion image
deliver **940–944 FM-S8 blocks/s (100 % duty cycle)** with **0 CP overruns** across
305,918 consecutive jobs (`AP push gap max = 1.16 ms`), **0 drops / 0 gap_overrun**,
**57–58 FPS** on native `VIDEO0`, **+9.2–10.3 dB** auto-gain CVBS SNR, and a **5.0 s**
51-channel hardware scan (`R5 5806 MHz -50 dBm hit=2`). Passed >129 s continuous soak
without Sparrow2 AP watchdog reset. On **2026-12-17**, with the N3 loader patch enabling
all four RXDFE chains (`RXDFE0..3`), a live cold-boot trial verified `tune_error=0`,
`link=1`, signal ~`-46 dB`, `stream=1`, **60 FPS sustained on native `VIDEO0`** (36 samples
over 72 s all presenting, `st_drops=0`, `chroma_pct=100`), all four RXDFE chains ticking
(`+0xb4=1`, `+0xb8/+0xbc` advancing), IQ8X4 layout accepted with `low_dead=0` (four live
chains), `fusion_lanes=4`. `s2/profiles/n3_0900.json` keeps `"status": "bringup"` because the
receiver/firmware support is still Early Alpha; the on-device LK hook load and a persistent
SELinux-Enforcing standalone install are now implemented and bench-verified (2026-12-17/18,
see “Permanent N3 install” below). See “Zero-overrun continuous streaming (2026-12-13)” and
“Four-chain live verification (2026-12-17)” below.

## Why this is not a profile clone

| | Goggles 3 (`e3t_zv902`) | Goggles N3 (`e3t_zv300`) |
| --- | --- | --- |
| Firmware / build | `01.00.1600` / `38460` | `01.00.0900` / `29024` |
| Radio module | `wa521` | `za530_lite` |
| Live RXDFE chains | all four (`RXDFE0..3`) | stock **two** (`RXDFE2/3`); Raven loader **four** (`RXDFE0..3`) — the hardware has four, stock firmware clocks two |
| `cp.img` | `509,312 B` | `411,200 B` |
| `l1c.img` | `644,736 B` | `547,616 B` |
| Stock I/Q dump destination | `0x731d8000` | `0x731d8000` |
| Quiet window used by Raven | `0x732f0000..0x733a3fff` (768 KiB) | **not quiet**; use `0x73340000..0x733bffff` (512 KiB) |

The AP side is a different firmware: every AP symbol and every L1C DTCM address moves.
The radio side is a different board: stock firmware clocks only two receive chains instead
of four, and the CP image is 96 KiB smaller. A profile file cannot bridge that; the CP kernel
and the UI plane need their own work.

## What the N3 already does

Not nothing — this is why a port is plausible at all:

- **Root ADB on `0900`** through the stock `dji_blackbox` log-export handler (session
  only; `01.00.1000` added a character whitelist). The same constraint would apply to
  an N3 Raven: no root, no port.
- **Live 15.36 MSPS I/Q** from the RXDFE chains (stock `RXDFE2/3`; all four with the Raven
  loader patch) through the L1C dump engine, and a 47-channel hardware scan.
- **FM-CVBS decode on the A55** with the decoder that Raven already vendors
  (`third_party/opendji/fm_cvbs_demod.h`): a real 5.8 GHz NTSC VTX at `-40..-45 dBm`
  produced an NTSC B/W `640×360` canvas on the N3. It tore and never locked colour
  because of the stock gain cycle, not because the decoder cannot run there.

Raven's contribution is exactly that missing half — **combine before demodulation** and
**present on the native `VIDEO0` plane** — and both run in the live bench bring-up below;
what remains unported is the on-device LK / SELinux install path.

## Address map: G3 `1600` → N3 `0900`

| Item | G3 `01.00.1600` | N3 `01.00.0900` | Provenance |
| --- | --- | --- | --- |
| `STOCK_OMC_INIT` | `0x0000a625` | `0x00028781` | live |
| `AP_LOG` | `0x00006409` | `0x0000587d` | live |
| `KAL_TASK_CREATE` | `0x0001e3d1` | `0x00023391` | live |
| `VTASK_DELAY` | `0x00031809` | `0x0003a7d9` | live |
| `XTASK_GET_TICK` | `0x000350ed` | `0x0003f6e9` | live |
| `DEV_FIND_NAME` / `OPEN_ID` / `READ` / `WRITE` | `0xe311` / `0xe36d` / `0xe399` / `0xe425` | `0xe4cd` / `0xe529` / `0xe555` / `0xe5e1` | live |
| `L1C_DUMP_BASE_PTR` | `0x71202780` | `0x71201ddc` | live |
| `L1C_RXDFE_DUMP_CTL` | `0x71203634` | `0x71202e64` | live |
| `L1C_RF_CUR_NF` | `0x71248f7c` | `0x71238dac` | live |
| scan-state slots | `0x71286ab0..c8` (5 words) | `0x7125331c` / `24` / `28` (3 words): `0x00050402`, `0x0a000200`, `0x00010856` | live |
| LK tbb bypass | `0x6110bcc9 = 0x57`, seven boot bytes → `0x06` | same | live (both) |
| CP entry | `0x0006e500` | **unknown** | — |
| L1C band-4 patch sites | `0x71047078..90`, `0x710493f4..940c` | `0x71047E30..48`, `0x7104B054..68` | image |
| UI auto-object (`libew_gls`) | build `38460` | `0x640c730` (`0900`) | static |
| `omc_slot` / fingerprint word | `0x898` / `0x894` (`0x0000a625`) | `0x890` / `0x88C` (`0x00028781`) | live |

The AP half of `s2/profiles/n3_0900.json` is complete: `profiles complete n3_0900` exits 0
and `profiles header n3_0900` emits the real N3 symbols, so the hook can be built. The LK
boot bytes and the band-4 expansion (check word, the eight patch sites **and their stock
words**) are filled from the plaintext `l1c_bllk` image and the live bringup sequence. The
only remaining `null` is `l1c_runtime.stock`, so `profiles cfg` refuses and bringup stays
blocked — deliberately, because a hook that cannot be configured must not be pushed.

## Hard problem 1: four antennas, two live chains — **resolved 2026-12-17**

**Resolved 2026-12-17 by the N3 loader patch in `sparrow_load.h`.** The loader patch enables
all four RXDFE chains (`RXDFE0..3`); live cold-boot verification measured all four chains
ticking (`+0xb4=1`, `+0xb8/+0xbc` advancing), `tune_error=0`, `link=1`, signal ~`-46 dB`,
`stream=1`, sustained 60 FPS `VIDEO0` with `chroma_pct=100` and 0 `st_drops` over 72 s, and
four-chain IQ8X4 accepted (`low_dead=0`, `fusion_lanes=4`). `rk_cal_align` aligns RXDFE0..3
path modes. The stock-firmware history below is kept for context: statements that only
RXDFE2/3 clock or that four-lane/four-chain fusion cannot work on N3 describe stock firmware
and are superseded by the loader patch.

QuadFusion is four-lane end to end: IQ8X4 records (four lanes packed per 64-bit beat),
`ant_mask = 0x0f`, `quad8_weights`/`quad8_iq`/`quad8_lanes`, and a CP budget of 28–36k
cycles per 1024 samples for the combine.

**The hardware has four antennas.** DJI's FCC antenna datasheet for this product (`ZV300`,
exhibit 7755384) lists `Ant0`–`Ant3`, all 5.8 GHz and all linear: `Ant0`/`Ant1` are the
right/left external omni (2.50 dBi), `Ant2`/`Ant3` are internal (4.00 dBi). DJI's own N3 page
says **2T4R**. So "two antennas" was our runtime observation, not the board.

**Stock firmware clocks two (superseded by the loader patch).** Only `RXDFE2/3` tick
(`ant_mask = 0x0c`) under stock; `RXDFE0/1` sample counters stay at 0. But all four blocks
answer with the RFIC id (`0xc4680000`), all four have fully programmed descriptor rings
(`+0xa4`/`+0xac`: `0x71210e80`, `0x71212280`, `0x71213680`, `0x71214a80` — the last two match
the known-good rings), and only `+0xb4` differs (`0, 0, 1, 1`). No single-bit enable exists in
`0x5204xxxx` or the safe `0x5200xxxx`/`0x5204xxxx` windows; `+0xb4` reads as a "running"
status. The best lead is the G3 precedent: the O4 search *computes* a receiver count (2 at
`bw=5`) and a four-byte call-site patch restores four chains — a code path in L1C, not a
register. Confirming it statically was blocked: the N3 `l1c.img` is an `IM*H` container whose
generation key is not public (all five public o-gs keys fail `plain_cksum`). That lead was
taken on 2026-12-17 by the N3 loader patch in `sparrow_load.h`, which enables all four chains
live.

**The payoff is modest, and that changes the priority.** The measured pair correlation is
`0.685`, so ideal two-branch MRC over the live pair is only ≈ **+0.75 dB**; the +1.25 dB
"pair vs weaker single" is AGC, not diversity. Four chains would pay off as robustness with
decorrelated external omni branches in multipath or off-axis, not as a headline SNR gain.
Also, the DMA has two word lanes: a four-chain view is always a *sequence* of captures, so
four-chain coherent fusion needs the engine's four-chain (8-bit) format, not four captures.

**The format follows the chain count.** Measured on one tuning: `ant_mask 0x0c` (stock two
chains) gives int16 lanes; `ant_mask 0x0f` (four) gives IQ8X4, with chains 0/1 exactly zero
under stock firmware. With the N3 loader patch, `0x0f` yields four live IQ8X4 chains
(`low_dead=0`) and Raven's existing four-lane kernel applies unchanged; the layout/weight
code still handles the all-zero low pair as the stock/two-chain fallback.

Three ways forward that were considered for the stock two-live-chain case (superseded by
the four-chain loader patch; option 2's IQ8X4 format is the one retained as the
stock/two-chain fallback):

1. **Two-lane kernel.** The two-chain capture is dual IQ16 (`0x0c`), so this is an IQ16x2
   kernel, not a narrower IQ8X4 one. Half the MACs and 16-bit precision, but it cannot read
   the `0x0f` format; the existing IQ8X4 kernel already covers two live chains at 8-bit.
2. **Use the IQ8X4 format with two live chains.** `ant_mask 0x0f` delivers the dead pair as
   zeros and the two-lane gate accepts it (measured, `why=0`). That was the bring-up path
   under stock firmware; it costs 4 bits of precision against the IQ16 capture and remains
   only as the stock/two-chain fallback once the loader patch enables all four chains.
3. **Switch between the two chains** at subframe boundaries (the existing antenna-switch
   mechanism). Cheap on the CP, but it is diversity by selection, not the coherent
   combine this project is built around.

The CP budget on N3 was unmeasured at the time of this stock analysis; later bring-up
measured ~29.6k cycles/job (see the bench bring-up below). G3 numbers do not transfer:
different `cp.img`, different link map, and (probably) the same M7 clock.

## Hard problem 2: the CP image is G3-linked — **resolved 2026-12-13**

`RK_CP_ENTRY 0x0006e500`, the mailbox at `0x611ff000`, the output slots at
`0x611f0000`, the private stack page at `0x611fe000` and the MPU regions 13–15 are all
fixed by `s2/rk_cp_fusion.ld`. On the N3 they were verified against the plaintext
`cp_bllk` and the live die: the entry is free, the mailbox/output/stack pages are unused,
and `RK_CP_READY` (`0x52434631`) appears after the branch. The one thing that did **not**
port is the idle patch address: LK `mw` silently refuses the halfword-aligned `wfi` at
`0x70003bc6`. The branch is now written to the 4-aligned `b.n` at `0x70003bc8`; see
`docs/CP-PORT-N3.md` §5 and the profile's `cp.idle_branch_at`.

## Hard problem 3: the quiet window moves

Raven's ring is `0x732f0000..0x733a3fff` (six 1 ms subframes at 10 MHz). On N3 `0900`
that range is **not** quiet: the AP partitions the 4 MiB SHARERAM aperture itself
(`CPIOT 0x73000000+512K`, `SHARERAM 0x73100000+1M`, `HARQRAM0 0x73200000+1M`,
`HARQRAM1 0x73300000+1M`), stock L1C keeps two live I/Q blocks in HARQRAM0
(`0x73200000`, `0x73280000`), and two independent code paths bound stock's own pool at
`0x73340000`.

OpenDJI shipped a 1.875 MiB ring at `0x731d8000` and had to move it: stock's DMA
overwrote the middle of every capture. The only 512 KiB no stock image addresses is
`0x73340000..0x733bffff` — four subframes plus a 32 KiB frame buffer, and the largest
whole-subframe ring that still leaves a buffer inside the window. An N3 port must adopt
that window (or redo the analysis); copying the G3 constant would corrupt captures in a
way that looks like bad RF.

## Suggested order

Each step has a stop criterion; do not continue past a failed one.

1. **AP hook on N3 `0900`.** The profile is complete enough to build it; selecting it needs
   the `--profile` flag from the profile-driven target PR. Stop: `CMD_INFO` answers, tune
   locks, `RXDFE` status words read back.
2. **L1C runtime config.** Dump base, dump control, scan slots are known; stock scan-state
   words are not (they are `null` in the profile). Stop: one continuous subframe, no
   overrun, `CMD_RESTORE_DIGITAL` puts stock back.
3. **Quiet window.** Adopt `0x73340000..0x733bffff`. Stop: 60 s with the cache on and no
   stock overwrite.
4. **Fusion on the CP (four-chain via the loader patch; two-lane draft retained as stock
   fallback).** Done in the live bench bring-up below: CP job under the per-subframe budget
   with a real VTX, picture on the canvas.
5. **Native presentation.** `ANALOG` in the N3 `libew_gls` menu (`0900` auto-object
   `0x640c730`) and the `VIDEO0` plane on `zv300`. Stop: analog under the DJI OSD, stock
   digital restored on exit.
6. **Band 4 expansion.** Done on paper: the check word, the eight sites and their stock
   words are in the profile (see below). It still has to be exercised through the hook.

## What the dumps filled in

The plaintext Sparrow2 images (`artifacts/sparrow2-plaintext/`) close most of the gap. The
L1C image is addressed linearly: `l1c_bllk.bin` offset == address − `0x71000000`, and the
band-4 check word `0x0a8009eb` sits exactly at `0x47E3C`, which pins the mapping.

| Address | Stock word (from the image) | Patch |
| --- | --- | --- |
| `0x71047E30` | `0x09ea08ec` | `0x00000000` |
| `0x71047E3C` | `0x0a8009eb` | `0x0ADF08EC` |
| `0x71047E40` | `0x00575d3c` | `0x00537924` |
| `0x71047E48` | `0x0ab30a81` | `0x00000000` |
| `0x7104B054` | `0x08ec0888` | `0x00000888` |
| `0x7104B058` | `0x0a8109eb` | `0x000008EC` |
| `0x7104B064` | `0x00ff0064` | `0x00000064` |
| `0x7104B068` | `0x00320096` | `0x000001F4` |

Those stock words are what `band4_stock()` checks before writing, so the expansion is now
gated by the build it was derived from instead of landing blind.

The LK redirect is the seven data-partition tbb bytes (`0x6110bcca..d1`) → `0x06`, the same
sequence the live bringup runs after `mb 0x6110bcc9 0x57`.

## The CP idle loop, from `cp_bllk`

`cp_bllk.bin` is the CP image at `0x70000000`, and the stock idle word `0xe7fdbf30`
(`wfi` + `b .`) sits at offset `0x3BC6` — so on N3 the CP parks at **`0x70003BC6`**, not
the G3's `0x70004118`. The branch encoding, the free ITCM area for the image (the G3 uses
`0x6e500`) and the mailbox page still have to be worked out, but the one address the
loader must patch is known.

## The live read

`l1c_runtime.stock` was the last missing field: the scan-state words live in L1C **DTCM**
at `+0x5331c`, above the 64 KiB DTCM dump we have, so they had to come from a unit. With
the hook loaded, `s2_usb3_ctl r32 0x7125331c 8` reads them through `CMD_R32`:

| Address | Value | Meaning |
| --- | --- | --- |
| `0x7125331c` | `0x00050402` | `bw_cfg`, 20 MHz (`bw` 5) |
| `0x71253324` | `0x0a000200` | scan slot 0 |
| `0x71253328` | `0x00010856` | scan slot 1 |

Stable across repeated reads and identical after `CMD_RESTORE_DIGITAL`, which is why the
hook's restore constants and these agree. `profiles cfg n3_0900` now emits the 60-byte
`RKCF` blob with layout `n3` and these three words.

## One thing that will bite the next person

This unit runs the **`za530_lite`** radio variant: `ap.img` is `330,848 B`, `l1c.img`
`620,640 B`. The bringup tool's table expects `298,688 B` for `e3t_zv300` and refuses
without `--allow-size-mismatch`; that number is stale for this build. The plaintext dumps
(`ap_bllk` 330,212 B, `l1c_bllk` 322,636 B, `cp_bllk` 431,892 B) are from this unit, so
every address here describes `za530_lite`. A second N3 build with a different radio image
needs its own profile, exactly like the G3's `wm1695` next to `za530_pro`.

## Quality: what the 16-bit path actually gives

Measured on the bench unit (VTX on R5 = 5806 MHz, `-39 dBm` at the goggles):

| Path | Result |
| --- | --- |
| One-shot 16 ms capture, `ant_mask 0x0c`, chain B | `hsync 151`, `vsync 1`, 178 partial rows decoded from 16 ms |
| Continuous stream (`s2_sdr_daemon --analog 5806 --ant ant2`, 60 frames) | `hsync 3597`, `vsync 13`, `cvbs=1`, `-39 dBm`, picture on the canvas |
| Same capture quantised to an 8-bit lane (`>>4`) | discriminator SNR 20.4 dB vs 20.5 dB — at this level the signal, not the bit depth, is the limit |

Two honest caveats:

- **The picture tears at this level.** `-39 dBm` is strong enough that the stock gain cycle
  overloads the front end; that is the same effect we measured on B8 in December, and it is
  independent of the capture format. A clean frame needs a lower RF level (distance or an
  attenuator), not a different kernel.
- **No 8-bit mode on the stock two-chain path to compare against.** The stock two-chain
  (`ant_mask 0x0c`) captures are int16 lanes (dual IQ16); with `ant_mask 0x0f` stock firmware
  writes IQ8X4 with chains 0/1 as an exact zero half, and with the N3 loader patch four live
  chains use IQ8X4 (`low_dead=0`, `fusion_lanes=4`). The quantization headroom the stock
  16-bit capture buys is real (`69 dB` vs `45 dB` at this signal power), but the current
  limiter is RF level.

That was the case for an IQ16x2 kernel under stock two-chain firmware; the live four-chain
bring-up uses Raven's IQ8X4 kernel.

## What is still open

- The CP half has since been built and run (see the 2026-12-13/17 bring-up and
  [CP-PORT-N3](CP-PORT-N3.md)): the entry `0x6e500`, idle branch at `0x70003bc8`, AP pages
  and N3 ring window/MPU regions 13/14 are in use. What remains open is the on-device LK
  bring-up / SELinux standalone install path.
- The N3 profile remains `status: "bringup"` in `s2/profiles/n3_0900.json` until that
  install path is ported.

## What is not verified

- The stock two-chain observation is measured on one N3 unit with `za530_lite`; another
  module variant could behave differently. The 2026-12-17 four-chain verification is
  likewise one live cold-boot trial on an N3 unit.
- The `0900` constraint is a root constraint, not an analog one: nothing above says
  anything about `1000+`.

## Credit

Numbers and tooling: OpenDJI (MIT), `sdr/s2_ap_hook.c` `TARGET_N3_0900` and the `findings/`
tree. No code was copied into this repository; the CVBS decoder that already runs on N3
is the same MIT file vendored under `third_party/opendji/`.

## Bench bringup 2026-12-13 (fw `01.00.0900`, build `29024`, `za530_lite`)

Measured on the bench unit, RAM-only, with OpenDJI's bringup loading Raven's images:

```
# build (from host/)
python -m raven_analog.s2build hook      --profile n3_0900   # 17,952 B of 24,576
python -m raven_analog.s2build cp-fusion --profile n3_0900   #  2,544 B of  6,912

# load (OpenDJI sdr/s2_ap_bringup_new.py, which now verifies the CP image and the branch)
python3 sdr/s2_ap_bringup_new.py --allow-size-mismatch \
  --hook build/rk_s2_hook_n3_0900_fm_quad.bin \
  --cp   build/rk_cp_fusion_n3_0900.bin
```

| Step | Result |
| --- | --- |
| AP enumerate | `2ca3:1020` at 5000 Mbps, `s2_usb3_ctl ping` → `PONG` |
| CP fusion | mailbox `0x611ff000 = 0x52434631` (`RK_CP_READY`) |
| `CMD_SET_CFG` | status 1, layout 1 (`LAYOUT_N3`), three slots accepted |
| `CMD_TUNE_5G(0x0a3c)` | locks in 56–69 ms, `cur_nf` reads `0x0a3c` (bits 31:16) |
| `CMD_SET_BW(4)` | `0x00040402` (bw 4 in bits 23:16, low `0x0402` kept) |
| `CMD_IQ_STREAM_BLK` | real FM-S8 blocks, `info=0x00ab0105`, CP jobs 65, ~29.6k cycles/job |

### Two fixes this needed

1. **CP idle branch site.** `RK_CP_IDLE_GLOBAL 0x70003bc6` is the `wfi`, which is only
   halfword-aligned; LK `mw` refuses it (`unaligned address, cannot modify`) and the write
   was a silent no-op. The following `b.n` at `0x70003bc8` is 4-aligned and the whole
   32-bit `b.w 0x7006e500` fits in one store. The profile now carries
   `cp.idle_branch_at` (G3 `0x70004118`, N3 `0x70003bc8`) and `cp.idle_branch`
   (`0xbc9af06a`, PC+4 relative). The G3 keeps its park step; the N3 does not need one
   because the CP falls through `wfi` into the `b.n`.
2. **Stock two live chains / two-chain fallback.** Under stock firmware, with
   `ant_mask 0x0f` the dump engine writes IQ8X4 with chains 0/1 **exactly zero** (stock
   clocks only RXDFE2/3). `quad8_layout_matches` used to refuse a constant lane; it now
   accepts any antenna that stands still near zero while another one is live (an IQ16 word
   has a uniform low byte and is still refused) and `quad8_weights` marks an all-zero chain dead
   so its bias cannot win the reference. The four-lane kernel combines all four live chains
   unchanged with the loader patch (2026-12-17), or the two live chains as the
   stock/two-chain fallback.

### The search hold (the L1C2 fix) — measured 2026-12-13

The G3 hold does port; it just lives at a different site. On N3 the L1C2 search state
machine has the same `(([r4+4]/10) % 48) >> 4` three-phase cycle as the G3
(`0x73029c00` vs `0x7302a688`). Its case-2 entry at **`0x73029d70`** holds the stock word
`0x0f01f1bb` (`cmp.w fp,#1`); writing **`0xbf00e070`** (`b.n 0x73029e54; nop`) jumps
straight to the keep-RX-window-open path (`#0xba/#0xbd`) and never closes the window
(`#0xbb`). This is a data-side hold like the G3, applied at runtime with the stock word
checked first.

The site is now a profile fact (`search_hold.branch_addr` / `stock_word` / `hold_word` /
`rxdfe_tick_chain`) and the hook takes it from `profile_gen.h`:

| | G3 `1600` | N3 `0900` |
| --- | --- | --- |
| branch site | `0x7302a690` | `0x73029d70` |
| stock → hold | `0xe027e146` → `0xe11ae11b` | `0x0f01f1bb` → `0xbf00e070` |
| RXDFE tick chain | 0 | 2 (RXDFE2 gate reference; all four chains tick with the loader patch) |

Measured live on the bench unit with `CMD_RX_DIAG` (1 ms, 1200 records, RXDFE2 power
`0x52043018`):

| | DEAD | WEAK | STRONG |
| --- | --- | --- | --- |
| before `CMD_SEARCH_HOLD 1` | 0.0 % | 68.4 % | 31.6 % |
| after `CMD_SEARCH_HOLD 1` | 0.0 % | 0.0 % | **100.0 %** |

`CMD_SEARCH_HOLD 0` restores `0x0f01f1bb` and the cycle returns (WEAK 73.0 / STRONG 26.9 %).
With the hold, `CMD_IQ_STREAM_BLK` returns 21–53 real FM-S8 blocks per 2 MiB request
instead of 1–2; the occasional remaining gap is a CP-scheduling overrun on the short
(3 ms) ring, not the AGC cycle, and the daemon's retry/fence handles it. The hook
advertises `RK_FM_CAP_SEARCH_HOLD`; `rk_analogd` turns the hold on for a firmware without
a ported gain table (`g_gain_ok == 0`), which is exactly the N3 case.

### Remaining polish

The 0.6 s AGC cycle is solved. What is left is scheduling headroom: the N3 ring is only
three 1 ms subframes (360 KiB), so a rare 1.4 ms CP wait can still overrun a block. A
longer ring needs a smaller USB output window (the 32 KiB block pair is fixed) or a
different quiet window; the daemon already retries a refused stream and fences the gap.


## Receive gain (fast gain) — stock two-chain tests, disabled on four-chain N3

The G3 fast-gain path (`rk_fast_gain.h`) is profile-driven; its live tests on N3 were on the
stock two-chain setup (`RXDFE2/3`). The RF bus is the same RFIC interface (`0x52008800`, `GO`
word `0xa42001` for chain 0/1); a page-0 write and a gain write both ack (`DONE` bit 1). The L1
core's per-chain gain words live at **`0x71273d4c`** (stock two-chain capture; gain byte 21,
step 0) and the band's gain table pointer at **`0x71273d84`** (points into
`0x73002b54..0x73003000`). The five gain-control tables are at **`0x7127da2c + i*0x13c`** with
the same stock words as G3 (`0x0aec1900` / `0x06121e2d`, one `0x06121e28`).

Measured live on the stock two-chain setup:

- writing gain byte `0x10` instead of `0x15` on chains 0/1 lowered RXDFE2 power; restoring
  `0x15` brings it back (the RF bus and the register map are right);
- `CMD_IQ_STREAM_BLK` with `RK_FM_FAST_GAIN_FLAG` reports the gain in the block header on
  **all 29 real blocks** of a 2 MiB request, and the loop stepped 45 dB → 31 dB on a strong
  signal (`cvr` bit 7 on, bits 0-6 = dB + 64).

A later 2026-12-13 bidirectional test proved direct `0x25xx`/`0x2dxx` RF bus writes do not
change N3 RXDFE2/3 gain, so the profile keeps `gain.chains: 0`: hook fast-gain is disabled on
N3. With the 2026-12-17 four-chain loader patch `RXDFE0/1` are live too, but direct RF bus
fast-gain remains disabled/untested; the five-table re-hold path (`0x7127da2c + i*0x13c`,
driven via clean search_hold release/re-hold) remains in use. The manual `CMD_SET_GAIN` path
needs the N3 `GAIN_STATE` word (the G3 `0x71248f40` is zero on N3); re-hold avoids it.

## First picture on the N3 (2026-12-13, PC bringup)

With the hook + CP loaded from the PC, `rk_analogd --ipc /data/local/tmp/raven-analog
--live --freq 5806` runs on the A55:

```
mode=analog  demod=quadversity  quad_path=cp  freq_mhz=5806
signal_db=-44  hsync=100  frames=406  cfg=1  stream=1
search_hold=1  search_held=1  fast_gain=active  fast_gain_db=33
canvas=file-argb
```

`sdr-canvas.bin` (64-byte header + 640×360 ARGB) holds a real NTSC picture with the OSD
`R5 5806MHz FM S8 NTSC QUADFUSION`. The horizontal tearing is the 3 ms ring / CP scheduling
(`quad_retries` and `st_gap_other`), not the AGC cycle.

### IPC path

`analog_conf.h` now sets `RK_ANALOG_IPC` to `TG_PATH_RUN "/raven-analog"` when a runtime
contract is on the include path (Raven standalone: `/data/raven/run/raven-analog`;
tinkerglass: `/data/tinkerglass/run/raven-analog`) and keeps `/dev/raven-analog` without
one. `rk_analogd --ipc` accepts any absolute directory (the tmpfs requirement is gone), so
`/data/local/tmp/raven-analog` works for a bench run.

`analog_view.c` skips `sparrow_prepare_on_device` when the IPC directory and a 60-byte
`l1c.cfg` exist (`sizeof SP_G3_1600_CFG == 60`, the same `struct rk_cfg` as N3). A PC
bringup therefore only needs the N3 `l1c.cfg` (and `band4`) pre-placed; the view launches
the daemon against the already-running hook.

### Standalone runtime / VIDEO0 on N3 — the /vendor install is blocked by SELinux (2026-12-13)

The standalone package now builds (with NDK r27c: `raven-0.1.01-*-standalone.zip`, 875 KB,
`tgd` + `loader.so` + `core.display/menu/background` + the mod + `rk_analogd`). The
`rk_analogd` unit in `mod.json` needed `receiver/s2` on the include path.

Installing it on the N3 0900 the way the G3 flasher does — a version tree under `/vendor/raven`,
`tgd commit`, SELinux made permissive first — does **not** work:

- `/vendor` is `ro`; a `mount -o remount,rw /vendor` succeeds from the `dji_services`
  context (the `dji_blackbox` RCE), but `mkdir /vendor/raven` is then denied by SELinux
  (`vendor_file` is not writable for that domain), and `u:r:su:s0` (the root ADB shell) is
  denied the `vendor_file` write as well (and `lsetxattr security.selinux`);
- `tgd` in `/data/raven/stage/files/bin` is not executable by `dji_services`
  (`shell_data_file` → `execute_no_trans` denied), and `su:s0` is denied `execute_no_trans`
  on anything in `/vendor`, so even a committed `tgd`/`tgd status` could not be run there;
- SELinux is **Enforcing** and `setenforce 0` is denied even as `dji_services`; the N3 0900
  kernel also returns `EPERM` on every System-RAM `/dev/mem` access from every domain, so the
  G3 flasher's signature-guarded devmem "permissive" step (`standalone/runtime/tgd/selinux.c`,
  fw 1600 known addresses) has no N3 0900 equivalent. There is no runtime permissive toggle.

Confirmed live on an N3 0900 by an independent audit of the flasher (`raven-webflasher` PRs
#20–#29), which reached the same three walls.

#### The N3 route: a non-persistent RAM-daemon trial, no /vendor, no SELinux toggle (2026-12-14)

So on the N3 the flasher does **not** install the `dji_glasses` UI mod at all — that half needs
its `loader.so`/`core.*.so` where `dji_services` can `dlopen` them, i.e. flat files in `/vendor`,
the one thing the policy allows there. Instead it runs the receiver exactly as the proven bench
bringup does, but driven over ADB from the browser:

- stage the receiver bins and the UI fonts from the package onto a `/data` root the flasher owns
  (`/data/raven/ram`, fonts via `TG_UI_FONTS`), under the root ADB shell (`u:r:su:s0`);
- launch `mods/twotoz_analog/bin/analog_view` from there. It loads the Sparrow2 hook on-device
  (`sparrow_load.h`), starts `rk_analogd` next to it and draws native `VIDEO0` itself; its own 5D
  UI drives scan/channel (no DJI Select-Aircraft entry on the N3). The daemon, hook image and
  logo resolve relative to `/proc/self/exe`, so the tree runs from `/data` with no `/vendor`
  reference;
- the receiver IPC is the writable `/data/raven/run/raven-analog` — the N3 package is built with
  `-DRK_N3` (`analog_conf.h`), because `/dev/raven-analog` is a read-only devtmpfs on the N3;
- teardown needs no SELinux toggle: `analog_view stop` (stock digital restored), kill the
  processes, `rm -rf /data/raven`.

The release entry for an N3 profile carries this as a `ram` block (`ram_descriptor` in
`host/raven_analog/standalone.py`). Nothing is written to `/vendor` and SELinux is never toggled,
so there is no brick path; after a power cycle the goggles are fully stock. Evidence level: the
daemon + `analog_view` on native `VIDEO0` is **verified on N3 hardware** (PC-assisted bench,
`rk_analogd --ipc /data/local/tmp/raven-analog`); the flasher-driven launch and staging are
**host-tested**, not yet verified end to end on hardware.

## Zero-overrun continuous streaming, dual-site search hold & cal alignment (2026-12-13)

Five root causes were isolated and fixed live on N3 (`fw 01.00.0900`, `za530_lite`),
taking the stream from ~640 blocks/s with ~60 Hz 6 ms dropouts (`st_gap_overrun ~6.4M/s`,
`AP overrun = 431`) to **100 % continuous 940–944 blocks/s with zero overruns**:

1. **Dual-site `search_hold` (`0x73029d70` + `0x73029de4`) — eliminates the 60 Hz 6 ms RX dropouts.**
   Even with `case 2` (`0x73029d70`) held, live 1 ms tracing of `0x7124c4f4` (`state`) and
   `RXDFE2_TICKS` showed `state` transitioning externally `2 → 3` every ~10–40 ms whenever a
   strong analog VTX was present. Disassembly of `l1c_bllk.bin` identified the writer at
   `0x71038354` (O4 sync-detect callback: `if (state == 2) state = 3`). In `l1c_seg1.bin`'s
   `tbb` at `0x73029c00`, `case 3` (`0x73029de4`, stock `0x20bae06d`: `b.n 0x73029ec2; movs r0,#0xba`)
   closed the RX window (`#0xbb`) and walked `3 → 4 → 5 → 6 → 7 → 0 → 1 → 2` over 6.0 ms
   (~36 % dead airtime). Adding a profile-driven second guarded hold site
   (`search_hold.branch2_addr = 0x73029de4`, `0x20bae06d → 0x20bae036` = `b.n 0x73029e54; movs r0,#0xba`)
   routes `case 3` to the exact same keep-window-open target as `case 2`:
   - Live tick trace: `1805 / 1805` ticks over 1.1 s (`0` frozen); restoring both words
     cleanly resumes stock search and 51-channel scanning.
   - Live `cp-status` across 305,918 consecutive CP jobs: `AP overrun = 0` (was `431`),
     `AP push gap max = 724,201` cycles (`1.16 ms`, down from `3,771,669` = `6.04 ms`).
2. **N3 RXDFE I/Q calibration alignment (`rk_cal_align`).**
   `l1c_bllk` (`0x7103a180`) reads 5.8 GHz (`band = 3`) RXDFE I/Q cal from SHARERAM
   `0x73195c40 + a*0x24` (`+0x00` mode, `+0x04..+0x10` taps `c0..c3`, `+0x20` valid).
   On this unit under stock two-chain capture, `RXDFE2` (`0x73195c88`) was calibrated in path
   mode 3 (`0x712136b0 = 0xb503`) while `RXDFE3` (`0x73195cac`) was in mode 2
   (`0x71214ab0 = 0xb502`) — 1 sample out of phase between the two live chains. Shifting mode
   `3 → 2` with taps `(0, c0, c1, c2 + c3)` aligned both descriptors (`0xb502`).
   `rk_cal_align` now checks all four RXDFE0..3 path modes; with the loader patch all four
   chains are live and aligned (2026-12-17).
3. **4.0 ms AP ring (`0x78000`) + AP task priority `0x15` with 20 ms cooperative yield.**
   Enlarged `ap_ring.length` from `0x5a000` (3 ms) to `0x78000` (4 ms) with `out_base = 0x733b8000`,
   `out_length = 0x8000` inside the verified 512 KiB quiet window (`0x73340000..0x733bffff`).
   Setting `RK_TASK_PRIO = 0x15u` (above `ui_rpt`/`data_feed` at `0x14`, below `ipc_sendbuf` at
   `0x18`) with `RK_STREAM_YIELD_MS = 20` on short-ring profiles dropped `AP phase max` 14×
   (`717,760 → 52,334` cycles = `0.084 ms`) and passed a **>129 s** continuous soak (past
   `dev_mgr_t`'s 100 s `rw_lock` timeout).
4. **Live-tick guard in `wait_active_rx_phase()` (`0xE000E112` fix).**
   Requires `RXDFE2` ticks (`0x520430b8`) to advance alongside `REG32(0x52043018) >= 0x400`,
   preventing `search_hold` from freezing a closed window whose power register held a stale value.
5. **N3 auto-gain start (`+20 dB`) and `fine_db = 48 dB` (`rk_analogd`).**
   Starting N3 (`!g_gain_state`) at `0 dB` pushed empty channels into the `±1 LSB` noise floor
   (triggering `quad8_layout_matches` repeated-record rejects) and left a 4 m VTX at `0 dB`
   (`pq_snr_cdb = 6.2 dB`). Starting at `+20 dB` with `fine_db = 48 dB` lets auto-gain
   converge cleanly to `+15 dB` (`gain_level_cdb = 523`), raising SNR to **`+9.18 dB`**
   (auto) / **`+10.33 dB`** (+20 dB) and halving FM clicks (`2837 → 1441`), while `GAIN_FAST`
   still steps down `-9 dB` in 1 ms on a close VTX.

### Live benchmark summary (`R5 5806 MHz`, N3 `0900`, `analog_view` on native `VIDEO0`)

| Metric | Before (3 ms ring, single-site hold) | After (4 ms ring, dual-site hold + cal + gain) |
| --- | --- | --- |
| `st_blocks` / s | ~640 | **940–944** (100 % continuous) |
| `st_gap_overrun` | ~6.4M samples/s | **0** |
| `AP overrun` (`cp-status`) | 431 | **0 / 305,918 jobs** |
| `AP push gap max` | `3,771,669` cyc (6.04 ms) | **`724,201` cyc (1.16 ms)** |
| `AP phase max` | `717,760` cyc (1.15 ms) | **`52,334` cyc (0.084 ms)** |
| `st_drops` / `st_skipped` | 6–75 / 17–25 | **0 / 0** |
| `st_video0` (native `VIDEO0`) | 24–40 FPS | **57–58 FPS** (`sharp`: `st_line_ns = 29.7 µs`) |
| `pq_snr_cdb` (auto) | 4.3–4.5 dB | **9.18 dB** (`gain_db = 15`, `clicks = 1441`) |
| 51-ch `search all` scan | locked / hung | **5.0 s** (`R5 5806 MHz -50 dBm hit=2`) |
| Continuous soak | stalled | **>129 s** (`usb=1, link=1, 0 overruns`) |

## Four-chain live verification (2026-12-17)

With the N3 loader patch in `sparrow_load.h` enabling all four RXDFE chains (`RXDFE0..3`;
stock firmware clocks only `RXDFE2/3`), a live cold-boot trial on N3 0900 measured:

- all four chains ticking: `+0xb4=1`, `+0xb8/+0xbc` sample counters advancing;
- `tune_error=0`, `link=1`, signal ~`-46 dB`, `stream=1`;
- sustained 60 FPS on native `VIDEO0`: 36 samples over 72 s all presenting, `st_drops=0`;
- `chroma_pct=100`;
- IQ8X4 layout accepted with `low_dead=0` (four live chains), `fusion_lanes=4`.

The profile keeps `search_hold.rxdfe_tick_chain: 2` (RXDFE2 remains the gate/tick reference
and power register pairing), `gain.chains: 0` (direct RF bus fast-gain disabled/untested on
the live four-chain N3; five-table re-hold path still in use), and `lanes: 4`.

## Lessons from OpenN3Display (2026-12-14)

Source: `nitinbngowda/OpenN3Display` commit `016d653` (2026-12-12), `docs/ANALOG_RESEARCH.md`
§10-12 and `device/analog-sdr/` (the hooks and daemon there are GPL-3.0, after AnalG3N v10 and
free-visor; the app is MIT). No code was copied: only addresses and measurements, credited here.
Evidence level of everything in this section: **reported by another implementation**, on their
N3 `0900` bench unit, unless a line says otherwise.

### What it confirms

- **Two chains (their stock-firmware observation; superseded by the 2026-12-17 loader patch).**
  They report stock `za530_lite` clocks only `RXDFE2`/`RXDFE3` (`0x04`/`0x08`), so four-lane
  QuadFusion cannot work on stock firmware. The Raven N3 loader patch enables all four RXDFE
  chains (`RXDFE0..3`, profile `lanes: 4`); the zero-weight low pair remains only as the
  stock/two-chain fallback. Their dual-antenna MRC on the CP reaches 60 fps, like ours.
- **The CP idle branch** (`wfi; b` at `0x70003bc6`, free CP ITCM `0x7006c000..0x7006ffff`) and
  the **USB TX pool** symbols (`0x279df` / `0x27aaf`, `f_bulk` write `0xb138`) match our profile.
- **The RFIC gain LUT** sits at SHARERAM `0x73002e34` (pointer `0x71273d84`): inside the
  `fast_table_min..max` range of our profile. They write G3's RFIC shadows `0x71273e20/24`
  nowhere on N3; neither may we.

### The 6 ms seizes: a second explanation, same result

They traced the ~60 Hz 6-7 ms RX cut-outs to the Eagle DSP RX-config IPC `0xc44b`, built at
L1C2 `0x730528ba` and sent at `0x73052e1e` (`bl 0x7305bbf8`): byte `[r0+0x17] = 2` arms the
O4 frame detector, which seizes the RX DMA 32-60 times a second next to a strong VTX. Their
fix is a 48-byte RAM stub that zeroes that byte while analog runs. Our fix (search hold case 3
at `0x73029de4`, above) keeps the window open at the state machine instead and measured
1805/1805 ticks continuous, so we do **not** take the stub. If seizes come back at close
range, the `0xc44b` byte is the next place to look.

### Negative results (do not repeat on N3 `0900`)

| Tried | Result |
| --- | --- |
| NOP the IPC call at `0x73052e1e` | periodic amplitude drop-outs, `hsync = 0 %` |
| `l1c_bllk` seize gate `0x71042104` forced (`beq` -> `b`, G3's `0x710419e8`) | H-sync lost, snow at -43 dB |
| Drop `0xc44b`, or send 1 in 8 | Eagle DSP asserts: it wants a monotonic SFN (`[r0+0x10]/[r0+0x12]`) |
| Change `0xc44b` fields `+0x1a/+0x40/+0x44/+0x4c` | no effect on the seizes |
| Branch at `0x73029e54` at boot | skips counters streaming needs |
| Patch L1C2 `0x73029e74`/`0x73029ebc` at runtime | stale M7 I-cache across retunes: patch in the LK window only |

`host/tests/test_n3_lessons.py` refuses a profile that patches any of these sites.

### The quiet window

They first used `0x731d8000..0x733bffff` (1.95 MiB), saw horizontal stripes at the ring's wrap
period and found stock's live RXDFE buffer at `0x73202000..0x7323bfff`; the `0xc44b` message
also hands stock four DMA buffers `0x7320f000 + k*0x1e000` (up to `0x73287000`). Both sit below
our window `0x73340000..0x733bffff`. Their note that `0x73371000..` holds "live Ch0 data" was
taken while their own 1.95 MiB ring covered that range, so it does not contradict our window
analysis. The test checks our rings stay clear of every stock range they reported.

### Stock recovery

On N3 `/proc` is mounted `hidepid=2`: `pidof dji_sdrs_agent` sees nothing, `getprop
init.svc.dji_sdrs_agent` does. Their revert (agent off, `gpio0` reset, agent on) restores O4
in RAM, without a power cycle. `stock_recovery.h` now runs that sequence on N3 as well
(host-tested with a mock device; not yet verified on actual Raven hardware).

### Not taken, and why

- **Circle-fit DC tracking**: they turned it off by default on N3 because its tight radius gate
  mistook the carrier droop in the 27 us broad V-sync pulses (-5.5 MHz, on the 10 MHz filter
  skirt) for a DC step and wiped the V-sync. We do not use a circle fit (`dc_slow` is a slow
  mean); keep it that way.
- **Pausing `dji_gfsk_agent`** during analog: they give no measured reason. Not taken.
- **AGC hysteresis** (`2.5 s` cooldown): our loop already turns up only after a 6 dB margin,
  never within `GAIN_HOLD` of a clip, and turns down at 4 dB.

## Permanent N3 install (2026-12-17)

Live bench result on fw `01.00.0900` / build `29024` with SELinux **Enforcing**: RAVEN survives a
cold boot and reaches `mode=analog`, `demod=quadversity`, `tune_error=0`, `usb=1`, `stream=1`
on `/vendor`-staged binaries. `/system` is never written and `/vendor` is left read-only.

### Layout

- **Flat `/vendor` payload (executables + shared libraries):** every package index entry labelled
  `exec` or `lib` is copied to `/vendor/raven_<index path with '/' -> '_'>`, e.g.
  `/vendor/raven_mods_twotoz_analog_bin_analog_view`, `/vendor/raven_core_display.so`.
  These inherit `vendor_file`; `u:r:dji_services:s0` can execute/read them with
  `execute_no_trans`, while `su:s0` cannot execute them. No `/vendor` directory can be created
  under the stock policy, so the flat prefix is required.
- **Package tree:** `/data/raven/current/` keeps the complete package (`index`, assets, fonts,
  `NOTICE`, `boot.rc`, `menu`, etc.). The flat binaries resolve assets through
  `TG_PATH_CURRENT` (`/data/raven/current/mods/twotoz_analog/assets`), while the RAM trial still
  runs from `/data/raven/ram` with exe-relative paths.
- **Mutable state:** `/data/raven/{config,data,state,log,run}` (`system_data_file`). Saved channels
  live under `/data/raven/data/twotoz_analog`; `config`, `data` are kept on non-purge uninstall.
- **Hidden UI helper:** `/vendor/n3_hide_gui.so` + `/data/dji/raven_hidden_ui.sh` (and the
  background `/data/dji/raven_hidden_ui_demote.sh`).
- **Boot scripts:** `/data/raven/{boot.sh,boot_main.sh,cache_boot.sh,run_view.sh,restore_ui.sh,
  start.sh,stop.sh,arm_cache.sh,disarm_boot.sh,install_flat.sh}`.

### Boot chain

1. **Stock `upgrade_test` loader (~9 s, `u:r:start_dji_system:s0`).** The saved command in
   `/cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD` is:
   `/system/bin/setprop ctl.loadrc /vendor/raven_boot.rc; /system/bin/setprop dji.raven.boot 1; :
   upgrade_test`. `ctl.loadrc` parses the fixed flat `/vendor/raven_boot.rc` synchronously; setting
   `dji.raven.boot=1` starts the `raven_boot` oneshot init service. A foreign saved command (e.g.
   Tinkerglass's `/vendor/tg_boot.rc` trigger or a pending DJI update) is detected by
   `arm_cache.sh`/`disarm_boot.sh` and left untouched.
2. **Init service + bootstrap (`u:r:dji_services:s0`).** `/vendor/raven_boot.rc` runs
   `/system/bin/dji_glasses` (`dji_services_exec`, so init's existing transition selects
   `dji_services`) with `LD_PRELOAD=/vendor/raven_bootstrap.so`, `RAVEN_N3_BOOT=1`,
   `RAVEN_BOOT_MODE=boot`. The bootstrap constructor unsets `LD_PRELOAD` and
   `execv`s `/system/bin/sh /data/raven/boot_main.sh boot` in the same domain. The init service is
   oneshot; `boot_main.sh` detaches the actual session with `setsid` and exits after presenting.
   This avoids the slower `sys_perf` compressor hook (legacy cleanup of those hook files is kept in
   `disarm_boot.sh`).
3. **`boot_main.sh` (`u:r:dji_services:s0`).** It re-plants the next-boot saved command when
   `/data/raven/state/boot_hook` is set, waits 120 s in `boot` mode for the cold boot to settle (the
   stock receiver/agent needs time before the first Sparrow2 hook load; manual `start.sh` skips the
   wait), ensures the hidden stock UI is ready (up to 80 s for `hide plane`; thread demotion runs in
   the background), clears stale receiver state (`l1c.cfg`, `analog.status`, `analog.cmd`,
   `sdr-canvas.bin`, `band4`, `stop.req`, `view.status`), and launches
   `/data/raven/run_view.sh` (wrapper around the flat `analog_view`) with
   `TG_UI_FONTS=/data/raven/current/lib/ui`. It waits for `view.status` `state=presenting` plus
   `mode=analog`/`usb=1`/`tune_error=0`, retrying up to 5 times with an 8 s gap. On success it
   writes `/data/raven/run/boot.done` and exits; on final failure it restores the stock UI.
4. **`run_view.sh` wrapper.** When `analog_view` exits for any reason, the wrapper clears
   `boot.done` and — unless `boot_main.sh` is still retrying (`/data/raven/run/boot.active`) —
   calls `restore_ui.sh` to stop the hidden `dji_glasses` and start the stock init service. This
   covers the menu’s exit-to-digital path, crashes and host stop.
5. **Stop:** `/data/raven/stop.sh` (run over the `19/31` service lane as `dji_services`) creates
   `/data/raven/run/twotoz_analog/stop.req`, lets `analog_view` restore the stock digital
   receiver and exit, kills any leftovers, restores the stock UI, and writes
   `/data/raven/log/stop.done`.
6. **Start now / boot start toggle:** `/data/raven/start.sh` clears `boot.done` and launches
   `boot_main.sh` directly (manual mode, no 120 s wait). Arming boot start runs `arm_cache.sh`
   (which refuses to overwrite a foreign trigger) and creates `/data/raven/state/boot_hook`;
   disarming runs `disarm_boot.sh` (removes only Raven's saved command and legacy hooks, leaving a
   foreign trigger untouched) and clears the marker.

### Live verification of the fast boot path (2026-12-18, fw 0900 build 29024)

- `setprop ctl.loadrc /vendor/raven_boot.rc; setprop dji.raven.ping 1` from the service lane made
  init set `dji.raven.pong=raven` — the N3 0900 init does parse the flat `/vendor/raven_boot.rc`
  via `ctl.loadrc`.
- `setprop dji.raven.boot 1` started `init.svc.raven_boot`; the preloaded
  `/vendor/raven_bootstrap.so` handed `/system/bin/dji_glasses` over to `boot_main.sh`, which
  reached `state=presenting` with `mode=analog`, `tune_error=0`, `usb=1`, `stream=1` on its first
  attempt on a settled system. After a cold boot the trigger ran the same service ~9 s after
  power-on and `boot_main.sh` re-planted the trigger for the next boot (`arm_cache.sh`).
- `/data/raven/stop.sh` stopped the session in ~4 s, restored the stock digital receiver and
  started the stock `dji_glasses` init service again.
- `ct.loadrc` is safe for boot: only the stock `upgrade_test` saved command executes it once; the
  arm/disarm scripts refuse to overwrite or remove a foreign saved command (e.g. Tinkerglass's
  `/vendor/tg_boot.rc` trigger). Live test: with Tinkerglass's saved command present,
  `arm_cache.sh` exited 2 and logged `refusing to overwrite foreign trigger`, `disarm_boot.sh`
  logged `left foreign trigger untouched`; the foreign files stayed byte-identical and Raven's
  own trigger was restored afterwards.
- Trigger cleanup on rollback/remove: a failed N3 update restores the previous tree/flat files and
  re-arms the trigger only when the previous version was boot-start armed; if the previous version
  was not armed (or boot start was off), the trigger stays removed. Uninstall disarms and verifies
  the trigger before deleting `/vendor/raven_*`, scripts or `/data/raven`, and aborts without
  deleting files if disarm cannot be verified. A foreign trigger is never removed.
- Cold-boot timing with the fast path and the 6 s queue wait: trigger at ~9 s after power-on,
  `boot_main.sh mode=boot` waits 120 s, hidden UI ready ~5 s later, attempt 1 hit the known
  `Sparrow tune failed (-5)` after ~35 s, attempt 2 started 9 s later and reached
  `state=presenting` with `mode=analog/tune_error=0/usb=1/stream=1` in ~11 s (~3 min 10 s total).
  The 120 s settle plus 5 retries is deliberate; the trigger was re-planted for the next boot.

### Live observations that shaped the scripts

- **First tune after a cold boot fails (`Sparrow tune failed (-5)`):** the hook loads and
  `CMD_SET_BW` succeeds, but `CMD_TUNE_5G` returns no-lock initially. A full retry (clear cached
  hook state, reset receiver via `sparrow_prepare_on_device`, re-tune) succeeds; cold boot took
  ~85 s to the hook, ~45 s hidden UI, ~85 s first attempt, ~35 s second attempt in the prototype,
  about 4.5 minutes total. With the fast `ctl.loadrc` boot path the trigger fires at ~9 s after
  boot, so `boot_main.sh` waits 120 s in `boot` mode before touching the receiver and retries up
  to 5 times with an 8 s gap. Manual `start.sh` skips the settle wait.
- **Queue busy (`RX109 ... queue busy, errno 16`) during cold boot:** `rk_analogd` polls
  `/data/raven/run/raven-analog/analog.cmd` every 100 ms, but the old writer waited only 25×20 ms
  (500 ms) for a pending command to be consumed. Under cold-boot load `rk_analogd` often took
  longer, so `analog_view` failed before tuning. `rk_queue_receiver_command()` now waits up to 300×
  20 ms (6 s), which removes the cold-boot `queue busy` failures.
- **Stale `l1c.cfg` breaks cold boot (`tune_error=-3`):** `analog_view` skips the RAM-only
  Sparrow2 hook load if `/data/raven/run/raven-analog/l1c.cfg` exists from a previous session; the
  hook is not in receiver RAM after power-on, so `SET_BW` fails on the stock receiver. Clearing
  the cached receiver state on every boot/attempt fixes it.
- **`/proc` visibility:** on N3 `/proc` is `hidepid=2` and SELinux blocks `su:s0` from inspecting
  `dji_services` processes. Health/state code reads `/data/raven/run/...` status files; stop/start
  scripts run in `dji_services` via the service lane where `ps`/`kill` work.
- **Process names:** the flat viewer’s comm is truncated (`raven_mods_twot`), so `pidof
  analog_view` does not find it. Scripts match `ps -A -o PID,NAME` containing `analog_view`
  instead.
- **Hidden UI cold-start timing:** `dji_glasses` can take ~30 s to log `hide plane`; the old
  30 s timeout raced with it. The final script waits up to 80 s and moves the potentially slow
  `chrt` thread-demotion pass into a background script so `done` is immediate.
- **Wrapper vs retry:** restoring the stock UI from the wrapper on every failed attempt would
  kill the hidden UI before the retry. `/data/raven/run/boot.active` tells the wrapper that
  `boot_main.sh` is still working; only after the final failure does `boot_main.sh` restore the
  UI itself.

### Web flasher integration

`raven-webflasher` implements the route in `src/lib/n3-scripts.ts` and `RealGoggles`
(`src/lib/goggles.ts`): package tree staging, flat `/vendor/raven_*` copy over the two-domain
route, fixed `/vendor/raven_boot.rc` + `/vendor/raven_bootstrap.so` installation/verification,
boot-start toggle with foreign-trigger protection, 6-minute health wait, update with
previous-tree/flat rollback, uninstall (flat files + rc/bootstrap + trigger + tree, preserving
`config`/`data` unless purge), and state detection from `/data/raven/current/index`,
`/data/raven/state/boot_hook` and `view.status`. The existing RAM trial remains a separate route
under `/data/raven/ram`. The boot pattern (`upgrade_test` saved command → `ctl.loadrc` flat rc →
init service running stock `dji_glasses` with `LD_PRELOAD` bootstrap in `dji_services`) follows
the Tinkerglass N3 port; Raven's bootstrap execs its own `boot_main.sh` instead of `tgd`.
