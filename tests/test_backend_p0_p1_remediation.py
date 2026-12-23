"""test_backend_p0_p1_remediation.py — Targeted verification of P0/P1 backend fixes.

Covers:
- P0.1: Transaction restore failure handling, read-only destination handling, logging guarantee.
- P0.2: Running-game preconditions: process name, exe_path match, install_dir match, conservative error handling.
- P1.1: Unified profile resolution: ProfileStore discovery via SourceResolver, memoization, plan consistency.
- P1.2: Xbox adapter subprocess caching, TTL, and cache invalidation.
- P1.3: Unified readiness semantics: offline capability enforcement, manual verification, unsupported states.
"""

from __future__ import annotations

import os
import stat
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from travelready import preparation as prep
from travelready import readiness as R
from travelready.discovery import clear_start_apps_cache, get_start_apps
from travelready.identity import build_identities
from travelready.launchers import NONE, PARTIAL, FULL, XboxAdapter, adapter_for
from travelready.library import GameEntry
from travelready.optimiser.diff import plan_for_game
from travelready.optimiser.model import TARGET_DEVICE, GameProfile, Recommendation
from travelready.optimiser.profiles import ProfileStore
from travelready.optimiser.rogallylife.bridge import Resolution, SourceResolver
from travelready.optimiser.rogallylife.cache import ProfileCache
from travelready.optimiser.transaction import (
    Backup,
    CriticalRestoreError,
    TransactionRecord,
    _rollback,
    check_preconditions,
    create_backup,
    restore_backup,
    restore_game_settings,
)
from travelready.processes import ProcInfo, ProcessTable

