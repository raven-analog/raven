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
    assert mod["version"] == "0.1.9-raven.2"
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


def test_tg_version():
    assert tg.mod_version("0.1.09.1") == "0.1.9-raven.1"
    assert tg.mod_version("0.1.10") == "0.1.10"
    assert tg.mod_version("0.1.10-beta.1") == "0.1.10-beta.1"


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
}
""", encoding="utf-8")
    exe = tmp_path / "guard"
    subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", f"-I{tmp_path}", f"-I{mod}",
                    str(src), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True, cwd=tmp_path)
