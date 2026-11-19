"""Tests for Stage G5.2 — Statistical Engine (synthetic data only)."""

from __future__ import annotations

import math
import statistics

import pytest

from travelready.benchmark import (
    DEFAULT_MAX_REPEATABILITY_CV,
    DEFAULT_MIN_VALID_RUNS,
    MEASUREMENT_STATUS_ESTIMATED,
    MEASUREMENT_STATUS_MEASURED,
    MEASUREMENT_STATUS_UNAVAILABLE,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    BenchmarkAggregation,
    BenchmarkConditions,
    BenchmarkDeviceSnapshot,
    BenchmarkMeasurement,
    BenchmarkRun,
    BenchmarkStatsError,
    BenchmarkStore,
)
from travelready.benchmark.stats import (
    aggregate_runs,
    analyze_within_run_frame_times,
    assess_repeatability,
    check_run_comparability,
    coefficient_of_variation,
    detect_outliers_tukey,
    percentile,
)
from travelready.optimiser.kb import MODE_BALANCED, MODE_MAX_BATTERY


def _snap(
    device_id: str = "rog_ally_x",
    family_id: str = "amd_ryzen_z1_extreme",
    driver: str = "24.8.1",
) -> BenchmarkDeviceSnapshot:
    return BenchmarkDeviceSnapshot(
        snapshot_id=f"snap-{device_id}",
        captured_at="2026-11-13T12:45:00+00:00",
        device_id=device_id,
        device_label=device_id,
        form_factor="handheld",
        processor_family_id=family_id,
        processor_name="AMD Ryzen Z1 Extreme",
        gpu_driver_version=driver,
        physical_ram_mb=24576,
        configured_uma_mb=8192,
        display_width=1920,
        display_height=1080,
        display_refresh_hz=120,
        power_source="battery",
    )


def _cond(
    *,
    game_id: str = "steam:1091500",
    game_version: str = "2.12",
    version_source: str = "steam_manifest",
    mode: str = MODE_BALANCED,
    resolution: str = "1920x1080",
    power_source: str = "battery",
    measurement_seconds: int = 60,
    warmup_seconds: int = 30,
    power_mode_label: str = "17W",
    applied_settings: dict | None = None,
) -> BenchmarkConditions:
    return BenchmarkConditions(
        game_id=game_id,
        game_title="Cyberpunk 2077",
        game_version=game_version,
        version_source=version_source,
        mode=mode,
        warmup_seconds=warmup_seconds,
        measurement_seconds=measurement_seconds,
        power_source=power_source,
        applied_settings=applied_settings or {"shadow_quality": "medium"},
        resolution=resolution,
        power_mode_label=power_mode_label,
    )


def _run(
    run_id: str,
    avg_fps: float | None,
    *,
    session_id: str = "sess-1",
    status: str = RUN_STATUS_COMPLETED,
    meas_status: str = MEASUREMENT_STATUS_MEASURED,
    device: BenchmarkDeviceSnapshot | None = None,
    conditions: BenchmarkConditions | None = None,
) -> BenchmarkRun:
    measurements = {}
    if avg_fps is not None:
        measurements["avg_fps"] = BenchmarkMeasurement(
            metric_name="avg_fps",
            status=meas_status,
            unit="fps",
            source="synthetic",
            value=avg_fps,
        )
    return BenchmarkRun(
        run_id=run_id,
        session_id=session_id,
        status=status,
        created_at="2026-11-13T12:46:00+00:00",
        device_snapshot=device or _snap(),
        conditions=conditions or _cond(),
        measurements=measurements,
        failure_reason="crash" if status == RUN_STATUS_FAILED else "",
    )


def test_1_2_3_mean_median_variance_stddev_and_percentiles():
    samples = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert statistics.fmean(samples) == 30.0
    assert statistics.median(samples) == 30.0
    assert percentile(samples, 0.0) == 10.0
    assert percentile(samples, 50.0) == 30.0
    assert percentile(samples, 95.0) == pytest.approx(48.0)
    assert percentile(samples, 100.0) == 50.0

    report = detect_outliers_tukey(
        [("r1", 10.0), ("r2", 20.0), ("r3", 30.0)],
        metric_name="avg_fps",
        unit="fps",
    )
    s = report.all_runs_summary
    assert s.mean == pytest.approx(20.0)
    assert s.median == pytest.approx(20.0)
    assert s.variance == pytest.approx(100.0)
    assert s.stddev == pytest.approx(10.0)


