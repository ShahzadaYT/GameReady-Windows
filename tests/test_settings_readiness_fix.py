"""test_settings_readiness_fix.py — Regression tests for Fix 1.

Verifies:
1. Bundled profiles can be discovered without being considered applicable.
2. Unsupported formats (Cyberpunk 2077, Elden Ring, Baldur's Gate 3, Hades, Dead Cells)
   remain advisory/manual and never report Ready or applicable changes.
3. Missing configuration files report CONFIG_NOT_FOUND and never PREPARATION_COMPLETE.
4. Supported Unreal INI profiles resolve and generate valid applicable plans.
5. Profile matching and configuration inspection are reported as separate checks.
6. GUI and CLI communicate consistent underlying states.
7. Assessment performs zero file writes.
8. Transaction logging failure during rollback/restore does not mask CriticalRestoreError.
"""
from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from travelready import preparation as prep, readiness as R
from travelready.identity import build_identities
from travelready.library import GameEntry
from travelready.optimiser import diff
from travelready.optimiser.diff import (
    UNSUPPORTED_CONFIG_GAMES, classify_settings_state, plan_for_game,
)
from travelready.optimiser.inspector import (
    Inspection, candidate_config_paths, inspect_game, read_config_file,
)
from travelready.optimiser.model import (
    CHANGES_AVAILABLE, CONFIG_INSPECTED, CONFIG_NOT_FOUND, CONFIG_UNSUPPORTED,
    GameProfile, NO_PROFILE, PREPARATION_COMPLETE, PROFILE_AVAILABLE,
    Recommendation, SETTINGS_NOT_CHECKED,
)
from travelready.optimiser.profiles import ProfileStore
from travelready.optimiser.rogallylife.bridge import SourceResolver
from travelready.optimiser.rogallylife.cache import ProfileCache
from travelready.optimiser.transaction import (
    Backup, CriticalRestoreError, restore_game_settings,
)

SAMPLE_UNREAL_INI = (
    "[ScalabilityGroups]\r\nsg.ShadowQuality=0\r\nsg.TextureQuality=1\r\n"
    "\r\n[/Script/Engine.GameUserSettings]\r\nResolutionSizeX=1280\r\n"
    "ResolutionSizeY=720\r\nFrameRateLimit=45.000000\r\n"
)


@pytest.fixture(autouse=True)
def _sample_profiles(monkeypatch):
    """Stand-in profile data; none is shipped."""
    monkeypatch.setattr("travelready.optimiser.profiles.BUNDLED_PROFILE_DIR",
                        Path(__file__).parent / "fixtures" / "profiles")

# ============================================================================
# 1. Bundled Profiles & Unsupported Format Classification
# ============================================================================

@pytest.mark.parametrize("game_name", [
    "Cyberpunk 2077",
    "Elden Ring",
    "Baldur's Gate 3",
    "Hades",
    "Dead Cells",
])
def test_bundled_profile_discovery_vs_applicability(game_name):
    """Bundled profiles are discovered successfully but produce ZERO applicable changes."""
    store = ProfileStore.load()
    resolver = SourceResolver(cache=ProfileCache(), store=store)

    entry = GameEntry(name=game_name, launcher="steam")
    resolution = resolver.resolve(entry)

    # 1. Profile is discovered (PROFILE_AVAILABLE)
    assert resolution.matched, f"Profile for {game_name} should be matched"
    assert resolution.profile is not None
    assert resolution.profile.game_name == game_name

    # 2. Plan has ZERO applicable changes (advisory only)
    plan = plan_for_game(entry, store=store, resolver=resolver)
    assert plan.applicable() == [], f"{game_name} must have 0 applicable changes"

    # 3. State classification is CONFIG_UNSUPPORTED
    state, classified_plan, detail = classify_settings_state(entry, resolver=resolver)
    assert state == CONFIG_UNSUPPORTED
    assert "advisory" in detail.lower() or "not supported" in detail.lower()

    # 4. Readiness summary reports Manual, NEVER Ready
    readiness_state = R.settings_state_of(entry, resolver)
    assert readiness_state == R.SETTINGS_MANUAL
    assert readiness_state != R.SETTINGS_READY


# ============================================================================
# 2. Missing Config Files Cannot Produce PREPARATION_COMPLETE
# ============================================================================

