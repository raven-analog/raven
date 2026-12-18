# Phase-aware JIT (stock 100 Hz only)

Stacked on the smart fast-path PR. The display is not camera-locked: retain the
stock G3 timing, observe scanout, retain fixed destination geometry and select
the highest quality that can still fit the next safe write window.

* Cubic with verified preceding source support and future taps clamped to the
  committed source end (existing path).
* Cached NEON bilinear when cubic cannot fit.
* Causal nearest-neighbor when both higher-cost tiers miss the deadline or
  preceding source rows are missing. Only completed NV12 pairs are sampled.
  One bounded NEON table lookup per 16 horizontal outputs; reuse the scaled
  source row for repeated destination rows, including proper UV pairing.
* If none can fit, wait for the next safe opportunity; do not write into the
  active fetch/prefetch window. Keep generation pinning, stock clock qualification,
  cost high-water guards, and coherent whole-field fallback.

The saved latency field is retained for compatibility, but all values normalize
to JIT; the Receiver menu has a read-only display status. Legacy IPC mode and
panel-sync overrides are ignored. No camera-driven changes to refresh rate,
PLL, or display geometry. Unqualified stock profiles retain the whole-field
fallback rather than assuming a measured 100 Hz clock.

The causal 50-us starting cost floor is provisional, plus the same existing
flush headroom and session high-water feedback; it is not a hardware guarantee.
The age histogram now records predicted mid-band scanout time minus source
readiness, excluding observed deadline overruns. It is not optical latency.
A missed 100 Hz refresh may add 10 ms; avoiding it for some bands does not halve
the fundamental 5 ms average uniformly distributed refresh wait.

Future validation: measure per-tier scale+flush/wakeup p99 and optical latency
on G3 with PAL and NTSC, with menu/OSD on and off, and startup/static transitions.
Compare fixed Native 2x placement in simulation before changing mapping.
Do not add future-tap eligibility until contiguous same-generation readiness
and ownership are proven. The first implementation retains existing fixed
mapping and does not add a new framebuffer or change the VIDEO0 HAL.

Use host JIT regression tests to check selected tier, missing prior support,
UV pairing, write extent, next-refresh deferral, and existing simulations.

Host simulation (synthetic costs, not target benchmarks): six scenarios spanning PAL/NTSC,
2/4/8 source rows and ten arrival phases each exercised the causal tier with zero
modeled guard violations. Predicted scanout p50 6.0 ms; p99 10.75–11.0 ms.

## Issue #90: deadline admission and tearing investigation

The render-side admission rechecks the remaining budget after selection and pinning.
If the requested tier no longer fits, it can use a cheaper eligible tier in the same
window. It never upgrades the selected tier, relaxes the guard, or reports late
writes as timely row coverage. This addresses an avoidable admission deferral,
not a proven explanation for the 20 MHz hardware symptom.

Compare 10/20 MHz under the same source and motion. The existing per-second
`view.stats` now includes cumulative JIT session totals; compare deltas over equal
intervals within a session:

* `jit_admission_misses_total`: no eligible tier fit at the render-side check.
* `jit_admission_downgrades_total`: a cheaper tier was attempted after selection.
* `jit_stale_slot_total` / `jit_stale_metadata_total`: the selected source was no
  longer usable/current before any write.
* `jit_late_spans_total`: scaling/flush completed after the deadline, so the
  write was excluded from timely coverage. This is not a physical tear counter.

The counts are separate from the displayed FPS, reset on JIT restart, and do not
measure missing decoder offers. Correlate with existing source-side gap/repair
statistics before attributing the symptom to the display scheduler. No change
to the input stream, display rate, framebuffer count, or security configuration.
Hardware validation remains required.
