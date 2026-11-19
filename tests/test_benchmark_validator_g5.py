"""Tests for G5.4 Evidence Lifecycle and Validation (travelready.benchmark.validator)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Dict, Optional

import pytest

from travelready.benchmark.models import (
    BenchmarkConditions,
    BenchmarkDeviceSnapshot,
    BenchmarkMeasurement,
    BenchmarkRun,
    CANDIDATE_STATE_CANDIDATE,
    CANDIDATE_STATE_RAW,
    CANDIDATE_STATE_REJECTED,
    CANDIDATE_STATE_VALIDATED,
    CANDIDATE_STATE_VERIFIED,
    MEASUREMENT_STATUS_ESTIMATED,
    MEASUREMENT_STATUS_MEASURED,
    MEASUREMENT_STATUS_UNAVAILABLE,
    PERFORMANCE_OUTCOME_NEGATIVE,
    PERFORMANCE_OUTCOME_NEUTRAL,
    PERFORMANCE_OUTCOME_POSITIVE,
    PERFORMANCE_OUTCOME_UNESTABLISHED,
    RUN_STATUS_ABORTED,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_INVALID,
)
from travelready.benchmark.stats import aggregate_runs
from travelready.benchmark.store import BenchmarkStore
from travelready.benchmark.validator import (
    BenchmarkLifecycleError,
    approve_and_promote_candidate,
    create_candidate_from_runs,
    get_transition_history,
    reconsider_rejected_candidate,
    validate_candidate,
    validate_runs_and_aggregation,
)
from travelready.hardware import (
    PROCESSOR_FAMILIES,
    BatteryContext,
    DeviceContext,
    DisplayContext,
    GpuAdapterInfo,
    MemoryContext,
)
from travelready.identity import GameIdentity, Installation
from travelready.library import GameEntry
from travelready.optimiser.kb import (
    KnowledgeBase,
    MODE_MAX_PERFORMANCE,
    OUTCOME_NEGATIVE,
    OUTCOME_POSITIVE,
    PROVENANCE_VERIFIED,
    SOURCE_FIRST_PARTY_TEST,
    bundled_kb_path,
)
from travelready.optimiser.recommender import recommend_for_mode


def _make_snapshot(processor_family_id: str = "amd_ryzen_z1_extreme") -> BenchmarkDeviceSnapshot:
    return BenchmarkDeviceSnapshot(
        snapshot_id="snap_1",
        captured_at="2026-11-13T12:00:00Z",
        device_id="rog_ally_z1e",
        device_label="ROG Ally Z1 Extreme",
        form_factor="handheld",
        processor_family_id=processor_family_id,
        processor_name="AMD Ryzen Z1 Extreme",
        physical_ram_mb=16384,
        configured_uma_mb=4096,
        display_width=1920,
        display_height=1080,
    )


def _make_conditions(
    *,
    power_mode_label: str = "Performance",
    power_source: str = "ac",
    game_id: str = "elden_ring",
    game_version: str = "1.16.0",
    mode: str = MODE_MAX_PERFORMANCE,
    applied_settings: Optional[Dict[str, str]] = None,
    config_file_hashes: Optional[Dict[str, str]] = None,
) -> BenchmarkConditions:
    return BenchmarkConditions(
        game_id=game_id,
        game_title="ELDEN RING",
        game_version=game_version,
        mode=mode,
        power_source=power_source,
        power_mode_label=power_mode_label,
        resolution="1920x1080",
        applied_settings=applied_settings
        if applied_settings is not None
        else {"shadow_quality": "low", "display_mode": "fullscreen"},
        config_file_hashes=config_file_hashes if config_file_hashes is not None else {"ini": "bbb"},
    )


def _make_run(
    run_id: str,
    *,
    status: str = RUN_STATUS_COMPLETED,
    failure_reason: str = "",
    game_id: str = "elden_ring",
    game_version: str = "1.16.0",
    mode: str = MODE_MAX_PERFORMANCE,
    processor_family_id: str = "amd_ryzen_z1_extreme",
    applied_settings: Optional[Dict[str, str]] = None,
    config_file_hashes: Optional[Dict[str, str]] = None,
    conditions: Optional[BenchmarkConditions] = None,
    fps_avg: Optional[float] = 60.0,
    fps_status: str = MEASUREMENT_STATUS_MEASURED,
    frame_time_p95_ms: Optional[float] = None,
    battery_drain_mw: Optional[float] = None,
) -> BenchmarkRun:
    measurements: Dict[str, BenchmarkMeasurement] = {}
    if fps_avg is not None or fps_status != MEASUREMENT_STATUS_MEASURED:
        measurements["fps_avg"] = BenchmarkMeasurement(
            metric_name="fps_avg",
            value=fps_avg,
            unit="fps",
            status=fps_status,
            source="presentmon_csv",
        )
    if frame_time_p95_ms is not None:
        measurements["frame_time_p95_ms"] = BenchmarkMeasurement(
            metric_name="frame_time_p95_ms",
            value=frame_time_p95_ms,
            unit="ms",
            status=MEASUREMENT_STATUS_MEASURED,
            source="presentmon_csv",
        )
    if battery_drain_mw is not None:
        measurements["battery_drain_mw"] = BenchmarkMeasurement(
            metric_name="battery_drain_mw",
            value=battery_drain_mw,
            unit="mW",
            status=MEASUREMENT_STATUS_MEASURED,
            source="windows_battery",
        )

    return BenchmarkRun(
        run_id=run_id,
        session_id="sess_test_1",
        status=status,
        created_at="2026-11-13T12:00:00Z",
        started_at="2026-11-13T12:00:00Z",
        ended_at="2026-11-13T12:01:00Z",
        device_snapshot=_make_snapshot(processor_family_id=processor_family_id),
        conditions=conditions
        or _make_conditions(
            game_id=game_id,
            game_version=game_version,
            mode=mode,
            applied_settings=applied_settings,
            config_file_hashes=config_file_hashes,
        ),
        measurements=measurements,
        failure_reason=failure_reason,
    )


def _valid_runs(fps_values=(60.0, 61.0, 59.5)) -> list[BenchmarkRun]:
    return [_make_run(f"run_{i}", fps_avg=v) for i, v in enumerate(fps_values, start=1)]


def test_valid_runs_validate_to_validated_never_verified(tmp_path: Path) -> None:
    store = BenchmarkStore(root=tmp_path / "bench")
    runs = _valid_runs()
    agg = aggregate_runs(runs, aggregation_id="agg_1", primary_metric="fps_avg")
    cand = create_candidate_from_runs(
        runs,
        aggregation=agg,
        performance_outcome=PERFORMANCE_OUTCOME_POSITIVE,
        store=store,
    )
    assert cand.lifecycle_state == CANDIDATE_STATE_CANDIDATE

    cand, result = validate_candidate(cand, runs, agg, store=store)
    assert result.passed is True
    assert cand.lifecycle_state == CANDIDATE_STATE_VALIDATED
    assert cand.lifecycle_state != CANDIDATE_STATE_VERIFIED
    assert cand.promoted_evidence_id is None
    history = get_transition_history(cand)
    assert [(h.from_state, h.to_state) for h in history] == [
        (CANDIDATE_STATE_RAW, CANDIDATE_STATE_CANDIDATE),
        (CANDIDATE_STATE_CANDIDATE, CANDIDATE_STATE_VALIDATED),
    ]


@pytest.mark.parametrize("bad_status", [RUN_STATUS_FAILED, RUN_STATUS_ABORTED, RUN_STATUS_INVALID])
def test_execution_failures_are_rejected(bad_status: str) -> None:
    runs = _valid_runs()
    runs[1] = replace(runs[1], status=bad_status, failure_reason="Game crashed")
    result = validate_runs_and_aggregation(runs)
    assert result.passed is False
    assert result.checks["execution_status_completed"] is False
    assert any(bad_status in r for r in result.rejection_reasons)


def test_negative_performance_outcome_on_completed_runs_validates() -> None:
    runs = _valid_runs((22.0, 22.5, 21.8))
    agg = aggregate_runs(runs, aggregation_id="agg_neg", primary_metric="fps_avg")
    cand = create_candidate_from_runs(runs, aggregation=agg, performance_outcome=PERFORMANCE_OUTCOME_NEGATIVE)
    cand, result = validate_candidate(cand, runs, agg)
    assert result.passed is True
    assert cand.lifecycle_state == CANDIDATE_STATE_VALIDATED


def test_estimated_measurement_rejected_as_measured_evidence() -> None:
    runs = _valid_runs()
    runs[0].measurements["fps_avg"] = BenchmarkMeasurement(
        metric_name="fps_avg",
        value=60.0,
        unit="fps",
        status=MEASUREMENT_STATUS_ESTIMATED,
        source="heuristic",
    )
    result = validate_runs_and_aggregation(runs)
    assert result.passed is False
    assert "fps_avg" in result.non_qualifying_metrics
    assert any("estimated" in r.lower() for r in result.rejection_reasons)


def test_unavailable_measurement_cannot_qualify() -> None:
    runs = [
        _make_run(f"run_{i}", fps_avg=None, fps_status=MEASUREMENT_STATUS_UNAVAILABLE)
        for i in range(1, 4)
    ]
    result = validate_runs_and_aggregation(runs)
    assert result.passed is False
    assert result.checks["has_qualifying_metric"] is False


def test_metric_specific_validation_independent() -> None:
    # Missing FPS does not invalidate valid battery drain
    battery_runs = [
        _make_run(
            f"run_b_{i}",
            fps_avg=None,
            fps_status=MEASUREMENT_STATUS_UNAVAILABLE,
            battery_drain_mw=15200.0 + i * 50,
        )
        for i in range(1, 4)
    ]
    res_b = validate_runs_and_aggregation(battery_runs)
    assert res_b.passed is True
    assert "battery_drain_mw" in res_b.qualifying_metrics
    assert "fps_avg" in res_b.non_qualifying_metrics

    # Missing battery does not invalidate valid frame-time
    ft_runs = [
        _make_run(
            f"run_ft_{i}",
            fps_avg=None,
            fps_status=MEASUREMENT_STATUS_UNAVAILABLE,
            frame_time_p95_ms=16.5 + i * 0.1,
        )
        for i in range(1, 4)
    ]
    res_ft = validate_runs_and_aggregation(ft_runs)
    assert res_ft.passed is True
    assert "frame_time_p95_ms" in res_ft.qualifying_metrics


def test_missing_game_version_or_hardware_or_non_canonical_setting_rejected() -> None:
    bad_ver = _valid_runs()
    bad_ver[0] = replace(bad_ver[0], conditions=replace(bad_ver[0].conditions, game_version="unknown"))
    assert validate_runs_and_aggregation(bad_ver).checks["game_version"] is False

    bad_hw = _valid_runs()
    bad_hw[0] = replace(bad_hw[0], device_snapshot=_make_snapshot(processor_family_id="not_a_real_family"))
    assert validate_runs_and_aggregation(bad_hw).checks["hardware_context"] is False

    bad_set = _valid_runs()
    bad_set[0].conditions.applied_settings["totally_made_up_setting"] = "high"
    assert validate_runs_and_aggregation(bad_set).checks["canonical_settings"] is False


def test_config_hash_mismatch_and_required_hashes() -> None:
    runs = _valid_runs()
    runs[2] = replace(runs[2], conditions=replace(runs[2].conditions, config_file_hashes={"ini": "different_hash"}))
    res = validate_runs_and_aggregation(runs)
    assert res.passed is False
    assert res.checks["config_hashes_consistent"] is False

    no_hash_runs = [_make_run(f"r_{i}", config_file_hashes={}) for i in range(1, 4)]
    res_req = validate_runs_and_aggregation(no_hash_runs, require_config_hashes=True)
    assert res_req.passed is False
    assert res_req.checks["config_hashes_consistent"] is False


def test_comparability_repeatability_and_min_runs_rejected() -> None:
    # Mixed power_source -> comparability failure
    mixed = _valid_runs()
    mixed[1] = replace(mixed[1], conditions=_make_conditions(power_source="battery"))
    assert validate_runs_and_aggregation(mixed).checks["comparability"] is False

    # High CV -> repeatability failure
    noisy = _valid_runs((20.0, 90.0, 45.0))
    assert validate_runs_and_aggregation(noisy).checks["repeatability"] is False

    # Too few runs
    two_runs = _valid_runs((60.0, 60.5))
    assert validate_runs_and_aggregation(two_runs).checks["min_valid_runs"] is False


def test_reconsider_rejected_candidate_preserves_history(tmp_path: Path) -> None:
    store = BenchmarkStore(root=tmp_path / "bench")
    noisy = _valid_runs((20.0, 90.0, 45.0))
    agg = aggregate_runs(noisy, aggregation_id="agg_noisy", primary_metric="fps_avg")
    cand = create_candidate_from_runs(noisy, aggregation=agg, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE, store=store)
    cand, _ = validate_candidate(cand, noisy, agg, store=store)
    assert cand.lifecycle_state == CANDIDATE_STATE_REJECTED
    prior_len = len(get_transition_history(cand))

    cand = reconsider_rejected_candidate(cand, reason="Re-testing with cleaner runs", actor="qa_user", store=store)
    assert cand.lifecycle_state == CANDIDATE_STATE_CANDIDATE
    reloaded = store.load_candidate(cand.candidate_id)
    assert len(get_transition_history(reloaded)) == prior_len + 1
    assert get_transition_history(reloaded)[-1].from_state == CANDIDATE_STATE_REJECTED
    assert get_transition_history(reloaded)[-1].to_state == CANDIDATE_STATE_CANDIDATE


def test_promotion_requires_validated_and_explicit_approval(tmp_path: Path) -> None:
    runs = _valid_runs()
    cand = create_candidate_from_runs(runs, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE)

    # Cannot promote from CANDIDATE directly
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "local_verified.json"
        )

    cand, _ = validate_candidate(cand, runs)
    assert cand.lifecycle_state == CANDIDATE_STATE_VALIDATED

    # Cannot promote with approved=False or empty reviewer/source
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand, approved=False, reviewer="alice", approval_source="cli", kb_path=tmp_path / "local_verified.json"
        )
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="", approval_source="cli", kb_path=tmp_path / "local_verified.json"
        )
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="", kb_path=tmp_path / "local_verified.json"
        )


@pytest.mark.parametrize("bad_outcome", [PERFORMANCE_OUTCOME_NEUTRAL, PERFORMANCE_OUTCOME_UNESTABLISHED])
def test_neutral_or_unestablished_cannot_promote_to_g2_verified(bad_outcome: str, tmp_path: Path) -> None:
    runs = _valid_runs()
    cand = create_candidate_from_runs(runs, performance_outcome=bad_outcome)
    cand, _ = validate_candidate(cand, runs)
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "local_verified.json"
        )


def test_promote_persists_to_local_verified_kb_and_feeds_g4_recommender(tmp_path: Path) -> None:
    store = BenchmarkStore(root=tmp_path / "bench")
    kb_path = tmp_path / "kb" / "local_verified.json"
    runs = _valid_runs((62.0, 62.5, 61.8))
    agg = aggregate_runs(runs, aggregation_id="agg_perf_1", primary_metric="fps_avg")

    cand = create_candidate_from_runs(
        runs,
        aggregation=agg,
        performance_outcome=PERFORMANCE_OUTCOME_POSITIVE,
        store=store,
    )
    cand, res = validate_candidate(cand, runs, agg, store=store)

    cand, record = approve_and_promote_candidate(
        cand,
        approved=True,
        reviewer="shahzad",
        approval_source="manual_cli",
        validation_result=res,
        evidence_id="ev_local_elden_perf_1",
        game_title="ELDEN RING",
        aggregation=agg,
        kb_path=kb_path,
        store=store,
    )

    assert record.provenance == PROVENANCE_VERIFIED
    assert record.source_type == SOURCE_FIRST_PARTY_TEST
    assert record.outcome == OUTCOME_POSITIVE
    assert cand.lifecycle_state == CANDIDATE_STATE_VERIFIED
    assert cand.promoted_evidence_id == "ev_local_elden_perf_1"
    assert kb_path.exists()

    # Duplicate evidence_id rejected
    cand2 = create_candidate_from_runs(runs, aggregation=agg, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE)
    cand2, res2 = validate_candidate(cand2, runs, agg)
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand2,
            approved=True,
            reviewer="shahzad",
            approval_source="manual_cli",
            validation_result=res2,
            evidence_id="ev_local_elden_perf_1",
            kb_path=kb_path,
        )

    # Loads cleanly via G2 KnowledgeBase and feeds G4 recommender
    kb = KnowledgeBase.load([kb_path])
    entry = GameEntry(name="ELDEN RING", launcher="steam", game_version="1.16.0")
    game_entry = kb.find_for_entry(entry)
    assert game_entry is not None
    assert len(kb.evidence_for_game("elden_ring")) == 1

    identity = GameIdentity(
        key="eldenring",
        canonical_title="ELDEN RING",
        installations=[Installation(entry=entry)],
    )
    device_ctx = DeviceContext(
        device_id="rog_ally_z1e",
        device_label="ROG Ally Z1 Extreme",
        manufacturer="ASUS",
        product_name="ROG Ally Z1 Extreme",
        form_factor="handheld",
        processor_name="amd_ryzen_z1_extreme",
        processor_family=PROCESSOR_FAMILIES["amd_ryzen_z1_extreme"],
        memory=MemoryContext(
            physical_ram_mb=16384,
            available_ram_mb=12288,
            configured_uma_mb=4096,
            dedicated_vram_mb=None,
            shared_gpu_memory_mb=None,
        ),
        gpus=(
            GpuAdapterInfo(
                name="AMD Radeon Graphics",
                vendor="amd",
                adapter_type="integrated",
                configured_uma_mb=4096,
                dedicated_vram_mb=None,
            ),
        ),
        display=DisplayContext(width=1920, height=1080, refresh_hz=120),
        battery=BatteryContext(present=True, power_source="ac"),
    )
    rec_set = recommend_for_mode(identity, game_entry, device_ctx, kb, mode=MODE_MAX_PERFORMANCE)
    by_setting = {r.canonical_setting: r for r in rec_set.recommendations}
    assert "shadow_quality" in by_setting
    assert by_setting["shadow_quality"].recommended_value == "low"
    assert by_setting["shadow_quality"].provenance == PROVENANCE_VERIFIED


def test_refuses_writing_to_bundled_kb_path() -> None:
    runs = _valid_runs()
    cand = create_candidate_from_runs(runs, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE)
    cand, res = validate_candidate(cand, runs)
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand,
            approved=True,
            reviewer="alice",
            approval_source="cli",
            validation_result=res,
            kb_path=bundled_kb_path(),
        )


def test_negative_outcome_promotion_sets_negative_g2_outcome(tmp_path: Path) -> None:
    kb_path = tmp_path / "kb" / "local_verified.json"
    runs = _valid_runs((21.0, 21.3, 20.9))
    cand = create_candidate_from_runs(runs, performance_outcome=PERFORMANCE_OUTCOME_NEGATIVE)
    cand = replace(cand, failure_or_negative_reason="Stutter below 25 FPS target")
    cand, res = validate_candidate(cand, runs)

    cand, record = approve_and_promote_candidate(
        cand,
        approved=True,
        reviewer="alice",
        approval_source="manual_cli",
        validation_result=res,
        kb_path=kb_path,
    )
    assert record.outcome == OUTCOME_NEGATIVE
    assert record.provenance == PROVENANCE_VERIFIED
    assert KnowledgeBase.load([kb_path]).evidence_for_game("elden_ring")[0].outcome == OUTCOME_NEGATIVE


# --------------------------------------------------------------------------
# G5.6 Hardening Tests
# --------------------------------------------------------------------------


@pytest.mark.parametrize("bad_device_id", ["", "   ", "unknown"])
def test_g5_6_missing_empty_or_unknown_device_id_rejected(bad_device_id: str) -> None:
    runs = _valid_runs()
    bad_snap = replace(runs[0].device_snapshot, device_id="placeholder", device_label="rog_ally_z1e")
    object.__setattr__(bad_snap, "device_id", bad_device_id)
    runs[0] = replace(runs[0], device_snapshot=bad_snap)

    res = validate_runs_and_aggregation(runs)
    assert res.passed is False
    assert res.checks["device_identity"] is False
    assert "device_snapshot.device_id" in res.missing_information
    # Original run record preserved untouched
    assert runs[0].device_snapshot.device_id == bad_device_id
    assert runs[0].device_snapshot.device_label == "rog_ally_z1e"


def test_g5_6_display_label_never_becomes_device_identity_in_evidence() -> None:
    from travelready.benchmark.validator import _build_hardware_applicability

    snap = replace(_make_snapshot(), device_id="unknown", device_label="rog_ally_z1e")
    hw = _build_hardware_applicability(snap)
    assert hw.device_model == "unknown"


def test_g5_6_distinct_same_apu_devices_remain_separate(tmp_path: Path) -> None:
    kb_path = tmp_path / "kb" / "local_verified.json"
    runs = _valid_runs()
    snap = replace(_make_snapshot(), device_id="legion_go_z1e", device_label="Legion Go")
    runs = [replace(r, device_snapshot=snap) for r in runs]
    cand = create_candidate_from_runs(runs, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE)
    cand, res = validate_candidate(cand, runs)
    _, record = approve_and_promote_candidate(
        cand,
        approved=True,
        reviewer="alice",
        approval_source="cli",
        validation_result=res,
        kb_path=kb_path,
    )
    assert record.hardware.device_model == "legion_go_z1e"
    assert record.hardware.processor_family_id == "amd_ryzen_z1_extreme"


def test_g5_6_caller_constructed_validated_candidate_cannot_bypass(tmp_path: Path) -> None:
    from travelready.benchmark.models import BenchmarkEvidenceCandidate
    from travelready.benchmark.validator import ValidationResult

    runs = _valid_runs()
    cand = create_candidate_from_runs(runs, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE)
    forged_empty = replace(cand, lifecycle_state=CANDIDATE_STATE_VALIDATED, validation_checks={})
    forged_booleans = replace(
        cand,
        lifecycle_state=CANDIDATE_STATE_VALIDATED,
        validation_checks={
            "has_qualifying_metric": True,
            "execution_status_completed": True,
            "comparability": True,
            "repeatability": True,
        },
    )

    # Without validation_result or runs -> fails closed
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            forged_empty, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json"
        )
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            forged_booleans, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json"
        )

    # Caller-constructed ValidationResult without trusted HMAC digest -> fails closed
    forged_vr = ValidationResult(
        passed=True,
        checks=dict(forged_booleans.validation_checks),
        qualifying_metrics=["fps_avg"],
        source_run_ids=[r.run_id for r in runs],
        candidate_id=forged_booleans.candidate_id,
    )
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            forged_booleans,
            approved=True,
            reviewer="alice",
            approval_source="cli",
            validation_result=forged_vr,
            kb_path=tmp_path / "lv.json",
        )


def test_g5_6_validation_result_bound_to_candidate_and_rejects_stale_changes(tmp_path: Path) -> None:
    runs = _valid_runs()
    cand1 = create_candidate_from_runs(runs, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE, candidate_id="cand_a")
    cand1, res1 = validate_candidate(cand1, runs)

    cand2 = create_candidate_from_runs(runs, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE, candidate_id="cand_b")
    cand2, _ = validate_candidate(cand2, runs)

    # Mismatched candidate_id rejected
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand2,
            approved=True,
            reviewer="alice",
            approval_source="cli",
            validation_result=res1,
            kb_path=tmp_path / "lv.json",
        )

    # Altering candidate after validation invalidates fingerprint
    stale = replace(cand1, applied_settings={"shadow_quality": "ultra"})
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            stale,
            approved=True,
            reviewer="alice",
            approval_source="cli",
            validation_result=res1,
            kb_path=tmp_path / "lv.json",
        )


def test_g5_6_cross_process_promotion_with_runs_revalidates(tmp_path: Path) -> None:
    store = BenchmarkStore(root=tmp_path / "bench")
    kb_path = tmp_path / "kb" / "local_verified.json"
    runs = _valid_runs()
    for r in runs:
        store.save_run(r)
    agg = aggregate_runs(runs, aggregation_id="agg_cross_1", primary_metric="fps_avg")
    store.save_aggregation(agg)
    cand = create_candidate_from_runs(runs, aggregation=agg, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE, store=store)
    cand, _ = validate_candidate(cand, runs, agg, store=store)

    # Reloaded in a simulated new process (store only, no in-memory validation_result)
    reloaded_cand = store.load_candidate(cand.candidate_id)
    promoted_cand, record = approve_and_promote_candidate(
        reloaded_cand,
        approved=True,
        reviewer="alice",
        approval_source="cli",
        kb_path=kb_path,
        store=store,
    )
    assert promoted_cand.lifecycle_state == CANDIDATE_STATE_VERIFIED
    assert record.provenance == PROVENANCE_VERIFIED


def test_g5_6_duplicate_bundled_evidence_id_rejected(tmp_path: Path) -> None:
    import json

    bundled_path = tmp_path / "bundled.json"
    local_path = tmp_path / "local_verified.json"
    bundled_payload = {
        "schema_version": "1",
        "games": [{"game_id": "elden_ring", "title": "ELDEN RING"}],
        "evidence": [
            {
                "evidence_id": "ev_bundled_dup",
                "game_id": "elden_ring",
                "provenance": "COMMUNITY_RECOMMENDED",
                "outcome": "untested",
                "source_type": "community_guide",
                "source": "Bundled",
                "mode": MODE_MAX_PERFORMANCE,
                "hardware": {"processor_family_id": "amd_ryzen_z1_extreme", "device_model": "rog_ally_z1e"},
                "settings": {"shadow_quality": "medium"},
            }
        ],
    }
    bundled_path.write_text(json.dumps(bundled_payload), encoding="utf-8")

    runs = _valid_runs()
    cand = create_candidate_from_runs(runs, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE)
    cand, res = validate_candidate(cand, runs)

    with pytest.raises(BenchmarkLifecycleError, match="bundled KB"):
        approve_and_promote_candidate(
            cand,
            approved=True,
            reviewer="alice",
            approval_source="cli",
            validation_result=res,
            evidence_id="ev_bundled_dup",
            kb_path=local_path,
            bundled_path=bundled_path,
        )
    assert not local_path.exists()
    assert json.loads(bundled_path.read_text(encoding="utf-8")) == bundled_payload


# --------------------------------------------------------------------------
# G5.7 Authoritative Cross-Process Trust Adversarial Tests
# --------------------------------------------------------------------------


def _persist_valid_session(tmp_path: Path):
    store = BenchmarkStore(root=tmp_path / "bench")
    runs = _valid_runs()
    for r in runs:
        store.save_run(r)
    agg = aggregate_runs(runs, aggregation_id="agg_auth_1", primary_metric="fps_avg")
    store.save_aggregation(agg)
    cand = create_candidate_from_runs(
        runs, aggregation=agg, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE, store=store
    )
    cand, _ = validate_candidate(cand, runs, agg, store=store)
    return store, runs, agg, cand


def test_g5_7_cross_process_without_store_rejected(tmp_path: Path) -> None:
    _, runs, agg, cand = _persist_valid_session(tmp_path)
    with pytest.raises(BenchmarkLifecycleError, match="BenchmarkStore"):
        approve_and_promote_candidate(
            cand,
            approved=True,
            reviewer="alice",
            approval_source="cli",
            runs=runs,
            aggregation=agg,
            kb_path=tmp_path / "lv.json",
            store=None,
        )


def test_g5_7_synthetic_runs_and_fabricated_aggregation_cannot_bypass_store(tmp_path: Path) -> None:
    store = BenchmarkStore(root=tmp_path / "bench")
    runs = _valid_runs()
    agg = aggregate_runs(runs, aggregation_id="agg_fake_1", primary_metric="fps_avg")
    cand = create_candidate_from_runs(
        runs, aggregation=agg, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE, store=store
    )
    cand, _ = validate_candidate(cand, runs, agg, store=store)

    # Runs and aggregation were never persisted to store -> rejected even if passed in-memory
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand,
            approved=True,
            reviewer="alice",
            approval_source="cli",
            runs=runs,
            aggregation=agg,
            kb_path=tmp_path / "lv.json",
            store=store,
        )


def test_g5_7_persisted_run_modified_after_validation_rejected(tmp_path: Path) -> None:
    store, runs, _, cand = _persist_valid_session(tmp_path)
    # Tamper with persisted run on disk (change fps_avg)
    tampered_run = replace(
        runs[0],
        measurements={
            "fps_avg": BenchmarkMeasurement(
                metric_name="fps_avg", value=120.0, unit="fps", status=MEASUREMENT_STATUS_MEASURED, source="presentmon_csv"
            )
        },
    )
    (store.runs_dir / f"{runs[0].run_id}.json").write_text(
        __import__("json").dumps(tampered_run.to_dict(), indent=2), encoding="utf-8"
    )
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )


def test_g5_7_candidate_altered_after_validation_rejected(tmp_path: Path) -> None:
    store, _, _, cand = _persist_valid_session(tmp_path)
    altered = replace(cand, performance_outcome=PERFORMANCE_OUTCOME_NEGATIVE)
    with pytest.raises(BenchmarkLifecycleError, match="does not match persisted"):
        approve_and_promote_candidate(
            altered, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )


def test_g5_7_runs_from_different_session_rejected(tmp_path: Path) -> None:
    store, runs, _, cand = _persist_valid_session(tmp_path)
    other_run = replace(runs[0], session_id="sess_other")
    (store.runs_dir / f"{runs[0].run_id}.json").write_text(
        __import__("json").dumps(other_run.to_dict(), indent=2), encoding="utf-8"
    )
    with pytest.raises(BenchmarkLifecycleError, match="session"):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )


def test_g5_7_aggregation_mismatched_membership_or_metrics_rejected(tmp_path: Path) -> None:
    import json

    store, runs, agg, cand = _persist_valid_session(tmp_path)
    # 1. Mismatched run_ids in persisted aggregation
    bad_agg_ids = replace(agg, run_ids=("run_1", "run_2", "run_999"))
    (store.aggregations_dir / f"{agg.aggregation_id}.json").write_text(
        json.dumps(bad_agg_ids.to_dict(), indent=2), encoding="utf-8"
    )
    with pytest.raises(BenchmarkLifecycleError, match="run_ids"):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )

    # 2. Fabricated mean in persisted aggregation metrics
    tampered_summary = replace(agg.metrics["fps_avg"], mean=999.0)
    bad_agg_metrics = replace(agg, metrics={"fps_avg": tampered_summary})
    (store.aggregations_dir / f"{agg.aggregation_id}.json").write_text(
        json.dumps(bad_agg_metrics.to_dict(), indent=2), encoding="utf-8"
    )
    with pytest.raises(BenchmarkLifecycleError, match="disagrees with recomputed"):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )


def test_g5_7_inconsistent_positive_outcome_with_zero_fps_rejected(tmp_path: Path) -> None:
    store = BenchmarkStore(root=tmp_path / "bench")
    runs = _valid_runs((0.0, 0.0, 0.0))
    for r in runs:
        store.save_run(r)
    agg = aggregate_runs(runs, aggregation_id="agg_zero", primary_metric="fps_avg")
    store.save_aggregation(agg)
    cand = create_candidate_from_runs(
        runs, aggregation=agg, performance_outcome=PERFORMANCE_OUTCOME_POSITIVE, store=store
    )
    cand_rejected, _ = validate_candidate(cand, runs, agg, store=store)
    assert cand_rejected.lifecycle_state == CANDIDATE_STATE_REJECTED

    # Even if a persisted candidate is forced to VALIDATED with 0.0 FPS, store revalidation rejects it
    forced = replace(cand, lifecycle_state=CANDIDATE_STATE_VALIDATED)
    store.save_candidate(forced)
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            forced, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )


def test_g5_7_missing_persisted_candidate_run_or_aggregation_rejected(tmp_path: Path) -> None:
    store, runs, agg, cand = _persist_valid_session(tmp_path)
    # Missing aggregation
    (store.aggregations_dir / f"{agg.aggregation_id}.json").unlink()
    with pytest.raises(BenchmarkLifecycleError, match="aggregation"):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )

    # Missing run
    store.save_aggregation(agg)
    (store.runs_dir / f"{runs[1].run_id}.json").unlink()
    with pytest.raises(BenchmarkLifecycleError, match="source run"):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )

    # Missing candidate
    store.save_run(runs[1])
    (store.candidates_dir / f"{cand.candidate_id}.json").unlink()
    with pytest.raises(BenchmarkLifecycleError, match="candidate"):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )


def test_g5_7_duplicate_source_run_ids_and_estimated_persisted_run_rejected(tmp_path: Path) -> None:
    import json

    store, runs, _, cand = _persist_valid_session(tmp_path)
    dup_cand = replace(cand, source_run_ids=("run_1", "run_1", "run_2"))
    store.save_candidate(dup_cand)
    with pytest.raises(BenchmarkLifecycleError, match="duplicate"):
        approve_and_promote_candidate(
            dup_cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )

    # Restore valid candidate, but make persisted run estimated
    store.save_candidate(cand)
    est_run = replace(
        runs[0],
        measurements={
            "fps_avg": BenchmarkMeasurement(
                metric_name="fps_avg", value=60.0, unit="fps", status=MEASUREMENT_STATUS_ESTIMATED, source="heuristic"
            )
        },
    )
    (store.runs_dir / f"{runs[0].run_id}.json").write_text(
        json.dumps(est_run.to_dict(), indent=2), encoding="utf-8"
    )
    with pytest.raises(BenchmarkLifecycleError):
        approve_and_promote_candidate(
            cand, approved=True, reviewer="alice", approval_source="cli", kb_path=tmp_path / "lv.json", store=store
        )
