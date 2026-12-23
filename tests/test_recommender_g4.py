"""Tests for Stage G4 — Three-Mode Recommendation Engine."""

from __future__ import annotations

import pytest

from travelready.hardware import (
    PROCESSOR_FAMILIES,
    UNKNOWN,
    BatteryContext,
    DeviceContext,
    DisplayContext,
    GpuAdapterInfo,
    MemoryContext,
)
from travelready.identity import GameIdentity, Installation
from travelready.library import GameEntry
from travelready.optimiser.diff import plan_from_recommendation_set
from travelready.optimiser.inspector import inspect_catalog_game
from travelready.optimiser.kb import (
    MODE_BALANCED,
    MODE_MAX_BATTERY,
    MODE_MAX_PERFORMANCE,
    OPTIMISATION_MODES,
    OUTCOME_NEGATIVE,
    OUTCOME_POSITIVE,
    OUTCOME_UNTESTED,
    PROVENANCE_BENCHMARK_BACKED,
    PROVENANCE_COMMUNITY_RECOMMENDED,
    PROVENANCE_ESTIMATED,
    PROVENANCE_VERIFIED,
    SOURCE_ANALYTICAL_ESTIMATE,
    SOURCE_COMMUNITY_GUIDE,
    SOURCE_FIRST_PARTY_TEST,
    SOURCE_THIRD_PARTY_BENCHMARK,
    EvidenceRecord,
    GameCatalogEntry,
    HardwareApplicability,
    KnowledgeBase,
    ModeProfileSeed,
)
from travelready.optimiser.model import MANUAL, RESEARCH_REQUIRED, SAFE
from travelready.optimiser.recommender import (
    APPLICABILITY_EDITABLE,
    APPLICABILITY_MANUAL,
    APPLICABILITY_READ_ONLY,
    APPLICABILITY_UNSUPPORTED,
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MEDIUM,
    MODE_POLICIES,
    recommend_all_modes,
    recommend_for_mode,
    recommendation_set_to_change_plan,
)
from travelready.optimiser.transaction import apply_plan
from helpers import clean_install_dir
from travelready.optimiser.vocab import CANONICAL_GAME_SETTINGS
from travelready.processes import FakeProcessTable


def _make_device(
    *,
    device_id: str = "rog_ally_x",
    family_id: str = "amd_ryzen_z1_extreme",
    physical_ram_mb: int | None = 24576,
    configured_uma_mb: int | None = 8192,
    dedicated_vram_mb: int | None = None,
    width: int | None = 1920,
    height: int | None = 1080,
    refresh_hz: int | None = 120,
    power_source: str = "battery",
) -> DeviceContext:
    return DeviceContext(
        device_id=device_id,
        device_label=device_id,
        manufacturer="ASUS",
        product_name=device_id,
        form_factor="handheld",
        processor_name=family_id,
        processor_family=PROCESSOR_FAMILIES[family_id],
        memory=MemoryContext(
            physical_ram_mb=physical_ram_mb,
            available_ram_mb=16384 if physical_ram_mb else None,
            configured_uma_mb=configured_uma_mb,
            dedicated_vram_mb=dedicated_vram_mb,
            shared_gpu_memory_mb=None,
        ),
        gpus=(
            GpuAdapterInfo(
                name="AMD Radeon Graphics",
                vendor="amd",
                adapter_type="integrated",
                configured_uma_mb=configured_uma_mb,
                dedicated_vram_mb=dedicated_vram_mb,
            ),
        ),
        display=DisplayContext(width=width, height=height, refresh_hz=refresh_hz),
        battery=BatteryContext(present=True, power_source=power_source),
    )


def _make_identity(name: str = "TestUnrealGame", version: str = "1.2.0") -> tuple[GameEntry, GameIdentity]:
    entry = GameEntry(name=name, launcher="steam", game_version=version)
    ident = GameIdentity(
        key="testunrealgame",
        canonical_title=name,
        installations=[Installation(entry=entry)],
    )
    return entry, ident


