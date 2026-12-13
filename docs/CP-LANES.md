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
  budget (28–36k cycles/1024 on a G3) has to be measured on an N3 before anything is said
  about headroom.
- **The record layout on an N3.** This assumes the N3 dump engine writes the same 8-byte
  IQ8X4 record with two dead lanes. That is the stock post-filter word (`0x00103100`) and
  the same engine, but nobody has looked at an N3 ring. If it turns out to write two-lane
  IQ16 instead, `quad8_layout_matches` refuses it and this kernel does not apply.
