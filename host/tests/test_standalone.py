# SPDX-License-Identifier: AGPL-3.0-or-later
"""Raven's standalone runtime: contract, generated header, index and launch table (no NDK)."""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import standalone as sa  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


def test_header_is_generated_from_the_contract():
    assert sa.gen(check=True), "run: python -m raven_analog.standalone gen"


def test_contract_is_ravens_own_tree():
    d = sa.device()
    assert d["name"] == "raven"
    for k, v in d["paths"].items():
        assert "tinkerglass" not in v, k
        if k in ("vendor_root", "current", "boot_rc"):
            assert v.startswith("/vendor/raven"), k
        if k in ("data_root", "config", "data", "state", "log", "run", "stage"):
            assert v.startswith("/data/raven"), k
    assert d["init"]["boot_trigger_property"] == "dji.raven.boot"
    assert "usb" not in d
    assert sa.firmware()["firmware"].keys() == {"01.00.1600", "01.00.0900"}


def test_boot_rc_matches_the_contract():
    d = sa.device()
    rc = (sa.RT / "boot" / "boot.rc").read_text(encoding="utf-8")
    assert f"on property:{d['init']['boot_trigger_property']}=1" in rc
    assert f"service {d['init']['service_boot']} {d['paths']['current']}/{d['files']['tgd']} boot" in rc
    assert f"service {d['init']['service']} {d['paths']['current']}/{d['files']['tgd']} start" in rc
    assert "usb" not in rc and "tinkerglass_" not in rc


def test_menu_adds_nothing_to_djis_menus():
    src = (sa.RT / "core" / "menu" / "menu.c").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    assert "MxBindableAbstractMenu" not in code and "AddItemFromData" not in code
    assert "launch_req" in code.lower()


def test_runtime_has_no_hub_link_or_usb_mode():
    for p in (sa.RT / "tgd").glob("*.[ch]"):
        code = re.sub(r"/\*.*?\*/", "", p.read_text(encoding="utf-8"), flags=re.S)
        for gone in ("cores_", "usb_mode", "TG_FILE_USBD", "TG_FILE_HUB", "TG_FILE_LINK", "LEGACY"):
            assert gone not in code, f"{p.name}: {gone}"
    assert not (sa.RT / "tgd" / "usb.c").exists() and not (sa.RT / "tgd" / "cores.c").exists()


def test_launch_table_keeps_the_ids_the_mod_launches():
    manifest = json.loads((sa.MOD_SHELL / "mod.json").read_text(encoding="utf-8"))
    rows = [l.split("\t") for l in sa.menu_text([manifest]).splitlines()]
    assert all(len(r) == 7 for r in rows)
    by_id = {r[0]: r for r in rows}
    # native_ui/entry.c starts "<mod>.0" (Band Search & Channels) through run/menu/launch.req
    assert by_id["twotoz_analog.0"][5] == "mods/twotoz_analog/bin/analog_channels"
    entry = (sa.MOD_SHELL / "native_ui" / "entry.c").read_text(encoding="utf-8")
    assert '"%s.0%s%s", H->mod_id' in entry


def test_index_format_and_order():
    files = [sa.FileEntry("bin/tgd", b"t", "0755", "exec"), sa.FileEntry("lib/loader.so", b"l", "0644", "lib"),
             sa.FileEntry("core/display.so", b"d", "0644", "lib"), sa.FileEntry("core/menu.so", b"m", "0644", "lib"),
             sa.FileEntry("mods/twotoz_analog/twotoz_analog.so", b"r", "0644", "lib"),
             sa.FileEntry("boot.rc", b"rc", "0644", "file")]
    manifests = sa.runtime_manifests() + [{"id": "twotoz_analog", "version": "0.1.00", "build": {"preload": {}}}]
    manifests[-1]["build"]["preload"] = {"src": ["x.c"]}
    index, vid = sa.index_text("raven", "0.1.00", 1, 1, "lib/loader.so", "boot.rc", files, manifests)
    lines = index.splitlines()
    assert lines[:4] == ["raven-index 1", "version 0.1.00", f"id {vid}", "sdk 1"]
    assert re.fullmatch(r"[0-9a-f]{8}", vid)
    pre = [l.split()[1] for l in lines if l.startswith("preload ")]
    assert pre == ["lib/loader.so", "core/display.so", "core/menu.so", "core/background.so", "core/sounds.so", "mods/twotoz_analog/twotoz_analog.so"]
    for l in lines:
        if l.startswith("file "):
            _, path, mode, label, sha, size = l.split()
            assert re.fullmatch(r"[0-9a-f]{64}", sha) and int(size) >= 0 and label in ("exec", "lib", "file")
    assert lines[-1] == "boot_rc boot.rc"
    # tgd's idx_load checks the header against TG_NAME
    assert 'TG_NAME "-index"' in (sa.RT / "tgd" / "index.c").read_text(encoding="utf-8")


