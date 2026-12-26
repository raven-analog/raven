"""The flight log on the SD card (flight_log.h), with a directory as the card."""
import csv
import os
from pathlib import Path
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parent
MOD = HERE.parents[1] / "tinkerglass" / "twotoz_analog"


@pytest.mark.skipif(sys.platform != "linux", reason="needs fork and /proc")
def test_the_log_names_the_recording_and_its_time(tmp_path):
    exe = tmp_path / "flight_log_check"
    built = subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Werror", f"-I{MOD}",
                            '-DFL_MOUNTS="mounts"', '-DFL_THERMAL="thermal"',
                            str(HERE / "data" / "flight_log_check.c"), "-o", str(exe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    run_dir = tmp_path / "run"
    clips = run_dir / "card" / "DCIM" / "DJI_001"
    clips.mkdir(parents=True)
    (run_dir / "internal").mkdir()
    (run_dir / "thermal" / "thermal_zone3").mkdir(parents=True)
    (run_dir / "thermal" / "thermal_zone3" / "temp").write_text("61500\n")
    old = clips / "DJI_20991231235959_0001_D.MP4"     # a later name, from a clock that was wrong
    old.write_text("x")
    os.utime(old, (1_600_000_000, 1_600_000_000))
    run = subprocess.run([str(exe), str(run_dir)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr

    assert not list((run_dir / "internal").iterdir())
    logs = list((run_dir / "card" / "RAVEN").iterdir())
    assert len(logs) == 1 and logs[0].name.startswith("RAVEN_") and logs[0].suffix == ".CSV"
    text = logs[0].read_text()
    assert len({line.count(",") for line in text.splitlines()}) == 1, text
    rows = list(csv.DictReader(text.splitlines()))
    events = [r["event"] for r in rows if r["event"]]
    assert events == ["start", "settings", "rec_start", "lock_lost", "lock_back", "phaselock_lost", "settings",
                      "rec_stop", "channel", "end"]
    by = {r["event"]: r for r in rows if r["event"]}

    clip = "DJI_20200101000000_0002_D.MP4"
    assert by["lock_lost"]["dvr_file"] == clip and abs(float(by["lock_lost"]["dvr_s"]) - 1.7) < 0.5
    assert by["rec_stop"]["dvr_file"] == clip and abs(float(by["rec_stop"]["dvr_s"]) - 3.2) < 0.6
    assert by["channel"]["dvr_file"] == by["channel"]["dvr_s"] == ""
    assert (by["channel"]["channel"], by["channel"]["mhz"]) == ("R6", "5843")

    assert by["start"]["info"] == "raven=v1 smooth=1" and by["phaselock_lost"]["info"] == "reason=clock"
    first, second = [r["info"] for r in rows if r["event"] == "settings"]
    assert first == "latency=phaselock picture=auto gain=auto bw=10 sampling=0 width=960"
    assert second == first.replace("auto gain", "sharp gain")

    seconds = [r for r in rows if not r["event"] and r["fields"]]
    assert len(seconds) >= 4
    r = seconds[1]
    assert (r["standard"], r["fields"], r["dropped_blocks"], r["snr_db"], r["gain_db"], r["temp_c"], r["ant1"]) == \
        ("NTSC", "60", "2", "21.5", "", "61", "255")
    assert (r["clicks"], r["shown"], r["info"]) == ("340", "58", "")
    dip = [r for r in seconds if r["signal_min_dbm"] == "-90"]
    assert dip and all(int(r["lock_pct"]) < 100 for r in dip)