NOW = datetime(2026, 11, 10, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _sample_profiles(monkeypatch):
    """Stand-in profile data; none is shipped."""
    monkeypatch.setattr("travelready.optimiser.profiles.BUNDLED_PROFILE_DIR",
                        Path(__file__).parent / "fixtures" / "profiles")

# ============================================================================
# P0.1 — Transaction Restore Failure Handling
# ============================================================================

def test_restore_backup_handles_readonly_destination(tmp_path):
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    # Change original and mark it read-only
    orig.write_text("modified_state", encoding="utf-8")
    os.chmod(orig, stat.S_IREAD)

    try:
        restore_backup(backup)
        assert orig.read_text(encoding="utf-8") == "initial_state"
    finally:
        # Restore write permissions for cleanup
        os.chmod(orig, stat.S_IWRITE | stat.S_IREAD)


def test_restore_backup_converts_permission_error_to_critical_restore_error(tmp_path):
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    with patch("shutil.copy2", side_effect=PermissionError("Access Denied")):
        with pytest.raises(CriticalRestoreError) as exc_info:
            restore_backup(backup)
        assert "Access Denied" in str(exc_info.value)
        assert "preserved" in str(exc_info.value)


def test_restore_backup_detects_hash_mismatch(tmp_path):
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    # Corrupt backup on disk
    Path(backup.backup_path).write_text("corrupted", encoding="utf-8")
    with pytest.raises(CriticalRestoreError) as exc_info:
        restore_backup(backup)
    assert "refusing to restore" in str(exc_info.value)


def test_rollback_logs_transaction_on_critical_failure(tmp_path):
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")
    log_path = tmp_path / "transactions.jsonl"

    record = TransactionRecord(game_name="TestGame", file_path=str(orig),
                               backup=backup.to_dict())

    with patch("travelready.optimiser.transaction.restore_backup",
               side_effect=CriticalRestoreError("Disk failure")):
        with pytest.raises(CriticalRestoreError):
            _rollback(record, backup, log_path)

    assert log_path.exists()
    content = log_path.read_text(encoding="utf-8")
    assert "CRITICAL: Disk failure" in content
    assert '"restored": false' in content.lower()


def test_restore_game_settings_logs_failure_on_exception(tmp_path):
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")
    log_path = tmp_path / "transactions.jsonl"

    with patch("travelready.optimiser.transaction.restore_backup",
               side_effect=CriticalRestoreError("Permission issue")):
        with pytest.raises(CriticalRestoreError):
            restore_game_settings(backup, log_path)

    assert log_path.exists()
    content = log_path.read_text(encoding="utf-8")
    assert "Permission issue" in content
    assert '"restored": false' in content.lower()
    assert '"succeeded": false' in content.lower()


# ============================================================================
# P0.2 — Running-Game Preconditions
# ============================================================================

def test_check_preconditions_detects_running_by_process_name():
    entry = GameEntry(name="Doom", expected_process="doom.exe")
    mock_table = MagicMock(spec=ProcessTable)
    mock_table.snapshot.return_value = [ProcInfo(pid=1001, name="doom.exe", exe_path=r"C:\Games\Doom\doom.exe")]
    mock_table.pids_by_name.side_effect = lambda name: [1001] if name.lower() == "doom.exe" else []

    problems = check_preconditions(entry, table=mock_table)
    assert len(problems) == 1
    assert "Doom' is running (doom.exe, PID 1001)" in problems[0]


def test_check_preconditions_detects_running_by_exe_path():
    # Process name does not match expected_process, but exe_path matches exactly
    entry = GameEntry(name="Doom", expected_process="doom_main.exe", exe_path=r"C:\Games\Doom\shipping.exe")
    mock_table = MagicMock(spec=ProcessTable)
    proc = ProcInfo(pid=2002, name="shipping.exe", exe_path=r"C:\Games\Doom\shipping.exe")
    mock_table.snapshot.return_value = [proc]
    mock_table.pids_by_name.return_value = []

    problems = check_preconditions(entry, table=mock_table)
    assert len(problems) == 1
    assert "executable match 'shipping.exe', PID 2002" in problems[0]


def test_check_preconditions_detects_running_under_install_dir(tmp_path):
    install_folder = tmp_path / "MyGame"
    install_folder.mkdir()
    helper_exe = install_folder / "Binaries" / "Win64" / "crash_helper.exe"
    helper_exe.parent.mkdir(parents=True)
    helper_exe.write_text("binary", encoding="utf-8")

    entry = GameEntry(name="MyGame", expected_process="game.exe",
                      exe_path=str(install_folder / "game.exe"),
                      install_dir=str(install_folder))

    mock_table = MagicMock(spec=ProcessTable)
    mock_table.snapshot.return_value = []
    mock_table.pids_by_name.return_value = []
    mock_table.pids_under.return_value = [3003]
    mock_table.is_launcher_infra.return_value = False
    mock_table.image_name_of.return_value = "crash_helper.exe"

    problems = check_preconditions(entry, table=mock_table)
    assert len(problems) == 1
    assert "crash_helper.exe, PID 3003 under install folder" in problems[0]


def test_check_preconditions_fails_conservatively_when_table_snapshot_fails():
    entry = GameEntry(name="MyGame", expected_process="game.exe")
    mock_table = MagicMock(spec=ProcessTable)
    mock_table.snapshot.side_effect = PermissionError("Cannot access process list")

    problems = check_preconditions(entry, table=mock_table)
    assert len(problems) == 1
    assert "Unable to query running processes: Cannot access process list" in problems[0]


# ============================================================================
# P1.1 — Unified Profile Resolution
# ============================================================================

def test_source_resolver_resolves_bundled_profile_from_store():
    store = ProfileStore.load()
    resolver = SourceResolver(cache=ProfileCache(), store=store)

    entry = GameEntry(name="Cyberpunk 2077", launcher="steam")
    resolution = resolver.resolve(entry)

    assert resolution.matched
    assert resolution.profile is not None
    assert resolution.profile.game_name == "Cyberpunk 2077"
    assert "Profile store" in resolution.match.reason


def test_source_resolver_memoization():
    store = ProfileStore.load()
    resolver = SourceResolver(cache=ProfileCache(), store=store)

    entry = GameEntry(name="Cyberpunk 2077", launcher="steam")
    res1 = resolver.resolve(entry)
    res2 = resolver.resolve(entry)

    # Identical cached object returned
    assert res1 is res2


def test_plan_for_game_unifies_with_resolver():
    store = ProfileStore.load()
    resolver = SourceResolver(cache=ProfileCache(), store=store)

    entry = GameEntry(name="Cyberpunk 2077", launcher="steam")
    plan = plan_for_game(entry, store=store, resolver=resolver)

    assert plan.profile is not None
    assert plan.profile.game_name == "Cyberpunk 2077"
    assert plan.resolution is not None
    assert plan.resolution.matched


def test_settings_check_passes_for_bundled_profile_without_web_cache():
    store = ProfileStore.load()
    resolver = SourceResolver(cache=ProfileCache(), store=store)

    entry = GameEntry(name="Cyberpunk 2077", launcher="steam")
    identities = build_identities([entry])
    env = MagicMock()
    env.windows = True

    check = prep._settings_check(identities[0], resolver=resolver, env=env)
    assert check.outcome == prep.PASS
    assert "Cyberpunk 2077" in check.reason


# ============================================================================
# P1.2 — Xbox Adapter Subprocess Caching
# ============================================================================

def test_xbox_adapter_detect_installed_is_cached():
    XboxAdapter.invalidate_installed_cache()
    clear_start_apps_cache()

    with patch("travelready.discovery.get_start_apps", return_value=[("App", "AppId")]) as mock_get:
        adapter = XboxAdapter()
        # Call 10 times in a loop
        for _ in range(10):
            res = adapter._detect_installed()
            assert res is True

        # Exactly 1 call because of 15s cache
        assert mock_get.call_count == 1


def test_xbox_adapter_invalidate_cache_triggers_new_query():
    XboxAdapter.invalidate_installed_cache()
    clear_start_apps_cache()

    with patch("travelready.discovery.get_start_apps", return_value=[("App", "AppId")]) as mock_get:
        adapter = XboxAdapter()
        assert adapter._detect_installed() is True
        assert mock_get.call_count == 1

        # Invalidate
        XboxAdapter.invalidate_installed_cache()
        assert adapter._detect_installed() is True
        assert mock_get.call_count == 2


# ============================================================================
# P1.3 — Unified Readiness Semantics
# ============================================================================

def test_battlenet_is_not_ready_without_a_rehearsal():
    # Battle.net needs the internet until a rehearsal says otherwise
    entry = GameEntry(name="Overwatch", launcher="battlenet", last_result="PASS",
                      online_launch_at=NOW.isoformat())

    state = R.state_of(entry)
    assert state == R.STATE_STALE


def test_readiness_state_of_unsupported_verification():
    entry = GameEntry(name="OnlineGame", launcher="steam", last_result="PASS",
                      online_launch_at=NOW.isoformat())
    entry.offline_support = "unsupported"

    state = R.state_of(entry)
    assert state == R.STATE_UNSUPPORTED


def test_readiness_state_of_manual_verification():
    entry = GameEntry(name="ManualGame", launcher="steam", last_result="PASS",
                      online_launch_at=NOW.isoformat(), verification="manual")

    state = R.state_of(entry)
    assert state == R.STATE_MANUAL


def test_is_travel_ready_rejects_unsupported_entries():
    ready_entry = GameEntry(name="GOG Game", launcher="gog", last_result="PASS",
                            online_launch_at=NOW.isoformat())
    unsupported_entry = GameEntry(name="Online Game", launcher="steam", last_result="PASS",
                                  online_launch_at=NOW.isoformat())
    unsupported_entry.offline_support = "unsupported"

    assert R.is_travel_ready([ready_entry]) is True
    assert R.is_travel_ready([ready_entry, unsupported_entry]) is False


def test_prepare_targets_skips_unsupported_entries():
    ready_entry = GameEntry(name="Steam Game", launcher="steam", expected_process="steam_game.exe")
    unsupported_entry = GameEntry(name="Online Game", launcher="steam", expected_process="bnet_game.exe")
    unsupported_entry.offline_support = "unsupported"

    targets, skipped = R.prepare_targets([ready_entry, unsupported_entry])
    assert ready_entry in targets
    assert unsupported_entry in skipped
