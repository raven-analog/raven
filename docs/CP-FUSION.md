# CP Fusion: what we know (Goggles 3, fw 01.00.1600)

Quadversity with the four-antenna fusion on the Sparrow2 CP (Cortex-M7), the phase on the
AP (Cortex-M7), FM_S8 over USB, CVBS decoded on the goggles (rk_analogd). Every figure below was
measured on actual Raven hardware (tinkerglass RAM try, quad VTX on A1 5865 MHz) on 2026-12-12
unless it says otherwise.

## Pipeline

```
DMA ring (IQ8X4, 0x732f0000..0x733a3fff)
  -> CP: quad8_weights + quad8_iq, 1024 samples a job      (mailbox 0x611ff000)
  -> output slots 0..7 (0x611f0000, 8 x 4 KiB, int16 I/Q words; two until 2026-12-23)
  -> AP: quad_iq16_phase (Standard, steady signal: quad_phase_carry) -> FM_S8 block -> USB
  -> goggles: rk_analogd demod_main -> CVBS decoder
```

The AP and the CP overlap: the CP fuses chunk N while the AP takes the phase of chunk N-1.
The stream keeps up only if both stay under the budget.

At High and Full the AP also hands over chunks of the next block before it finishes and sends this
one (`rk_stream_ahead`), so the CP works on during the USB write. The jobs sit in a queue of eight
at 0x611ff200, in the mailbox page. The mailbox itself now only carries ready, request, done and
active. The figures below predate the queue. `host/tests/test_stream_loop.py` runs the loop on a
simulated Sparrow2; on goggles it is still to be measured.

**Budget:** 15.36 MS/s, so 1024 samples arrive every 66.7 us, about **40k cycles** at ~600 MHz
(one 1 ms tick measured about 600k cycles on the AP).

## Root causes found, in order

| # | Symptom | Cause | Fix |
|---|---|---|---|
| 1 | VTX on: DMA pointer stuck at 0 (reject e1), no IQ | our CP loop ran on the stock idle task's stack | the naked entry `rk_cp_idle` sets its own 2 KiB stack (`.stack` in rk_cp_fusion.ld) |
| 2 | CP job ~200k cycles per 1024 samples | the ring sits in CP stock region 6 (shareable, so the M7 does not cache it): one bus read per word | CP regions 13/14 map the ring non-shareable write-through; DCIMVAC over the job's input first |
| 3 | still 167k | the IQ8X4 kernel loads its lane correction from the stack every sample (`ldr r11, [sp]`); the stack sat in non-cacheable RAM | CP region 15: bss + stack page (0x611fe000, 4 KiB) write-back, its lines dropped before first use. **CP job 28k** |
| 4 | blocks arrive, but every one is dropped (st_drops == st_usb_blocks) | rk_analogd: the decoder holds the slot of its line in progress; the empty blocks sent after an overrun piled up behind it until the 48-slot ring was full | an empty block ends the line in progress (feed flush). **First picture, ~3 fps** |
| 5 | AP phase step ~50k per 1024 samples (~49 cycles a sample) | AP stock region 4 maps 0x61000000 (2 MiB) normal non-cacheable, so every output word is a bus read | AP region 14 (free) over the two output slots, write-through, while the cache is on (rk_cache_regions). **AP phase 21.9k: full rate** |

Also: the AP waits for the CP by spinning up to half a tick before it yields (it was 1/10 tick,
and a late job then cost a whole tick of ring). AP wait max went from 912k to 164k cycles.

## Measurements

| Build | CP job (1024) | AP phase (1024) | Overruns | Result |
|---|---|---|---|---|
| own stack, ring + stack uncached | ~200k (max 245k) | - | 118 / 708 jobs | no video |
| ring cached on the CP | 167k (min 167k) | - | 152 / 912 | no video |
| ring + stack cached on the CP | 28k (min 27.9k, max 85.5k) | - | 162 / 20508 | 49 blocks with samples, all dropped |
| + longer AP spin | 28k (max 81k) | - | 191 / 28043 | all blocks dropped (deadlock) |
| + daemon empty-block fix | 28-30k (max 100k) | **50k** (max 292k) | 640 / 92864 | **~3 fps picture** |
| + AP caches the output slots | 28-36k (min 27.8k, max 96k) | **21.9k** (max 267k) | **0 / 356052** | **60 fields/s, hsync 100, no empty blocks, drops or gaps** |

Errors, timeouts and "not ready" stayed 0 in every run. The min ~ last values say the
per-job cost is steady; the maxima are stock interrupts. The DMA ring holds about 6 ms, so
spikes are absorbed as long as the average stays under budget.

## The stock MPU maps (read on the unit with `cp-status`)

CP: MPU_CTRL 3 (no background map), CCR 0x70210 (D-cache on).

| Region | Base | Size | Attributes |
|---|---|---|---|
| 0 | 0x00000000 | 512 KiB | read-only, WT (ITCM: data writes into it reset the radio) |
| 1 | 0x20000000 | 1 MiB | RW, shareable WT |
| 2 | 0x60200000 | 512 KiB | RW, shareable WT |
| 3 | 0x40000000 | 512 MiB | device |
| 4 | 0x61000000 | 2 MiB | RW, shareable WT |
| 5 | 0x71200000 | 1 MiB | RW, shareable WT, SRD 0xe0 |
| 6 | 0x73000000 | 4 MiB | RW, shareable WT (the DMA ring) |
| 8 | 0x62000000 | 1 MiB | read-only, WT |
| 7, 9-15 | | | free (we use 12-15) |

