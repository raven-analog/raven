# Picture: noise-adaptive decoding (Auto / Sharp / Rescue)

Status: 2026-12-13, v0.1.05. Implemented and **host-tested** (synthetic FM channel, real decoder
source); compiled for the goggles; **not yet verified on actual Raven hardware**.

## v0.1.05 Auto compared with v0.1.04

On weak signals, Auto blends luma with the preceding decoded row of the same field.
For noise levels 128 to 256, the threshold T ranges from 4 to 24 Y codes based on
the measured SNR. Up to T, the correction is half the difference. It tapers to zero
at 2T so a high-contrast edge stays intact. The maximum adjustment is 12 codes.
Low-contrast horizontal detail can soften. The decoder holds one extra 640-byte
luma row and does not wait for another line. ARM64 processes 16 pixels at a time.

Below level 128, Auto uses a quarter of the preceding filtered chroma when the
sum of the absolute U and V differences is below 10% of the video span.
Larger colour transitions pass through unchanged by this vertical stage.
Both vertical filters start fresh after sample gaps, skipped rows and field boundaries.
Sharp and Rescue retain their previous filters. The receiver stays at 10 MHz.

Host-tested using the NTSC photo fixture below, seed 7, with the same Sharp calibration
on both versions. Values are PSNR in dB. Higher means less error against the source.

| CNR | Y 0.1.04 | Y 0.1.05 | Colour 0.1.04 | Colour 0.1.05 |
|---|---:|---:|---:|---:|
| 40 dB | 34.62 | 34.64 | 38.36 | 39.02 |
| 24 dB | 33.99 | 34.08 | 36.13 | 36.13 |
| 16 dB | 32.15 | 33.23 | 32.23 | 32.23 |
| 10 dB | 28.07 | 30.73 | 24.53 | 24.53 |

Reproduce on each checkout with `python -m raven_analog.picture_bench --cnr 40,24,16,10 --levels ""`
from `host/`. Check moving grass, thin branches, OSD text, colour boundaries,
decode CPU time, frame drops and optical latency on the goggles before release.

## The problem

The analog picture is grainy. FM noise rises with frequency, so most of it sits in the fine,
high-frequency detail, and on top of that:

- the decoder used one fixed luma filter, with a peak of 1.2x around 2 MHz, and the viewer
  sharpened again before scaling (`v0_detail`): good on a clean signal, but on a weaker one it
  enlarges the grain;
- chroma noise came out as coloured specks and horizontal colour stripes (a 1-pole filter along
  the line, nothing across lines), and the 1-pole filter shifted the colour ~2 pixels right;
- FM clicks were filled by repeating the last good sample.

## What Auto does

One measurement drives everything. On every active line the decoder measures the noise on the
sync tip (flat by definition, so every step there is noise) relative to the video span, plus the
FM clicks it repairs; once per field the line in the middle gives the picture SNR (`pq_snr_cdb` in
`analog.status`): a burst of static on some lines says nothing about the signal. Two levels follow from it, each fast to get worse (~3 fields) and slow to get
better (~1 s), with a dead band so they hold still on a steady signal:

| | full at | strongest at | what it does |
|---|---|---|---|
| luma level (`pq_level`, 0..256) | >= 34 dB | <= 18 dB | a 7-tap Gaussian low-pass on the 640 pixels (sigma 0.3 .. 1.1 px, -3 dB ~5.4 .. 1.5 MHz); the viewer's sharpening fades out by half the level |
| colour | >= 12 dB | <= 5 dB | colour fades to grey; a grey line computes no chroma at all |

Always in Auto (and Rescue), whatever the level:

- **zero-phase chroma**: the line's chroma is filtered forward and backward, so the colour sits
  on its pixels instead of 2 pixels to the right. The pole is a shift (1/4, 1/8 from half the
  level up): no multiply in the serial loop.
- **vertical chroma**: each line's chroma is blended with the row above (same field, already
  decoded), up to 0.65 at the top level. This removes the colour stripes.
- **clicks** are filled by a straight line between the good samples on either side.

