# Colour plan: why the picture looks grey, and the fix

Last updated: 2026-12-11. Status: implemented (`cvbs_acc=1`, default), tested on the PC; not yet on the goggles.

## What we see

On the goggles (NTSC camera, R5 5806, quad close, auto gain on) the picture is mostly grey with a
little colour (a green sweater shows, the rest does not). Two live canvas frames measured
(`~/raven-recordings/color/canvas6.bin`, `canvas7.bin`):

| | measured | a normal decode |
|---|---|---|
| darkest 1 % of pixels (Y) | 45-46 | ~16 |
| chroma strength \|C\| median / 90th pct | 2 / 9 | tens; saturated colours 50-110 |
| rows with no colour at all | 20-32 % | ~0 |

The viewer copies the canvas NV12 to VIDEO0 unchanged, so the screen shows what the decoder
writes. The cause is in the decoder (`device/rk_cvbs_demod.c`, `rk_line_decode_fx`).

## How upstream tinkerglass does it (mods/analog/view/fm_cvbs_demod.c, 7c6f29f)

1. **ACC (automatic colour control).** Chroma is scaled by `2 * nominal / burst_amp_ema`, a
   1/8 running mean of the burst amplitude, so a weak burst gives the same colour as a nominal
   one. Their comment: the FM link often leaves the burst at ~0.4x nominal.
2. **Colour killer on phase, not amplitude.** A line is in colour when the burst is above
   0.2x nominal and consecutive bursts agree in phase (coherence >= 0.8, 3 votes of 8). Their
   comment: an amplitude floor of 0.55x switched colour off on nearly every line.
3. **NTSC setup.** Black is 7.5 IRE above blanking: subtracted, and the span scaled by
   1 / (1 - 0.075). PAL has none.
4. Output Rec.709 video range NV12, as we do.

## What we do

1. **No ACC.** The burst only gives the phase (it is normalised to a unit vector, times a fixed
   2.45). Colour strength follows the chroma's level against the luma span. Measured burst:
   0.0065-0.011 amp2 before the gain fix and 0.020 after it, i.e. 0.40-0.52x and 0.71x of
   nominal (amp2 0.04). So colour shows at 40-70 % strength.
2. **Amplitude killer at amp2 > 0.014, which is 0.59x nominal.** Every line below it is grey:
   the 20-32 % grey rows, more when the signal is weaker.
3. **No NTSC setup.** Black lands at Y ~32 instead of 16 (lifted, greyish blacks); the rest of
   the measured 45 is the scene and the black-level estimate, to check after this fix.

## The fix (in `rk_line_decode_fx`, one decoder path since C4)

1. **ACC:** keep a running mean of the burst amplitude (1/8 per line, reset with the sync);
   chroma gain = nominal / mean, clamped (e.g. to 4x) so a noise burst can't blow colours up.
   Fixed point: fold it into `bc2`/`bs2` as upstream folds it into its matrix.
2. **Killer:** floor 0.2x nominal (amp2 > 0.0016 NTSC) plus burst phase coherence of two
   consecutive lines >= 0.8, with upstream's vote (3 of 8). Keep `burst_amp2` in the status.
3. **Setup:** NTSC black = blanking + 0.075 x span, luma scaled by 1 / 0.925.
4. **A/B switch:** `<ipc>/cvbs_acc` 0 = today's behaviour (bit-identical), 1 = new, default 1.
5. **Optional later:** a saturation setting in the mod menu (0.5x-1.5x on top of ACC).

## How to check it

- PC, synthetic (`neon_regress`): colour bars with the burst at 1.0, 0.7, 0.4 and 0.25x
  nominal must come out within ~10 % of the nominal saturation; noise must stay grey (no
  coloured snow); `cvbs_acc=0` gives today's output bit for bit; regenerate `c4_golden.json`.
- PC, real signal: replay `autogain1.fmrec` before/after and compare the three numbers in the
  table above (target: grey rows < 2 %, \|C\| up ~1.4x, black near 16).
- Goggles: A/B with `cvbs_acc` on the same scene, owner judges; then a far/weak signal check
  (burst ~0.4x) for coloured snow.

Credit: the ACC, the phase-coherence killer and the setup follow upstream tinkerglass
`fm_cvbs_demod.c` (AGPL-3.0-or-later, Zuim and contributors; it credits FelipeCris, LAP87/OpenDJI
PR #6, for the ACC idea). Add that to NOTICE with the code.

## Result on the PC (2026-12-11)

A fourth cause turned up while testing: **the decoder put out only ~0.64x of the correct colour
level** even on perfect 75 % NTSC bars (old path ~0.6x). `RK_ACC_CAL` 1.56 corrects it.

75 % NTSC bars, burst and chroma at a share of nominal (colour as a share of the correct Cb/Cr):

| burst | old path | new |
|---|---|---|
| 1.0x | 0.59, 11 % rows grey | 1.00, hue within 7 deg |
| 0.7x | all grey | 0.98 |
| 0.4x | all grey | 0.83 |
| 0.25x | all grey | 0.59 |

Noise: rows with colour 66.6 % (coloured snow) -> 0.8 %. Real recording (`autogain1`, quad
close): grey rows 30.5 % -> 0 %, \|C\| median 2.8 -> 11.2, 90th pct 17 -> 63.5, darkest pixels
Y 46 -> 30. `cvbs_acc=0` equals the old code bit for bit (7 runs incl. real recordings and gaps).

The synthetic test signals now carry a continuous subcarrier, as a camera does (the colour killer
needs it); `c4_golden.json` regenerated for that.

**Found, not fixed (pre-existing):** PAL hue is wrong on the synthetic PAL bars in the old code as
well (errors up to ~170 deg, alternating rows), so the PAL V switch needs its own look.

## Saturation and hue measured again (2027-01-02, host-tested only)

The tests compared the BT.709 output with BT.601 Cb/Cr: that was most of the "within 7 deg". Against BT.709
the hue is within 4 deg for bars, skin,
grass, sky and orange (NTSC and PAL, every rate, 20 MHz). What was wrong is the strength:

| cause | error | fix |
|---|---|---|
| ACC read the burst against the line's own span, which moves with the picture | 10-12 % between a white and a dark scene | burst and picture on the same held span |
| a square root that had not settled | -7 % at 0.4x burst, -25 % at 0.25x | `__builtin_sqrtf` |
| ACC followed the noise peaks of single bursts | -7 % at 20 dB CNR, -25 % at 15 dB | the flywheel's mean burst |
| NTSC setup taken off the luma, not the colour | -7.5 % with a setup camera | both |
| the comb keeps more colour at a higher rate | NTSC +8 / +15 %, PAL +13 / +24 % at High / Full | a factor per rate |
| the noise meter reads 5-8 dB lower at 20 MHz for the same colour | grey from 10 dB CNR, where 10 MHz keeps its colour | the fade takes that off (`rk_cvbs_set_wide`) |

**PAL at 10 MHz stays uneven (up to 2x between colours).** 4.43 MHz on either side of the carrier does
not fit the channel, so most brightness levels lose one FM sideband and half their colour, and mid-grey
may keep both. Which levels depends on the carrier offset and the filter's edge: a correction made for
the nominal values makes it worse (up to 4x) with the offset 0.5 MHz or the edge 5 % off. It needs both
measured on the goggles first; 20 MHz does not have the problem.

PAL stays at 0.37 of the bars' level (`RK_ACC_CAL_PAL` 0.76, judged on a real camera); 2.03 would be 1.0.
