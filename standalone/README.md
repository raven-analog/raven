# Raven standalone runtime

Raven on DJI Goggles 3 (fw 01.00.1600) **without tinkerglass**: the receiver with its own small
runtime, installed by the web flasher (`raven-analog/raven-webflasher`). Select **ANALOG** in
Select Aircraft. Press the 5D button for the Raven menu.

Evidence level: `source-code verified` and `host-tested` (the package builds with the NDK, the
index and launch table are checked in `host/tests/test_standalone.py`). **Not yet verified on
actual Raven hardware.**

## Session controls

Raven remembers the last channel with video lock and saves receiver and display preferences.
In analog, choose **Exit digital**, select **Exit digital** again and press OK to confirm.
Cancel or Back returns to the analog menu.

In the digital UI, **More > Back to stock till next reboot** ends the current Raven session.
Automatic startup resumes at the next boot if previously enabled.

On an installed G3, **More > Uninstall Raven** asks for confirmation with Cancel selected.
Back or a 30-second timeout cancels. Removal uses the existing `tgd uninstall` command and
keeps channels and settings. A RAM trial cannot remove the underlying installation.
Use the web flasher on N3 or if the G3 preflight refuses removal.

## Supported setups

The standalone flasher is for stock goggles. TinkerGlass users can build the separate
[Raven Analog mod](../tinkerglass/README.md). The flasher refuses to install when it
finds tinkerglass, a running natartos, a library preloaded into `dji_glasses` that isn't Raven's, a
program running from writable storage, or a saved boot command that isn't Raven's; `tgd arm` itself
never overwrites a foreign boot command.

**Firmware:** stock 01.00.1600 only. Don't upgrade or downgrade the DJI firmware while Raven is
installed: `tgd boot` sees the changed build and starts the stock UI instead of Raven (logged as
`skipped: firmware build changed since install`). Remove Raven before changing firmware.

## What it is

`runtime/` is a cut-down copy of tinkerglass (commit `8c953eb`, with Raven's
`tinkerglass/core.patch`), credited in [NOTICE](NOTICE):

| Part | From tinkerglass | Kept for Raven |
|---|---|---|
| `tgd` | `device/runtime/tgd` | install (`commit`, `--ram`), `finalize`, `rollback`, `uninstall`, `leave-ram`, `start`/`stop`, `status`, `log`, boot start (`arm`/`disarm`, the boot gates, BACK bypass, attempt ladder), kill switch (`safe`). Gone: hub and control-link processes, USB mode, `config`, `power`, battery |
| loader | `device/runtime/loader` | unchanged |
| `core.display` | `device/core/display` | unchanged (the GUI lease VIDEO0 needs, popups, key filter) |
| `core.menu` | `device/core/menu` | **launch-only**: starts the mod's apps on `run/menu/launch.req`; the analog module provides the native More action |
| `core.background` | `mods/background` | **one picture**: serves RAVEN's home screen background (`core/assets/raven_background.jpg`) in place of DJI's `background_disconnect.jpg` by interposing `open`/`openat`/`stat` in `dji_glasses`; `/system` untouched, DJI's picture when the file is missing. No presets, settings, upload or live reload |
| `splash/` (`bin/raven-splash`) | new | **start screen**: while `tgd` swaps the stock UI for RAVEN's (8-10 s with nothing drawn), shows "Starting RAVEN" on DJI's VIDEO0 plane beneath the UI. Started before the stock UI stops, gone shortly after `core.display` writes `run/display/ui_ready` (new) or after 40 s; skipped when VIDEO0 is busy. Picture from `tools/gen_splash.py` |
| `core.sounds` | `mods/sounds` | **one set**: the button clicks (move, select, back) and the connected chime play tinkerglass' **Bubble** set at 50 % through DJI's own `BuzzerManager::playBack`, by interposing `buzzer_play`; warnings, recording and all other sounds stay stock. No choice, volume or preview |
| UI toolkit, SDK | `device/lib/ui`, `device/sdk` | unchanged (`tg_contract.h` generated from `contract/`) |
| `boot.rc` | `device/runtime/boot/boot.rc` | the two services, without the USB mode |

