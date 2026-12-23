"""Collect passive Goggles 3 bench snapshots or summarize saved measurements."""

from __future__ import annotations

import argparse
import csv
import json
import math
import subprocess
import sys
import time
from pathlib import Path

COUNTERS = (
    "decoded", "published", "shed", "usb_blocks", "usb_empty", "dropped_blocks",
    "skipped_blocks", "resyncs", "request_errors", "gap_overrun", "gap_away", "gap_other",
)
HISTOGRAM_BINS = 129
U32 = (1 << 32) - 1


def parse_status(text):
    snapshot = {"meters": {}}
    for line in text.splitlines():
        key, value = line.split("=", 1)
        if key == "meter":
            agc, chain, *counts = map(int, value.split(","))
            if not (0 <= agc < 128 and 0 <= chain < 4 and len(counts) == 5):
                raise ValueError(f"Invalid meter row {line!r}")
            snapshot["meters"][f"{agc}:{chain}"] = counts
        elif key in ("rx_to_publish_hist_ms", "rx_to_video0_hist_ms"):
            snapshot[key] = [int(item) for item in value.split(",")]
        elif key == "mode":
            snapshot[key] = value
        else:
            snapshot[key] = int(value)
    required = (*COUNTERS, "monotonic_ms", "started_ms", "input_hz", "stream", "frequency_mhz", "standard")
    if snapshot.get("schema") != 1 or any(key not in snapshot for key in required):
        raise ValueError("Incomplete or unsupported bench.status")
    if len(snapshot.get("rx_to_publish_hist_ms", [])) != HISTOGRAM_BINS:
        raise ValueError("Incomplete latency histogram")
    if "rx_to_video0_hist_ms" in snapshot and len(snapshot["rx_to_video0_hist_ms"]) != HISTOGRAM_BINS:
        raise ValueError("Incomplete VIDEO0 latency histogram")
    return snapshot


def delta(before, after):
    return (after - before) & U32


def histogram_percentiles(counts):
    total = sum(counts)
    if not total:
        return {}
    result = {}
    for percentile in (50, 95, 99):
        remaining = math.ceil(total * percentile / 100)
        for lower_ms, count in enumerate(counts):
            remaining -= count
            if remaining <= 0:
                result[f"p{percentile}"] = lower_ms
                break
    return result


def latency_report(snapshots, stage):
    key = f"rx_to_{stage}_hist_ms"
    counts = [0] * HISTOGRAM_BINS
    for a, b in zip(snapshots, snapshots[1:]):
        for i, (start, end) in enumerate(zip(a[key], b[key])):
            counts[i] += delta(start, end)
    return {
        "samples": sum(counts), "percentile_bin_lower_ms": histogram_percentiles(counts),
        "overflow_at_or_above_ms": HISTOGRAM_BINS - 1,
        "max_since_daemon_start_us": snapshots[-1].get(f"rx_to_{stage}_max_since_start_us"),
    }