def test_notices_credit_tinkerglass():
    n = (sa.SA / "NOTICE").read_text(encoding="utf-8")
    assert "8c953eb6a14f29b9207f0d7c7c7efb659fb37fd5" in n
    assert "toolya — https://toolya.dev" in n
    assert "Zuim" in n


def test_uninstall_checks_before_it_changes_anything():
    """No half uninstall: SELinux and the /vendor remount are checked before the session stops."""
    src = (REPO / "standalone" / "runtime" / "tgd" / "install.c").read_text(encoding="utf-8")
    body = src[src.index("int cmd_uninstall(int purge) {"):]
    assert body.index("uninstall_possible()") < body.index("tgd_session_stop(")
    pre = src[src.index("static int uninstall_possible(void)"):src.index("int cmd_uninstall(int purge) {")]
    assert "/sys/fs/selinux/enforce" in pre and "nothing was changed" in pre


def test_splash_covers_the_ui_swap():
    """tgd shows raven-splash before it stops the stock UI; core.display says when RAVEN's UI is up."""
    rt = REPO / "standalone" / "runtime"
    s = (rt / "tgd" / "session.c").read_text(encoding="utf-8")
    stop = s[s.index("static int stop_stock(void) {"):s.index("static pid_t spawn_ui(")]
    assert stop.index("splash_start();") < stop.index("plat_service(TG_INIT_UI_SERVICE, 0);")
    restore = s[s.index("static void restore_stock(const char *why) {"):]
    assert "splash_stop();" in restore[:restore.index("}")]
    assert "TG_FILE_UI_READY" in s and "TG_FILE_UI_READY" in (rt / "core" / "display" / "display.c").read_text(encoding="utf-8")
    sp = (rt / "splash" / "splash.c").read_text(encoding="utf-8")
    assert "#define VIDEO0 4" in sp and "release_plane" in sp and '"shown' in sp
    assert (rt / "core" / "assets" / "raven_splash.nv12").stat().st_size == 960 * 540 * 3 // 2


def test_sounds_are_bubble_without_settings():
    """core.sounds plays tinkerglass' Bubble set, fixed, through DJI's own buzzer player."""
    rt = REPO / "standalone" / "runtime" / "core" / "sounds"
    src = (rt / "sounds.c").read_text(encoding="utf-8")
    assert '#define RAVEN_SOUND "Bubble"' in src and "snd_choice(RAVEN_SOUND)" in src
    assert "cfg_get" not in src and "tg_mod_changed" not in src
    assert "_ZN13BuzzerManager8playBackEiii" in src and 'dlsym(RTLD_NEXT, "buzzer_play")' in src
    assert '{ "Bubble",' in (rt / "patterns.h").read_text(encoding="utf-8")
    assert any(m["id"] == "core.sounds" and m["build"]["preload"]["libs"] == ["m"] for m in sa.runtime_manifests())


def test_background_is_raven_picture_without_settings():
    """core.background serves one picture (a baseline 1920x1080 JPEG) for DJI's home background only."""
    rt = REPO / "standalone" / "runtime"
    src = (rt / "core" / "background" / "background.c").read_text(encoding="utf-8")
    assert '"background_disconnect.jpg"' in src and '"assets/raven_background.jpg"' in src
    assert "cfg_get" not in src and "tg_mod_changed" not in src
    jpg = (rt / "core" / "assets" / "raven_background.jpg").read_bytes()
    assert jpg[:2] == b"\xff\xd8" and b"\xff\xc2" not in jpg   # JPEG, not progressive
    i = jpg.index(b"\xff\xc0")                                   # baseline frame header
    h, w = int.from_bytes(jpg[i + 5:i + 7], "big"), int.from_bytes(jpg[i + 7:i + 9], "big")
    assert (w, h) == (1920, 1080)