**Sharp** is the old decoder, pixel for pixel (the `c4_golden.json` hashes are recorded with it).
**Rescue** is the strongest level, grey, always.

### Latency

Nothing waits: every filter uses the line in hand (its samples are all there when it is
decoded) and rows above it in the same field. No later line or field is ever needed. The
level of a field is fixed from the fields before it.

### Compute (host-measured, x86 plain C; E3T numbers to measure)

Decode stage, `rk_cvbs_regress`, 8 NTSC fields of a photo, best of 7:

| | clean (40 dB) | noisy (16 dB) |
|---|---|---|
| Sharp | 25.6 ms | 25.6 ms |
| Auto | +0.6 % | +4.9 % |
| Rescue | -40 % | -41 % |

On a clean signal Auto costs nearly nothing (level 0 skips the luma filter); the extra work only
runs when the signal is noisy, and colour fading to grey removes the chroma work altogether.

## Results (host-tested)

`python -m raven_analog.picture_bench`: a photo (`docs/readme/feed.jpg`) as NTSC composite,
through the suite's FM channel model (`neon_regress.through_channel`) at a range of CNRs,
decoded by the real decoder, scored as PSNR (dB, higher is better) against the source picture
through a gain/offset fit on the clean decode. `test_picture_quality.py` holds the gates.

| CNR | measured SNR | luma Sharp | luma Auto | colour Sharp | colour Auto |
|---|---|---|---|---|---|
| 40 dB | 36.5 | 34.4 | 34.6 | 33.4 | 38.4 |
| 24 dB | 21.8 | 32.4 | 34.0 | 28.6 | 36.1 |
| 16 dB | 13.8 | 27.9 | 32.2 | 22.0 | 32.2 |
| 10 dB | 7.7 | 22.7 | 28.1 | 16.9 | 24.5 |
| 8 dB | 5.5 | 20.9 | 25.8 | 16.8 | 22.5 |

Auto is never worse than Sharp and up to ~5 dB (luma) and ~10 dB (colour) better. PSNR favours
blur more than the eye does, so the luma scale is deliberately less aggressive than the PSNR
optimum (which would filter even at 40 dB).

## Where it lives

- `device/rk_cvbs_demod.c`: the meter (`rk_pq_field`), the levels, `rk_pq_luma`,
  `rk_pq_chroma`, `rk_pq_chroma_vertical`, `rk_pq_declick`.
- `device/rk_analogd.c`: `set-picture auto|sharp|rescue`; status `picture`, `pq_level`,
  `pq_snr_cdb`, `pq_clicks`; the level in the canvas header (`RK_CANVAS_PQ`, `s2/rk_canvas.h`).
- `tinkerglass/twotoz_analog/video0_scale.h`: `v0_detail_k`, sharpening by level.
- Menu: Receiver → **Picture: Auto / Sharp / Rescue**, saved as `picture=` in `analog.conf`,
  sent at start (`analog_view.c`).

## Colour grain in the dark (v0.1.15)

Chroma noise is as strong in the dark as in the light, but dark areas have little luma to hide it: it
shows as rainbow grain. The SNR meter reads the sync tip, so it does not see what a camera adds in low
light either. `rk_dark_chroma` works on the finished NV12 chroma rows, in Auto only:

- the noise is measured on dark ground itself (steps between chroma rows, lower quartile of a field;
  `dark_noise` in `analog.status`, hundredths of a code);
- a dark row takes up to 3/4 of the same row of the field before, only where the two differ by no more
  than that noise, and colour no stronger than the noise fades to grey;
- in full below Y 48, nothing from Y 88. Luma keeps every byte. Nothing waits.

Simulated (a photo at 12 % light, chroma error in codes on dark grey, and the colour that is left):

| | before | after | colour before | colour after |
|---|---|---|---|---|
| 26 dB CNR, still | 1.8 | 1.0 | 0.88 | 0.88 |
| 18 dB CNR, still | 3.0 | 1.3 | 0.81 | 0.78 |
| 18 dB CNR, 16 pixels a field | 3.0 | 1.6 | 0.83 | 0.72 |