def test_mode_policies_use_exact_g2_modes_and_canonical_vocab():
    assert set(MODE_POLICIES.keys()) == set(OPTIMISATION_MODES)
    assert set(MODE_POLICIES.keys()) == {MODE_MAX_PERFORMANCE, MODE_BALANCED, MODE_MAX_BATTERY}
    for mode_id, policy in MODE_POLICIES.items():
        for key in policy.analytical_defaults:
            assert key in CANONICAL_GAME_SETTINGS, f"{mode_id} uses non-canonical key {key}"
    # Maximum Performance must not claim battery runtime savings
    perf_obj = MODE_POLICIES[MODE_MAX_PERFORMANCE].objective.lower()
    assert "maximise frame rate" in perf_obj
    assert "does not target battery runtime savings" in perf_obj


def test_mode_specific_evidence_isolation_and_estimated_fallback():
    entry, ident = _make_identity()
    catalog = GameCatalogEntry(
        game_id="steam:100",
        title="TestUnrealGame",
        supported_schemas=("unreal_gus_v1",),
        supported_settings=("shadow_quality", "frame_rate_limit", "anisotropic_filtering"),
    )
    # Only max_battery evidence exists for shadow_quality=low; none for max_performance.
    ev_bat = EvidenceRecord(
        evidence_id="ev-bat-1",
        game_id="steam:100",
        provenance=PROVENANCE_COMMUNITY_RECOMMENDED,
        outcome=OUTCOME_UNTESTED,
        source_type=SOURCE_COMMUNITY_GUIDE,
        source="Handheld Guide",
        mode=MODE_MAX_BATTERY,
        hardware=HardwareApplicability(processor_family_id="amd_ryzen_z1_extreme", device_model="rog_ally_x"),
        settings={"shadow_quality": "low", "frame_rate_limit": "30"},
    )
    kb = KnowledgeBase([catalog], [ev_bat])
    dev = _make_device()

    all_modes = recommend_all_modes(ident, catalog, dev, kb)

    bat_shadow = all_modes.max_battery.for_setting("shadow_quality")
    assert bat_shadow is not None
    assert bat_shadow.provenance == PROVENANCE_COMMUNITY_RECOMMENDED
    assert bat_shadow.evidence_id == "ev-bat-1"

    # max_performance must NOT reuse ev-bat-1; falls back to ESTIMATED
    perf_shadow = all_modes.max_performance.for_setting("shadow_quality")
    assert perf_shadow is not None
    assert perf_shadow.provenance == PROVENANCE_ESTIMATED
    assert perf_shadow.evidence_id == ""
    assert any(
        d.evidence_id == "ev-bat-1" and not d.accepted and d.gate == "mode_isolation"
        for d in all_modes.max_performance.evidence_decisions
    )


def test_setting_applicability_separated_from_performance_transferability():
    entry, ident = _make_identity()
    catalog = GameCatalogEntry(
        game_id="steam:200",
        title="TestUnrealGame",
        supported_schemas=("unreal_gus_v1",),
        supported_settings=("shadow_quality",),
    )
    # Benchmark on a DIFFERENT device (rog_ally vs rog_ally_x, 16GB vs 24GB RAM)
    ev = EvidenceRecord(
        evidence_id="ev-bench-ally",
        game_id="steam:200",
        provenance=PROVENANCE_BENCHMARK_BACKED,
        outcome=OUTCOME_POSITIVE,
        source_type=SOURCE_THIRD_PARTY_BENCHMARK,
        source="Benchmark Lab",
        mode=MODE_BALANCED,
        hardware=HardwareApplicability(
            processor_family_id="amd_ryzen_z1_extreme",
            device_model="rog_ally",
            ram_gb=16,
            configured_uma_mb=4096,
        ),
        settings={"shadow_quality": "medium"},
        measured_results={"avg_fps": 55},
    )
    kb = KnowledgeBase([catalog], [ev])
    target = _make_device(device_id="rog_ally_x", physical_ram_mb=24576, configured_uma_mb=8192)

    rec_set = recommend_for_mode(ident, catalog, target, kb, mode=MODE_BALANCED)
    rec = rec_set.for_setting("shadow_quality")
    assert rec is not None
    assert rec.setting_applicability.applicable is True
    assert rec.performance_transferability is not None
    assert rec.performance_transferability.transferable is False
    assert rec.performance_transferability.source_hardware.device_model == "rog_ally"
    assert rec.performance_transferability.target_device_id == "rog_ally_x"
    assert rec.confidence == CONFIDENCE_MEDIUM  # downgraded from high because not transferable


