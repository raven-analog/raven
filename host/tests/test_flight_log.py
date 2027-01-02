"""The flight log on the SD card (flight_log.h), with a directory as the card."""
import csv
import os
from pathlib import Path
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parent
MOD = HERE.parents[1] / "tinkerglass" / "twotoz_analog"


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="needs fork and /proc")


@pytest.fixture
def exe(tmp_path):
    exe = tmp_path / "flight_log_check"
    built = subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Werror", f"-I{MOD}",
                            '-DFL_MOUNTS="mounts"', '-DFL_THERMAL="thermal"',
                            str(HERE / "data" / "flight_log_check.c"), "-o", str(exe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    return exe


def test_the_log_names_the_recording_and_its_time(exe, tmp_path):
    run_dir = tmp_path / "run"
    clips = run_dir / "card" / "DCIM" / "100MEDIA"
    clips.mkdir(parents=True)
    (run_dir / "internal").mkdir()
    (run_dir / "thermal" / "thermal_zone3").mkdir(parents=True)
    (run_dir / "thermal" / "thermal_zone3" / "temp").write_text("61500\n")
    old = clips / "DJI_0001.MOV"     # newer than the new one: the goggles' clock went back
    old.write_text("x")
    os.utime(old, (4_000_000_000, 4_000_000_000))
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

    clip = "100MEDIA/DJI_0002.MOV"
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


def test_rows_keep_their_time_and_recording_when_the_card_held_the_log_up(exe, tmp_path):
    clips = tmp_path / "run" / "card" / "DCIM" / "100MEDIA"
    clips.mkdir(parents=True)
    for n in (1, 2, 3, 4):
        (clips / f"DJI_000{n}.MOV").write_text("x")
    run = subprocess.run([str(exe), str(tmp_path / "run"), "held_up"], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
    log, = (tmp_path / "run" / "card" / "RAVEN").iterdir()
    rows = [(r["event"], r["dvr_s"], r["dvr_file"]) for r in csv.DictReader(log.read_text().splitlines())]
    clip = "100MEDIA/DJI_0004.MOV"      # the other one's name can no longer be told
    assert rows == [("start", "", ""), ("rec_start", "0.0", ""), ("lock_lost", "10.0", ""), ("lock_back", "11.0", ""),
                    ("rec_stop", "13.0", ""), ("channel", "", ""), ("rec_start", "0.0", clip), ("lock_lost", "5.0", clip),
                    ("lock_back", "6.0", clip), ("end", "9.0", clip)]
    times = [float(r["session_s"]) for r in csv.DictReader(log.read_text().splitlines())][1:]
    assert times == sorted(times) and times[-1] - times[0] == pytest.approx(27, abs=0.11)


def test_a_card_put_in_later_does_not_lend_its_last_recording(exe, tmp_path):
    clips = tmp_path / "run" / "card" / "DCIM" / "100MEDIA"
    clips.mkdir(parents=True)
    (clips / "DJI_0007.MOV").write_text("x")
    run = subprocess.run([str(exe), str(tmp_path / "run"), "late"], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
    log, = (tmp_path / "run" / "card" / "RAVEN").iterdir()
    names = [r["dvr_file"] for r in csv.DictReader(log.read_text().splitlines()) if r["dvr_s"]]
    assert set(names) <= {"", "100MEDIA/DJI_0008.MOV"} and names[-1], names


def test_a_recording_that_runs_when_analog_starts_keeps_its_start(tmp_path):
    """native_ui/entry.c writes dvr.rec when the recorder starts, not when analog does."""
    from test_dvr_timing import SDK_DIR
    exe = tmp_path / "dvr_rec_check"
    built = subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG", "-Wall", "-Wextra", f"-I{MOD / 'native_ui'}", f"-I{SDK_DIR}",
                            str(HERE / "data" / "dvr_rec_check.c"), "-o", str(exe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    run = subprocess.run([str(exe), str(tmp_path)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