def test_4_5_within_run_fps_frame_time_and_sample_thresholds():
    # 50 samples: avg_fps + median + p95 available; p99/1% low and p99.9/0.1% low unavailable
    ft_50 = [16.0] * 47 + [20.0, 25.0, 30.0]
    res_50 = analyze_within_run_frame_times(ft_50)
    assert res_50.measurements["avg_fps"].status == MEASUREMENT_STATUS_MEASURED
    assert res_50.measurements["avg_fps"].value == pytest.approx(1000.0 / statistics.fmean(ft_50))
    assert res_50.measurements["median_frame_time_ms"].value == pytest.approx(16.0)
    assert res_50.measurements["frame_time_p95_ms"].status == MEASUREMENT_STATUS_MEASURED
    assert res_50.measurements["fps_1_percent_low"].status == MEASUREMENT_STATUS_UNAVAILABLE
    assert res_50.measurements["fps_0_1_percent_low"].status == MEASUREMENT_STATUS_UNAVAILABLE

    # 100 samples: 1% low available via 1000/p99_ms; 0.1% low still unavailable
    ft_100 = [16.0] * 99 + [32.0]
    res_100 = analyze_within_run_frame_times(ft_100)
    p99 = res_100.measurements["frame_time_p99_ms"].value
    assert res_100.measurements["fps_1_percent_low"].status == MEASUREMENT_STATUS_MEASURED
    assert res_100.measurements["fps_1_percent_low"].value == pytest.approx(1000.0 / p99)
    assert res_100.measurements["fps_0_1_percent_low"].status == MEASUREMENT_STATUS_UNAVAILABLE

    # 1000 samples: both 1% low and 0.1% low available
    ft_1000 = [16.0] * 999 + [40.0]
    res_1000 = analyze_within_run_frame_times(ft_1000)
    p999 = res_1000.measurements["frame_time_p99_9_ms"].value
    assert res_1000.measurements["fps_0_1_percent_low"].status == MEASUREMENT_STATUS_MEASURED
    assert res_1000.measurements["fps_0_1_percent_low"].value == pytest.approx(1000.0 / p999)


def test_6_7_8_empty_invalid_nan_inf_zero_negative_and_estimated_rejected():
    with pytest.raises(BenchmarkStatsError):
        analyze_within_run_frame_times([])
    with pytest.raises(BenchmarkStatsError):
        analyze_within_run_frame_times([16.0, 0.0])
    with pytest.raises(BenchmarkStatsError):
        analyze_within_run_frame_times([16.0, -5.0])
    with pytest.raises(BenchmarkStatsError):
        analyze_within_run_frame_times([16.0, math.nan])
    with pytest.raises(BenchmarkStatsError):
        analyze_within_run_frame_times([16.0, math.inf])
    with pytest.raises(BenchmarkStatsError):
        analyze_within_run_frame_times([16.0, 16.0], status=MEASUREMENT_STATUS_ESTIMATED)

    # Estimated measurements in runs must NOT be treated as measured in aggregate_runs
    runs = [
        _run("r1", 50.0, meas_status=MEASUREMENT_STATUS_ESTIMATED),
        _run("r2", 51.0, meas_status=MEASUREMENT_STATUS_ESTIMATED),
        _run("r3", 52.0, meas_status=MEASUREMENT_STATUS_ESTIMATED),
    ]
    agg = aggregate_runs(runs, aggregation_id="agg-est")
    assert "avg_fps" not in agg.metrics
    assert agg.confidence == "low"