def test_benchmark_memory_not_treated_as_minimum_requirement():
    entry, ident = _make_identity()
    catalog = GameCatalogEntry(
        game_id="steam:201",
        title="TestUnrealGame",
        supported_settings=("shadow_quality",),
    )
    # Benchmarked on 32 GB device, NO explicit minimum_requirements
    ev = EvidenceRecord(
        evidence_id="ev-32gb",
        game_id="steam:201",
        provenance=PROVENANCE_BENCHMARK_BACKED,
        outcome=OUTCOME_POSITIVE,
        source_type=SOURCE_THIRD_PARTY_BENCHMARK,
        source="Bench32",
        mode=MODE_BALANCED,
        hardware=HardwareApplicability(
            processor_family_id="amd_ryzen_z1_extreme",
            device_model="desktop_test",
            ram_gb=32,
        ),
        settings={"shadow_quality": "medium"},
    )
    kb = KnowledgeBase([catalog], [ev])
    target_16gb = _make_device(device_id="rog_ally", physical_ram_mb=16384)

    rec_set = recommend_for_mode(ident, catalog, target_16gb, kb, mode=MODE_BALANCED)
    rec = rec_set.for_setting("shadow_quality")
    assert rec is not None
    assert rec.evidence_id == "ev-32gb"


def test_unknown_hardware_preserved_and_negative_evidence_scoped():
    entry, ident = _make_identity(version="1.2.0")
    catalog = GameCatalogEntry(
        game_id="steam:300",
        title="TestUnrealGame",
        supported_settings=("texture_quality", "shadow_quality"),
    )
    ev_neg = EvidenceRecord(
        evidence_id="ev-neg",
        game_id="steam:300",
        provenance=PROVENANCE_VERIFIED,
        outcome=OUTCOME_NEGATIVE,
        source_type=SOURCE_FIRST_PARTY_TEST,
        source="LocalQA",
        mode=MODE_BALANCED,
        game_version="1.2.0",
        hardware=HardwareApplicability(
            processor_family_id="amd_ryzen_z1_extreme",
            device_model="rog_ally_x",
        ),
        settings={"shadow_quality": "ultra"},
        failure_reason="Stuttering in city hub",
    )
    ev_pos = EvidenceRecord(
        evidence_id="ev-pos",
        game_id="steam:300",
        provenance=PROVENANCE_COMMUNITY_RECOMMENDED,
        outcome=OUTCOME_UNTESTED,
        source_type=SOURCE_COMMUNITY_GUIDE,
        source="Community",
        mode=MODE_BALANCED,
        hardware=HardwareApplicability(processor_family_id="amd_ryzen_z1_extreme"),
        settings={"shadow_quality": "medium"},
    )
    kb = KnowledgeBase([catalog], [ev_neg, ev_pos])
    dev_unknown = _make_device(
        configured_uma_mb=None,
        dedicated_vram_mb=None,
        width=None,
        height=None,
        refresh_hz=None,
        power_source=UNKNOWN,
    )

    rec_set = recommend_for_mode(ident, catalog, dev_unknown, kb, mode=MODE_BALANCED)
    assert "usable_vram_or_uma" in rec_set.unknown_factors
    assert "display_resolution" in rec_set.unknown_factors
    assert "power_source" in rec_set.unknown_factors
    assert any("ev-neg" in w for w in rec_set.warnings)

    shadow = rec_set.for_setting("shadow_quality")
    assert shadow is not None
    assert shadow.recommended_value == "medium"
    assert shadow.evidence_id == "ev-pos"


