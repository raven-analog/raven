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

## Measured: the N3 record is not IQ8X4

A live N3 capture settles the assumption this kernel was built on, and it is wrong. With the
stock post-filter word (`0x00103100`) and `ant_mask = 0x0c`, the 8-byte record is **two
chains of int16 I/Q**, not four int8 chains:

- bytes 0/2/4/6 carry the four sample bytes (mean |v| 33–41, change rate 99 %);
- bytes 1/3/5/7 are exactly `0x00`/`0xFF` — the sign extension of the byte before them — for
  **100 %** of samples, and never exceed |1|. An IQ8X4 Q byte cannot be `sign(I)` 2048 times;
- the high/low ratio within each "chain" is 64–80× against the gate's 8× threshold, so the
  low half is not a dead chain: it is chain A at full amplitude;
- with `ant_mask = 0x04` or `0x08`, bytes 0..3 are live and 4..7 are exactly zero — one
  chain is 4 B (I int16, Q int16), packed from byte 0, not at a fixed `2a` offset.

`quad8_layout_matches` refuses the real ring in both builds (`why=12` four-lane, `why=14`
two-lane: "antenna a's I/Q apart", `high=2617`). That refusal is correct: this kernel does
not apply. On a synthetic genuine IQ8X4 ring with chains 2/3 live the same gate accepts and
the kernel recovers FM at `corr +1.000`, so the kernel and the gate behave as designed — the
N3 record layout is the thing that differs.

Consequence for the N3 port: a two-chain combine there needs an **IQ16x2** kernel (two
complex int16 lanes, 8 B/sample), not `quad8_iq2` on bytes 4..7. The lane-count plumbing
(estimator over `LANE_FIRST`/`LANE_COUNT`, lane-aware gate) is still the right shape; the
combine arithmetic and the record decode are not.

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
- **A user for this kernel.** G3 has four live chains and N3 does not write IQ8X4, so the
  IQ8X4 two-lane path has no model today. It is kept because the lane-count plumbing is what
  an IQ16x2 port needs, not because it runs anywhere.
