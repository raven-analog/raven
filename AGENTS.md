# AGENTS.md — Raven Engineering Invariants

Raven is an analog receiver for the DJI Goggles 3 (firmware `01.00.1600`, build `38460`) and the
DJI Goggles N3 (firmware `01.00.0900`, build `29024`), run through tinkerglass. The G3 is `ported`;
the N3 is `bring-up` (`s2/profiles/n3_0900.json`). One receiver path: **QuadFusion on the CP**.
Upstream tinkerglass' hardware measurements and negative results are engineering inputs, not a
replacement architecture.

## The receive path (must remain)

- **QuadFusion** (`docs/CP-FUSION.md`): the profile's live receive chains as IQ8X4 records in
  the quiet DMA ring (G3 1600: four; N3 0900: four, profile `lanes: 4`, with the N3 loader patch
  enabling `RXDFE0..3`; stock firmware clocks only `RXDFE2/3`, so an all-zero low pair is still
  accepted as the stock/two-chain fallback and gets zero weight), combined coherently on the Sparrow2 CP M7 (`s2/rk_cp_fusion.c`, `quad8_iq`/`quad8_iq_avg`
  in `s2/demods/fm_quad/quad_fm.S`, weights from `quad8_weights` in `quad.c`), the FM phase of
  the combined sample on the AP M7 (`quad_iq16_phase`, `quad_phase.S`; at
  Standard on a steady signal `quad_phase_carry`, which carries the rounding on), FM_S8 blocks over USB.
  The AP and CP run as a pipeline (`s2/rk_cp_pipe.h`). Never substitute antenna switching,
  post-demod blending or duplicated single-lane streams.
- **FM_S8 wire format**: signed phase difference (`RK_FMT_FM_S8 = 5`, 127 codes per pi rad),
  sample-indexed `rk_blk_hdr`, decoded by `rk_analogd`'s CVBS decoder (`device/rk_cvbs_demod.c`).
- **Quiet DMA ring + M7 caching** (`s2/rk_m7_cache.h`): G3 `0x732f0000..0x733a3fff` (6 x 122,880 B:
  six 1 ms subframes at 10 MHz, three at 20 MHz; clear of stock's 20 MHz I/Q area
  `0x73200000..0x732effff`); N3 only the profile's `0x73340000..0x733bffff` (the G3 window is
  not quiet there, see `docs/N3-PORT.md`), cached on the AP via MPU region 13, the output slots via region 14;
  the CP's own regions 13-15 (`rk_cp_fusion.c`). `rk_cache_off()` on every exit/park/restore path.
- **Budget**: ~40k cycles per 1024 samples at 15.36 MS/s. Measured 2026-12-12: CP ~28-36k, AP
  phase 21.9k, 60 fields/s, 0 overruns (`docs/CP-FUSION.md`). Measure (`cp-status`) before and
  after any change on the hot path.

## Hardware & evidence rules

- Never claim hardware operation from compilation or host/ARM emulation alone.
- Every claim states its evidence level: `source-code verified`, `host-tested`, `ARM-emulated`,
  `reported by another implementation`, or `verified on actual Raven hardware`.
- Two profiles: `s2/profiles/g3_1600.json` and `s2/profiles/n3_0900.json`. Firmware addresses
  (G3: `G3_SEARCH_BR`, `G3_DC_BASE`, `libew_gls.so` build `38460`; N3: its own search-hold/gain
  addresses) stay scoped to their profile — never share a G3 address with the N3 build or vice
  versa.
- N3 0900 patch sites proven harmful live by another implementation (OpenN3Display,
  `docs/N3-PORT.md` "Lessons from OpenN3Display"): never NOP the DSP RX-config IPC call at
  L1C2 `0x73052e1e`, never force the `l1c_bllk` seize gate `0x71042104`, never drop or throttle
  the `0xc44b` IPC (the Eagle DSP asserts on a skipped SFN), never patch L1C2 at runtime (stale
  M7 I-cache; patch in the LK window only), never write G3's RFIC shadows `0x71273e20/24` on N3.
  `host/tests/test_n3_lessons.py` pins these.
- Respect file-level license provenance (`AGPL-3.0-or-later` for Raven/Tinkerglass-derived
  files, `MIT` for OpenDJI-derived files).

## Goggles UI (tinkerglass mod, `tinkerglass/twotoz_analog/`)

1. **Select Aircraft menu**: `Analog` in DJI's existing menu, original menus and settings kept.
2. **Direct `VIDEO0` presentation**: NV12 on the native plane under the DJI OSD, no ARGB
   intermediate canvas.
3. **DVR & Album**: native DVR works while analog runs; Album pauses without breaking the radio.
4. **Display & recovery**: native refresh and brightness kept, the armed-aircraft guard before
   switching to analog, stock digital reception restored on leaving.

Build and try: `python -m raven_analog.tryout build|push|start` (`docs/TRY-ON-TINKERGLASS.md`).
`tinkerglass/core.patch` must stay LF.

## Standalone runtime (`standalone/`)

Raven without tinkerglass, installed by the web flasher: a cut-down copy of tinkerglass' runtime
(`standalone/runtime`, credited in `standalone/NOTICE`) with its own tree (`/vendor/raven`,
`/data/raven`). It adds only Analog to DJI's menus (`core.menu` is launch-only). Contract values
live in `standalone/contract/`; regenerate `standalone/runtime/sdk/tg_contract.h` with
`python -m raven_analog.standalone gen`. Build: `python -m raven_analog.standalone build`
(`standalone/README.md`). Never write `/system`; only `tgd` writes `/vendor`.