Cost at 960 pixels, emulated Cortex-A53 cycles a field: 0.57 M on an all dark noisy field, 0.02 M on a
light one, 0.06 M on a clean dark one.

A fast pan on a noisy signal costs some dark colour. `<ipc>/dark_colour` 0 turns it off (N3: off).
Not tried on goggles yet.

## No rainbow on the OSD

The flight controller's characters are hard black-white edges in the composite. They have energy at
the subcarrier, so they decode as colour, and `rk_pq_luma_detail` then takes that colour out of the
luma: coloured, soft and serrated strokes. On an NTSC camera the subcarrier turns half a cycle a frame,
so a frame later the false colour on the same spot is the exact opposite (on a DVR recording: + + - -
field by field, correlation -0.9 a frame apart). `rk_pq_chroma_frame` takes the mean of the two where a
block of 16 chroma columns has a change of colour and a step of 0.6 of the span in the composite, and
only for columns that are opposite. Nothing waits: it compares with what was decoded a frame ago. It
runs below half the level range; not for PAL (a quarter of a cycle a frame) or 262-line NTSC.

Simulated (interlaced, 960 Detail, OSD over a photo, rms error in codes):

| | colour on the OSD | luma on the OSD | colour elsewhere |
|---|---|---|---|
| clean | 19.3 -> 6.5 | 33.4 -> 21.9 | 3.08 -> 3.06 |
| 30 dB CNR | 19.8 -> 7.2 | 38.9 -> 35.3 | 4.12 -> 4.11 |
| clean, 16 pixels a field | 19.3 -> 7.4 | 33.6 -> 22.2 | 3.29 -> 3.43 |

Not tried on goggles yet.

## Scaler: cubic and field parity (v0.1.05)

Every field (240 / 288 lines) was scaled to the panel's 1080 rows on its own, linear, and both
fields of a frame landed on the same rows. Interlaced cameras film the two fields half a field
line apart, so horizontal edges jumped by about two panel rows at 60 Hz and the eye saw 240
lines instead of 480.

- **Field parity (decoder).** A field's first rendered row measures where it sits against the
  start of its field (`rk_field_parity`, `vs_at`): interlaced fields alternate by half a line. Each line carries `vshift` in quarter field lines (+1 lower, -1 higher, 0
  progressive or unsure); the daemon passes it in the canvas header (`rk_canvas_pq_vshift`) and
  in every line-mode stripe. Measured on the field start, not on the decoder's own row count,
  so it also corrects how whole rows are assigned after a V-sync that begins mid-line.
- **Scaler (viewer).** The scaler draws each field a quarter line down or up (chroma: one of
  the two fields by a quarter chroma row, since v0.1.14) and interpolates with Catmull-Rom cubic, vertical on quarter phases (1/128) and
  horizontal (1/64, the 3x path at weights 5, 50, 21, 2), in NEON with a matching C path
  (host/tests/picture.c, also under qemu-aarch64 in CI). Line mode clamps the taps to its
  8-row stripe, as before.

Host-tested (`picture_bench.ntsc_interlaced`: 525-line interlace with burst, through the real
decoder and both scalers, 1440 wide; contrast left per frequency, against 20 cycles):

| vertical, cycles per picture height | 60 | 100 | 140 | 180 |
|---|---|---|---|---|
| v0.1.04 (linear, no parity), two fields averaged | 0.80 | 0.43 | 0.16 | 0.02 |
| v0.1.05 (cubic + parity) | 0.99 | 0.66 | 0.29 | 0.05 |

A soft edge across the two fields: 0.46 rows apart as decoded, 0.04 after the shift (0.53 /
0.03 at 10 dB CNR); a progressive source gets no shift (`test_picture_quality.py`).

## The height of a field

