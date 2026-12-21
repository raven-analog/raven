# SPDX-License-Identifier: AGPL-3.0-or-later
import json
from pathlib import Path
import sys
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import tg_mod as tg  # noqa: E402


def test_tg_build_is_separate(monkeypatch, tmp_path):
    monkeypatch.setenv("RAVEN_VERSION", "0.1.9.2")
    source = (tg.REPO / "tinkerglass/twotoz_analog/mod.json").read_text(encoding="utf-8")
    mod = tg.manifest(source)
    assert mod["version"] == tg.mod_version()
    assert "Raven 0.1.9.2" in mod["description"]
    assert mod["links"]["source"].endswith("/tinkerglass-mod-raven")
    assert mod["build"]["preload"]["src"] == ["src/native_ui/*.c"]
    assert mod["summary"] == "Analog mod, made by the same developers as C5VRX"
    assert mod["name"] == "Raven Analog"
    assert mod["platforms"] == {"zv902": "1.0.1600"}
    assert mod["conflicts"] == {"analog": "*"}
    assert tg.WARNING in mod["description"]
    assert [entry["run"] for entry in mod["menu"]] == ["analog_channels"]
    assert mod["menu"][0]["subtitle"] == tg.WARNING
    assert "-DRAVEN_STANDALONE" not in json.dumps(mod)
    assert json.loads(source)["schema"] == 2 and "-DRAVEN_TG_MOD" not in source
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("release.json", json.dumps({"manifest": mod}))
        archive.writestr("files/core/sounds.so", b"")
    with pytest.raises(ValueError, match="payload"):
        tg.check_archive(bad, mod)


def test_tg_version(monkeypatch, tmp_path):
    monkeypatch.setattr(tg, "REPO", tmp_path)
    path = tmp_path / "tinkerglass/MOD_VERSION"
    path.parent.mkdir()
    path.write_text("0.1.92")
    assert tg.mod_version() == "0.1.92"
    for version in ("0.1.9.2", "0.1.9-raven.2", "0.1.09", "v0.1.92"):
        path.write_text(version)
        with pytest.raises(ValueError, match="plain SemVer"):
            tg.mod_version()


def test_export_preserves_existing_files(tmp_path):
    marker = tmp_path / "README.md"
    marker.write_text("existing")
    with pytest.raises(ValueError, match="empty"):
        tg.export_mod(tmp_path)
    assert marker.read_text() == "existing"


@pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX flock and faccessat")
def test_tg_receiver_conflicts(tmp_path):
    import subprocess
    mod = tg.REPO / "tinkerglass/twotoz_analog"
    (tmp_path / "tg_contract.h").write_text('#define TG_PATH_CURRENT "."\n#define TG_PATH_RUN "."\n')
    src = tmp_path / "guard.c"
    src.write_text(r"""
#include <assert.h>
#include <sys/stat.h>
#include "tg_guard.h"
int main(void) {
    assert(!mkdir("mods", 0700));
    assert(!mkdir("mods/twotoz_analog", 0700));
    assert(!mkdir("mods/sounds", 0700));
    assert(!mkdir("mods/background", 0700));
    assert(!raven_conflict_at("session", "mods"));
    int fd = open("session", O_CREAT | O_RDWR, 0600);
    assert(fd >= 0 && !flock(fd, LOCK_EX | LOCK_NB));
    assert(raven_conflict_at("session", "mods"));
    close(fd);
    assert(!raven_conflict_at("session", "mods"));
    assert(!mkdir("mods/analog", 0700));
    assert(raven_conflict_at("session", "mods"));
    assert(!rename("mods/analog", "mods/fork"));
    assert(!mkdir("mods/fork/bin", 0700));
    assert(!raven_conflict_at("session", "mods"));
    assert(!close(open("mods/fork/bin/analog_view", O_CREAT | O_WRONLY, 0600)));
    assert(raven_conflict_at("session", "mods"));

    /* each reason gives its own advice; only a real conflict blames another analog mod */
    char why[200], text[320];
    const char *r = raven_conflict_why("session", "mods", why, sizeof why);
    raven_block_text(text, sizeof text, r, why);
    assert(!strcmp(text, "Another analog mod is installed. Install only one analog mod at a time. (fork)"));
    assert(!unlink("mods/fork/bin/analog_view"));
    fd = open("session", O_RDWR);
    assert(fd >= 0 && !flock(fd, LOCK_EX | LOCK_NB));
    raven_block_text(text, sizeof text, raven_conflict_why("session", "mods", why, sizeof why), why);
    assert(!strcmp(text, "Standalone Raven is running. Stop it, then try again."));
    close(fd);
    assert(!raven_conflict_why("session", "mods", why, sizeof why));
    /* no other analog mod, but the Select Aircraft hook is not up: 0.1.92 blamed another mod here */
    r = raven_launch_block(why, sizeof why);
    raven_block_text(text, sizeof text, r, why);
    assert(r && !strstr(text, "analog mod") && strstr(text, "Restart the goggles"));
}
""", encoding="utf-8")
    exe = tmp_path / "guard"
    subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", f"-I{tmp_path}", f"-I{mod}",
                    str(src), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True, cwd=tmp_path)
