# UI/UX plan: in-view quick menu, channels, scan, top bar, RAVEN look

Status: U4 (receiver page, Diagnostics, About; the menu entries open the same RAVEN menu) built and run on our goggles 2026-12-12, see [U4 notes](#u4-notes). U3 (scan screen, channel grid, Best signal from a fresh scan with a video check) built and run on our goggles 2026-12-12, see [U3 notes](#u3-notes). U2 (RAVEN top bar, quieter No video) built and run 2026-12-12, owner: "Looks good", see [U2 notes](#u2-notes). U1 (5D quick menu in the live view) built and run on our goggles 2026-12-11, owner: "Looks good", see [U1 notes](#u1-notes). U0 (look) built 2026-12-11: `mod/ui/raven_ui.{c,h}`, `mod/assets/raven_logo.rgba`, PC preview `python -m raven_analog.uipreview`, mockups in [docs/ui/raven/](ui/raven/README.md), waiting for the owner's review. Nothing on the goggles yet. Written 2026-12-11. The receiver work (S2 headroom, Quadversity)
is paused while this goes first; see "Receiver work parked" at the end.

## 1. Where we are

What a pilot sees and does today:

| Today | Problem |
|---|---|
| Analog starts from DJI's Select Aircraft menu, and **Band Search & Channels** is a second entry in DJI's menu (`analog_channels`, a popup list) | To change channel you leave the picture, open a menu outside the view, and come back. No way to change channel while watching. |
| In the view, **5D press toggles colour bars** (`analog_view.c` key loop); BACK leaves analog | The main button does a test feature; nothing useful under the thumb. |
| The top bar (channel, MHz, dBm, antenna, NTSC/PAL, BEST, scanner panel, NO VIDEO) is drawn by `s2/rk_osd.h`: a 5x7 upper-case block font into a 640x360 raster scaled onto VIDEO0, Raven teal | Blocky, low resolution, no hierarchy, can't be switched off, doesn't match DJI's UI or the RAVEN look. |
| The channel list is one long text list: settings rows (search, band filter, "Race SH+DC", demod, standard/scope) mixed with channel rows, hint line "OK tune/select · L/R options · BACK close" | Developer menu, not a pilot menu. Jargon (SH+DC, scope), no signal bars, best channel not obvious. |
| Scan shows "Scanning... N s" text, then rows with numbers | No sense of what's strong; you read numbers. |
| Receiver Status is a page of counters | Useful for us, noise for pilots. |

What we already have to build on:
- `tg_ui` (tinkerglass `device/lib/ui`, with our `core.patch`): real fonts (Atkinson Hyperlegible: title, strong, body, small), rounded rects, outlines, lists, a popup card, and `tg_ui_osd_commit` (an overlay canvas blended over video, converted once per change).
- The daemon: `set-mode analog band X ch N freq F`, `search common|all no-tune`, `scan-results.txt` (per channel: dBm, RMS, hit), `analog.status` (signal, sync, fields, gain, standard). The OSD state already carries `scan_dbm[]`, best channel and lock.
- The fast VIDEO0 present path (`video0_beam.h`, 57–61 fields/s) that composes the OSD per row while scaling. That speed must stay.

## 2. Goal

A pilot stays in the picture. **Press 5D**: a quick menu slides in over the video. From there they can:
- switch channel;
- scan and see which channel is strongest;
- jump to the best channel;
- turn the top bar on or off;
- reach the few receiver settings that matter.

The look is RAVEN (#27): it should feel built in, not bolted on.

## 3. The quick menu (5D press in the view)

### Controls in the view (menu closed)
| Button | Action |
|---|---|
| 5D press | open the quick menu |
| 5D left / right | previous / next channel in the current band, with a short toast "R4 · 5769 MHz" (proposal, see open questions) |
| 5D up / down | nothing for now (reserved; DJI uses up/down for other things in some views) |
| BACK | close the menu if open; otherwise a small "Leave analog? OK = yes" confirm instead of leaving straight away |

### Menu layout (one card on the right third, video stays visible on the left)

```
 ┌──────────────────────────────┐
 │ RAVEN  Analog G3        R5 ● │   header: logo, current channel, lock dot
 │──────────────────────────────│
 │ Channel        ‹  R5 5806  › │   L/R steps channel, OK opens the channel grid
 │ Band           ‹    Race   › │   A B E F R L H, shown by name (Race, Fatshark...)
 │ Scan                  ▸      │   OK = scan screen
 │ Best signal    R5  ▮▮▮▮▯  ▸  │   OK = tune to the strongest from the last scan
 │ Top bar        ‹  Auto     › │   On / Auto (shows 3 s after a change) / Off
 │ Receiver              ▸      │   sub page: video standard, RF assist, demod
 │ Exit to digital       ▸      │
 │──────────────────────────────│
 │ OK select  ‹ › change  BACK  │   hint line
 └──────────────────────────────┘
```

- Opening the menu never stops the video. A row that changes the channel tunes at once (live preview), and the header follows.
- The menu closes after 8 s of no input, or on BACK.
- Changes save to `analog.conf` straight away, as today.

### Channel grid (OK on "Channel")
A grid with bands as rows (A B E F R L H) and channels 1–8 as columns, each cell showing the frequency. Cells are tinted by the last scan's signal: strong is bright, weak is dim, never scanned is outlined. The cursor moves with 5D; OK tunes and closes. The current channel is ringed.

### Scan screen
- **While scanning:** a live bar chart builds left to right over the band, one bar per channel, with a progress line ("Scanning common bands · 3 s"). BACK cancels.
- **When done:** a sorted list, top 8 strongest, with signal bars and a "video" tag where sync was found. The first row is selected; OK tunes it. Left/right switches between "sorted" and "by band".
- "Common" vs "All bands" becomes a choice on this screen, not a cryptic row in the main list.
- Scan pauses the picture (the receiver can only listen to one channel); show the last frame dimmed behind the scan card, not black.

### Receiver page (rare settings, plain words)
| Today | New label |
|---|---|
| Race SH+DC (`rf_assist`) | always on since v0.1.02 (the **RF mode** Race/Stock row was removed) |
| std auto/ntsc/pal | **Video standard**: Auto / NTSC / PAL |
| Demod Classic/Quadversity | **Antennas**: Single (Classic) / Fusion (Quadversity), with "experimental" and greyed out while the hook refuses it |
| Receiver Status counters | **Diagnostics** sub page (developer, last row); colour bars move here too |

## 4. Top bar

- **Content, left to right:** channel ("R5"), frequency, signal bars (from `signal_db`) with a lock dot, video standard, and REC while DVR runs. Antenna and BEST move out of the bar (BEST lives in the menu).
- **Modes:** On / Auto / Off, saved as `topbar=` in `analog.conf`. Auto shows the bar for 3 s after a channel change, a lock change or opening the menu, then fades out.
- **NO VIDEO** stays as a centred message, independent of the bar setting, but quieter: small text plus the channel, not a big block.
- Drawn with `tg_ui` fonts at full screen resolution, not the 5x7 font.

## 5. RAVEN look (from #27)

- **Identity:** wordmark RAVEN with red "RA" and near-black "VEN", "Analog G3" descriptor. Flat colours, no gradients. Not DJI, and nothing suggests DJI affiliation (keep the disclaimer in About).
- **Palette (to confirm against the supplied artwork):**
  - near-black card `#121417`, about 88 % opaque over video;
  - text white `#FFFFFF`, secondary `#9AA3AB`;
  - accent RAVEN red, from the artwork (placeholder `#E1251B`), used sparingly: selection bar, lock dot, the "RA";
  - warning amber, error red.
- **Type:** Atkinson Hyperlegible (already in tinkerglass): strong for values, body for labels, small for hints.
- **Components** (build once, use everywhere):
  - card;
  - list row: label + value + chevron, or ‹ value ›;
  - selected row: red bar at the left edge plus a lighter fill;
  - signal bars: 5 steps;
  - toast pill;
  - grid cell;
  - hint line.
- **Motion:** none or minimal (instant open, 3 s fade for Auto top bar). The goggles' frame budget goes to video.
- **Naming in the UI (owner decision 2026-12-11): use RAVEN now.** "RAVEN" with "Analog G3" in the menu header, the Select Aircraft entry and the start/stop messages. Package id `twotoz_analog`, paths, the daemon and the repository stay as they are (#27: no breaking renames). About links to the source repository and its [third-party notices](../NOTICE).

## 6. How to build it (architecture)

1. **One UI module, two hosts.** `mod/ui/raven_ui.{c,h}` holds the components, the menu state machine, the channel grid, scan screen and top bar. Both `analog_view` (in-view quick menu) and `analog_channels` (the DJI-menu entry, kept as a way in when analog isn't running) call it, so there is one menu, not two.
2. **Drawing over the fast video path.** The quick menu and top bar are drawn with `tg_ui` calls into the canvas. On change only, the canvas is converted to a sparse per-row overlay (like today's `rk_osd_raster`, but full colour with alpha) that `video0_beam.h` already applies row by row while scaling. Nothing per frame except the existing compose, so 57–61 fields/s must hold. If that costs too much, fall back to `tg_ui_osd_commit` on the `tg_ui_present_video` path; measure both.
3. **Data in:** `analog.status` (signal, sync, standard, fields), `scan-results.txt`, `analog.conf`. **Commands out:** `analog.cmd` (publish by rename, as now). No daemon change is needed for the first phases; the daemon's own OSD drawing (`rk_osd_state`) stays for the standalone path and is retired from the mod's view once the new bar works.
4. **Keys:** `rk_ui_key_or_fd` already wakes on frames and keys in the view loop. The menu is a state on top of that loop, so video keeps flowing while it is open.
5. **Fast iteration without goggles:** a PC preview tool (`host/raven_analog/uipreview.py` plus a small C harness built for the PC with the same `raven_ui.c` and a canned `analog.status`/scan file) that writes PNGs of each screen over a sample video frame. Screens get reviewed as images in the PR before they go on the goggles.

## 7. Phases (each its own PR, each tested on the goggles)

| Phase | What | Done when |
|---|---|---|
| **U0 Look** | RAVEN tokens and components; PC preview tool; mockup PNGs of menu, grid, scan, top bar | Owner approves the PNGs |
| **U1 Quick menu** | 5D opens the menu in the view; Channel ‹ ›, Band ‹ ›, Exit; live tune; BACK closes; colour bars moved to Diagnostics | On the goggles: open/close and channel change while video plays at ≥ 57 fields/s |
| **U2 Top bar** | New bar, On/Auto/Off saved in `analog.conf`; quieter NO VIDEO; old 5x7 OSD off in the mod view | Bar readable in flight, toggles persist across restarts |
| **U3 Scan + best** | Scan screen (live bars, sorted result, tune on OK), Best signal row, channel grid tinted by scan | Scan → best → tune in three presses |
| **U4 Receiver page** | Plain-word settings, Diagnostics sub page; `analog_channels` uses the same module | Old long list gone; DJI-menu entry opens the same menu |
| **U5 Polish** | 5D left/right zap (if wanted), leave-analog confirm, toasts, timings | Owner sign-off after a flying session |

## 8. Open questions for the owner

1. ~~**#27 approval:** RAVEN now or later?~~ **Decided 2026-12-11: RAVEN now** (section 5).
2. **5D left/right in the view:** quick channel zap (fast, but easy to bump in flight), or nothing (only through the menu)?
3. **BACK in the view:** confirm before leaving analog, or leave at once as now?
4. **Top bar default:** On, or Auto?
5. **Menu side:** right third (video visible) or centred card?

## 9. Receiver work parked (pick up later)

Measured 2026-12-11 (PR #57):
- **S2 time:** demod 54 %, polling ~31 %, idle ~2 %.
- **Next for S2 headroom:** a blocking DMA wait instead of polling.
- **Quadversity is blocked twice:**
  - the hook's `quad8_layout_matches` rejects a weak antenna; it should judge per antenna;
  - Fusion needs about 4x Classic's demod time.
- **Daemon:** a lower, uneven block rate on noise (407–485 blocks/s), not explained yet.

## U1 notes

Built 2026-12-11 (`mod/view_menu.h`, `mod/ui/raven_overlay.h`, changes in `analog_view.c` and
`video0_plane.h`). What it does:

- **5D press** in the view opens the RAVEN card; **BACK** closes it; it closes by itself after 15 s.
- **Channel ‹ ›** and **Band ‹ ›** tune at once (the receiver keeps running) and save
  `analog.conf`; channels outside 5470-5969 MHz are skipped. **Best signal** tunes to the
  strongest channel of the last scan (`scan-results.txt`, from Band Search). **Top bar**
  Off / Auto / On hides or shows the old receiver OSD (Auto: while there is no lock and 4 s after
  a change; the new top bar is U2). **Exit to digital** stops analog and restores stock.
  **Scan** and **Receiver** show "Soon" (U3, U4).
- **Goggles menu** (new row; removed again in v0.1.02, it did not help in practice): DJI's UI stays in front of VIDEO0, so while analog runs the 5D
  press belongs to RAVEN. This row hands the next 5D press back to DJI's menu, until that menu
  has been opened and closed (`display/ui_busy`) or 8 s pass.

How:

- Buttons: the lease line claims `keys=28` (OK) while the card is closed and all six while it
  is open; core.display keeps claimed keys from DJI's UI while that UI is not busy. The viewer
  reads `gpio_keys` and `omc_keys` itself, found **by name**: the contract's `event3` for the
  joystick is only right after a boot (we saw `event1` after a tinkerglass session switch, which
  also breaks `tg_ui` key reading in `analog_channels` until the next renumbering).
- Drawing: raven_ui on an off-screen rk_ui canvas (the UI library's draw code and fonts),
  converted to premultiplied NV12 in 16-byte blocks (flat blocks are one word, the rest packed in
  a pool), blended in `v0_scale_nv12_rows` row by row. The card is now fully opaque (was 94 %), so
  most blocks are a plain NEON store. Drawing + converting (~35 ms) runs on a menu thread into
  the overlay the present is not reading (hazard pointer `v0_menu_reading`).
- `<ipc>/no_menu` turns the menu off; the headless launcher builds with `-DRK_NO_RAVEN_MENU`.

Measured on our goggles (RAM try, Classic R5, quad off, buttons injected with `sendevent`):

| | presented / s | present (scale) avg |
|---|---|---|
| menu closed | 60-61 | 1.5 ms |
| menu open | 60-62 | 3.4-3.8 ms |
| 4 channel steps in 1.5 s | 58 | 3.6 ms |

Since then 960 Detail made the picture itself dearer, and the open menu with it. From v0.1.14 (A53
issue cycles of the ARM code in an emulator, 960 Detail; not measured on goggles):

| million cycles | before | v0.1.14 | v0.1.15 |
|---|---|---|---|
| a field, menu closed (4:3) | 5.0 | 5.0 | 4.8 |
| a field, menu open (4:3) | 6.6 | 5.1 | 5.1 |
| a field, menu open (16:9; closed 4.9) | 6.9 | 6.0 | 6.0 |
| drawing menu and bar again | 22 | 14 | 14 |
| one step up or down, main menu | 18 | 11 | 2.3 |
| one step up or down, Experimental | | 14 | 5.1-5.7 |

- Picture that lies behind the opaque card up to its right edge (4:3) is not scaled any more
  (`raven_ovl_shown`), and colour rows under the menu share their work as the others do.
- A new signal strength or frame rate, up to twice a second, drew the whole menu again although only
  the bar shows them. Now it draws the bar.
- A step up or down draws the two rows that change, and the hint below them when that changes
  (`raven_draw_moved`, v0.1.15). A changed value still draws the whole page.
- PhaseLock painted the black bars beside a 4:3 picture again with every field. They now stay, and
  neither PhaseLock nor JIT writes them back to memory again.

Channel and band steps retuned live (5806 -> 5843 -> 5547 -> 5473, 5806 -> 5658 -> 5806), 60
fields/s throughout; Exit to digital stopped the receiver and restored the O4 cards; the
Goggles-menu hand-off opened DJI's menu and gave the button back after BACK. Not yet checked:
how the card looks on the goggles (owner), Best signal with a real scan.

## U2 notes

Built 2026-12-12 (`mod/view_menu.h`, `mod/ui/raven_ui.c`, `mod/analog_conf.h`, one line in
`analog_view.c`). What it does:

- **New top bar** in the view: channel, MHz, signal bars + dBm, lock dot ("VIDEO" / "NO VIDEO")
  and NTSC/PAL, drawn with the UI fonts at full resolution. The old 5x7 receiver OSD is off
  whenever the RAVEN overlay runs (it stays for a view without fonts or buttons, and in the
  headless launcher). REC is left to DJI's own record indicator.
- **On / Auto / Off** from the quick menu, saved as `topbar=on|auto|off` in `analog.conf`
  (default On; no `topbar=` line = On). Auto: 3 s after a channel change, a lock change or the
  menu closing, and while the menu is open.
- **No video**: a small see-through card in the lower third ("No video", channel and MHz) after
  1 s without a lock, whatever the bar setting.
- Fed from the daemon's OSD state (the same seqlock the old OSD used), so the bar follows the
  tuned channel and lock at once; `analog.status` is only read when that state is missing.
- One overlay for bar, card and menu (rows of all three merged). Signal-only changes redraw at
  most every 500 ms; nothing to show removes the overlay.

Measured on our goggles (RAM try, Classic R5, quad on, buttons injected with `sendevent`):

| | presented / s | present (scale) avg |
|---|---|---|
| bar hidden (Off, or Auto after 3 s) | 58-61 | 0.85-0.9 ms |
| bar on | 60 | 1.5-1.8 ms |
| bar + No video card | 60-61 | 1.5-1.9 ms |

Auto hid the bar 3 s after the menu closed; tuning two bands away (5885 MHz) showed bar and card
while there was no lock; Off survived stopping and starting analog. (The try-out tool's `start`
used to rewrite `analog.conf` without unknown keys and dropped `topbar=`; fixed in PR #56.) Not
yet checked: how the bar reads on the goggles and in flight (owner).

## U3 notes

Built 2026-12-12 (`mod/view_menu.h`, `mod/ui/raven_ui.c`, daemon `device/rk_analogd.c`). What it
does:

- **Scan** row (OK): the scan screen. While it runs, every channel of the range sits at its
  frequency on a spectrum and gets a bar once measured, with a progress line and "Strongest so
  far"; BACK cancels (the last full result stays and the receiver goes back to its channel). When
  done: the 8 strongest frequencies (one row per frequency, a red **VTX** tag where the daemon's
  power scan marks a carrier well above the noise); OK tunes the selected row and closes the menu;
  ‹ › switches common / all bands (saved as `scan_all=`) and scans again.
- **Channel** row (OK): the channel grid, cells tinted by the last scan, cursor on the current
  channel; OK tunes and closes the menu (channels outside 5470-5969 MHz can't be picked).
- **Best signal** uses the fresh result.
- The daemon writes `<ipc>/scan-progress.txt` (the result rows so far under `# progress=d/t`)
  after each channel and stops at `<ipc>/scan.cancel` (the sender removes an old one first).
  Because the view presents only on a new canvas, the daemon republishes the last picture,
  dimmed once, while the stream is stopped for the scan; the scan card sits over it.

Measured on our goggles (RAM try, Classic R5, buttons injected with `sendevent`): a common-band
scan is 39 channels in ~5 s; the screen updates per channel (~7 presents/s during the scan, 60
again after); cancel stopped at 17/39 with the result kept; OK on a result row and in the grid
tuned (5785, 5866 MHz) and saved `analog.conf`.

### Video check (sync), 2026-12-12

The power scan alone is not enough: with the quad off it ranked noise (a different top channel
every scan), and with the quad close it put the quad's neighbours above 5806. So after the power
scan the daemon checks the 5 strongest carriers for video (`device/rk_sync_probe.h`): tune, one
4 ms raw capture of two antennas (`CMD_IQ_CAPTURE`, 16-bit I/Q), FM-demodulate, and look for the
line rhythm (correlation at one line, 63.5-64 us, minus the highest correlation at 0.6-0.85 of
a line). `score_pm` >= 250 = video: the row's `hit` becomes 2 (1 = carrier only) and gets the red
**VIDEO** tag; video rows sort first and Best signal takes them first. Among video channels
within 3 MHz of each other (one transmitter shows on all of them), Best keeps the tuned channel,
else R, else F. Scores per candidate in `<ipc>/scan-sync.txt`; the screen shows "Checking for
video · n of 5".

- PC (`tests/test_sync_probe.py`, synthetic FM video): NTSC/PAL 640, weak (6 dB SNR) 610, noise
  -18, a bare carrier -8.
- Goggles, quad on (R5): 5805 / 5806 / 5809 / 5800 scored 955 / 951 / 479 / 389 (all the quad,
  within 6 MHz), a carrier at 5760 -13, noise at 5645 4. Tuned away to 5885, scanned, Best signal
  went to R5 5806. Not yet run with the quad off on the new build (the PC test covers noise).

## U4 notes

Built 2026-12-12 (branch `ui-u4-receiver`, stacked on `ui-u3-scan`).

- **One menu, two hosts.** The menu logic (model, screens, keys, scan, receiver settings) moved
  from `mod/view_menu.h` into `mod/raven_menu.h`. `view_menu.h` keeps what only the live view
  needs (off-screen canvas, input devices, GUI lease, overlay thread). `analog_channels` (Band
  Search & Channels, Scan Now, Receiver Status and the Select Aircraft entry's search) now draws
  the same RAVEN screens in its popup instead of the old long list (251 lines, was ~600).
  Hooks: `VM_LEASE_KEYS`, `VM_BEFORE_SCAN` (the popup starts a scan-only receiver and waits for it
  when analog is not running), `VM_AFTER_TUNE` (a channel picked from the popup starts analog when
  it closes). In the popup "Goggles menu" is off, and "Exit to digital" only while analog runs.
  Scan Now opens straight on the scan, Receiver Status straight on Diagnostics.
- **Receiver page:** (RF mode Race/Stock removed in v0.1.02: always Race) Video standard
  Auto/NTSC/PAL (`set-std`), Antennas (Single; Fusion greyed while the hook refuses
  Quadversity), Diagnostics, About. ‹ › changes, saved in `analog.conf`.
- **Diagnostics:** 10 plain rows from `analog.status`, refreshed every second; the menu does not
  idle-close on it. Replaces the old Receiver Status counter page.
- **About** shows the version, licence, source link, OpenDJI credit and DJI disclaimer. Full
  third-party credits are in [NOTICE](../NOTICE).
- **Goggles (RAM try, R5):** RF Stock/Race and NTSC/Auto reach the daemon (`search_hold`,
  `dc_slow`, `standard` follow) and `analog.conf`; Diagnostics stays open past the 15 s idle
  close; 60-61 presented/s with any page open (scale ~2.7 ms; 0.9 ms closed). Popup: Receiver
  Status → Diagnostics → BACK → receiver page → BACK → menu; Band ‹ › retunes the running
  receiver and saves; Scan Now scans 51 channels with the video check and OK tunes the top row.
- **Seen, not fixed:** in the popup run the quad was weak or off (R5 ~-77 dBm in the scan, the
  strongest carrier 5621 MHz at -43 dBm, likely Wi-Fi); the video check scored R5 0 there, so it
  found no video. Whether the check misses weak real video (~-75 dBm) is open: redo with the quad
  on at a known distance.
- Not moved yet: the colour bars (§3 table) are still only in `analog_view`.