A goggles recording (NTSC, 13450 frames of normal signal) had 16 fields that stood 1 to 15 lines too
high for one field. The five of 2 lines or more all followed a disturbance that ran from the last
lines into the V-sync. In simulation: a row's height was a count of line ends, which static
changes, and a V-sync counted when that count was within 12 lines of its end. A V-sync that lost its
first broad pulse is half a line late: one line up, and only on the field that starts at a line
start. A V-sync made by the static after the true one: up by as many lines.

Now lines are numbered by the time since the last steady lines (`rk_line_end`), and a V-sync
counts a whole frame (524, 525 or 526 lines; PAL 624 to 626) after the one a frame before
(`rk_vsync`). One that is elsewhere moves nothing, unless two of them are a frame apart (the camera
moved) or none was in its place for three fields. A field whose V-sync is missing starts on time
without it. The shift between the two fields follows from the same places: on a V-sync without
equalizing pulses the old measurement put the mid-line field 0.38 line late and took the camera for
progressive. Host-tested (`test_field_height.py`, `test_vertical_hold.py`): static, a steady level and lost blocks over the V-sync
or anywhere, interlaced, 262, 263 and 262 + 263 lines. Not tried on goggles yet.

## Luma detail in Auto (v0.1.05)

Horizontal detail was lost in the decoder, not the scaler: luma is `(2 raw + prev + next) / 4`
at half a subcarrier cycle, a notch with cos^2(pi f / 2 fsc): 0.31 left at 2.5 MHz, 0.06 at
3 MHz. In Auto the decoder now takes the colour it has already filtered (u, v after the
horizontal and vertical chroma filters), modulates it back onto the line's own burst-locked
carrier (the one it demodulated with, so line timing jitter cancels) and subtracts that from
the composite (`rk_pq_luma_detail`): luma keeps its band where there is no colour and loses only
what the colour filters take for colour (the subcarrier itself stays out: no dot crawl). FM
noise rises with frequency and the notch removed most of it, so the detail fades out over the
first half of the level range, ahead of the luma low-pass. 16 x 16-bit NEON, the same integer
steps in C. Sharp stays the v0.1.02 decoder; a weak burst (g < 512) keeps the notch.

Clean grey sine, luma amplitude against the source: 2.5 MHz Sharp 0.31, Auto 1.15; 3.0 MHz 0.06
and 0.52; at the subcarrier both ~0.

The bench now scores against the source shifted by the decoder's own delay (`align()`: 1.05
pixels, the input low-pass and the slicer): unaligned, PSNR charged that constant offset to
every sharp edge and favoured the notch. Same photo, aligned (luma / colour PSNR, dB):

| CNR | Sharp | Auto before | Auto now |
|---|---|---|---|
| clean | 37.99 / 33.90 | 38.52 / 39.77 | 39.07 / 39.77 |
| 30 | | 35.42 / 37.05 | 35.48 / 37.05 |
| 24 | 33.24 / 28.63 | 34.85 / 36.18 | 34.85 / 36.18 |
| 16 | 28.10 / 22.02 | 33.60 / 32.25 | 33.60 / 32.25 |
| 10 | 22.71 / 16.96 | 30.91 / 24.55 | 30.91 / 24.55 |

End to end through the scaler (1440 wide, Auto), contrast at 140 cycles per picture width
(2.7 MHz): 0.16 -> 0.77.

## Colour killer: a burst flywheel (v0.1.06)

Reported: now and then a few random lines lose their colour. The killer judged every line on its
own 2.5 us burst (38 samples, 7.4 codes at 20 IRE) against the line before: coherent within 53 deg
(coh >= 0.8) or -2 votes, colour from 3 of at most 8. A near-click or a short fade on the burst
(a full click alone adds 2 x 254 / 38 = 13.4 codes, 1.8 x the burst) failed that line and the
next, -4; two in a few lines turned a run of lines grey, a single one gave its line a wrong hue.
Measured with the real decoder, 1 us noise bursts (sigma 40) on 10 % of the bursts: 1.8 % (NTSC) /
1.5 % (PAL) grey lines and 4.5 % / 4.1 % with a hue more than 20 deg off; with the FM noise model
alone, grey lines from 12 dB CNR (0.2 %; 1.7 % at 10 dB, 10 % at 8 dB). The 8.95-cycle window also
made the hue wobble 5..9 deg from line to line with the sampling phase.

