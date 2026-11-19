"""Tests for G5.5 Closed-Loop Recommendation Refinement (travelready.benchmark.refinement)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Optional

import pytest

from travelready.benchmark.models import (
    BenchmarkConditions,
    BenchmarkDeviceSnapshot,
    BenchmarkMeasurement,
    BenchmarkRun,
    MEASUREMENT_STATUS_MEASURED,
    PERFORMANCE_OUTCOME_NEGATIVE,
    PERFORMANCE_OUTCOME_POSITIVE,
    RUN_STATUS_COMPLETED,
)
from travelready.benchmark.refinement import (
    RecommendationRefinementReport,
    diff_recommendation_sets,
    refine_recommendations_with_local_kb,
)
from travelready.benchmark.stats import aggregate_runs
from travelready.benchmark.store import BenchmarkStore
from travelready.benchmark.validator import (
    approve_and_promote_candidate,
    create_candidate_from_runs,
    validate_candidate,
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
from travelready.optimiser.diff import plan_from_recommendation_set
from travelready.optimiser.kb import (
    KB_SCHEMA_VERSION,
    KnowledgeBase,
    MODE_BALANCED,
    MODE_MAX_BATTERY,
    MODE_MAX_PERFORMANCE,
    OUTCOME_UNTESTED,
    PROVENANCE_COMMUNITY_RECOMMENDED,
    PROVENANCE_VERIFIED,
    SOURCE_COMMUNITY_GUIDE,
)
from travelready.optimiser.recommender import recommend_for_mode


def _make_device_ctx(
    device_id: str = "rog_ally_z1e",
    device_label: str = "ROG Ally Z1 Extreme",
    family_id: str = "amd_ryzen_z1_extreme",
) -> DeviceContext:
    return DeviceContext(
        device_id=device_id,
        device_label=device_label,
        manufacturer="ASUS" if "ally" in device_id else "Lenovo",
        product_name=device_label,
        form_factor="handheld",
        processor_name=family_id,
        processor_family=PROCESSOR_FAMILIES[family_id],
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


def _make_identity(version: str = "1.16.0") -> GameIdentity:
    entry = GameEntry(
        name="ELDEN RING",
        launcher="steam",
        launch_target="steam://rungameid/1245620",
        game_version=version,
    )
    return GameIdentity(
        key="eldenring",
        canonical_title="ELDEN RING",
        installations=[Installation(entry=entry)],
    )


def _write_baseline_kb(path: Path) -> None:
    payload = {
        "schema_version": KB_SCHEMA_VERSION,
        "games": [
            {
                "game_id": "elden_ring",
                "title": "ELDEN RING",
                "steam_appid": "1245620",
                "executables": ["eldenring.exe"],
                "known_versions": ["1.16.0"],
                "engine": "proprietary",
                "demand_tier": "aaa_heavy",
                "supported_schemas": ["elden_ring_xml_v1"],
                "supported_settings": ["shadow_quality", "display_mode"],
                "unsupported_settings": ["motion_blur"],
                "mode_profiles": {
                    MODE_MAX_PERFORMANCE: {
                        "evidence_ids": ["ev_comm_perf_1"],
                        "settings": {"shadow_quality": "medium"},
                    }
                },
            }
        ],
        "evidence": [
            {
                "evidence_id": "ev_comm_perf_1",
                "game_id": "elden_ring",
                "provenance": PROVENANCE_COMMUNITY_RECOMMENDED,
                "outcome": OUTCOME_UNTESTED,
                "source_type": SOURCE_COMMUNITY_GUIDE,
                "source": "Community Guide",
                "source_url": "https://rogallylife.com/2023/06/01/elden-ring-rog-ally-game-settings/",
                "recorded_at": "2026-10-01T00:00:00Z",
                "game_version": "1.16.0",
                "mode": MODE_MAX_PERFORMANCE,
                "hardware": {
                    "processor_family_id": "amd_ryzen_z1_extreme",
                    "device_model": "rog_ally_z1e",
                    "ram_gb": 16,
                    "configured_uma_mb": 4096,
                    "display_resolution": "1920x1080",
                },
                "settings": {"shadow_quality": "medium"},
            }
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _make_runs(
    *,
    fps_values=(62.0, 62.5, 61.8),
    device_id: str = "rog_ally_z1e",
    mode: str = MODE_MAX_PERFORMANCE,
    game_version: str = "1.16.0",
    applied_settings: Optional[Dict[str, str]] = None,
) -> list[BenchmarkRun]:
    snap = BenchmarkDeviceSnapshot(
        snapshot_id="snap_1",
        captured_at="2026-11-13T12:00:00Z",
        device_id=device_id,
        device_label="ROG Ally Z1 Extreme",
        form_factor="handheld",
        processor_family_id="amd_ryzen_z1_extreme",
        processor_name="AMD Ryzen Z1 Extreme",
        physical_ram_mb=16384,
        configured_uma_mb=4096,
        display_width=1920,
        display_height=1080,
    )
    runs: list[BenchmarkRun] = []
    for idx, fps in enumerate(fps_values, start=1):
        cond = BenchmarkConditions(
            game_id="elden_ring",
            game_title="ELDEN RING",
            game_version=game_version,
            mode=mode,
            power_source="ac",
            power_mode_label="Performance",
            resolution="1920x1080",
            applied_settings=applied_settings
            if applied_settings is not None
            else {"shadow_quality": "low", "display_mode": "fullscreen"},
            config_file_hashes={"xml": "hash_v1"},
        )
        runs.append(
            BenchmarkRun(
                run_id=f"run_{idx}",
                session_id="sess_g5_5",
                status=RUN_STATUS_COMPLETED,
                created_at="2026-11-13T12:00:00Z",
                started_at="2026-11-13T12:00:00Z",
                ended_at="2026-11-13T12:01:00Z",
                device_snapshot=snap,
                conditions=cond,
                measurements={
                    "fps_avg": BenchmarkMeasurement(
                        metric_name="fps_avg",
                        value=fps,
                        unit="fps",
                        status=MEASUREMENT_STATUS_MEASURED,
                        source="presentmon_csv",
                    )
                },
            )
        )
    return runs


def _promote_runs(
    runs: list[BenchmarkRun],
    *,
    outcome: str,
    local_kb_path: Path,
    store: BenchmarkStore,
    evidence_id: str,
) -> None:
    agg = aggregate_runs(runs, aggregation_id=f"agg_{evidence_id}", primary_metric="fps_avg")
    cand = create_candidate_from_runs(runs, aggregation=agg, performance_outcome=outcome, store=store)
    cand, res = validate_candidate(cand, runs, agg, store=store)
    assert res.passed is True
    approve_and_promote_candidate(
        cand,
        approved=True,
        reviewer="shahzad",
        approval_source="manual_cli",
        validation_result=res,
        evidence_id=evidence_id,
        game_title="ELDEN RING",
        aggregation=agg,
        kb_path=local_kb_path,
        store=store,
    )


def test_closed_loop_refinement_upgrades_recommendation_without_auto_apply(tmp_path: Path) -> None:
    baseline_kb = tmp_path / "kb" / "bundled.json"
    local_kb = tmp_path / "kb" / "local_verified.json"
    store = BenchmarkStore(root=tmp_path / "bench")
    _write_baseline_kb(baseline_kb)

    runs = _make_runs()
    _promote_runs(
        runs,
        outcome=PERFORMANCE_OUTCOME_POSITIVE,
        local_kb_path=local_kb,
        store=store,
        evidence_id="ev_local_perf_1",
    )

    identity = _make_identity("1.16.0")
    device_ctx = _make_device_ctx("rog_ally_z1e")

    report = refine_recommendations_with_local_kb(
        identity,
        device_ctx,
        mode=MODE_MAX_PERFORMANCE,
        baseline_paths=[baseline_kb],
        local_kb_path=local_kb,
    )
    assert isinstance(report, RecommendationRefinementReport)
    assert report.auto_applied is False

    before_map = {r.canonical_setting: r for r in report.before.recommendations}
    after_map = {r.canonical_setting: r for r in report.after.recommendations}
    assert before_map["shadow_quality"].recommended_value == "medium"
    assert before_map["shadow_quality"].provenance == PROVENANCE_COMMUNITY_RECOMMENDED

    assert after_map["shadow_quality"].recommended_value == "low"
    assert after_map["shadow_quality"].provenance == PROVENANCE_VERIFIED
    assert after_map["shadow_quality"].performance_transferability.transferable is True
    assert after_map["display_mode"].recommended_value == "fullscreen"

    deltas = {d.canonical_setting: d for d in report.changes}
    assert deltas["shadow_quality"].change_type == "updated"
    assert deltas["shadow_quality"].previous_value == "medium"
    assert deltas["shadow_quality"].new_value == "low"
    assert deltas["display_mode"].change_type == "added"

    # Building a ChangePlan from refined recommendations stays unapplied until explicit user apply
    plan = plan_from_recommendation_set(report.after, identity.best_installation().entry)
    assert plan.recommendation_set is report.after


def test_mode_isolation_prevents_cross_mode_adoption(tmp_path: Path) -> None:
    baseline_kb = tmp_path / "kb" / "bundled.json"
    local_kb = tmp_path / "kb" / "local_verified.json"
    store = BenchmarkStore(root=tmp_path / "bench")
    _write_baseline_kb(baseline_kb)

    _promote_runs(
        _make_runs(mode=MODE_MAX_PERFORMANCE),
        outcome=PERFORMANCE_OUTCOME_POSITIVE,
        local_kb_path=local_kb,
        store=store,
        evidence_id="ev_perf_only",
    )

    identity = _make_identity("1.16.0")
    device_ctx = _make_device_ctx("rog_ally_z1e")

    for other_mode in (MODE_MAX_BATTERY, MODE_BALANCED):
        rep = refine_recommendations_with_local_kb(
            identity,
            device_ctx,
            mode=other_mode,
            baseline_paths=[baseline_kb],
            local_kb_path=local_kb,
        )
        assert rep.changes == ()


def test_cross_device_same_apu_transferability_remains_false(tmp_path: Path) -> None:
    baseline_kb = tmp_path / "kb" / "bundled.json"
    local_kb = tmp_path / "kb" / "local_verified.json"
    store = BenchmarkStore(root=tmp_path / "bench")
    _write_baseline_kb(baseline_kb)

    _promote_runs(
        _make_runs(device_id="rog_ally_z1e"),
        outcome=PERFORMANCE_OUTCOME_POSITIVE,
        local_kb_path=local_kb,
        store=store,
        evidence_id="ev_ally_z1e",
    )

    identity = _make_identity("1.16.0")
    for other_dev in ("legion_go_z1e", "rog_ally_x"):
        rep = refine_recommendations_with_local_kb(
            identity,
            _make_device_ctx(device_id=other_dev, device_label=other_dev),
            mode=MODE_MAX_PERFORMANCE,
            baseline_paths=[baseline_kb],
            local_kb_path=local_kb,
        )
        after_map = {r.canonical_setting: r for r in rep.after.recommendations}
        assert after_map["shadow_quality"].performance_transferability.transferable is False


def test_merged_kb_preserves_bundled_catalog_metadata(tmp_path: Path) -> None:
    baseline_kb = tmp_path / "kb" / "bundled.json"
    local_kb = tmp_path / "kb" / "local_verified.json"
    store = BenchmarkStore(root=tmp_path / "bench")
    _write_baseline_kb(baseline_kb)

    _promote_runs(
        _make_runs(),
        outcome=PERFORMANCE_OUTCOME_POSITIVE,
        local_kb_path=local_kb,
        store=store,
        evidence_id="ev_merge_1",
    )

    merged = KnowledgeBase.load([baseline_kb, local_kb])
    entry = merged.find_for_entry(_make_identity("1.16.0").best_installation().entry)
    assert entry is not None
    assert entry.steam_appid == "1245620"
    assert entry.executables == ("eldenring.exe",)
    assert entry.supported_schemas == ("elden_ring_xml_v1",)
    assert entry.unsupported_settings == ("motion_blur",)


def test_negative_verified_evidence_blocks_same_device_same_version_only(tmp_path: Path) -> None:
    baseline_kb = tmp_path / "kb" / "bundled.json"
    local_kb = tmp_path / "kb" / "local_verified.json"
    store = BenchmarkStore(root=tmp_path / "bench")
    _write_baseline_kb(baseline_kb)

    # Promote negative evidence for shadow_quality=medium on 1.16.0 / rog_ally_z1e
    _promote_runs(
        _make_runs(
            fps_values=(21.0, 21.3, 20.9),
            applied_settings={"shadow_quality": "medium"},
            game_version="1.16.0",
            device_id="rog_ally_z1e",
        ),
        outcome=PERFORMANCE_OUTCOME_NEGATIVE,
        local_kb_path=local_kb,
        store=store,
        evidence_id="ev_neg_med",
    )

    # Same device + same version: negative VERIFIED evidence is rejected by G4 gate
    rep_same = refine_recommendations_with_local_kb(
        _make_identity("1.16.0"),
        _make_device_ctx("rog_ally_z1e"),
        mode=MODE_MAX_PERFORMANCE,
        baseline_paths=[baseline_kb],
        local_kb_path=local_kb,
    )
    decisions = {d.evidence_id: d for d in rep_same.after.evidence_decisions}
    assert decisions["ev_neg_med"].accepted is False

    # Different game version: negative evidence from 1.16.0 does not apply to 1.17.0
    rep_diff_ver = refine_recommendations_with_local_kb(
        _make_identity("1.17.0"),
        _make_device_ctx("rog_ally_z1e"),
        mode=MODE_MAX_PERFORMANCE,
        baseline_paths=[baseline_kb],
        local_kb_path=local_kb,
    )
    decisions_v2 = {d.evidence_id: d for d in rep_diff_ver.after.evidence_decisions}
    assert decisions_v2["ev_neg_med"].gate != "negative_rejected"


def test_diff_recommendation_sets_rejects_mismatched_game_or_mode(tmp_path: Path) -> None:
    baseline_kb = tmp_path / "kb" / "bundled.json"
    _write_baseline_kb(baseline_kb)
    kb = KnowledgeBase.load([baseline_kb])
    ident = _make_identity("1.16.0")
    entry = kb.find_for_entry(ident.best_installation().entry)
    assert entry is not None
    dev = _make_device_ctx("rog_ally_z1e")

    r_perf = recommend_for_mode(ident, entry, dev, kb, mode=MODE_MAX_PERFORMANCE)
    r_batt = recommend_for_mode(ident, entry, dev, kb, mode=MODE_MAX_BATTERY)
    with pytest.raises(ValueError):
        diff_recommendation_sets(r_perf, r_batt)
