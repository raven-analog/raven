"""Build the separate Raven Analog mod with an unmodified TinkerGlass SDK."""
# SPDX-License-Identifier: AGPL-3.0-or-later
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from .standalone import REPO, build_version, image_names, prepare_mod, validate_viewer

PROFILE = "g3_1600"
WARNING = "Install only one analog mod at a time."


def mod_version(version: str) -> str:
    """Map Raven's four numeric components to a TinkerGlass SemVer."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?(-[\w.-]+)?", version)
    if not match:
        raise ValueError(f"unsupported Raven version: {version}")
    major, minor, patch, revision, suffix = match.groups()
    base = f"{int(major)}.{int(minor)}.{int(patch)}"
    if revision:
        base += f"-raven.{int(revision)}"
    return base + (suffix or "")


def manifest(source: str) -> dict:
    """Adapt only the external mod. Standalone and legacy tryout keep schema 2."""
    m = json.loads(source)
    m.pop("firmware")
    version = build_version(m["version"])
    m.update(
        schema=3, sdk="^1.1.0", platforms={"zv902": "1.0.1600"},
        name="Raven Analog", version=mod_version(version), maturity="alpha",
        summary="Analog mod, made by the same developers as C5VRX",
        description=f"{WARNING} Deselect Analog FPV and stop standalone Raven first. "
                    "Select Raven Analog in Select Aircraft to use the 5.8 GHz receiver. "
                    f"Raven {version} for Goggles 3 firmware 01.00.1600 only.",
        requires={"core.menu": "^1.1.0", "core.display": "^1.1.0"},
        conflicts={"analog": "*"}, default=False,
    )
    m["capabilities"] = [
        WARNING,
        "Uses the goggles' radio for analog video. The digital link is unavailable while analog is active.",
        "Adds Raven Analog to Select Aircraft and uses VIDEO0 under the DJI menus.",
        "Restores digital reception on exit and supports native recording.",
    ]
    # Keep one entry point. Every tune or scan goes through the guarded channels UI.
    m["menu"] = [next(row for row in m["menu"] if row["run"] == "analog_channels" and not row["args"])]
    m["menu"][0].update(subtitle=WARNING, kind="app")
    for unit in (m["build"]["preload"], *m["build"]["bins"].values()):
        unit.setdefault("cflags", []).append("-DRAVEN_TG_MOD")
    return m


def check_archive(archive: Path, expected: dict) -> None:
    root = "mods/twotoz_analog/"
    assets = {"NOTICE", "tile.rgba", "icon.rgba", "raven_logo.rgba", *image_names(PROFILE)}
    files = {root + "assets/" + name for name in assets}
    files.update(root + name for name in ("twotoz_analog.so", "bin/analog_view",
                                         "bin/analog_channels", "bin/rk_analogd"))
    with zipfile.ZipFile(archive) as z:
        meta = json.loads(z.read("release.json"))
        if meta["manifest"] != expected:
            raise ValueError("unexpected TinkerGlass manifest")
        if sorted(z.namelist()) != sorted(["release.json", *("files/" + f for f in files)]):
            raise ValueError("unexpected TinkerGlass payload")
        if {entry["path"] for entry in meta["files"]} != files:
            raise ValueError("incorrect TinkerGlass file list")
        binaries = [z.read("files/" + name) for name in files if "/assets/" not in name]
        forbidden = (b"Uninstall Raven", b"Back to stock till next reboot", b"raven_background.jpg",
                     b"/vendor/raven/", b"/dev/raven-analog", b"raven-splash", b"core.sounds", b"core.background")
        if any(marker in binary for binary in binaries for marker in forbidden):
            raise ValueError("standalone feature in TinkerGlass payload")
        if b"Raven Analog" not in z.read("files/" + root + "twotoz_analog.so"):
            raise ValueError("missing Raven Analog menu")
        validate_viewer(z.read("files/" + root + "bin/analog_view"), PROFILE)


def pack(sdk: Path, out: Path) -> Path:
    cli = sdk / "host/cli/src/main.ts"
    if not cli.is_file():
        raise ValueError(f"TinkerGlass checkout missing in {sdk}")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as work:
        mod = prepare_mod(Path(work), PROFILE)
        path = mod / "mod.json"
        m = manifest(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(m, indent=2), encoding="utf-8")
        subprocess.run(["node", str(cli), "dev", "pack", f"--dir={mod}"], cwd=sdk, check=True)
        archive = sdk / "out/tinkerglass-mod.zip"
        check_archive(archive, m)
        return Path(shutil.copy2(archive, out))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=REPO / "build/tinkerglass")
    args = parser.parse_args()
    print(pack(args.sdk.resolve(), args.out.resolve()))