def test_same_value_allowed_across_modes():
    entry, ident = _make_identity()
    catalog = GameCatalogEntry(
        game_id="steam:301",
        title="TestUnrealGame",
        supported_settings=("vsync",),
        mode_profiles={
            MODE_MAX_PERFORMANCE: ModeProfileSeed(mode=MODE_MAX_PERFORMANCE, evidence_ids=("ev-vsync-neutral",)),
            MODE_BALANCED: ModeProfileSeed(mode=MODE_BALANCED, evidence_ids=("ev-vsync-neutral",)),
            MODE_MAX_BATTERY: ModeProfileSeed(mode=MODE_MAX_BATTERY, evidence_ids=("ev-vsync-neutral",)),
        },
    )
    ev = EvidenceRecord(
        evidence_id="ev-vsync-neutral",
        game_id="steam:301",
        provenance=PROVENANCE_VERIFIED,
        outcome=OUTCOME_POSITIVE,
        source_type=SOURCE_FIRST_PARTY_TEST,
        source="LocalQA",
        mode=MODE_BALANCED,
        hardware=HardwareApplicability(processor_family_id="amd_ryzen_z1_extreme", device_model="rog_ally_x"),
        settings={"vsync": "off"},
        test_conditions={"mode_neutral": True},
    )
    kb = KnowledgeBase([catalog], [ev])
    all_modes = recommend_all_modes(ident, catalog, _make_device(), kb)
    assert all_modes.max_performance.for_setting("vsync").recommended_value == "off"
    assert all_modes.balanced.for_setting("vsync").recommended_value == "off"
    assert all_modes.max_battery.for_setting("vsync").recommended_value == "off"


def test_provisional_read_only_and_unsupported_never_become_safe_and_apply_plan_respects_approval(tmp_path):
    # Verified authoritative Unreal GUS schema vs unsupported setting
    cfg_dir = tmp_path / "AppData" / "Local" / "TestUnrealGame"
    cfg_dir.mkdir(parents=True)
    gus = cfg_dir / "GameUserSettings.ini"
    gus.write_bytes(b"[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n")

    entry, ident = _make_identity()
    entry.install_dir = clean_install_dir()
    catalog_auth = GameCatalogEntry(
        game_id="steam:400",
        title="TestUnrealGame",
        supported_schemas=("unreal_gus_v1",),
        supported_settings=("shadow_quality",),
        unsupported_settings=("frame_generation",),
    )
    ev = EvidenceRecord(
        evidence_id="ev-auth",
        game_id="steam:400",
        provenance=PROVENANCE_VERIFIED,
        outcome=OUTCOME_POSITIVE,
        source_type=SOURCE_FIRST_PARTY_TEST,
        source="LocalQA",
        mode=MODE_BALANCED,
        hardware=HardwareApplicability(processor_family_id="amd_ryzen_z1_extreme", device_model="rog_ally_x"),
        settings={"shadow_quality": "medium"},
    )
    kb = KnowledgeBase([catalog_auth], [ev])
    inspection = inspect_catalog_game(entry, catalog_auth, paths=[str(gus)])
    rec_set = recommend_for_mode(ident, catalog_auth, _make_device(), kb, mode=MODE_BALANCED, inspection=inspection)

    shadow_rec = rec_set.for_setting("shadow_quality")
    assert shadow_rec is not None
    assert shadow_rec.applicability == APPLICABILITY_EDITABLE

    fg_rec = rec_set.for_setting("frame_generation")
    assert fg_rec is not None
    assert fg_rec.applicability == APPLICABILITY_UNSUPPORTED

    plan = plan_from_recommendation_set(rec_set, entry, inspection)
    shadow_change = next(c for c in plan.changes if c.key == "shadow_quality")
    fg_change = next(c for c in plan.changes if c.key == "frame_generation")

    assert shadow_change.safety == SAFE
    assert shadow_change.approved is False
    assert fg_change.safety == RESEARCH_REQUIRED
    assert fg_change.approved is False

    # Applying requires explicit per-change approval
    shadow_change.approved = True
    tx = apply_plan(
        entry,
        plan,
        str(gus),
        [shadow_change],
        table=FakeProcessTable([]),
        backup_dir=tmp_path / "backups",
        log_path=tmp_path / "tx.json",
    )
    assert tx.succeeded is True
    assert b"sg.ShadowQuality=1" in gus.read_bytes()

    # Now verify provisional/read_only schema (redengine4_usersettings_json_v1) NEVER becomes SAFE
    json_cfg = cfg_dir / "UserSettings.json"
    json_cfg.write_bytes(b'{"video": {"vsync": true}}\n')
    catalog_prov = GameCatalogEntry(
        game_id="steam:1091500",
        title="Cyberpunk 2077",
        supported_schemas=("redengine4_usersettings_json_v1",),
        supported_settings=("vsync",),
    )
    ev_prov = EvidenceRecord(
        evidence_id="ev-cp-vsync",
        game_id="steam:1091500",
        provenance=PROVENANCE_COMMUNITY_RECOMMENDED,
        outcome=OUTCOME_UNTESTED,
        source_type=SOURCE_COMMUNITY_GUIDE,
        source="Community",
        mode=MODE_BALANCED,
        hardware=HardwareApplicability(processor_family_id="amd_ryzen_z1_extreme"),
        settings={"vsync": "off"},
    )
    insp_prov = inspect_catalog_game(entry, catalog_prov, paths=[str(json_cfg)])
    rec_prov = recommend_for_mode(ident, catalog_prov, _make_device(), KnowledgeBase([catalog_prov], [ev_prov]), mode=MODE_BALANCED, inspection=insp_prov)
    vsync_rec = rec_prov.for_setting("vsync")
    assert vsync_rec is not None
    assert vsync_rec.applicability == APPLICABILITY_READ_ONLY

    plan_prov = recommendation_set_to_change_plan(rec_prov, entry, insp_prov)
    vsync_change = next(c for c in plan_prov.changes if c.key == "vsync")
    assert vsync_change.safety == MANUAL
    assert plan_prov.safe == []


