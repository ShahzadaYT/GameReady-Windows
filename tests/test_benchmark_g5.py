"""Tests for Stage G5.1 — Benchmark Data Models and Atomic Storage (synthetic data only)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from travelready.benchmark import (
    BENCHMARK_SCHEMA_VERSION,
    CANDIDATE_STATE_CANDIDATE,
    DEFAULT_MAX_REPEATABILITY_CV,
    DEFAULT_MIN_VALID_RUNS,
    FRAME_METRIC_DEFINITIONS,
    MEASUREMENT_STATUS_ESTIMATED,
    MEASUREMENT_STATUS_MEASURED,
    MEASUREMENT_STATUS_UNAVAILABLE,
    PERFORMANCE_OUTCOME_NEGATIVE,
    RUN_STATUS_ABORTED,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_INVALID,
    BenchmarkAggregation,
    BenchmarkConditions,
    BenchmarkDeviceSnapshot,
    BenchmarkEvidenceCandidate,
    BenchmarkMeasurement,
    BenchmarkRun,
    BenchmarkStore,
    BenchmarkStoreError,
    BenchmarkValidationError,
    DuplicateRunError,
    MetricSummary,
    local_verified_kb_path,
)
from travelready.hardware import (
    PROCESSOR_FAMILIES,
    UNKNOWN,
    BatteryContext,
    DeviceContext,
    DisplayContext,
    GpuAdapterInfo,
    MemoryContext,
)
from travelready.optimiser.kb import MODE_BALANCED, bundled_kb_path


def _sample_device(device_id: str = "rog_ally_x", *, unknown_uma: bool = False) -> BenchmarkDeviceSnapshot:
    ctx = DeviceContext(
        device_id=device_id,
        device_label=device_id,
        manufacturer="ASUS",
        product_name=device_id,
        form_factor="handheld",
        processor_name="AMD Ryzen Z1 Extreme",
        processor_family=PROCESSOR_FAMILIES["amd_ryzen_z1_extreme"],
        memory=MemoryContext(
            physical_ram_mb=24576 if device_id == "rog_ally_x" else 16384,
            available_ram_mb=16384,
            configured_uma_mb=None if unknown_uma else 8192,
            dedicated_vram_mb=None,
            shared_gpu_memory_mb=None,
        ),
        gpus=(GpuAdapterInfo(name="AMD Radeon Graphics", vendor="amd", adapter_type="integrated"),),
        display=DisplayContext(width=1920, height=1080, refresh_hz=120),
        battery=BatteryContext(present=True, power_source="battery", charge_percent=85),
    )
    return BenchmarkDeviceSnapshot.from_device_context(
        ctx,
        snapshot_id=f"snap-{device_id}",
        captured_at="2026-11-13T12:30:00+00:00",
    )


def _sample_conditions() -> BenchmarkConditions:
    return BenchmarkConditions(
        game_id="steam:1091500",
        game_title="Cyberpunk 2077",
        game_version="2.12",
        version_source="steam_manifest",
        mode=MODE_BALANCED,
        warmup_seconds=30,
        measurement_seconds=60,
        power_source="battery",
        applied_settings={"shadow_quality": "medium", "upscaling_mode": "quality"},
        config_file_hashes={"UserSettings.json": "abc123"},
        resolution="1920x1080",
    )


def _sample_run(run_id: str, session_id: str = "sess-1", status: str = RUN_STATUS_COMPLETED) -> BenchmarkRun:
    return BenchmarkRun(
        run_id=run_id,
        session_id=session_id,
        status=status,
        created_at="2026-11-13T12:31:00+00:00",
        device_snapshot=_sample_device(),
        conditions=_sample_conditions(),
        measurements={
            "avg_fps": BenchmarkMeasurement(
                metric_name="avg_fps",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="fps",
                source="synthetic_trace",
                value=54.2,
                samples=(53.0, 54.2, 55.4),
                sample_interval_ms=1000,
                sample_count=3252,
                calculation_method=FRAME_METRIC_DEFINITIONS["avg_fps"]["calculation"],
            ),
            "package_power_w": BenchmarkMeasurement(
                metric_name="package_power_w",
                status=MEASUREMENT_STATUS_UNAVAILABLE,
                unit="W",
                source="unavailable",
                reason_unavailable="Unprivileged sensor not exposed on this OS configuration.",
            ),
        },
        failure_reason="Game crashed" if status == RUN_STATUS_FAILED else "",
        invalidity_reasons=("Power source switched mid-run",) if status == RUN_STATUS_INVALID else (),
    )


def test_1_2_model_construction_and_json_round_trip():
    run = _sample_run("run-001")
    raw = json.dumps(run.to_dict())
    restored = BenchmarkRun.from_dict(json.loads(raw))
    assert restored == run
    assert restored.is_valid_observation is True
    assert FRAME_METRIC_DEFINITIONS["fps_1_percent_low"]["unit"] == "fps"
    assert "frame_time_p99_ms" in FRAME_METRIC_DEFINITIONS["fps_1_percent_low"]["calculation"]


def test_3_schema_version_validation_and_forward_compat():
    run_dict = _sample_run("run-002").to_dict()
    run_dict["future_sensor_flag"] = "kept"
    restored = BenchmarkRun.from_dict(run_dict)
    assert restored.extra_fields["future_sensor_flag"] == "kept"

    bad = dict(run_dict)
    bad["schema_version"] = "g5.benchmark.v999"
    with pytest.raises(BenchmarkValidationError, match="schema_version"):
        BenchmarkRun.from_dict(bad)


def test_4_unknown_hardware_and_distinct_same_apu_devices():
    ally = _sample_device("rog_ally", unknown_uma=True)
    ally_x = _sample_device("rog_ally_x", unknown_uma=False)
    assert ally.device_id != ally_x.device_id
    assert ally.processor_family_id == ally_x.processor_family_id
    assert ally.configured_uma_mb is None
    assert "usable_vram_or_uma" in ally.unknown_factors


def test_5_6_measured_estimated_unavailable_validation():
    # Unavailable must have no numeric value
    with pytest.raises(BenchmarkValidationError):
        BenchmarkMeasurement(
            metric_name="avg_fps",
            status=MEASUREMENT_STATUS_UNAVAILABLE,
            unit="fps",
            source="none",
            value=60.0,
        )

    # Estimated must be rejected where measured is required
    est = BenchmarkMeasurement(
        metric_name="avg_fps",
        status=MEASUREMENT_STATUS_ESTIMATED,
        unit="fps",
        source="heuristic",
        value=45.0,
    )
    with pytest.raises(BenchmarkValidationError, match="requires measured data"):
        est.require_measured()

    meas = BenchmarkMeasurement(
        metric_name="avg_fps",
        status=MEASUREMENT_STATUS_MEASURED,
        unit="fps",
        source="synthetic",
        value=52.0,
    )
    assert meas.require_measured() == 52.0


def test_7_8_9_individual_runs_repeated_sessions_and_failed_vs_negative(tmp_path):
    store = BenchmarkStore(root=tmp_path / "benchmarks")
    r1 = _sample_run("run-r1", session_id="sess-repeat", status=RUN_STATUS_COMPLETED)
    r2 = _sample_run("run-r2", session_id="sess-repeat", status=RUN_STATUS_COMPLETED)
    r_fail = _sample_run("run-fail", session_id="sess-repeat", status=RUN_STATUS_FAILED)
    r_abort = _sample_run("run-abort", session_id="sess-repeat", status=RUN_STATUS_ABORTED)
    r_inv = _sample_run("run-inv", session_id="sess-repeat", status=RUN_STATUS_INVALID)

    for r in (r1, r2, r_fail, r_abort, r_inv):
        store.save_run(r)

    loaded = store.list_runs(session_id="sess-repeat")
    assert {r.run_id for r in loaded} == {"run-r1", "run-r2", "run-fail", "run-abort", "run-inv"}
    assert r1.is_valid_observation is True
    assert r_fail.is_valid_observation is False
    assert r_abort.is_valid_observation is False
    assert r_inv.is_valid_observation is False

    # Negative performance outcome represents valid observation where settings performed worse
    neg_cand = BenchmarkEvidenceCandidate(
        candidate_id="cand-neg-1",
        lifecycle_state=CANDIDATE_STATE_CANDIDATE,
        aggregation_id="agg-1",
        session_id="sess-repeat",
        source_run_ids=("run-r1", "run-r2"),
        game_id="steam:1091500",
        game_version="2.12",
        mode=MODE_BALANCED,
        performance_outcome=PERFORMANCE_OUTCOME_NEGATIVE,
        device_snapshot=_sample_device(),
        applied_settings={"shadow_quality": "ultra"},
        created_at="2026-11-13T12:35:00+00:00",
        failure_or_negative_reason="1% low FPS dropped below playable threshold on ultra shadows.",
    )
    store.save_candidate(neg_cand)
    assert store.load_candidate("cand-neg-1") == neg_cand


def test_10_aggregation_retains_original_run_ids(tmp_path):
    store = BenchmarkStore(root=tmp_path / "benchmarks")
    agg = BenchmarkAggregation(
        aggregation_id="agg-001",
        session_id="sess-1",
        run_ids=("run-001", "run-002", "run-003"),
        valid_run_count=3,
        total_run_count=3,
        min_valid_runs=DEFAULT_MIN_VALID_RUNS,
        max_repeatability_cv=DEFAULT_MAX_REPEATABILITY_CV,
        created_at="2026-11-13T12:35:00+00:00",
        metrics={
            "avg_fps": MetricSummary(
                metric_name="avg_fps",
                unit="fps",
                status=MEASUREMENT_STATUS_MEASURED,
                sample_run_count=3,
                mean=54.0,
                median=54.2,
                variance=0.5,
                stddev=0.71,
                min_val=53.2,
                max_val=54.6,
                repeatability_cv=0.013,
            )
        },
        confidence="high",
    )
    store.save_aggregation(agg)
    restored = store.load_aggregation("agg-001")
    assert restored == agg
    assert restored.run_ids == ("run-001", "run-002", "run-003")


def test_11_12_13_atomic_storage_no_overwrite_no_silent_discard_and_kb_paths(tmp_path, monkeypatch):
    store = BenchmarkStore(root=tmp_path / "benchmarks")
    run = _sample_run("run-unique")
    path = store.save_run(run)
    assert path.is_file()

    # Duplicate run IDs must never overwrite
    with pytest.raises(DuplicateRunError):
        store.save_run(run)

    # Corrupted JSON must raise BenchmarkStoreError, never silently discard
    bad_file = store.runs_dir / "run-corrupt.json"
    bad_file.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(BenchmarkStoreError):
        store.list_runs()

    # Local verified KB path uses apppaths and stays separate from bundled KB
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path / "appdata"))
    local_kb = local_verified_kb_path()
    assert local_kb.name == "local_verified.json"
    assert local_kb != bundled_kb_path()
    assert local_kb.parent.name == "kb"