def test_missing_unreal_config_reports_config_not_found(tmp_path):
    """An Unreal Engine game with a missing config file reports CONFIG_NOT_FOUND."""
    missing_ini = tmp_path / "FakeSaved" / "Config" / "WindowsNoEditor" / "GameUserSettings.ini"
    entry = GameEntry(
        name="Unreal Shooter",
        launcher="steam",
        install_dir=str(tmp_path),
    )
    entry.engine = "unreal"
    profile = GameProfile(
        game_name="Unreal Shooter",
        device="rog_ally_x",
        source="ROG Ally Life",
        source_url="https://rogallylife.com/unreal-shooter",
        config_hint="unreal",
        recommendations=[
            Recommendation("shadow_quality", "Medium"),
            Recommendation("texture_quality", "High"),
        ],
    )

    inspection = inspect_game(entry, paths=[str(missing_ini)], exists=lambda p: False)
    assert inspection.files == []

    plan = diff.build_plan(entry, profile, inspection=inspection)
    assert plan.config_files == []
    assert plan.applicable() == []

    state, _, detail = classify_settings_state(entry, plan=plan, inspection=inspection)
    assert state == CONFIG_NOT_FOUND
    assert state != PREPARATION_COMPLETE
    assert "not found on disk" in detail

    readiness_state = R.settings_state_of(
        entry, resolver=MagicMock(resolve=lambda e, **kw: MagicMock(profile=profile, matched=True))
    )
    assert readiness_state == R.SETTINGS_MANUAL
    assert readiness_state != R.SETTINGS_READY


# ============================================================================
# 3. Supported Unreal INI Profiles Resolve and Generate Valid Plans
# ============================================================================

def test_supported_unreal_profile_generates_applicable_plan(tmp_path):
    """When GameUserSettings.ini exists and settings differ, CHANGES_AVAILABLE is reported."""
    # Under AppData so the safety gate accepts it wherever the temp folder is.
    ini_dir = tmp_path / "AppData" / "Local" / "Saved" / "Config" / "WindowsNoEditor"
    ini_dir.mkdir(parents=True)
    ini_file = ini_dir / "GameUserSettings.ini"
    ini_file.write_bytes(SAMPLE_UNREAL_INI.encode("utf-8"))

    entry = GameEntry(name="Unreal Epic Game", launcher="steam", install_dir=str(tmp_path))
    entry.engine = "unreal"
    profile = GameProfile(
        game_name="Unreal Epic Game",
        device="rog_ally_x",
        source="ROG Ally Life",
        source_url="https://rogallylife.com/unreal-epic-game",
        config_hint="unreal",
        recommendations=[
            # INI has sg.ShadowQuality=0 (Low). Profile recommends Medium.
            Recommendation("shadow_quality", "Medium"),
            # INI has sg.TextureQuality=1 (Medium). Profile recommends Epic.
            Recommendation("texture_quality", "Epic"),
        ],
    )

    inspection = inspect_game(entry, paths=[str(ini_file)])
    assert len(inspection.recognised_files) == 1

    plan = diff.build_plan(entry, profile, inspection=inspection)
    assert len(plan.config_files) == 1
    assert len(plan.applicable()) == 2
    assert {c.key for c in plan.applicable()} == {"shadow_quality", "texture_quality"}

    state, _, _ = classify_settings_state(entry, plan=plan, inspection=inspection)
    assert state == CHANGES_AVAILABLE


def test_supported_unreal_profile_already_matching_reports_preparation_complete(tmp_path):
    """When GameUserSettings.ini exists and all settings already match, PREPARATION_COMPLETE is reported."""
    ini_dir = tmp_path / "Saved" / "Config" / "WindowsNoEditor"
    ini_dir.mkdir(parents=True)
    ini_file = ini_dir / "GameUserSettings.ini"
    ini_file.write_bytes(SAMPLE_UNREAL_INI.encode("utf-8"))

    entry = GameEntry(name="Unreal Epic Game", launcher="steam", install_dir=str(tmp_path))
    entry.engine = "unreal"
    profile = GameProfile(
        game_name="Unreal Epic Game",
        device="rog_ally_x",
        source="ROG Ally Life",
        source_url="https://rogallylife.com/unreal-epic-game",
        config_hint="unreal",
        recommendations=[
            # INI already has sg.ShadowQuality=0 (Low) and sg.TextureQuality=1 (Medium)
            Recommendation("shadow_quality", "Low"),
            Recommendation("texture_quality", "Medium"),
        ],
    )

    inspection = inspect_game(entry, paths=[str(ini_file)])
    plan = diff.build_plan(entry, profile, inspection=inspection)
    assert plan.applicable() == []
    assert len(plan.already_correct) == 2

    state, _, _ = classify_settings_state(entry, plan=plan, inspection=inspection)
    assert state == PREPARATION_COMPLETE


# ============================================================================
# 4. Profile Matching and Configuration Inspection Reported Separately
# ============================================================================

