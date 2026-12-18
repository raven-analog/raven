# Pipeline fast-path follow-up to #83

Scope: portable CVBS/DSP math and application renderer, retaining existing device interfaces,
HAL, shared canvas layout and renderer qualification. No new frame queues or frames.

| Stage | Change | Numerical/ownership contract |
| --- | --- | --- |
| FM_S8 to Q12 | shared primitive, SSHLL + SQRDMULH on AArch64 | all 256 codes, both signs, same rounding |
| SmartPicture luma | dispatch 3/5/7 active taps once per line | same existing coefficients, sum and final rounding |
| Comb/chroma | no ccol store when detail cannot consume it; one clamped tail tuple rather than eight full tables | same nominal positions and constant short-line suffix |
| Burst rotation | MAC/M(S)UL long on signed 16-bit inputs; 32-bit accumulator | same final round/clamp; coefficients bounded by the existing unit burst-vector scale |
| JIT bilinear | cache two horizontal Q2 rows per pinned span; vertical interpolation from cached rows | preserve full fixed-point precision through final /16 rounding; UV pair parity and available-row bounds unchanged |
| JIT scheduling | committed-version cache, local pending bitset, same EDF ordering and motion score; POSIX sub-ms waiting on frame or clock events | new generations replace stale ones, no new shared ABI, preserve slot-generation pin, scanout bounds and deadline recheck |

## Validation on the development host

- Direct A/B replay against #83 head e4f32011b3583b1715e74837e709dd3f39cb5d3c
  (native GCC, scalar execution): bars NTSC, bars PAL, PAL fade, NTSC clipping and static;
  3 picture modes x packed/native NV12 x whole vs uneven/gapped blocks per input:
  **60/60 identical field and NV12 hash sequences**.
- Exact kernel regression checks Q12 (512 combinations), symmetric FIR against seven-tap
  oracle, short-line prefix/suffix comb against scalar oracle and rotation/clamp.
- JIT host tests: cached-vs-reference scaler including partial fields and bounded UV taps;
  version-cache/contended snapshot tests, sparse scheduler vs complete scan on every
  selection; six PAL/NTSC simulations with no modeled scanout hazards.
- Native host testing does not validate target AArch64 instruction generation, measured
  latency/scaler speed or G3/N3 hardware. No speedup claim before target profiling.

## Deliberately deferred

- Reducing USB/canvas/HAL pool capacities: measure active-owner high-water marks and
  capture/decoder age first; capacity is not queued latency. Test fallback, transition,
  scanout and DVR ownership before changing allocation. No buffer contract change here.
- Adaptive batch size: compare 1/2/4 on JIT and BEAM under clean and weak signal;
  track decoder queue age p95/p99, CPU, throughput and dropped fields.
- SmartColor hardware sqrt, extended chroma gating and shared signal statistics:
  keep the #83 color/phase behavior intact until RF replay and target color/lock tests
  establish comparable results.
- Further fusion of spatial filters and DSP transport stages: preserve quality and
  actual parallel throughput. Do not remove a working state/history buffer without
  proving it can be read from the same owned canvas safely.

Target qualification: run scalar-vs-NEON exact decoder/scaler checks, PAL/NTSC colour and
noise/gap replay, full-quality and deadline-bilinear scaler timing distribution, CPU and
sample/row age, dropped fields, scanout safety and mode switching. Measure glass-to-glass
separately rather than equating a compute saving with display latency.