def test_9_10_11_min_runs_cv_and_repeatability_decisions():
    assert DEFAULT_MIN_VALID_RUNS == 3
    assert DEFAULT_MAX_REPEATABILITY_CV == pytest.approx(0.10)

    # Too few valid runs -> low confidence, not repeatable
    agg_2 = aggregate_runs([_run("r1", 50.0), _run("r2", 50.2)], aggregation_id="agg-2")
    assert agg_2.valid_run_count == 2
    assert agg_2.confidence == "low"
    assert agg_2.extra_fields["repeatability"]["repeatable"] is False

    # 3 tight runs -> high confidence, repeatable
    agg_3 = aggregate_runs(
        [_run("r1", 50.0), _run("r2", 50.5), _run("r3", 50.2)],
        aggregation_id="agg-3",
    )
    assert agg_3.valid_run_count == 3
    assert agg_3.confidence == "high"
    assert agg_3.extra_fields["repeatability"]["repeatable"] is True
    assert agg_3.metrics["avg_fps"].repeatability_cv < 0.02

    # High variance (CV > 0.10) -> low confidence, not repeatable
    agg_noisy = aggregate_runs(
        [_run("r1", 30.0), _run("r2", 60.0), _run("r3", 45.0)],
        aggregation_id="agg-noisy",
    )
    assert agg_noisy.confidence == "low"
    assert agg_noisy.extra_fields["repeatability"]["repeatable"] is False
    assert coefficient_of_variation([30.0, 60.0, 45.0]) > 0.10


def test_12_outlier_identification_preserves_all_runs():
    runs = [
        _run("r1", 55.0),
        _run("r2", 55.2),
        _run("r3", 54.8),
        _run("r4", 55.1),
        _run("r_out", 12.0),  # clear outlier
        _run("r_fail", None, status=RUN_STATUS_FAILED),
    ]
    agg = aggregate_runs(runs, aggregation_id="agg-out")
    assert agg.run_ids == ("r1", "r2", "r3", "r4", "r_out", "r_fail")
    assert agg.total_run_count == 6
    assert agg.valid_run_count == 5
    assert agg.outlier_run_ids == ("r_out",)
    assert agg.metrics["avg_fps"].sample_run_count == 5  # all valid runs included


def test_13_14_comparability_rejection_and_contextual_warnings():
    # Hard incompatibility: same APU, different device_id (rog_ally vs rog_ally_x)
    r_x = _run("rx", 55.0, device=_snap("rog_ally_x"))
    r_a = _run("ra", 52.0, device=_snap("rog_ally"))
    comp_dev = check_run_comparability([r_x, r_a])
    assert comp_dev.comparable is False
    assert any("device_id" in h for h in comp_dev.hard_incompatibilities)
    with pytest.raises(BenchmarkStatsError, match="not comparable"):
        aggregate_runs([r_x, r_a], aggregation_id="agg-bad-dev")

    # Hard incompatibility: mode mismatch
    r_bat = _run("rb", 40.0, conditions=_cond(mode=MODE_MAX_BATTERY))
    with pytest.raises(BenchmarkStatsError, match="mode mismatch"):
        aggregate_runs([r_x, r_bat], aggregation_id="agg-bad-mode")

    # Contextual warning only: driver version & warmup differ
    r1 = _run("r1", 55.0, device=_snap("rog_ally_x", driver="24.8.1"), conditions=_cond(warmup_seconds=30))
    r2 = _run("r2", 55.1, device=_snap("rog_ally_x", driver="24.9.1"), conditions=_cond(warmup_seconds=45))
    r3 = _run("r3", 54.9, device=_snap("rog_ally_x", driver="24.8.1"), conditions=_cond(warmup_seconds=30))
    comp_warn = check_run_comparability([r1, r2, r3])
    assert comp_warn.comparable is True
    assert any("gpu_driver_version" in w for w in comp_warn.contextual_warnings)
    assert any("warmup_seconds" in w for w in comp_warn.contextual_warnings)

    agg_warn = aggregate_runs([r1, r2, r3], aggregation_id="agg-warn")
    assert agg_warn.confidence == "medium"  # downgraded due to contextual warnings


def test_15_16_17_determinism_and_g5_1_storage_compatibility(tmp_path):
    runs = [_run("r1", 54.0), _run("r2", 54.5), _run("r3", 54.2)]
    a1 = aggregate_runs(runs, aggregation_id="agg-det", created_at="2026-11-13T12:50:00+00:00")
    a2 = aggregate_runs(runs, aggregation_id="agg-det", created_at="2026-11-13T12:50:00+00:00")
    assert a1 == a2

    store = BenchmarkStore(root=tmp_path / "benchmarks")
    store.save_aggregation(a1)
    loaded = store.load_aggregation("agg-det")
    assert isinstance(loaded, BenchmarkAggregation)
    assert loaded == a1
    assert loaded.run_ids == ("r1", "r2", "r3")
