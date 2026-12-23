import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import bench


def status(ms, *, frames, gap, latency, meter):
    data = {key: 0 for key in bench.COUNTERS}
    data.update(decoded=frames, published=frames, video0=frames, gap_other=gap)
    hist = [0] * bench.HISTOGRAM_BINS
    for i, count in latency.items():
        hist[i] = count
    text = [
        "schema=1", "started_ms=1", f"monotonic_ms={ms}", "mode=analog", "stream=1",
        "input_hz=15360000", "frequency_mhz=5806", "standard=2",
        *(f"{key}={value}" for key, value in data.items()),
        "rx_to_publish_hist_ms=" + ",".join(map(str, hist)),
        "meter=2,0," + ",".join(map(str, meter)),
    ]
    return bench.parse_status("\n".join(text))


def test_bench_summarizes_counter_wrap_and_sparse_meters():
    a = status(1000, frames=5, gap=bench.U32 - 7679, latency={2: 5}, meter=[10, 4, 1, 2, 64])
    b = status(3000, frames=105, gap=7680, latency={2: 100, 8: 3, 128: 2},
               meter=[35, 18, 3, 8, 288])
    report = bench.summarize([a, b])
    assert report["fields_per_s"] == {"decoded": 50, "published": 50, "video0": 50}
    assert report["known_gap_ms"] == pytest.approx(1.0)
    assert report["usb_receive_to_publish"]["samples"] == 100
    assert report["usb_receive_to_publish"]["percentile_bin_lower_ms"] == {"p50": 2, "p95": 2, "p99": 128}
    assert report["meters_by_agc_and_chain"] == [{
        "agc_state": 1, "rx_chain": 0, "sampled_blocks": 25, "valid": 14, "clipped": 2,
        "selected": 6, "mean_power_log2": 2.0,
    }]


def test_bench_rejects_restarted_receiver():
    a = status(1000, frames=1, gap=0, latency={}, meter=[0] * 5)
    b = {**a, "monotonic_ms": 2000, "started_ms": 1500}
    with pytest.raises(ValueError, match="restarted"):
        bench.summarize([a, b])


def test_optical_measurement_is_separate(tmp_path):
    path = tmp_path / "optical.csv"
    path.write_text("trigger_ms,display_ms\n10,35\n20,48\n30,62\n", encoding="utf-8")
    assert bench.optical_latency(path) == {
        "samples": 3, "p50_ms": 28, "p95_ms": 32, "p99_ms": 32, "max_ms": 32,
    }


def test_bench_reports_video0_latency_cpu_and_sample_rate():
    a = status(1000, frames=30, gap=0, latency={2: 30}, meter=[0] * 5)
    b = status(2000, frames=80, gap=0, latency={2: 80}, meter=[0] * 5)
    a.update(rx_to_video0_hist_ms=[30 if i == 4 else 0 for i in range(129)],
             usb_samples=50_000_000, prep_cpu_us=200_000, demod_cpu_us=300_000)
    b.update(rx_to_video0_hist_ms=[80 if i == 4 else 0 for i in range(129)],
             usb_samples=65_360_000, prep_cpu_us=400_000, demod_cpu_us=700_000)
    report = bench.summarize([a, b])
    assert report["usb_receive_to_video0"]["samples"] == 50
    assert report["usb_receive_to_video0"]["percentile_bin_lower_ms"] == {"p50": 4, "p95": 4, "p99": 4}
    assert report["usb_samples_per_s"] == 15_360_000
    assert report["thread_cpu_pct_one_core"] == {"prep": 20.0, "demod": 40.0}


def test_evicted_decoder_samples_are_counted_separately_from_rf_gaps():
    a = status(1000, frames=5, gap=100, latency={}, meter=[0] * 5)
    b = status(2000, frames=50, gap=1636, latency={}, meter=[0] * 5)
    a.update(gap_jobs=100, jobs_evicted=30, low_latency_jobs=1)
    b.update(gap_jobs=13924, jobs_evicted=32, low_latency_jobs=1)
    report = bench.summarize([a, b])
    assert report["known_gap_ms"] == pytest.approx(1.0)
    assert report["counts"]["gap_jobs"] == 13824
    assert report["counts"]["gap_other"] == 1536
    assert report["counts"]["jobs_evicted"] == 2
    assert report["low_latency_jobs"] == [1]


def test_bench_distinguishes_usb_boundary_and_video0_buffer_return():
    a = status(1000, frames=5, gap=0, latency={}, meter=[0] * 5)
    b = status(2000, frames=50, gap=0, latency={}, meter=[0] * 5)
    a.update(usb_block_bytes=16384)
    b.update(usb_block_bytes=16384)
    a.update(usb_window_blocks=128, usb_windows=7, usb_boundary_intervals=4,
             usb_boundary_sum_us=20_000, video0_return_intervals=2, video0_return_sum_us=33_000)
    b.update(usb_window_blocks=128, usb_windows=11, usb_boundary_intervals=8,
             usb_boundary_sum_us=42_000, usb_boundary_max_since_start_us=6500,
             video0_return_intervals=4, video0_return_sum_us=69_000,
             video0_return_max_since_start_us=20_000)
    report = bench.summarize([a, b])
    assert report["usb_window_blocks"] == [128]
    assert report["usb_block_bytes"] == [16384]
    assert report["usb_windows_per_s"] == 4
    assert report["pipeline_timings"] == {
        "usb_boundary": {"samples": 4, "mean_us": 5500, "max_since_start_us": 6500},
        "video0_return": {"samples": 2, "mean_us": 18000, "max_since_start_us": 20_000},
    }


def test_bench_reports_beam_late_stripes_and_panel_sync_telemetry():
    a = status(1000, frames=10, gap=0, latency={}, meter=[0] * 5)
    b = status(2000, frames=60, gap=0, latency={}, meter=[0] * 5)
    a.update(beam_fields=100, beam_misses=0, beam_late_stripes=1, beam_panel_syncs=1,
             beam_overflow=0, beam_lost_clock=4, beam_panel_hz_milli=59940, beam_lead_us=1580,
             beam_skew_ppm_x100=-1825, beam_field_ns=16683333)
    b.update(beam_fields=159, beam_misses=0, beam_late_stripes=3, beam_panel_syncs=2,
             beam_overflow=0, beam_lost_clock=7, beam_panel_hz_milli=59940, beam_lead_us=1610,
             beam_skew_ppm_x100=-1825, beam_field_ns=16683333)
    report = bench.summarize([a, b])
    assert report["counts"]["beam_fields"] == 59
    assert report["counts"]["beam_late_stripes"] == 2
    assert report["counts"]["beam_lost_clock"] == 3
    assert report["counts"]["beam_panel_syncs"] == 1
    assert report["counts"]["beam_misses"] == 0
    assert report["beam_panel_hz_milli"] == [59940]
    assert report["beam_lead_us"] == [1580, 1610]
    assert report["beam_skew_ppm_x100"] == [-1825]
    assert report["beam_field_ns"] == [16683333]

