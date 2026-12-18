# SmartDecimator — 20 MHz adaptive decimation (issue #90)

**Evidence:** synthetic host simulation, host regression tests and cross-compiled CP images.
The firmware path is source-code verified and host-tested, not verified on actual Raven hardware.

The experiment asked whether a block-adaptive decimator can preserve the information
that an idealized 20 MHz receiver makes available while reducing logical sample
reads. The fixed 20 MHz reference averages adjacent complex samples before
decimation to 15.36 MS/s. The adaptive reference conservatively averages the
first block, then uses a short spectral probe from the preceding block to choose
between pair averaging and downsampling without averaging. A fixed 2% risk
threshold was selected as an exploratory assumption rather than tuned per case.
The model is deliberately causal; it does not inspect a future block.

## Firmware integration

The existing RF-bandwidth settings keep their persisted values and command protocol:

- `10 MHz Rescue` uses the original stride-2 `quad8_iq` path unchanged.
- `20 MHz Smart` uses 30.72 MS/s IQ8X4 input and emits 15.36 MS/s. The first block after
  reset is pair-averaged. Each later block either pair-averages or retains the even sample,
  using only the preceding block's risk decision.
- `Auto Smart` uses that same SmartDecimator whenever the bandwidth controller is in 20 MHz,
  and falls back to the original 10 MHz path under the existing Rescue policy.

The real-time selector reuses the 32 sparse sample centres already read by QuadFusion's weight
estimator. Around each centre it forms a 3-tap two-channel QMF split: `[1, 2, 1]` estimates the
low half retained by averaging and `[1, -2, 1]` estimates alias-prone high-band energy. It
selects pair averaging when the high-band share is at least 2%; silence also averages. The
adjacent samples share the weight probe's cache lines; the selector needs no FFT or probe
buffer, though its arithmetic still has to be measured in the CP cycle budget.

Run on a desktop with NumPy and SciPy installed:

    python host/experiments/smart_decimator.py --self-test
    python host/experiments/smart_decimator.py

The second command uses five scenarios and six deterministic seeds per case.
It compares 10 and 20 MHz synthetic RF responses (with a 0.5 MHz transition),
fixed pair averaging and adaptive decimation, all at the same 15.36 MS/s output.
The metric is recovered FM waveform signal-to-error ratio after a common
4.2 MHz low-pass, with one constant timing alignment per recording. It is not
RF SNR, range, or a measurement of a decoded PAL/NTSC picture.

| Synthetic scenario | 10 MHz (dB) | 20 MHz (dB) | Adaptive (dB) | Adaptive logical MB/s |
|---|---:|---:|---:|---:|
| Clean / narrow | 37.642 | 37.941 | 37.261 | 196.710 |
| Fine detail | 15.479 | 28.290 | 33.846 | 196.710 |
| Weak / detail | 13.066 | 16.189 | 15.765 | 196.710 |
| Adjacent carrier | 15.369 | 20.409 | 20.409 | 318.630 |
| Bursty carrier | 15.369 | 23.384 | 17.185 | 248.550 |
| Mean across these five cases | 19.385 | 25.243 | 24.893 | 231.462 |

Baseline logical datavolume assumptions: 184.32 MB/s for 10 MHz and 307.20 MB/s
for 20 MHz (four antenna IQ8 pairs in each 8-byte raw record, 4-byte combined output).
The adaptive model includes the separate probe reads, so its all-average case
can cost more than the fixed 20 MHz baseline. The mean is about 24.7% below the
fixed 20 MHz logical-volume estimate; its mean recovered signal-to-error ratio
is 0.35 dB lower. Equal weighting across scenarios is exploratory, not a flight
distribution.

## Limitations and validation

- The model uses a single synthetic complex waveform. No measured RF response,
  receiver IQ quantization, multi-antenna weights, gain transitions, real CVBS
  fields or flight recordings are modeled.
- The logical byte counts do not measure physical bus traffic. The CP cache fetches complete
  32-byte lines, so retaining only even records may primarily save combine instructions rather
  than the model's estimated 24.7% of logical traffic. `cp-status` measurements are
  required before making a bandwidth or cycle claim.
- The bursty interference case loses about 6.20 dB against fixed averaging.
  A previous-block probe cannot predict sudden interferers, and changes of
  decimation response can introduce phase/timing discontinuities.
- The strong-detail result is scenario-specific, not proof of superior RF
  reception; the fixed pair average attenuates some simulated desired detail.

The integration does not by itself establish a fix for issue #90. Before release, validate the
CP last/max cycles, overrun and gap counters, mode-transition picture continuity, weak-signal
quality and bursty adjacent-channel behavior on actual G3 hardware. Keep the issue open until
those measurements pass.

Local run: Python 3.12.16, NumPy 2.3.5, SciPy 1.17.0; the deterministic model
self-test and all 30 cases completed. No device test or full CI result claimed.
