"""The DVR's full capture rate (native_ui/capture.c): a child process plays DJI's media service."""
from pathlib import Path
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parent
NATIVE_UI = HERE.parents[1] / "tinkerglass" / "twotoz_analog" / "native_ui"


@pytest.mark.skipif(sys.platform != "linux", reason="needs /proc/<pid>/mem")
def test_capture_takes_every_refresh_and_gives_it_back(tmp_path):
    exe = tmp_path / "capture_check"
    built = subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Werror", f"-I{NATIVE_UI}",
                            str(HERE / "data" / "capture_check.c"), "-o", str(exe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    run = subprocess.run([str(exe), str(tmp_path)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