`rk_acc_burst` now keeps a flywheel in the free-running subcarrier frame: per class (NTSC one, PAL
the two +-45 deg line kinds) the mean burst, and its turn per line (the camera's subcarrier against
our clock), a second-order loop (0.25 / 1/32). A burst that agrees with the prediction updates it,
one that does not is ignored; every line demodulates with the flywheel's burst. Locking still asks
for coherent lines in a row (8, a miss costs 2, so noise stays grey); once locked a bad line costs
2 and a usable one gives 1 back, the colour goes above 60 (noise unlocks in ~50 lines). Same bars:
0 % grey lines, 0.02 % / 0.6 % wrong hue, no hue wobble; FM noise at 12 dB: no grey lines, wrong
hue 25 % -> 9 % (NTSC). Goldens re-recorded (the first field locks 4 lines later; hue steadier).

## N3 picture tuning (build with `-DRK_N3`)

`rk_cvbs_demod.c` defaults the N3 package to the following (overridable by the existing
`<ipc>/...` files through `rk_cvbs_stream.h` setters):

- **NTSC setup off** (`<ipc>/ntsc_setup` = `off`/`on`/`auto`). FPV cameras are zero-setup; adding
  the broadcast 7.5 IRE setup shifted the black point up into dark scene content and clipped it
  to solid Y=16 blotches alongside the FM noise. The adaptive detector (`auto`) now averages
  32-sample patches and accumulates across the N3 stream's periodic short gaps; it still needs a
  scene with real near-blank content, so zero-setup is the safer default for this receiver.
- **Noise-aware black pedestal** (`<ipc>/black_lift`, thousandths of the span at max level,
  N3 default 100). The black point is lowered by `lift * level / 256` of the span and the span
  rescaled, so white stays put while noisy near-black compresses into dark grey instead of
  hard-clipping. This is applied only in Auto/Rescue.
- **Sync-tip noise only in Auto's meter** (`<ipc>/pq_click_w`, N3 default 0). On the N3 stream,
  active whites and impulse spikes reach the legacy ±98-code click threshold thousands of times
  per field; counting each as 0.02 of the noise power made Auto read ~4.3 dB on a ~27 dB signal,
  pinning it to maximum blur and killing colour. Declick still repairs the samples; the noise
  estimate now comes from the sync tip alone.
- **Colour fades to grey over 26..12 dB** (`<ipc>/pq_col_hi`, `pq_col_lo`, tenths of a dB; N3
  defaults 260/120) instead of the G3 12..5 dB, so a noisy signal stays clean B/W while a good
  one keeps colour. Chroma is cored by up to `pq_core` YUV codes at high level (N3 default 2),
  and `chroma_pct` defaults to 60 to trim ACC cross-colour on weak bursts. Live N3 at 24–35 dB
  measured SNR: solid black pixels dropped from ~5–6 % of active pixels to ~0.2–1.1 %, with
  the dark regions retaining detail and colour only where the source has it.

## On the goggles (to do)

1. `analog.status` while flying out: `pq_snr_cdb` should fall smoothly, `pq_level` follow,
   `st_shed` and `st_drops` stay where Sharp has them (no sample or field is given up for this).
2. A/B Sharp vs Auto on the same scene near and far; Rescue at the edge of range.
3. `st_dec_pct` Auto vs Sharp: the E3T cost.
4. Scaler: `view.stats` scale time v0.1.04 vs v0.1.05 (cubic reads four rows); a fine
   horizontal pattern (a fence, a roof edge) should stop twittering.

## Next

- Sync robustness by level (flywheel weight, sync filter): the picture breaking up, not the
  grain, ends the range.
- Motion-adaptive temporal noise reduction in the viewer's scaler pass (chroma first).
- Click marks from the AP (IQ amplitude), see the 20 MHz notes in the v0.1.03 PR.
