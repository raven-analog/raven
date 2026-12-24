# Raven â€” Hardware Validation Guide (Goggles 3 `01.00.1600`)

All hardware gates below require a physical DJI Goggles 3 running firmware `01.00.1600` (build `38460`), owner authorization, and a **non-flying, disarmed** bench setup.

## Gate A: Preflight & Non-Destructive Bringup
1. Verify `adb devices` shows the goggles and `ro.build.version.incremental == 38460`.
2. Run `python -m raven_analog preflight` and `python -m raven_analog check` (must restore stock).
3. Run `python -m raven_analog bringup --hook build/rk_s2_hook_g3_1600_fm_quad.bin --freq 5806`.

## Gate B: 507 ms Cycle & Receiver Ownership (`CMD_RX_DIAG`)
1. Run `CMD_RX_DIAG` (`a0 = 2000` ms) with Gate B on, Search-Hold off (`set-search-hold 0`; on is now the default), and a steady analog VTX at fixed attenuation.
2. Record `RXDFE_POWER(0..3)`, `cur_nf`, `agc`, and `wr_ptr` at 1 ms cadence; measure duty cycle and period of any common-mode drop (~507 ms).
3. `dc_slow=1` is now the default; record step 2 once with `set-dc-cal 0` (stock) as well. Repeat with `set-search-hold 1` (the default since 2026-12-12): verify that the 507 ms cycle disappears, `search_held=1` in `analog.status`, AND that the gain still follows a 20 dB attenuation step: with the hook's fast gain (`fast_gain=active`, `fast_gain_db`), and once with `set-fast-gain 0` (the daemon's table loop: `gain_db`, `gain_changes`; each gain write reopens the held window).

## Gate C: Classic 4-Antenna Acceptance
1. Start `Classic` and check for `antenna_policy=power-meter` in `analog.status`.
2. Test each physical antenna (1..4) individually with controlled attenuation and verify `RXDFE_POWER(0..3)` and `classic4_select` switch to the unattenuated antenna.
3. Run a 60 s steady test and a 10-minute stability run on both PAL and NTSC VTXs:
   - Confirm `st_gap_overrun == 0`, `st_drops == 0`, and `CMD_PROF_STATS` `block_cycles_max` fits the 15.36 MSPS budget (~40.36 cycles/sample at 620 MHz).