AP: MPU_CTRL 1, CCR 0x40200 with the stream paused (the hook turns the D-cache on for the stream).

| Region | Base | Size | RASR |
|---|---|---|---|
| 0 | 0x00000000 | 512 KiB | 0x06080027 |
| 1 | 0x20000000 | 1 MiB | 0x13080027 |
| 2 | 0x40000000 | 512 MiB | 0x13010039 (device) |
| 3 | 0x52000000 | 2 KiB | 0x13010021 |
| 4 | 0x61000000 | 2 MiB | 0x13080029, normal non-cacheable |
| 5 | 0x70200000 | 1 MiB | 0x13080027 |
| 6 | 0x71200000 | 1 MiB | 0x13080027 |
| 7 | 0x72000000 | 512 KiB | 0x13080025 |
| 8 | 0x733ec000 | 16 KiB | 0x1308001b |
| 9 | 0xe0000000 | 1 MiB | 0x13000027 |
| 10 | 0x73000000 | 512 KiB | 0x13080025 |
| 11 | 0x733c0000 | 512 KiB | 0x13080025 |
| 12 | 0x73000000 | 4 MiB | 0x1308002b (the hook's) |
| 13 | 0x73200000 | | the hook's cached ring/out window while streaming |
| 14, 15 | | | free (14: the CP output slots, ours) |

Note: a Cortex-M7 does not cache shareable normal memory (unless CACR.SIWT is set), so on both
cores "shareable WT" means uncached.

## Grey bands: a DC offset after a gain step

Simulated only (2027-01-02); the goggles run below is still to be done.

In a flight recording (v0.1.15) flat grey bands (median 7 field lines, at most 33) start sharply,
turn into a beat and fade: about 60 a minute, hardly any in strong signal. Where a second, weaker one
follows, it mostly comes 3 or 4 FM blocks later, the distance from a SmartGain step down to the
next step up. The model that gives this picture, with the real weights and the real SmartGain:

1. SmartGain writes the gain registers of the four chips at once (mostly 12 dB down, when a fade ends).
2. The radio's slow DC correction still holds the value of the old gain. It follows about once a
   millisecond; until then a DC offset as strong as the signal is in every chain.
3. That offset is coherent over the chains, so the weights turned to it: grey, then the beat of
   offset against signal. With ideal weights the same offsets give 0 to 35
   bands a minute where the real ones gave 40 to 270.

`quad_offset` (quad.c) finds the offset from the constant envelope of FM, in the 32 probes the
weights use anyway, and `quad8_lanes` takes it out with the bias term the kernel adds already. No
offset found: the same output, bit for bit. Instructions a job (emulated Cortex-M7, not cycles):
30.2k before; 30.7-30.8k now, 1 to 2 jobs in 100 up to 38.6k; 37-38k (at most 42.6k) in the jobs
with an offset, 1 to 4 % of all jobs in the simulation. They come in runs after a step, which the DMA
ring (6 ms) should absorb; check overruns on goggles. The image has to fit 6912 bytes, so
`noise_scale` and `cp_dcache_inv` are calls: some 270 are free. The next to go are the unrolled loops of
`fit` (136 bytes for 0.7 % more instructions a job).

What stays: up to one job (1 line) at the step itself, as the weights are estimated once a job.

On goggles: `record 64` (4 s) while the bands show. Bits 8-15 of a record's info are the block's gain
byte (bit 7: fast gain on, bits 0-6: dB + 64). Bands that start where it drops confirm this; bands
at a constant gain do not.

## Things that did not help or broke

- The two-step idle patch (park `b .`, then the branch): correct by encoding, did not fix #1.
- Writing scratch data into free CP ITCM for a timing test reset the radio (region 0 is read-only).
- Plain Quadversity on main (no CP): 10 MHz refused 0202, 20 MHz refused 6404; with a fixed gain
  the layout passed, but raw IQ8X4 needs ~123 MB/s of USB and the stream fell back.
- VTX off: the bytes are nearly constant (DC only, noise below 1 LSB of the >>4 bytes), so the
  probe refuses (why 11/3+b). The probe needs signal.

## Bench tools

- `cp-status` (daemon command): pauses video and logs the mailbox, the diag counters
  (RK_CP_D_*), the CP's MPU map (dumped by the CP at start to 0x611ff100) and the AP's MPU map,
  as `cp-status:` lines in rk_analogd.log.
- Loader knobs (files in /data/local/tmp): rk_no_cp, rk_cp_nopatch, rk_cp_dump (CP ITCM to
  /dev/raven-analog/cp_itcm.txt).

## Open

- If stock work still eats the margin: profile which stock AP tasks run during analog and pause
  only those that are not part of receiving.
- test_iq8x4_hook_fits_and_profiles_still_build fails on this branch (quad8_copy assertion),
  before and after the CP changes.
- The fusion output itself is not yet compared against Classic on the unit (sync %, noise).