def test_build_version_comes_from_git_refs(monkeypatch):
    """The package version follows the release tag or the v<x.y.z> branch, so mod.json needs no
    bump per release; any other branch keeps mod.json's."""
    monkeypatch.setattr(sa, "_git", lambda *a: "")
    v = sa.build_version
    assert v("0.1.06", {}) == "0.1.06"
    assert v("0.1.06", {"TAG": "v0.1.07"}) == "0.1.07"
    assert v("0.1.06", {"TAG": "v0.1.07-beta.1"}) == "0.1.07-beta.1"
    assert v("0.1.06", {"GITHUB_HEAD_REF": "decode-batch", "GITHUB_REF_NAME": "v0.1.08"}) == "0.1.08"
    assert v("0.1.06", {"GITHUB_REF_NAME": "15/merge"}) == "0.1.06"
    assert v("0.1.06", {"RAVEN_VERSION": "v9.9.9", "TAG": "v0.1.07"}) == "9.9.9"
    monkeypatch.setattr(sa, "_git", lambda *a: "v0.1.09" if a[0] == "rev-parse" else "")
    assert v("0.1.06", {}) == "0.1.09"


def test_release_profiles_are_distinct(tmp_path):
    g3 = sa.target("g3_1600")
    n3 = sa.target("n3_0900")
    assert (g3["model"], g3["firmware"], g3["lanes"]) == ("G3", ["01.00.1600"], 4)
    assert (n3["model"], n3["firmware"], n3["lanes"]) == ("N3", ["01.00.0900"], 4)
    # The G3 ships an installable package. The N3 is paused: it builds, but is not packaged.
    fw = sa.firmware()["firmware"]
    assert fw["01.00.1600"]["status"] == "supported" and fw["01.00.1600"]["boot_start"] is True
    assert fw["01.00.0900"]["status"] == "paused" and fw["01.00.0900"]["boot_start"] is False
    assert "supported" in sa.PACKAGED_STATUS and "paused" not in sa.PACKAGED_STATUS
    with pytest.raises(sa.BuildError, match="'paused' is not packaged"):
        sa.build(tmp_path, profile="n3_0900")
    # an unported/unknown profile is still refused before the toolchain is needed
    with pytest.raises(sa.BuildError, match="unknown profile"):
        sa.build(tmp_path, profile="../g3_1600")
    assert not list(tmp_path.iterdir())


def test_n3_ram_descriptor_runs_from_data_without_vendor():
    """The N3 release entry's RAM-daemon descriptor keeps the whole trial on /data: nothing it
    names touches /vendor, the launched binary and daemon sit in the mod's bin dir, and the IPC and
    run roots are the writable /data run root the N3 bins are built for (-DRK_N3)."""
    d = sa.device()
    root = sa.mod_root(sa.MOD)
    ram = sa.ram_descriptor(d, root)
    assert ram["entry"] == f"{root}/bin/analog_view"
    assert ram["daemon"] == f"{root}/bin/rk_analogd"
    assert ram["fonts"] == d["files"]["ui_fonts"]
    assert ram["run_root"] == d["paths"]["run"] and ram["run_root"].startswith("/data/raven")
    assert ram["ipc"].startswith(ram["run_root"] + "/")
    assert ram["data_root"] == d["paths"]["data_root"]
    assert ram["root"].startswith("/data/") and ram["data_root"].startswith("/data/")
    # every file prefix the flasher uploads is inside the package tree, none under /vendor
    assert ram["push"] and all(not p.startswith("/") for p in ram["push"])
    assert f"{root}/" in ram["push"]
    for v in (ram["entry"], ram["daemon"], ram["fonts"], *ram["push"]):
        assert "/vendor" not in v


def test_wrong_profile_data_is_rejected(monkeypatch):
    from raven_analog import profiles
    n3 = profiles.load("n3_0900")
    monkeypatch.setattr(profiles, "load", lambda _: n3)
    with pytest.raises(sa.BuildError, match="identity mismatch"):
        sa.target("g3_1600")


def test_viewer_rejects_mixed_assets_and_config():
    from raven_analog import profiles
    g3, n3 = "g3_1600", "n3_0900"
    names = bytes(1).join(name.encode() for name in sa.image_names(g3))
    viewer = names + profiles.load(g3).cfg_blob()
    sa.validate_viewer(viewer, g3)
    for wrong in (names + profiles.load(n3).cfg_blob(), viewer + sa.image_names(n3)[1].encode(),
                  viewer.replace(b"g3_1600", b"n3_0900", 1)):
        with pytest.raises(sa.BuildError, match="viewer"):
            sa.validate_viewer(wrong, g3)