## Gate D: Quadversity Physical Lane & Throughput Acceptance
Phase D (IQ8X4, see `docs/PIPELINE-SIMPLIFICATION-PLAN.md`): upstream tinkerglass reports that the
stock dump word `0x00103100` with mask 0x0f writes IQ8X4 on fw 1600 once all four antennas are in
one path mode (the hook's `rk_cal_align`). Step 0 confirms that on our unit. The release hook's quad
path reads IQ8X4 records (`probe_quad_stride` with `quad8_stride_from_cycles` +
`quad8_layout_matches`); the IQ16 steps below apply to an IQ16 quad research build (no
`RK_QUAD_IQ8X4`).

0. VTX close by on the tuned channel: `echo iq8x4-probe >> /dev/raven-analog/analog.cmd`, pull
   `iq8x4.raw`, `python -m raven_analog.iq8x4 classify iq8x4.raw` must say `iq8x4`. Then pick
   Quadversity: `demod=quadversity`, `quad_active=1`. A `quad_fallback=layout` here means the
   upstream report does not hold on our unit (or path-mode alignment failed): record it.
0b. After Quadversity, exit to digital and check the O4 link (Gate E): path-mode alignment changes
   the L1C calibration table in RAM until the next radio start.
1. Run `probe_quad_stride` + `quad_layout_matches` with masks `0x03`, `0x0c`, and `0x0f`.
2. Attenuate one physical antenna at a time and verify only the corresponding IQ slot drops in `quad_weights` / raw capture, and cross-correlation confirms simultaneous sample timing.
3. Measure `CMD_PROF_STATS` (`inv_cycles`, `demod_cycles`, `clean_cycles`, `usb_cycles`, `max_backlog_bytes`) under live `Quadversity` load; confirm `st_gap_overrun == 0` and verify automatic `classic-fallback` on `RK_FM_STATUS_LAYOUT`.

## Gate E: Stock Recovery Acceptance
1. Exit analog mode (`set-mode digital` or `python -m raven_analog stop`).
2. Verify `dji_sdrs_agent` restarts, GPIO0 resets Sparrow2, D-cache/MPU R13 are disabled, and a digital O4 air unit links normally.

## PR #7 Classic comparison builds

The v0.1.25 release build uses four-meter Classic, the established IQ ring and synchronous USB. A fixed antenna is used on hooks that lack the four-meter capability. Since Phase D the release hook is Classic + the IQ8X4 quad path (`-DRK_QUAD_IQ8X4`); Quadversity uses the stock dump word with path-mode alignment (upstream report, not yet seen on our unit). `RAVEN_S2_CLASSIC_ONLY=1` builds the previous Classic-only hook, and the async-USB and persistent builds below are Classic-only (they do not fit next to IQ8X4).

Use a separate output directory for each comparison package. Set only the build variables needed for the experiment.

| Feature | Build or daemon setting | Evidence needed on Goggles 3 |
|---|---|---|
| Fixed antenna baseline | Select antenna `1` through `4` in the receiver IPC `antenna` setting | Clean PAL/NTSC rate, color, gaps and recovery |
| Four-meter Classic | Select Classic or set `antenna` to `auto` | Verify meter cadence, clipping and comparability under AGC. Check the discard interval at every antenna switch |
| Short IQ ring | Build with `RAVEN_S2_DMA_HALF_BYTES=32768` or `122880`. Set `s2_dma_halves` to `1` before starting the daemon | Verify writer pointer cadence, both half boundaries and automatic fallback. Record missed halves and discarded samples |
| Async USB | Build with `RAVEN_S2_USB_WRITE_RELEASES_BUFFER=1` after confirming the driver releases each source span on a positive write. Set `s2_async_usb` to `1` before starting the daemon | Check partial writes, stop and retune, source ownership, framing and USB drops under backpressure |
| Packed M7 kernel | Build with `RAVEN_S2_CLASSIC_PACKED_STORES=1` | Compare DWT cycles/sample with the baseline and check decode performance on the same captured I/Q |
| Fixed-point CVBS, Phases C1-C3 (A/B against float) | Only on the C3 build (PR #48), which keeps every old path: `cvbs_q13`, `cvbs_fx=1` (C1 pixel stage), `cvbs_fx=2` (C2 sync stage), `cvbs_feed` (C3 fed in place, the default with `cvbs_fx=2`). The C4 build has none of these switches | Same picture, lock and colours as the float path, and the CPU (`st_prep_pct`, `st_demod_pct`, `st_dec_pct`), `st_shed`, `st_skipped`, `st_drops` and fields/s of each against float. Details per step in `mod/ON-DEVICE-CHECKS.md`. This is the gate for merging C4 |
| One decoder path (Phase C4) | Nothing to set: the C3 path is the only one; `analog.status` has no `cvbs_*`, `raw`, `usb_loan` or `st_prep_pct` keys | `neon_regress device`: no problems (plain C and hand NEON give the golden output, release within one code). Live: the same numbers as the C3 build fed in place, then stop/start, retune, `view off`/`on` and 10 min running; any growing `st_drops` with `st_skipped` at 0, a stall after a stop or a frozen picture means a ring slot was not given back |

Read `CMD_PROF_STATS` with `a0=2` after stopping the stream. Its flags record Classic, four-meter Classic, short DMA and async USB in bits 0â€“3. Bits 8 and 9 are the applied Search Hold and Slow DC states. USB cycles measure time inside the driver and wait cycles include explicit DMA and USB yields.

Record 60 s and 10 min for each video standard under the same RF conditions. Compare unique decoded, published and VIDEO0-submitted fields. The Receiver Status USB-to-publish number starts at host receipt of the latest block used for the field. Measure RF-to-display latency separately for p50, p95 and p99. Raw hardware validation remains pending.

### Sparrow2 memory

The Goggles 3 package reuses the 64 KiB USB output window for I8 and RX diagnostic replies. The command task parks the previous stream before using that window. Async USB retains exclusive ownership of an in-flight slot, and its worker starts on the first enabled async request.

On the bench, compare I8 and the full 2,048-record RX diagnostic before streaming and immediately after an async stop. Check reply sizes and framing through synchronous streaming, retune and stock recovery. The 960 KiB DMA ring and the short-ring experiments keep their existing acceptance criteria.

## v0.1.26 baseline capture for #8

Run an unchanged display and RF configuration first. The follow-up PR adds opt-in telemetry so the receiver can collect the baseline before the display and RF experiments.

With existing access to the authorized bench goggles, set the receiver IPC file `/dev/raven-analog/bench` to `1` before starting the analog daemon. Start Classic and establish lock. On the host, record a separate run for each standard, attenuation setting and receiver configuration.

```sh
PYTHONPATH=host python -m raven_analog.bench --seconds 60 --record pal-clean.jsonl
PYTHONPATH=host python -m raven_analog.bench --seconds 600 --record pal-endurance.jsonl
PYTHONPATH=host python -m raven_analog.bench --snapshots pal-clean.jsonl --optical pal-clean-optical.csv
```

Record the same 60 s and 600 s runs for NTSC. Include controlled attenuation and gain steps to compare the four meters. Stop and start or rename the output for each run. Keep retune and recovery checks separate from steady-state FPS.

- Meter rows group one sampled chain per FM block by the AGC state in the stream. Unknown gain is reported separately. A row counts eligible, saturated and selected readings and shows the mean log-power of valid readings. Use controlled attenuation and the existing diagnostic capture for raw power confirmation.
- Frame counts distinguish decode, publication and VIDEO0 submission. The collector reports FM_S8 samples received per second and prep and demod thread CPU time as a percentage of one core. The CPU clock is sampled once per 32 jobs. Known gaps use the 15.36 MS/s source clock. A resync or missing final samples can leave additional loss unquantified.
- The USB-receipt-to-publication histogram records one observation per unique published field in 1 ms buckets. The last bucket starts at 128 ms. Its percentiles cover receiver queueing, decoding and scaling after USB receipt. A separate histogram ends when VIDEO0 accepts the field. Measure panel scanout with the optical setup.
- For glass-to-glass latency, record the stimulus and display in the same high-speed camera recording or common timebase. Provide `trigger_ms,display_ms` pairs in the optical CSV. The report keeps those measurements distinct from receiver timing.

### A/B controls for #10

Change one setting per run and restart the analog daemon after editing an IPC file. (`cvbs_q13_gate` and `usb_loan` are gone since C4: the decoder has one path and the reader always copies each block into its ring, whose slots the decoder holds until it has read them.)

Since Phase A (`docs/PIPELINE-SIMPLIFICATION-PLAN.md`) the display path has no switches. The decoder always writes native-height NV12 (240 NTSC / 288 PAL rows) straight into a reserved slot of the shared canvas. The daemon publishes that slot unchanged. The viewer draws the OSD from `rk_osd_state` while it scales into VIDEO0. `direct_field` and `native_height` are no longer read; the status still prints them as `2` and `1` for older bench reports. Since Phase B the decoder writes those NV12 rows itself (no packed `fb` row in between); rows missing from a field come from the previous field (`nv12_rows_from_prev`) or are black after a restart (`nv12_rows_black`).

The collector reports intermediate full-field copy traffic, USB payload copy traffic, slot shortages, thread CPU time, unique fields, sample gaps and software latency through VIDEO0 acceptance. Compare USB copy traffic, gaps and recovery through stop, retune and restart. Check PAL/NTSC geometry, damaged-row recovery, status overlays, DVR and mode changes for the display experiments. Measure panel scanout independently with the optical setup.

### E3T worker wakeup and overload

In v0.1.05 the reader wakes the demod thread with a futex on publication.
Set `/dev/raven-analog/low_latency_jobs` to `0` before starting the daemon
to compare with the 250 us polling loop. Independently, set
`/dev/raven-analog/short_blocks` to `0` to compare with legacy 32 KiB transfers.
The N3 uses 8 KiB. On the G3, **Receiver > Experimental > USB blocks**
(`usb_kib` in `analog.conf`) offers 16 (default), 8 and 4 KiB. Changing it
restarts the stream. The `short_blocks` file overrides the menu (1 = 16,
2 = 8, 3 = 4 KiB). Check `usb_block_bytes` for the negotiated size. A 4 KiB
request falls back to 8, 16 or 32 KiB according to the radio's capabilities.
At 15.36 MS/s, collecting the payload takes 1.065, 0.531 or 0.265 ms at
16, 8 or 4 KiB. Full sampling takes one size up (32, 16 or 8 KiB), so a block
keeps its time. Each halving doubles the block rate. Compare CPU, CP overruns,
`st_gap_overrun`, frame rate and backlog at 20 MHz before reducing the margin.

### New defaults after an update

`defaults=` in `analog.conf` is the number of the defaults the file was saved
under (`RK_CONF_DEFAULTS`). A file with an older number, or without one, gets the
current defaults for sync trim, USB blocks, scanout margin, sampling and
resolution. All other settings stay, and so does what is chosen afterwards.

### G3 experimental sampling and resolution

Use a matched daemon, viewer and radio build. The shared NV12 slots now
hold up to 1600 × 288 pixels. File previews and the OSD remain 640 × 360.
Change **Receiver > Experimental > Sampling**, **Resolution** or
**Deinterlacing**. BACK then asks to restart Analog.
**Later** keeps the running settings until Analog opens again. Start at 16 KiB USB,
1.2 ms margin and 800 px with deinterlacing off for a fixed-width comparison.

| Sampling | FM_S8 output | Widths in pixels |
| --- | --- | --- |
| Standard (default) | 15.36 MS/s | 640, 704, 720, 768, 800, 960 (Detail, default) |
| High | 20.48 MS/s | Standard plus 1024 |
| Full | 30.72 MS/s | High plus 1152, 1280, 1440, 1600 |

High and Full require G3, 20 MHz and a verified 30.72 MS/s IQ8X4 stream.
High uses quarter-phase linear interpolation of each group of three IQ
records before the weighted MACs. This short filter can alias high-frequency
noise. Full runs the single-record kernel on every record. Neither mode
guarantees extra optical detail or real-time throughput. Check the same
resolution chart for contrast, false colour and aliasing at all three rates.

Check `input_hz`, `sampling_requested`, `sampling_fallback`, `decode_width`
and `st_gap_overrun` in analog.status. Compare measured USB sample counts
per second and cp-status against Standard, including CP cycles, AP phase
time, overruns, field rate, stripe deadlines and CPU. At 600 MHz the
1024-output budgets are 40k, 30k and 20k cycles respectively. Confirm
Standard on a 10 MHz switch and N3 at 640 without experimental controls.
Check both standards and aspect ratios, right edge, scan preview and OSD.

A rate refusal or three consecutive 100 ms windows with gaps, empty
blocks, dropped/skipped blocks or shed fields latches Standard until
reopening Analog. Check Diagnostics for the fallback indicator. The
session keeps its output width to avoid changing stride under live
readers. Wider output then interpolates the Standard stream. If the
viewer remains overloaded, reopen at 800 px or less. Verify the saved
preference survives the fallback.

Adaptive deinterlacing is off by default. It reuses opposite-field luma
only in live bilinear stripes after both parities repeat with stable
16-pixel groups. 960 Detail always uses it, with groups of 8 pixels that differ
by 8 (clean) to 12 (noisy) levels on average. The older lines are about 16.7 ms (NTSC) or 20 ms (PAL)
old. Check fine stationary lines, fast pans, alternating patterns, broken
sync, progressive sources and retunes for combing and ghosts. Chroma,
whole-field presentation and urgent causal stripes stay single-field.
The decoder still emits 240/288 rows per field. No panel timing changes.

The default **Scanout margin** is 0.8 ms. Test NTSC and PAL at 1.2 ms first,
then lower it one step at a time. Watch for late rows, tearing and changes in p99 under fades.
Check `busy_skipped` in view.stats while testing VIDEO0 contention. A busy
field gets one retry only if a buffer returns within 2 ms.
(Since C4 there is no job queue: the name is kept, and `jobs_evicted` and
`gap_jobs` are gone. Under load the demod thread skips to the newest blocks as a
known gap, counted in `st_skipped`, and sheds whole fields, counted in `st_shed`.)

Compare host-receive-to-VIDEO0 timing, E3T CPU usage and unique fields with the
option off. Test startup, idle, retune, stop and stock recovery as separate runs.

### Select Aircraft order

On Goggles 3 build 38460 the order is on by default. With recognizable O4
and O4 Pro stock labels present, the expected top rows are O4 Pro, O4 and
Analog. The rest retain their stock relative order. Without a unique match
for both devices, the UI keeps its stock order and appends Analog. Writing
`0` to `aircraft_priority` in the `twotoz_analog` run directory before the
DJI UI starts turns it off.

On the disarmed bench, confirm the highlighted row, actual device type, pairing
and analog-to-digital recovery for O4 and O4 Pro. Repeat from digital mode and
exercise a lower stock row. Toggle the option off for the baseline.

### Goggles block queue (latency)

Every 16 KiB block waiting in the daemon's ring before the sync stage takes it is
about 1.07 ms of delay on the screen (8 KiB: 0.53 ms, 4 KiB: 0.26 ms). `analog.status` reports, per second,
`st_queue_age_avg_us` / `st_queue_age_max_us` (USB arrival to the sync stage)
and `st_queue_blocks_max`; `bench.status` has the totals since start
(`queue_age_*`, shown by `bench.py` under `pipeline_timings.queue_age`). When
the decoder falls more than `backlog_skip` blocks behind (default 24, about
26 ms) it jumps to the newest third of that as a known gap, counted in
`st_skipped`. A skip throws samples away, so v0.1.06 keeps 24 as the last
resort and makes the decoder keep up instead (two decode workers, no
field-end drain). Set `/dev/raven-analog/backlog_skip` (2..40) before the
analog start to compare 6 with 24: watch the queue age, `st_skipped` and
whether lock or picture suffer.

### Field end without the drain (latency)

Measured 2026-12-13 (quad on R1): the decoder's skips were not USB bursts (`st_skip_burst`
~0, skipped runs had arrived over 12-35 ms) but the sync thread stalling at each field end in
`rk_cvbs_decode_drain`, waiting for the decode thread (73-92 % busy) to finish the field: 35-86
steps a second over 2 ms, up to 15-40 ms. Now the sync stage queues a field-end record behind
the field's last line and the decode thread publishes the field when it gets there
(`rk_cvbs_set_field_end`, `field_done` in `rk_analogd.c`). The next field is shed when more
than `shed_lines` (default 160, ~10 ms) lines wait for the decode thread, which bounds the
delay that queue can add.

`analog.status` per second: `st_skip_events`, `st_skip_burst` (skips after a burst of
arrivals), `st_skip_span_max_us`, `st_iter_slow` (sync steps over 2 ms), `st_iter_max_us`,
`st_rx_gap3` (USB arrival gaps over 3 ms), `st_rx_gap_max_us`. A/B: `<ipc>/sync_field_end`
= 1 restores the drain, `<ipc>/shed_lines` = 0 turns the line-based shedding off.

| 60 s bench, quad on R1 | USB -> VIDEO0 p50/p95/p99 | fields/s | skipped blocks/min |
|---|---|---|---|
| v0.1.05 | 9 / 19 / 25 ms | 59.7 | 3128 |
| + scaler threads | 8 / 17 / 22 ms | 59.5 | 5093 |
| + async field end, no line shedding | 6 / 18 / 36 ms | 59.0 | 822 |
| + shed_lines 120 | 6 / 14 / 21 ms | 57.7 | 297 |
| + shed_lines 160 (default) | 6 / 14 / 24 ms | 58.7 | 446 |
| + shed_lines 200 | 6 / 16 / 26 ms | 59.1 | 436 |

### Decode workers in batches (latency)

Measured 2026-12-13 on the goggles (quad on R1): with one line per hand-off, two decode workers
showed fewer fields than one (live 54.3 vs 59.2 fields/s, shed rules off, back to back). Each
worker switched ~7,500 times a second with 11-13 % kernel time: every line waited for its turn
and every finished line woke all sleepers. Now a worker takes up to `RK_DECODE_BATCH` (8) queued
lines, runs their fronts, waits for its turn once, runs their backs and wakes once. Auto's level
is taken at the same point as before (a field's first line flushes the backs before it). The
front's scratch is per worker, its output per line of the batch (~10 KB).

- Rows: identical to v0.1.06 with one worker in all 36 on-goggle cases (the `autogain1` quad
  recording at every picture level, synthetic NTSC/PAL/noise), with 1, 2 and 3 workers.
- Harness, `autogain1`, picture Auto, goggles idle: v0.1.06 1/2/3 workers 3.53/3.21/3.39 s,
  batched 3.36/2.28/2.51 s.
- Live, two workers: ~2,650 switches/s and 3-4 % kernel time a worker (user ~50 % each); 60 s
  bench USB -> VIDEO0 p50/p95/p99 5 / 15 / 22 ms. ~3 fields/s are still shed, as with one
  worker: that floor comes from uneven block arrival, not the decoder. (Runs with signal
  dropouts, -67 dBm average or no carrier, are left out.)

### Receive threads at SCHED_FIFO 1 (dropped fields)

Measured 2026-12-13 on the goggles (PAL source, picture Auto at level ~200, two decode workers):
at nice 0 the decode workers lost their cores mid-field. The system was ~85 % busy:
`dji_media_serve` re-reads the durations of the ten background-record files (`0.mov`..`9.mov`)
about every 3 s (one binder thread, ~0.5 core), plus the GUI. `st_dec_pct` read 100-117 % (it counts
wall time, so preemption included) while the workers used ~0.7 core of CPU. The reader, demod and
decode threads now set themselves SCHED_FIFO 1 (`<ipc>/rt_prio`, 0 = off; status `rt_prio`,
`rt_threads`). All of them block (futex, USB reap, nanosleep); RT throttling is 950 ms / 1 s.

| Receive threads | fields/s | shed / 30 s | decode backlog max | `st_dec_pct` |
|---|---|---|---|---|
| nice 0 | 44.9 | 162 | 20-50 ms | 99-117 |
| nice -10 (renice, live) | 47.3 | 83 | | |
| SCHED_FIFO 1 | 50.0 | 0 | ~1 ms | 85-89 |

Every field reached VIDEO0 (`st_video0` = `st_fields`); the DJI UI and DVR were reported fine.

### Scaler threads (latency)

The cubic scaler takes ~5 ms of A53 time per whole field (1620 output rows of 1920 bytes;
measured 2026-12-13 into cached memory, ~7 ms live into VIDEO0). It is pure delay before
the field reaches the screen, so whole fields are split by output row over the viewer and
one helper thread (`video0_plane.h`, `v0_scale_nv12_rows`); beam stripes stay on one
thread. The output is bit-identical to one thread (36 width, height, field-shift and
sharpening combinations compared on the goggles). Measured: ~5.3 -> ~3.0 ms in the
benchmark, ~7.0 -> ~4.5 ms live (`scale_avg_us` in `view.stats`). Write `1` to
`/dev/raven-analog/scale_threads` before the analog start for the one-thread baseline.

### USB request spacing and VIDEO0 buffer returns

With bench telemetry on, compare `usb_window_blocks=64` (default), `128`,
and `256` in the receiver IPC directory. These correspond to about 136, 273
and 546 ms of FM_S8 samples per request at 15.36 MS/s. Larger windows reduce
how often the existing request boundary occurs. Compare inter-block spacing
within a response and across response boundaries, plus sample gaps, FPS and
the time to stop or retune. The reader still drains at most the current and
one prefetched response. It starts prefetch during the final 64 blocks,
so a stop earlier in a longer window drains only the current response.

From v0.1.04 the VIDEO0 return callback wakes the viewer by default.
Compare against v0.1.03 without `/dev/raven-analog/video0_wake` for the
previous polling behavior. If all buffers are occupied, the
viewer releases its shared canvas pin and retries the newest field when it
wakes. Compare software preparation, push-call time and the return interval
for buffers identified by the HAL callback. The return timing starts before
the push call, and only explicit callbacks count. Older buffers reclaimed by
a later callback do not produce separate timing samples.

The HAL callback reports buffer lifecycle. Use an independent per-row optical
test and a verified scanout signal before using it for panel pacing or writing
a buffer that may already be visible. The Sparrow2 profile also needs a verified
RTOS notification primitive before replacing the async worker's tick wait.

### Larger Sparrow2 USB TX buffers

Build with `RAVEN_S2_USB_TX_POOL=1` (works with or without persistent FM).
Write `8`, `16` or `32` (KiB) to `/dev/raven-analog/usb_tx_pool` before
starting the daemon; `0` or no file keeps the stock 2 KiB driver buffers.
`bench.status` shows `usb_tx_pool_bytes` and `usb_tx_pool_status` (0 = applied).
Switching to digital restores stock. Compare against `0` with everything else
equal. Driver findings, memory layout and the first measurements are in
[USB-TX-POOL.md](USB-TX-POOL.md). `device/rk_usbbench.c` measures the raw
transport with the daemon stopped.

### Persistent Sparrow2 FM between USB requests

Build a separate experimental package for Goggles 3 01.00.1600. Enable
`RAVEN_S2_PERSISTENT_FM=1` together with
`RAVEN_S2_USB_WRITE_RELEASES_BUFFER=1` only for testing the driver's positive
and partial write ownership contract. This variant combines a persistent FM task
with one owner for both USB OUT commands and USB IN responses. Its runtime
fallback is the synchronous, finite producer. The earlier async TX worker is
available in its separate comparison build.

Set `/dev/raven-analog/s2_persistent_fm` to `1` before starting the daemon.
The daemon requests it only when the hook advertises the capability. Check
`s2_persistent_fm` and `s2_persistent_failed` in `bench.status). A rejected
mode or transport failure selects the finite producer for the rest of the daemon
session.

- The FM task owns DMA, phase history and writes to FREE or unclaimed READY
  slots. The USB task owns an IN_FLIGHT slot until the complete block is
  accepted. Both tasks reuse the existing 64 KiB output window. Absolute
  sample indices identify gaps caused by dropped blocks.
- The USB task continues to serve declared fixed-length responses. The FM
  task runs between them and stops for a pending control command or after its
  request lease expires. Under a DMA stall the USB task pads a committed
  response with empty blocks, then parks the producer. New capture epochs
  carry an explicit first-block marker so E3T resets sync and phase history.
- On orderly stop, E3T drains the active and any prefetched response, cancels
  the remaining URBs, and sends the park command before relinquishing the
  endpoint. A disconnect stops renewal of the 1,500-tick producer lease.
  Whichever task relinquishes ownership last restores the cache mapping.
  Retune, scan, and stock recovery are interlocked with this teardown.
- Compare the 64-block default against the finite producer at identical rates
  first. Check known sample gaps, boundary versus within-request timing, M7
  cycles, queue overwrites, stop acknowledgement, repeated retune and stock
  recovery. In `CMD_PROF_STATS` v2, bit 4 identifies persistent FM and
  `usb_drops` counts READY blocks discarded by the producer. The v1 block
  and sample totals count completed production in this mode.
- Simulate delayed requests and partial writes. Verify that held USB buffers
  stay intact, FM advances across response boundaries, and missing samples are
  reported to E3T. Measure whether the RTOS scheduler lets both tasks keep up.
  The USB task still uses a tick wait when it has no READY buffer.

### Manual display mode (Goggles 3, build 38460)

In **Receiver > Display**, switch between **JIT 100Hz (Standard)** and
**PhaseLock 60Hz (Low Latency)** for NTSC (59.94 Hz) or **PhaseLock 50Hz (Low Latency)**
for PAL. Close the menu to apply. Verify persistence, retained channel and RF
bandwidth, the diagnostics label and the confirmed standard change. Check
that signal loss retains the selected panel mode. N3 keeps standard presentation.

### Historical camera-synchronized beam racing and panel timing

The following procedure applies only to builds that expose Beam Racing.

Enable **Receiver → Low latency (beta)**; the choice is saved as `low_latency=` in
`analog.conf` and applies at the next start too. `/dev/raven-analog/beam_racing`
(`0` or `1`, written before the analog viewer starts) overrides the saved choice
for a test. The default is off. Active indicates recent complete stripe output. Cropped
means zoom needs whole fields. Fallback means whole fields are in use.
Toggle off and on to retry. Check fallback after 3 s without acquisition or
200 ms without a completed field on the armed buffer. Check moving detail
across the top 80 panel rows with the menu and top bar hidden.

For the 10 ms optical target compare 03, 04, 05 off and 05 active with the
same camera, standard, screen row and brightness. Record at least 100
randomly timed LED transitions at 1000 fps or faster, both source and display
in frame. Report median, p95 and p99 separately at top, center and bottom
with missed fields. USB and scanout timestamps exclude camera and panel delay.
The option selects native-height direct NV12. On Goggles 3 build 38460, the
viewer opens a separate display helper process for
`duss_hal_display_wait_sync_signal` and panel timing / VSync phase alignment
(adapted from [Tinkerglass PR #84](https://github.com/tinkerglass-org/tinkerglass/pull/84)):

- **Active panel timing & VSync phase alignment (`panel_sync=1`, default when `beam_racing=1`):**
  The daemon measures radio-to-monotonic clock skew (`beam_skew_ppm_x100`, minimum
  arrival delay per 1 s bucket across sample gaps) and 2-field camera cadence +
  warm-up drift (`beam_field_ns`). When the panel is in stock 100 Hz mode or
  another rate, the helper switches the 237.6 MHz pixel-clock timing to integer
  `(h, v)` factors (`v` in `1112..1320`, 16 post-VSync blanking rows) matching
  59.94 Hz NTSC or 50 Hz PAL within a few ppm (`+2 ppm` slower bias so stripes
  do not drift late into scanout). Over a 30-field window (~0.5 s) of tear-free
  whole-field output, the pacer measures the 3rd-worst stripe-to-scanout lead
  (`beam_lead_us`) and aligns VSync phase (`output_ctrl(0/1)` with bimodal start
  verification, bounded to at most 3 re-syncs per 5 minutes) to ~1.6 ms behind
  incoming stripes before reserving and racing the VIDEO0 front buffer. Set
  `/dev/raven-analog/panel_sync` to `0` to test passive-only timing without
  calling `duss_hal_display_timing_detail_set`.
- **Non-latching per-field stripe recovery:** A single late stripe, sample gap or
  missed deadline aborts remaining front-buffer writes for **that field only**
  (`beam_late_stripes`) and resumes beam racing on `row == 0` of the very next
  field. One or two OS-delayed fields in a 30-field window are filtered out by
  the 3rd-worst (`least[2]`) window statistic; re-synchronization triggers only
  after 3 consecutive out-of-window 30-field periods. Sustained stalls can
  force earlier fallback. Retired front buffers return to `V0_QUEUED` so the HAL
  callback reclaims them on the next whole-field VSync flip without leaking ION
  slots.
- **Guaranteed `MODE_PANEL` restoration:** Custom panel timings set DJI's display
  mode to `MODE_OWN (1000)`. On viewer exit, stop, fallback, or Album pause,
  `v0_close_plane()` restores the saved display mode (`MODE_PANEL = 0`, stock
  100 Hz) and recovers if a prior crashed session left `w[4] == 0`.

In v0.1.04 verify that a failed timing command, mismatched stable timing or
1.5 s timeout leaves beam racing disabled and restores the saved panel mode.
Check the same restoration on sustained drift fallback and automatic crop.
When crop clears, check that the viewer acquires fresh timing before racing.
Compare optical p50/p95/p99 against v0.1.03 at the same screen position.

Start with stable PAL/NTSC inputs and check `beam_fields`, `beam_late_stripes`,
`beam_misses`, `beam_panel_syncs`, `beam_panel_hz_milli`, `beam_lead_us`,
`beam_skew_ppm_x100`, `beam_field_ns` and `beam_overflow` with telemetry enabled.
With PhaseLock also check `beam_lost_*` (why the race stopped) and, in the status,
`st_beam_age_p50_us` and `st_beam_age_p99_us`: a steady picture has p99 close to p50.
`st_usb_late_p50_us`, `_p95_us` and `_p99_us` show how much later than the promptest
block the others arrive. PhaseLock waits for the worst of these in every field.
A zero `beam_fields` count means the experiment did not complete a raced field.
Measure optical delay at the top, middle and bottom of the picture. Verify
cache visibility, field integrity, repeated retune, loss and reacquisition,
DVR/Album, and stock 100 Hz recovery before and after each run. Copying a stripe
before its software deadline does not measure when the panel actually showed it.

### Sparrow2 resets ~6 s into a stream (stream loop yield)

Before `RK_STREAM_YIELD_MS`, every Classic stream on our Goggles 3 ended about 6 s in:
the stream was clean at full rate (~348 blocks/s, 45-60 fields/s), then Sparrow2 dropped
off USB (`rk_analogd`: `IN completion -108`), came back in its BootROM (`2ca3:0040`) and
DJI's `sa_bootctrl` reflashed stock firmware, so the hook was gone and the daemon kept
retrying. It happened with and without a VTX on, with the hook from before this PR
(`df6dfef`) too, and with `dji_sdrs_agent` frozen (SIGSTOP), so the agent did not reset
the die. The Sparrow2 AP console (`/dev/ttyS1`, 921600) logs several lines a second until
the stream starts, then nothing for ~5.6 s, then a silent reset with no fault dump: the
stream loop (priority 0x1a, blocks only when the DMA ring runs dry) starves every lower
task until a watchdog fires.

`run_iq_stream_blk` now calls `vTaskDelay(1)` every `RK_STREAM_YIELD_MS` ticks (default
50; `-D RK_STREAM_YIELD_MS=0` turns it off). Release hook 20,035 B (was 20,019); persistent
FM + USB TX pool 22,941 B (was 22,901). On our Goggles 3 with the release hook:

| | before | with the yield |
|---|---|---|
| time to Sparrow2 reset | ~6 s, every run (5 runs) | none in >120 s (no VTX), none in ~100 s (VTX on R5) |
| AP console while streaming | silent | keeps logging, `cpu_loading=96.6` |
| VTX on R5 5806, -37 dBm | 45-60 fields/s until the reset | hsync 100, 43-62 fields/s, 330-358 blocks/s, 0 request errors |

Not yet run: the persistent FM + USB TX pool build with the yield, and sessions longer
than ~2 minutes.
