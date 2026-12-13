# Two-lane fusion (`RK_QUAD_LANES = 2`)

QuadFusion assumes four live receive chains: IQ8X4 records, `ant_mask = 0x0f`, and a kernel
that combines all four. The Goggles N3 radio we measured (`za530_lite`) only ticks
`RXDFE2/3`, so a four-lane kernel would spend half its MACs on chains that carry nothing —
and, worse, the envelope estimator could pick a dead pair as the phase reference.

`RK_QUAD_LANES = 2` keeps the record layout and the estimator and changes three things.

| | 4 lanes (G3) | 2 lanes (N3) |
| --- | --- | --- |
| Record layout | IQ8X4, 8 B/sample | unchanged (the engine's, not ours) |
| Chains the estimator sees | 0..3 | **2..3 only** (`LANE_FIRST`/`LANE_COUNT`) |
| Kernel | `quad8_iq(_avg)`, two `SXTB16` + four packed MACs | `quad8_iq2(_avg)`, one `SXTB16` + two packed MACs |
| Layout gate | all four chains must change | only chains 2/3 must change |
| `quad8_lanes` | unchanged | unchanged; the kernel is handed `lanes + 2` |

The estimator restriction is the important half. Its reference is chosen by envelope
quality, and a chain that never changes looks like a strong DC signal to that model, so
"just zero the weights afterwards" is not enough: the dead pair must never enter the
estimate. `quad8_weights` zeroes the inactive pair on every block, and `quad_seed` seeds
`LANE_FIRST` instead of chain 0.

## Build

```sh
python -m raven_analog.s2build cp-fusion --lanes 2
```

A profile can carry `"lanes": 2` and `s2build` uses it when `--lanes` is omitted; the G3
profile stays at the default 4. Selecting a *different* profile is the profile-driven
target PR, not this one. Output names gain
`_l2` for a two-lane build so a four-lane image is not silently overwritten.

## Evidence

| Claim | How |
| --- | --- |
| The two-lane kernel equals the four-lane kernel with the low pair at zero | host: `test_quad8_two_lane_build_ignores_the_dead_pair` and the qemu-arm check in `test_quad8_kernel_matches_on_arm`, both strides |
| The dead pair cannot influence weights or output | host: replacing chains 0/1 with strong junk leaves the two-lane build's FM and weights **bit-identical** |
| The layout gate still accepts a ring whose low pair is dead | host: `test_quad8_layout_gate_is_lane_aware` |
| The four-lane path is unchanged | the rest of the suite (fusion gain, bias, ring wrap, CP pipe, qemu) is bit-identical |

## Measured: the N3 record format depends on how many chains you select

The N3 dump engine writes 8 bytes per sample whatever you ask for, and the precision it
uses depends on the number of selected chains. Live captures from one tuning (VTX on R5,
stock post-filter word `0x00103100`) show both formats:

| `ant_mask` | bytes 0..3 | bytes 4..7 | format |
| --- | --- | --- | --- |
| `0x04` / `0x08` (one chain) | live, 4 B | zero | one chain, int16 I/Q |
| `0x0c` (chains 2/3) | live | live | **two chains, int16 I/Q** (dual IQ16) |
| `0x07` (chains 0/1/2) | zero | chain 2 live, chain 3 zero | 8-bit lanes |
| `0x0f` (all four) | **exactly zero** | live | **IQ8X4 with chains 0/1 dead** |

In the `0x0c` capture bytes 1/3/5/7 are exactly the sign extension of the byte before them
for 100 % of samples — that is int16, not IQ8X4. In the `0x0f` capture bytes 0..3 are
`0x00` for every record and bytes 4..7 carry chains 2/3 at the 8-bit scale.

So the assumption holds where it matters: **a capture that selects three or four chains is
IQ8X4**, and on the N3 the two dead chains arrive as zeros. `quad8_layout_matches` accepts
the real `0x0f` capture in the two-lane build (`why=0`, `high=348`) and refuses the `0x0c`
one (`why=8`), which is exactly right. The four-lane build refuses `0x0f` because chains 0/1
never change — also right.

Two consequences:

- **Today's two-chain N3** is better served by dual IQ16 (`0x0c`, full 16-bit precision)
  than by IQ8X4 (`0x0f`, 8-bit). This kernel runs on the `0x0f` path; it is the bringup
  path, not the best-quality path.
- **If the fourth chain is ever enabled** (see the four-antenna section in the N3 port
  notes), `0x0f` becomes four live chains at 8-bit and Raven's existing four-lane kernel
  applies unchanged — this two-lane variant is then only the fallback for two live chains.

## What the N3 bench says about the pair

Live on the unit we used for this work (N3 `0900`, VTX on R5 = 5806 MHz, `s2_usb3_ctl
antsurvey`): `ANT2` alone reads `rms 15,249`, `ANT3` alone `311`, and the `0x0c` pair
`27` on both lanes at that instant. That is a **strong asymmetry**, not a dead pair: the
2026-12-08 matrix on the same model had both lanes live under `0x0c` (`rms 65.1 / 57.1`),
so the pair capture works and per-lane weights are what a two-lane combine needs. It also
says the antenna choice must not be left to `auto`: with `--ant auto` the daemon produced
`cvbs=0`, with `--ant ant2` the same channel decoded (`cvbs=1`, 20 frames, `-39 dBm`).

Not measured, and not claimed:

- **Cycles on the CP.** The two-lane kernel does half the MACs and half the loads, but the
  budget (28–36k cycles/1024 on a G3) has to be measured before anything is said about
  headroom.
- **A user for this kernel on a stock unit.** The N3 produces IQ8X4 only when three or four
  chains are selected, and stock firmware clocks two — so the natural N3 capture is dual
  IQ16, which this kernel does not read. It applies when the capture uses `ant_mask 0x0f`
  (measured to work) or when the fourth chain is enabled.