Its own tree, so it never touches a tinkerglass install: `/vendor/raven` (versions, `current`,
`boot.rc`), `/data/raven` (config, data, state, log, run, stage), init services `raven_boot` /
`raven`, trigger property `dji.raven.boot`. The boot hook in `/cache/upgrade_test` is DJI's single
saved-command slot: tgd never overwrites a command that is not its own (tinkerglass' included), so
only one platform can have boot start armed; `tgd arm` says so.

## Build

```
cd host
python -m raven_analog.standalone gen       # contract/*.json -> runtime/sdk/tg_contract.h
python -m raven_analog.standalone build     # needs the Android NDK and `pip install ziglang`
```

Two profiles: `g3_1600` (G3 01.00.1600, the default) and `n3_0900` (N3 01.00.0900, its
only firmware). Pass `--profile`. A profile whose firmware is `supported` or `bringup` in
`contract/firmware.json` is packaged into an installable standalone zip. **G3 is
`supported`; N3 0900 is `bringup`**: both build, with the receiver and the on-goggles loader
(`tinkerglass/twotoz_analog/sparrow_load.h`) both driven from the profile. The two packages
install by different routes, because the N3's SELinux policy is far stricter (see
`docs/N3-PORT.md`):

- **G3** installs a version tree under `/vendor/raven` (`tgd commit`), with boot start.
- **N3** cannot: `/vendor` is not writable for any reachable domain, the staged `tgd` is not
  executable, and there is no runtime SELinux-permissive toggle. So the N3 package installs
  **nothing in `/vendor`** — the flasher runs it as a non-persistent RAM-daemon trial from
  `/data` instead (the `ram` block in the release entry, `ram_descriptor` in
  `host/raven_analog/standalone.py`): it launches `analog_view` straight from `/data` under the
  root ADB shell, which loads the hook, starts `rk_analogd` and draws `VIDEO0`. No `/vendor`
  write, no SELinux toggle, nothing to brick; a power cycle returns the goggles to stock. Boot
  start is unavailable. The N3 bins are built with `-DRK_N3` so their IPC is the writable
  `/data/raven/run` root (`/dev/raven-analog` is read-only there).

Standalone output in `build/`, per profile `<p>` (`g3_1600` or `n3_0900`):

- `raven-<version>-<git>-<p>-standalone.zip`: `index` plus `files/<path>`, an extracted version for
  `tgd commit` (the flasher uploads it as is; the device parses no JSON or zip);
- `raven-<version>-<git>-<p>.json`: the release entry the flasher lists.

CI builds both on every push (artifact `raven-standalone`); `.github/workflows/release.yml`
attaches them to a published GitHub release, which is where the flasher finds them.

## Install, as the flasher does it

### G3 (version tree in `/vendor/raven`)

1. ADB on (DUML enable), SELinux permissive (fw 01.00.1600's known addresses).
2. Checks: firmware 01.00.1600, no tinkerglass (`/vendor/tinkerglass`) or natartos
   (`/vendor/natartos`) and no session of theirs running.
3. `rm -rf /data/raven/stage; mkdir`, push `index` and `files/*` to `/data/raven/stage`.
4. `/data/raven/stage/files/bin/tgd commit /data/raven/stage [--ram]`: hashes checked, written
   next to the running version, `current` swapped, `/vendor` read-only again (RAM: a tmpfs over
   `/vendor/raven`, gone after a restart).
5. `runcon u:r:dji_services:s0 /vendor/raven/current/bin/tgd start --detach`, then `tgd status`
   until `healthy=1` (35 s); `finalize` (or `rollback`), and `tgd arm` for start at power-on.

Uninstall: `/vendor/raven/current/bin/tgd uninstall` (`--purge` also removes channel settings).

Recovery is tinkerglass': hold BACK while powering on (one stock boot), two starts that never get
healthy pause boot start, and a firmware update stops it.

### N3 (RAM-daemon trial from `/data`, no `/vendor`)

Everything runs under the root ADB shell (`u:r:su:s0`); SELinux is never toggled.

1. ADB on, check the firmware (01.00.0900) and that no RAM trial of ours is already running.
2. Stage the `ram` block's `push` paths from the package (`mods/twotoz_analog/`, `lib/ui/`) onto
   `/data/raven/ram`; `mkdir -p /data/raven/run`.
3. `chmod 755` the staged `analog_view` and `rk_analogd`; launch
   `TG_UI_FONTS=/data/raven/ram/lib/ui setsid /data/raven/ram/mods/twotoz_analog/bin/analog_view …`
   detached. It loads the hook, starts `rk_analogd` and draws `VIDEO0`; its own 5D UI drives
   scan/channel.
4. Watch the receiver come up through its IPC (`/data/raven/run/raven-analog/analog.status`).

Uninstall / leave RAM: `analog_view stop` (stock digital restored), kill the processes, then
`rm -rf /data/raven`. A power cycle alone also returns the goggles to fully stock.
