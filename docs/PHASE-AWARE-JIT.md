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

On G3, Receiver → Display defaults to **JIT 100Hz (Standard)**. Legacy low_latency values
0–3 still select JIT. N3 retains whole-field presentation. The JIT path
ignores legacy IPC overrides and leaves panel timing and PLL alone.

Experimental PhaseLock (4) applies on menu close. The menu shows
**PhaseLock 60Hz (Low Latency)** for NTSC and **PhaseLock 50Hz (Low Latency)**
for PAL. The NTSC label rounds 59.94 Hz to 60 Hz. It opens at 59.94 Hz
unless PAL is selected or detected when entering from JIT. Only change
between 50 and 59.94 Hz after 16 distinct fields with matching camera
cadence and source geometry. Each change attempts one direct timing write,
without blanking or passing through 100 Hz. Failed timing checks leave
whole-field presentation active. JIT entry or VIDEO0 close (including
Album pause) restores stock timing. Acquisition and recovery use whole
fields. Trim is limited to ±100 ppm with a maximum step of 1 ppm per refresh.
After 1.2 s without phase feedback, only the filtered frequency estimate applies. Large phase offsets can take over a minute to settle. If trim
is unavailable or the source drifts too fast, stripe racing may never lock.
Validate on G3 with a probe before flight, including signal loss, reacquisition,
switching standards, Album resume and return to digital.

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

## Predictive PhaseLock controller (G3)

At an authorized mode change the decoder's first eight completed rows provide
a monotonic phase reference. Schedule the single timing write within one
field, subtracting vertical blanking and the observed write-to-VSync offset
modulo the field period. The first transition of each type uses zero offset.
Only the next transition of that type in this process can use the learned
value. Without a fresh matching reference, switch immediately. The timestamp
precedes scaling and the hardware may latch on another edge. This is an
initial estimate, never a reason to repeat the write.

Every four fields after the first twelve, use the third-lowest per-field
lead from an overlapping twelve-field window. Subtract the estimated phase
travel while returning from the applied trim to the filtered camera rate.
Use a ±75 µs deadband on the predicted residual. The 1,600 µs target is
the floor. Late feedback adds margin and 45 clean updates remove 100 µs.
The previous hard-resync policy is excluded from PhaseLock decisions.

Host simulation covers both field rates, initial phase errors from −5 to
+5 ms, and −40/0/+40 ppm offsets assuming an accurate rate estimate.
Validate startup and steady-state behavior separately on the physical panel.

### Timing selection and recovery

At an allowed mode change, use the measured field duration and radio skew
only with a matching standard and a first-stripe timestamp at most two
fields old. Otherwise use nominal timing. Phase placement includes the
largest geometric deficit across all eight-row stripes, using both the
luma and chroma scaler support boundaries. The estimate excludes execution
time. Check actual scanout and the selected totals on hardware.

During acquisition the available pull in each direction depends on the
frequency fit. Compare the times to enter the initial lead window and to
reach ±200 µs around the target. Prefer a different direction only when
both estimates improve by over a second. Only the existing slew-limited
PLL request changes. No extra timing writes are scheduled.

A missed active write deadline releases the front, skips the broken field
and retains the PLL fit and phase history. Require two complete staged
fields within the acquisition lead window before requesting a fresh front.
Actual RF or clock loss still invalidates phase confidence. Front ownership
and stripe deadlines must still pass before active writing resumes.