def test_g4_1_change_plan_config_state_and_serialisation(tmp_path):
    import json
    from types import SimpleNamespace
    from travelready.optimiser.model import (
        CAUTION,
        CHANGES_AVAILABLE,
        CONFIG_INSPECTED,
        NO_PROFILE,
        PREPARATION_COMPLETE,
        ChangePlan,
    )

    cfg_dir = tmp_path / "AppData" / "Local" / "TestUnrealGame"
    cfg_dir.mkdir(parents=True)
    gus = cfg_dir / "GameUserSettings.ini"
    gus.write_bytes(b"[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n")

    entry, ident = _make_identity()
    catalog = GameCatalogEntry(
        game_id="steam:500",
        title="TestUnrealGame",
        supported_schemas=("unreal_gus_v1",),
        supported_settings=("shadow_quality",),
    )
    ev = EvidenceRecord(
        evidence_id="ev-g41",
        game_id="steam:500",
        provenance=PROVENANCE_VERIFIED,
        outcome=OUTCOME_POSITIVE,
        source_type=SOURCE_FIRST_PARTY_TEST,
        source="LocalQA",
        mode=MODE_BALANCED,
        hardware=HardwareApplicability(processor_family_id="amd_ryzen_z1_extreme", device_model="rog_ally_x"),
        settings={"shadow_quality": "medium"},
    )
    kb = KnowledgeBase([catalog], [ev])
    dev_unknown_uma = _make_device(configured_uma_mb=None, dedicated_vram_mb=None)
    inspection = inspect_catalog_game(entry, catalog, paths=[str(gus)])
    rec_set = recommend_for_mode(ident, catalog, dev_unknown_uma, kb, mode=MODE_BALANCED, inspection=inspection)
    plan = recommendation_set_to_change_plan(rec_set, entry, inspection)

    # 1. Correct config_state (not NO_PROFILE), resolution untouched
    assert plan.profile is None
    assert plan.resolution is None
    assert plan.recommendation_set is rec_set
    assert plan.config_state == CHANGES_AVAILABLE
    assert all(c.approved is False for c in plan.changes)

    # 2 & 3. to_dict() preserves mode, hardware, unknown_factors, warnings, recommendations, provenance
    payload = plan.to_dict()
    encoded = json.dumps(payload)
    decoded = json.loads(encoded)
    assert decoded["config_state"] == CHANGES_AVAILABLE
    assert decoded["match"] is None
    assert decoded["profile_selection"] is None
    rs = decoded["recommendation_set"]
    assert rs["mode"] == MODE_BALANCED
    assert rs["hardware"]["device_id"] == "rog_ally_x"
    assert "usable_vram_or_uma" in rs["unknown_factors"]
    assert any("unknown" in w.lower() for w in rs["warnings"])
    assert rs["recommendations"][0]["canonical_setting"] == "shadow_quality"
    assert rs["recommendations"][0]["provenance"] == PROVENANCE_VERIFIED
    assert rs["recommendations"][0]["evidence_id"] == "ev-g41"

    # When already matching, config_state == PREPARATION_COMPLETE
    gus.write_bytes(b"[ScalabilityGroups]\r\nsg.ShadowQuality=1\r\n")
    insp_done = inspect_catalog_game(entry, catalog, paths=[str(gus)])
    rec_done = recommend_for_mode(ident, catalog, dev_unknown_uma, kb, mode=MODE_BALANCED, inspection=insp_done)
    plan_done = recommendation_set_to_change_plan(rec_done, entry, insp_done)
    assert plan_done.config_state == PREPARATION_COMPLETE

    # When only MANUAL/read-only changes exist, config_state == CONFIG_INSPECTED
    catalog_ro = GameCatalogEntry(
        game_id="steam:501",
        title="TestUnrealGame",
        supported_settings=("shadow_quality",),
    )
    insp_ro = inspect_catalog_game(entry, catalog_ro, paths=[str(gus)])
    plan_manual = recommendation_set_to_change_plan(
        recommend_for_mode(ident, catalog_ro, dev_unknown_uma, KnowledgeBase([catalog_ro], [EvidenceRecord(
            evidence_id="ev-ro", game_id="steam:501", provenance=PROVENANCE_VERIFIED,
            outcome=OUTCOME_POSITIVE, source_type=SOURCE_FIRST_PARTY_TEST, source="LocalQA",
            mode=MODE_BALANCED, settings={"shadow_quality": "low"},
        )]), mode=MODE_BALANCED, inspection=insp_ro),
        entry,
        insp_ro,
    )
    assert plan_manual.config_state == CONFIG_INSPECTED

    # 4 & 5 & 6. Existing ChangePlan positional/keyword callers + NO_PROFILE + resolution preserved
    legacy_empty = ChangePlan("LegacyGame")
    assert legacy_empty.config_state == NO_PROFILE
    assert legacy_empty.recommendation_set is None

    fake_res = SimpleNamespace(
        match=SimpleNamespace(matched_title="Legacy", confidence="high", reason="exact", source_url="https://example.com"),
        selection=SimpleNamespace(profile=SimpleNamespace(label="Balanced"), mode="balanced", reason="default", alternatives=[]),
    )
    legacy_res = ChangePlan("LegacyGame", None, [], [], [], fake_res, "2026-01-01T00:00:00+00:00")
    legacy_dict = legacy_res.to_dict()
    assert legacy_dict["match"]["matched_title"] == "Legacy"
    assert legacy_dict["profile_selection"]["profile"] == "Balanced"
    assert legacy_dict["recommendation_set"] is None

    # 8. Device safety classifications not broadened: evidence from a same-APU
    # sibling is shown for review (CAUTION, never applied), not SAFE.
    dev_other = _make_device(device_id="rog_ally")
    rec_other = recommend_for_mode(ident, catalog, dev_other, kb, mode=MODE_BALANCED, inspection=inspection)
    plan_other = recommendation_set_to_change_plan(rec_other, entry, inspection)
    assert plan_other.changes[0].safety == CAUTION
    assert plan_other.safe == []