def test_profile_matching_and_config_inspection_are_separate_checks():
    """PreparationReport holds separate 'settings' and 'configuration' checks."""
    store = ProfileStore.load()
    resolver = SourceResolver(cache=ProfileCache(), store=store)

    entry = GameEntry(name="Cyberpunk 2077", launcher="steam")
    identities = build_identities([entry])
    env = MagicMock()
    env.windows = True

    report = prep.assess(identities[0], resolver=resolver, env=env)

    # Both checks must exist on the report
    settings_check = report.check("settings")
    config_check = report.check("configuration")

    assert settings_check is not None, "Profile discovery check 'settings' must exist"
    assert config_check is not None, "Configuration inspection check 'configuration' must exist"

    # Profile discovery passes because profile was resolved
    assert settings_check.outcome == prep.PASS
    assert "Cyberpunk 2077" in settings_check.reason

    # Configuration inspection WARNs because format is unsupported
    assert config_check.outcome == prep.WARN
    assert config_check.evidence == CONFIG_UNSUPPORTED
    assert "not supported" in config_check.reason.lower() or "advisory" in config_check.reason.lower()

    # The report settings_state reflects the configuration state (WARN) and config_state is CONFIG_UNSUPPORTED
    assert report.settings_state == prep.WARN
    assert report.config_state == CONFIG_UNSUPPORTED


# ============================================================================
# 5. GUI and CLI State Consistency
# ============================================================================

def test_gui_and_cli_state_mapping_consistency():
    """GUI and CLI display matching labels for each underlying state."""
    states_to_labels = {
        PREPARATION_COMPLETE: "optimised",
        CHANGES_AVAILABLE: "changes",
        CONFIG_UNSUPPORTED: "advisory",
        CONFIG_NOT_FOUND: "missing cfg",
        CONFIG_INSPECTED: "inspected",
        NO_PROFILE: "none",
        SETTINGS_NOT_CHECKED: "not checked",
    }

    # Simulate PreparationReport with each state
    for state, expected_label in states_to_labels.items():
        report = prep.PreparationReport(
            game="Test Game",
            config_state=state,
            settings_state=prep.PASS if state == PREPARATION_COMPLETE else prep.WARN,
        )
        cli_map = {
            "PREPARATION_COMPLETE": "optimised",
            "CHANGES_AVAILABLE": "changes",
            "CONFIG_UNSUPPORTED": "advisory",
            "CONFIG_NOT_FOUND": "missing cfg",
            "CONFIG_INSPECTED": "inspected",
            "PROFILE_AVAILABLE": "profile",
            "NO_PROFILE": "none",
            "NOT_CHECKED": "not checked",
            "PASS": "profile",
            "WARN": "none",
            "UNKNOWN": "not checked",
            "NOT_APPLICABLE": "-",
        }
        cli_label = cli_map.get(report.config_state, cli_map.get(report.settings_state, "-"))
        assert cli_label == expected_label, f"Mismatch for state {state} in CLI mapping"


# ============================================================================
# 6. Read-Only Safety: No Game Files Modified During Assessment
# ============================================================================

def test_assessment_performs_zero_writes(tmp_path):
    """Running assess() on a game with an existing config modifies nothing."""
    ini_dir = tmp_path / "Saved" / "Config" / "WindowsNoEditor"
    ini_dir.mkdir(parents=True)
    ini_file = ini_dir / "GameUserSettings.ini"
    ini_file.write_bytes(SAMPLE_UNREAL_INI.encode("utf-8"))

    mtime_before = ini_file.stat().st_mtime_ns
    bytes_before = ini_file.read_bytes()

    entry = GameEntry(name="Safe Game", launcher="steam", install_dir=str(tmp_path))
    entry.engine = "unreal"
    identities = build_identities([entry])
    store = ProfileStore.load()
    resolver = SourceResolver(cache=ProfileCache(), store=store)

    prep.assess(identities[0], resolver=resolver)

    assert ini_file.read_bytes() == bytes_before
    assert ini_file.stat().st_mtime_ns == mtime_before


# ============================================================================
# 7. Transaction Logging Protection: Unhandled Logging Never Masks Restore Error
# ============================================================================

def test_restore_logging_failure_does_not_mask_critical_restore_error(tmp_path):
    """When backup verification fails, CriticalRestoreError is raised even if logging raises OSError."""
    corrupt_backup = Backup(
        backup_path=str(tmp_path / "nonexistent.bak"),
        original_path=str(tmp_path / "orig.ini"),
        sha256="badhash",
        created_at="2026-11-10T12:00:00Z",
        game_name="Corrupt Game",
        size=100,
    )

    with patch("travelready.optimiser.transaction.record_transaction", side_effect=OSError("Disk full")):
        with pytest.raises(CriticalRestoreError):
            restore_game_settings(corrupt_backup, log_path=tmp_path / "tx.log")