def summarize(snapshots):
    if len(snapshots) < 2:
        raise ValueError("Need at least two distinct snapshots")
    first, last = snapshots[0], snapshots[-1]
    if any(s["started_ms"] != first["started_ms"] for s in snapshots):
        raise ValueError("Receiver restarted. Analyze each daemon session separately.")
    if any(b["monotonic_ms"] <= a["monotonic_ms"] for a, b in zip(snapshots, snapshots[1:])):
        raise ValueError("Expected snapshots in increasing device time")
    elapsed_s = (last["monotonic_ms"] - first["monotonic_ms"]) / 1000
    keys = COUNTERS + (("video0",) if all("video0" in s for s in snapshots) else ())
    totals = {key: sum(delta(a[key], b[key]) for a, b in zip(snapshots, snapshots[1:])) for key in keys}
    for key in ("gap_jobs", "jobs_evicted", "beam_fields", "beam_misses",
                "beam_late_stripes", "beam_panel_syncs", "beam_overflow", "beam_lost_phase",
                "beam_lost_signal", "beam_lost_clock", "beam_lost_covered", "beam_lost_stall"):
        if all(key in s for s in snapshots):
            totals[key] = sum(delta(a[key], b[key]) for a, b in zip(snapshots, snapshots[1:]))
    meters = {}
    for a, b in zip(snapshots, snapshots[1:]):
        for meter, end in b["meters"].items():
            start = a["meters"].get(meter, [0] * 5)
            totals_for_meter = meters.setdefault(meter, [0] * 5)
            for i, (x, y) in enumerate(zip(start, end)):
                totals_for_meter[i] += delta(x, y)
    meter_rows = []
    for key, counts in sorted(meters.items(), key=lambda row: tuple(map(int, row[0].split(":")))):
        agc, chain = map(int, key.split(":"))
        sampled, valid, clipped, selected, power_sum = counts
        if not sampled:
            continue
        meter_rows.append({
            "agc_state": agc - 1 if agc else None, "rx_chain": chain,
            "sampled_blocks": sampled, "valid": valid, "clipped": clipped, "selected": selected,
            "mean_power_log2": power_sum / (8 * valid) if valid else None,
        })
    gaps = {key: totals[key] for key in ("gap_overrun", "gap_away", "gap_other")}
    report = {
        "elapsed_s": elapsed_s,
        "active_snapshots": sum(s["stream"] for s in snapshots),
        "snapshot_count": len(snapshots),
        "frequencies_mhz": sorted({s["frequency_mhz"] for s in snapshots if s["stream"]}),
        "standards": sorted({s["standard"] for s in snapshots if s["standard"]}),
        "counts": totals,
        "fields_per_s": {key: totals[key] / elapsed_s for key in ("decoded", "published", "video0", "beam_fields") if key in totals},
        "known_gap_ms": (sum(gaps.values()) + totals.get("gap_jobs", 0)) * 1000 / first["input_hz"],
        "usb_receive_to_publish": latency_report(snapshots, "publish"),
        "meters_by_agc_and_chain": meter_rows,
    }
    if all("rx_to_video0_hist_ms" in s for s in snapshots):
        report["usb_receive_to_video0"] = latency_report(snapshots, "video0")
    if "usb_samples" in first and "usb_samples" in last:
        report["usb_samples_per_s"] = (last["usb_samples"] - first["usb_samples"]) / elapsed_s
    cpu = {
        stage: (last[f"{stage}_cpu_us"] - first[f"{stage}_cpu_us"]) / (elapsed_s * 10000)
        for stage in ("prep", "demod")
        if first.get(f"{stage}_cpu_us") and last.get(f"{stage}_cpu_us")
    }
    if cpu:
        report["thread_cpu_pct_one_core"] = cpu
    copies = {
        label: (last[key] - first[key]) / elapsed_s
        for label, key in (("stage", "stage_frame_copy_bytes"), ("canvas", "canvas_frame_copy_bytes"))
        if key in first and key in last
    }
    if copies:
        report["full_field_copy_bytes_per_s"] = copies
    if "canvas_no_slot" in first and "canvas_no_slot" in last:
        report["canvas_no_slot_fields"] = delta(first["canvas_no_slot"], last["canvas_no_slot"])
    if "usb_copy_bytes" in first and "usb_copy_bytes" in last:
        report["usb_payload_copy_bytes_per_s"] = (last["usb_copy_bytes"] - first["usb_copy_bytes"]) / elapsed_s
    if "usb_loan_blocks" in first and "usb_loan_blocks" in last:
        report["usb_loaned_blocks"] = delta(first["usb_loan_blocks"], last["usb_loan_blocks"])
    if all("usb_windows" in s for s in snapshots):
        report["usb_windows_per_s"] = sum(
            delta(a["usb_windows"], b["usb_windows"]) for a, b in zip(snapshots, snapshots[1:])
        ) / elapsed_s
    timings = {}
    for stage in ("usb_within", "usb_boundary", "queue_age", "video0_prepare", "video0_push", "video0_return"):
        count_key, total_key = f"{stage}_intervals", f"{stage}_sum_us"
        if count_key in first and count_key in last and total_key in first and total_key in last:
            count = last[count_key] - first[count_key]
            if count > 0:
                timings[stage] = {
                    "samples": count,
                    "mean_us": (last[total_key] - first[total_key]) / count,
                    "max_since_start_us": last.get(f"{stage}_max_since_start_us"),
                }
    if timings:
        report["pipeline_timings"] = timings
    for key in ("q13_gate", "direct_field", "native_height", "usb_loan", "low_latency_jobs", "usb_window_blocks",
                "usb_block_bytes", "s2_persistent_fm", "s2_persistent_failed", "beam_panel_hz_milli", "beam_lead_us",
                "beam_skew_ppm_x100", "beam_field_ns", "backlog_skip"):
        if key in first and key in last:
            report[key] = sorted({s[key] for s in snapshots if key in s})
    return report


def optical_latency(path):
    with path.open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None or not {"trigger_ms", "display_ms"} <= set(reader.fieldnames):
            raise ValueError("Optical CSV requires trigger_ms and display_ms")
        latency = sorted(float(row["display_ms"]) - float(row["trigger_ms"]) for row in reader)
    if not latency or any(not math.isfinite(x) or x < 0 for x in latency):
        raise ValueError("Optical CSV requires finite, nonnegative latency samples")
    return {
        "samples": len(latency), "max_ms": latency[-1],
        **{f"p{p}_ms": latency[math.ceil(len(latency) * p / 100) - 1] for p in (50, 95, 99)},
    }


def collect(seconds, serial):
    adb = ["adb"] + (["-s", serial] if serial else [])
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Duration must be finite and positive")
    end = time.monotonic() + seconds
    snapshots = []
    while True:
        reply = subprocess.run(
            [*adb, "shell", "cat", "/dev/raven-analog/bench.status"],
            capture_output=True, text=True, timeout=5,
        )
        if reply.returncode:
            raise ValueError(reply.stderr.strip() or "ADB could not read bench.status")
        current = parse_status(reply.stdout)
        if not snapshots and not current["stream"]:
            raise ValueError("Start a live analog receiver session before collecting")
        if not snapshots or (current["started_ms"], current["monotonic_ms"]) != (
            snapshots[-1]["started_ms"], snapshots[-1]["monotonic_ms"]
        ):
            snapshots.append(current)
        if time.monotonic() >= end:
            return snapshots
        time.sleep(0.25)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--serial", help="ADB device serial")
    parser.add_argument("--snapshots", type=Path, help="Analyze a saved JSON Lines file instead of using ADB")
    parser.add_argument("--record", type=Path, help="Save raw snapshots to a new JSON Lines file")
    parser.add_argument("--optical", type=Path, help="Optional same-clock trigger and display CSV")
    args = parser.parse_args(argv)
    try:
        if args.snapshots:
            snapshots = [json.loads(line) for line in args.snapshots.read_text(encoding="utf-8").splitlines()]
        else:
            snapshots = collect(args.seconds, args.serial)
        if args.record:
            with args.record.open("x", encoding="utf-8") as record:
                for snapshot in snapshots:
                    record.write(json.dumps(snapshot) + "\n")
        report = summarize(snapshots)
        if args.optical:
            report["glass_to_glass"] = optical_latency(args.optical)
        print(json.dumps(report, indent=2))
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        print(f"bench: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
