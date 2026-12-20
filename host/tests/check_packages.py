# SPDX-License-Identifier: AGPL-3.0-or-later
"""CI integration check. Run with the Android NDK and the receiver toolchain.

Builds the receiver for both release profiles (G3 01.00.1600 and N3 01.00.0900) and checks their
images are distinct, then packages every profile whose firmware is packaged (`supported` or
`bringup`) in contract/firmware.json into an installable standalone zip. Both the G3 (ported) and
the N3 (bring-up, boot-start off) package build here."""
import hashlib
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import standalone as sa  # noqa: E402

PROFILES = ("g3_1600", "n3_0900")


def verify_package(out: Path, profile: str, images: dict) -> None:
    """Build the package and compare its shipped receiver bytes to the isolated check build."""
    pkg = sa.build(out, profile=profile)
    entry = json.loads(pkg.entry.read_text(encoding="utf-8"))
    assert pkg.zip.name == entry["id"] + "-standalone.zip"
    assert pkg.entry.stem == entry["id"] and entry["id"].endswith(f"-{profile}")
    assert sa.target(profile).items() <= entry.items()
    assert hashlib.sha256(pkg.zip.read_bytes()).hexdigest() == entry["standalone"]["sha256"]
    root = f"files/{sa.mod_root(sa.MOD)}"
    with zipfile.ZipFile(pkg.zip) as archive:
        binaries = sorted(p for p in archive.namelist() if p.endswith(".bin"))
        assert binaries == sorted(f"{root}/assets/{name}" for name in images)
        for path in binaries:
            assert hashlib.sha256(archive.read(path)).hexdigest() == images[Path(path).name]["sha256"]
        viewer = archive.read(f"{root}/bin/analog_view")
        ui = archive.read(f"{root}/twotoz_analog.so")
        channels = archive.read(f"{root}/bin/analog_channels")
        assert b"Back to stock till next reboot" in ui
        assert (b"Uninstall Raven" in ui) == (profile == "g3_1600")
        assert (b"Are you sure you want to uninstall Raven?" in channels) == (profile == "g3_1600")
        assert b"/data/tinkerglass/run/twotoz_analog/receiver" not in viewer
        assert "files/core/background.so" in archive.namelist()
        assert "files/core/sounds.so" in archive.namelist()
        # The N3 bins are built with -DRK_N3, so their receiver IPC is the writable /data run root
        # (the flasher's RAM-daemon route runs from /data); the G3 keeps the historical /dev path.
        if profile == "n3_0900":
            assert b"/data/raven/run/raven-analog" in viewer
            assert b"/dev/raven-analog" not in viewer
        else:
            assert b"/dev/raven-analog" in viewer
            assert b"/data/raven/run/raven-analog" not in viewer


def main(out: Path) -> None:
    def check(profile):
        path = sa.check_profile(out / "checks", profile)
        return json.loads(path.read_text(encoding="utf-8"))["images"]

    images = {profile: check(profile) for profile in PROFILES}
    for profile, imgs in images.items():
        assert set(imgs) == set(sa.image_names(profile))
    # every receiver image across both profiles is distinct (two images per profile)
    hashes = [img["sha256"] for imgs in images.values() for img in imgs.values()]
    assert len(set(hashes)) == len(hashes) == 2 * len(PROFILES)

    # package every profile whose firmware is packaged (supported or bring-up); build after the
    # isolated checks so the shipped bytes are compared to a separate, independent build
    fw = sa.firmware()["firmware"]
    packaged = [p for p in PROFILES if fw.get(sa.target(p)["firmware"][0], {}).get("status") in sa.PACKAGED_STATUS]
    assert "g3_1600" in packaged and "n3_0900" in packaged
    for profile in packaged:
        verify_package(out, profile, images[profile])


if __name__ == "__main__":
    main(sa.REPO / "build")
