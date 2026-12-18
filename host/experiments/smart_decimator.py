#!/usr/bin/env python3
"""Offline SmartDecimator experiment for issue #90; synthetic complex FM only.

Requires NumPy and SciPy. Not part of the production receiver or its build.
Run: python host/experiments/smart_decimator.py [--self-test] [--trials 6]
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass

import numpy as np
from scipy import signal

RAW_RATE = 30_720_000
OUTPUT_RATE = 15_360_000
REFERENCE_RATE = 2 * RAW_RATE
BLOCK = 1024
PROBE_POINTS = 32
PROBE_READS = 3 * PROBE_POINTS
THRESHOLD = 0.02
BLOCKS = 128
IQ_RECORD_BYTES = 8  # logical four-chain traffic model only; waveform is one complex lane
OUTPUT_BYTES = 4


@dataclass(frozen=True)
class DecimationResult:
    output: np.ndarray
    averaged: np.ndarray
    probe_ratios: np.ndarray

    @property
    def logical_cp_mb_s(self) -> float:
        """Count separate input probe reads, logical sample reads and output writes.

        This is not a measurement of bus traffic, cache fills or CPU time.
        """
        n = len(self.output)
        nblocks = len(self.averaged)
        reads = n + int(np.count_nonzero(self.averaged)) * BLOCK + (nblocks - 1) * PROBE_READS
        return OUTPUT_RATE * (IQ_RECORD_BYTES * reads / n + OUTPUT_BYTES) / 1e6


def spectral_risk(block: np.ndarray) -> float:
    """Firmware-equivalent sparse 3-tap QMF alias-risk proxy."""
    if len(block) != 2 * BLOCK:
        raise ValueError(f"probe block must contain exactly {2 * BLOCK} raw samples")
    # quad8_weights centres its 32 probes halfway through each output-sample interval.
    centres = 2 * (BLOCK // (2 * PROBE_POINTS) + np.arange(PROBE_POINTS) * (BLOCK // PROBE_POINTS))
    low = block[centres - 1] + 2 * block[centres] + block[centres + 1]
    high = block[centres - 1] - 2 * block[centres] + block[centres + 1]
    low_energy = float(np.sum(np.abs(low) ** 2))
    high_energy = float(np.sum(np.abs(high) ** 2))
    return high_energy / max(low_energy + high_energy, 1e-30)


def smart_decimate(raw: np.ndarray, threshold: float = THRESHOLD) -> DecimationResult:
    """Reference block-adaptive *offline* selector.

    Average the first block; select each later block using only the preceding
    block's spectral probe. No lookahead, no device access, no firmware hooks.
    The two branches have different fractional delay and frequency response;
    their transitions remain a known quality risk, tested below.
    """
    if raw.ndim != 1 or not len(raw) or len(raw) % (2 * BLOCK):
        raise ValueError("input must contain a whole number of 2*BLOCK raw samples")
    if not 0 <= threshold <= 1:
        raise ValueError("threshold must lie between 0 and 1")
    n = len(raw) // 2
    blocks = n // BLOCK
    out = np.empty(n, dtype=raw.dtype)
    modes = np.empty(blocks, dtype=bool)
    ratios = np.empty(blocks - 1, dtype=float)
    average = True
    for k in range(blocks):
        l, r = k * BLOCK, (k + 1) * BLOCK
        modes[k] = average
        even = raw[2*l:2*r:2]
        if average:
            out[l:r] = (even + raw[2*l+1:2*r:2]) * 0.5
        else:
            out[l:r] = even
        if k + 1 < blocks:
            ratios[k] = spectral_risk(raw[2*l:2*r])
            average = ratios[k] >= threshold
    return DecimationResult(out, modes, ratios)


def self_test() -> None:
    t = np.arange(2 * BLOCK) / RAW_RATE
    low = np.exp(2j * np.pi * 0.5e6 * t)
    high = np.exp(2j * np.pi * 9.0e6 * t)
    assert spectral_risk(low) < THRESHOLD
    assert spectral_risk(high) > THRESHOLD
    raw = np.concatenate((low, high, low))
    adaptive = smart_decimate(raw)
    # High interference in block 1 cannot affect its own selection; only block 2.
    assert adaptive.averaged.tolist() == [True, False, True]
    assert len(adaptive.output) == 3 * BLOCK
    assert np.allclose(adaptive.output[:BLOCK], (low[::2] + low[1::2]) * 0.5)
    assert np.array_equal(adaptive.output[BLOCK:2*BLOCK], high[::2])
    assert np.allclose(adaptive.output[2*BLOCK:], (low[::2] + low[1::2]) * 0.5)
    # Prefix invariance: changing future samples cannot change previous output.
    prefix = smart_decimate(raw[:4*BLOCK])
    assert np.array_equal(prefix.output, adaptive.output[:2*BLOCK])
    expected = OUTPUT_RATE * (8 * (1 + 2/3 + 2*PROBE_READS/(3*BLOCK)) + 4) / 1e6
    assert np.isclose(adaptive.logical_cp_mb_s, expected)
    print("Self-test passed: mode selection, causal prefix, output length and traffic accounting.")


@dataclass(frozen=True)
class Case:
    name: str
    deviation: float
    noise_snr_db: float
    carrier: float
    bursty: bool
    detail: bool


CASES = (
    Case("Clean / narrow", 2.8e6, 35, 0, False, False),
    Case("Fine detail", 4.5e6, 35, 0, False, True),
    Case("Weak / detail", 4.5e6, 12, 0, False, True),
    Case("Adjacent carrier", 4.5e6, 26, 0.42, False, True),
    Case("Bursty carrier", 4.5e6, 26, 0.42, True, True),
)


def run_case(case: Case, seed: int) -> tuple[float, ...]:
    n = BLOCKS * BLOCK
    hn = 4 * n
    t = np.arange(hn) / REFERENCE_RATE
    f = np.fft.fftfreq(hn, 1 / REFERENCE_RATE)

    def response(edge: float) -> np.ndarray:
        # Synthetic RF amplitude responses: passband edges +/- 5/10 MHz,
        # 0.5 MHz raised cosine transition. Not the measured radio filters.
        z = (np.abs(f) - (edge - 0.5e6)) / 0.5e6
        return np.where(z <= 0, 1, np.where(z >= 1, 0, 0.5 + 0.5 * np.cos(np.pi * np.clip(z, 0, 1))))

    h10, h20 = response(5e6), response(10e6)
    rng = np.random.default_rng(seed)
    terms = ([(.35, .11e6), (.2, .73e6), (.22, 3.58e6), (.23, 4e6)] if case.detail else
             [(.6, .11e6), (.27, .73e6), (.13, 1.4e6)])
    m = sum(a * np.sin(2*np.pi*freq*t + rng.uniform(0, 2*np.pi)) for a, freq in terms)
    m = m / max(float(np.max(np.abs(m))), 1e-12)
    clean = np.exp(1j * 2 * np.pi * np.cumsum(case.deviation * m) / REFERENCE_RATE)
    noise = (rng.standard_normal(hn) + 1j*rng.standard_normal(hn)) / np.sqrt(2)
    noise *= 10**(-case.noise_snr_db/20) / np.sqrt(np.mean(h20**2))
    x = clean + noise
    if case.carrier:
        gate = np.ones(hn)
        if case.bursty:
            z = (np.arange(hn)/(4*BLOCK) + .37) % 12
            gate = (z < 4).astype(float)
        x += case.carrier * gate * np.exp(1j*(2*np.pi*8.6e6*t + rng.uniform(0, 2*np.pi)))
    X = np.fft.fft(x)
    raw20 = np.fft.ifft(X * h20)[::2]
    narrow = np.fft.ifft(X * h10)[::4]
    wide = (raw20[::2] + raw20[1::2]) * 0.5
    smart = smart_decimate(raw20)
    sos = signal.butter(5, 4.2e6, btype="lowpass", fs=OUTPUT_RATE, output="sos")

    def demod(iq: np.ndarray) -> np.ndarray:
        return np.angle(iq[1:] * np.conj(iq[:-1]))

    def video_filter(x: np.ndarray) -> np.ndarray:
        return signal.sosfiltfilt(sos, x)[64:-64]

    refs = [video_filter(demod(clean[d:d+4*n:4])) for d in (0, 1)]

    def score(iq: np.ndarray) -> float:
        output = video_filter(demod(iq))
        results = []
        # Compensate one constant timing offset over the complete recording;
        # do not change alignment per block or per mode switch.
        for ref in refs:
            error = output - ref
            error -= error.mean()
            results.append(10*np.log10(np.mean(ref**2) / max(float(np.mean(error**2)), 1e-30)))
        return max(results)

    return (score(narrow), score(wide), score(smart.output), float(np.mean(smart.averaged)),
            smart.logical_cp_mb_s, float(np.count_nonzero(np.diff(smart.averaged))))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="run only deterministic model regression tests")
    parser.add_argument("--trials", type=int, default=6, help="seeds per scenario (positive integer)")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    if args.trials < 1:
        parser.error("--trials must be positive")
    self_test()
    print("case | 10 MHz dB | 20 MHz dB | smart dB | averaged fraction | smart logical MB/s | switches")
    results = []
    for case in CASES:
        mean = np.mean([run_case(case, k + 821) for k in range(args.trials)], axis=0)
        results.append(mean)
        print(case.name + " | " + " | ".join(f"{v:.3f}" for v in mean))
    print("Mean | " + " | ".join(f"{v:.3f}" for v in np.mean(results, axis=0)))
    print("Baseline logical CP MB/s: 10=184.32, 20=307.20. No measured cycles or physical bus traffic.")


if __name__ == "__main__":
    main()
