# Raven Analog for TinkerGlass

Analog mod, made by the same developers as C5VRX

**Install only one analog mod at a time.** Deselect Analog FPV and stop standalone Raven first.
Goggles 3 on firmware 01.00.1600 only. This alpha build is host-tested. Operation on goggles
still needs verification. The digital link is unavailable while analog reception is active.

The `raven-tinkerglass-g3_1600` CI artifact contains `tinkerglass-mod.zip`.
Select **Raven Analog** in Select Aircraft or open **Raven Analog** in the TinkerGlass Mods
console for band search and channels. Manage the mod through TinkerGlass.

The mod shares Raven's G3 receiver and UI sources. TinkerGlass supplies the loader, menu
and display services. The package excludes the standalone background, sounds, boot files,
uninstaller and runtime. It uses mod-specific data and run directories. The planner rejects
`analog` alongside Raven. Startup also checks for an active standalone session, other mod IDs
containing `analog` and forks with a matching receiver executable. A third-party mod with an
unrelated name and different executables may be undetectable.

## Build the external mod

Use Python 3.12 with `ziglang`, Android NDK r27c, Node 24 and pnpm 12.23.0.
From the Raven repository root, prepare a dedicated unmodified SDK checkout once.

```sh
git clone https://github.com/tinkerglass-org/tinkerglass.git build/tg-sdk
git -C build/tg-sdk checkout 27ce5cb5b4efb7c64e112eaace8b85d094d12366
pnpm --dir build/tg-sdk install --frozen-lockfile --ignore-scripts
```

With `ANDROID_NDK_HOME` set, build and run the offline planner checks.

```sh
cd host
python -m raven_analog.tg_mod --sdk ../build/tg-sdk
node tests/check_tg_mod.mjs ../build/tg-sdk ../build/tinkerglass/tinkerglass-mod.zip
```

The [SDK packer](https://github.com/tinkerglass-org/tinkerglass/blob/27ce5cb5b4efb7c64e112eaace8b85d094d12366/docs/mods.md)
builds a schema 3 archive from the same source tree that is synced to the
[mod repository](https://github.com/raven-analog/tinkerglass-mod-raven). Add
`--export ../build/mod-source` to the Python command to save that tree in an empty directory.
The G3 firmware images are built from this checkout. `SOURCE.json` records the source commit.

The independent marketplace version in [MOD_VERSION](MOD_VERSION) uses plain SemVer.
Raven 0.1.9.2 ships the initial mod build 0.1.92. Bump MOD_VERSION before a new mod release.
The mod repository checks for new stable Raven releases and can also import a branch manually.
It publishes only on a matching mod tag. Standalone G3 and N3 keep their own release workflow.

## Legacy try-out route

Used by `python -m raven_analog.tryout` (guide: [docs/TRY-ON-TINKERGLASS.md](../docs/TRY-ON-TINKERGLASS.md)).

| File | What |
|---|---|
| `UPSTREAM` | the tinkerglass repository and the commit the patch applies to |
| `core.patch` | our changes to tinkerglass core: `tg_ui_present_video` / `tg_ui_key_or_fd` for the viewer, and the display lease blending DJI's GUI with global alpha 0 so VIDEO0 shows under it |
| `twotoz_analog/` | the mod shell: menu entries, channel list, VIDEO0 viewer, on-goggle Sparrow2 loader, stock recovery |

`tryout get` clones upstream tinkerglass at `UPSTREAM`, applies `core.patch`. `tryout sync` copies
`twotoz_analog/` into `mods/twotoz_analog`, adds the receiver from this repository (`device/`,
`s2/`, `third_party/opendji/sdr/fm_cvbs_demod.h`) and builds the Sparrow2 hook into its `assets/`.

To move to a newer tinkerglass: check out the new commit, apply `core.patch` (fix it where it no
longer applies), test on the goggles, then write the new commit into `UPSTREAM` and regenerate the
patch with `git diff --binary <commit> -- device host > core.patch`.

Applied, this is a modified version of tinkerglass (AGPL-3.0-or-later); see `../NOTICE`.
