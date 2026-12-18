# SmartDecimator — offline feasibility experiment (issue #90)

**Evidence:** synthetic host simulation, not hardware-verified. This experiment is
not integrated with the receiver runtime and is not included in production builds.

The question is whether a block-adaptive decimator can preserve the information
that an idealized 20 MHz receiver makes available while reducing logical sample
reads. The fixed 20 MHz reference averages adjacent complex samples before
decimation to 15.36 MS/s. The adaptive reference conservatively averages the
first block, then uses a short spectral probe from the preceding block to choose
between pair averaging and downsampling without averaging. A fixed 2% risk
threshold was selected as an exploratory assumption rather than tuned per case.
The model is deliberately causal; it does not inspect a future block.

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
| Clean / narrow | 37.642 | 37.941 | 37.261 | 200.520 |
| Fine detail | 15.479 | 28.290 | 33.846 | 200.520 |
| Weak / detail | 13.066 | 16.189 | 15.356 | 210.280 |
| Adjacent carrier | 15.369 | 20.409 | 20.409 | 322.440 |
| Bursty carrier | 15.369 | 23.384 | 17.635 | 242.760 |
| Mean across these five cases | 19.385 | 25.243 | 24.901 | 235.304 |

Baseline logical datavolume assumptions: 184.32 MB/s for 10 MHz and 307.20 MB/s
for 20 MHz (four antenna IQ8 pairs in each 8-byte raw record, 4-byte combined output).
The adaptive model includes the separate probe reads, so its all-average case
can cost more than the fixed 20 MHz baseline. The mean is about 23.4% below the
fixed 20 MHz logical-volume estimate; its mean recovered signal-to-error ratio
is 0.34 dB lower. Equal weighting across scenarios is exploratory, not a flight
distribution.

## Limitations and decision

- The model uses a single synthetic complex waveform. No measured RF response,
  receiver IQ quantization, multi-antenna weights, gain transitions, real CVBS
  fields or flight recordings are modeled.
- The model's spectral probe has a compute cost not included in the logical
  byte counts. Actual cache fills, bus traffic and CP cycles could eliminate
  the apparent savings.
- The bursty interference case loses about 5.75 dB against fixed averaging.
  A previous-block probe cannot predict sudden interferers, and changes of
  decimation response can introduce phase/timing discontinuities.
- The strong-detail result is scenario-specific, not proof of superior RF
  reception; the fixed pair average attenuates some simulated desired detail.

The experiment does not establish a fix for issue #90. Retain the existing
runtime and leave the issue open until the underlying tearing mechanism is
confirmed. The evidence supports further offline DSP study, not deployment of
the adaptive reference algorithm.

Local run: Python 3.12.16, NumPy 2.3.5, SciPy 1.17.0; the deterministic model
self-test and all 30 cases completed. No device test or full CI result claimed.
