"""test_transaction_restore_fix.py — Regression tests for Fix 2: Transaction Restore Integrity.

Verifies:
1. Read-only destination restoration.
2. Original read-only attribute preservation.
3. Successful restore with matching hash.
4. Hash mismatch.
5. Missing backup.
6. Destination permission failure.
7. Partial copy failure.
8. Backup preservation after failure.
9. Transaction logging failure.
10. Rollback failure propagation.
11. Repeated restore attempts.
12. Windows-specific attribute behaviour.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from travelready.library import GameEntry
from travelready.optimiser.model import (
    SAFE, ChangePlan, GameProfile, ProposedChange, SettingValue,
)
from travelready.optimiser.transaction import (
    Backup,
    CriticalRestoreError,
    TransactionError,
    TransactionRecord,
    _rollback,
    _safe_unlink,
    apply_plan,
    create_backup,
    restore_backup,
    restore_game_settings,
)

SAMPLE_INI = (
    "[ScalabilityGroups]\r\nsg.ShadowQuality=0\r\nsg.TextureQuality=1\r\n"
)


# ============================================================================
# 1. Read-only destination restoration
# ============================================================================

def test_readonly_destination_restoration(tmp_path):
    """A destination currently marked read-only is successfully restored without error."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    # Modify original and mark it read-only
    orig.write_text("modified_state", encoding="utf-8")
    os.chmod(orig, stat.S_IREAD)

    try:
        restore_backup(backup)
        assert orig.read_text(encoding="utf-8") == "initial_state"
        assert backup.verify()
    finally:
        os.chmod(orig, stat.S_IWRITE | stat.S_IREAD)


# ============================================================================
# 2. Original read-only attribute preservation
# ============================================================================

def test_original_readonly_attribute_preservation(tmp_path):
    """If original file was read-only when backed up, it remains read-only after restoration."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_protected_state", encoding="utf-8")
    os.chmod(orig, stat.S_IREAD)

    try:
        backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")
        assert backup.original_mode is not None
        assert not (backup.original_mode & stat.S_IWRITE)

        # Make writable and change contents
        os.chmod(orig, stat.S_IWRITE | stat.S_IREAD)
        orig.write_text("tampered_state", encoding="utf-8")

        restore_backup(backup)

        assert orig.read_text(encoding="utf-8") == "initial_protected_state"
        # Confirm read-only attribute is preserved
        is_ro = not (orig.stat().st_mode & stat.S_IWRITE)
        assert is_ro, "Destination must be read-only after restoring a read-only original"
    finally:
        os.chmod(orig, stat.S_IWRITE | stat.S_IREAD)


# ============================================================================
# 3. Successful restore with matching hash
# ============================================================================

def test_successful_restore_with_matching_hash(tmp_path):
    """Standard restore reproduces exact bytes and sets transaction record fields accurately."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    orig.write_text("corrupted_state", encoding="utf-8")
    record = restore_game_settings(backup, log_path=tmp_path / "tx.log")

    assert record.succeeded is True
    assert record.restored is True
    assert record.restore_attempted is True
    assert record.restore_failed is False
    assert record.backup_preserved is True
    assert record.backup_verified is True
    assert orig.read_text(encoding="utf-8") == "initial_state"


# ============================================================================
# 4. Hash mismatch refuses restore and preserves backup
# ============================================================================

def test_hash_mismatch_refuses_restore_and_preserves_backup(tmp_path):
    """Corrupted backup is refused and preserved without modifying destination."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    orig.write_text("current_state", encoding="utf-8")

    # Corrupt backup file on disk
    bak_path = Path(backup.backup_path)
    # Ensure writable before corrupting
    os.chmod(bak_path, stat.S_IWRITE | stat.S_IREAD)
    bak_path.write_text("tampered_backup", encoding="utf-8")
    tampered_bytes = bak_path.read_bytes()

    with pytest.raises(CriticalRestoreError) as exc_info:
        restore_backup(backup)

    assert "refusing to restore" in str(exc_info.value)
    # Destination must remain unchanged
    assert orig.read_text(encoding="utf-8") == "current_state"
    # Backup was preserved
    assert bak_path.exists()
    assert bak_path.read_bytes() == tampered_bytes


# ============================================================================
# 5. Missing backup raises CriticalRestoreError
# ============================================================================

def test_missing_backup_raises_critical_restore_error(tmp_path):
    """Missing backup file raises CriticalRestoreError."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    # Delete backup file
    bak_path = Path(backup.backup_path)
    os.chmod(bak_path, stat.S_IWRITE | stat.S_IREAD)
    bak_path.unlink()

    with pytest.raises(CriticalRestoreError) as exc_info:
        restore_backup(backup)

    assert "missing or does not match" in str(exc_info.value)


# ============================================================================
# 6. Destination permission failure preserves backup
# ============================================================================

def test_destination_permission_failure_preserves_backup(tmp_path):
    """Failure to replace destination raises CriticalRestoreError and preserves backup."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    with patch("os.replace", side_effect=PermissionError("Destination locked by OS")):
        with pytest.raises(CriticalRestoreError) as exc_info:
            restore_backup(backup)

    assert "preserved" in str(exc_info.value)
    assert backup.verify()


# ============================================================================
# 7. Partial copy failure leaves destination untainted
# ============================================================================

def test_partial_copy_failure_leaves_destination_untainted(tmp_path):
    """Failure during copy to staging file leaves destination completely untouched."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    orig.write_text("destination_current_content", encoding="utf-8")

    with patch("shutil.copy2", side_effect=OSError("Disk write failed mid-copy")):
        with pytest.raises(CriticalRestoreError) as exc_info:
            restore_backup(backup)

    assert "Failed to copy backup" in str(exc_info.value)
    # Destination must not be corrupted or partially written
    assert orig.read_text(encoding="utf-8") == "destination_current_content"
    # Staging file cleaned up
    staging = orig.with_name(orig.name + ".restore.tmp")
    assert not staging.exists()
    assert backup.verify()


# ============================================================================
# 8. Backup preservation after failure
# ============================================================================

def test_backup_preservation_after_failure(tmp_path):
    """Backup file remains byte-for-byte identical after any restore failure."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    bak_bytes_before = Path(backup.backup_path).read_bytes()

    # Trigger failure in verification of destination
    with patch("travelready.optimiser.transaction.file_hash", side_effect=[backup.sha256, "wrong_hash"]):
        with pytest.raises(CriticalRestoreError):
            restore_backup(backup)

    assert Path(backup.backup_path).read_bytes() == bak_bytes_before
    assert backup.verify()


# ============================================================================
# 9. Transaction logging failure preserves original exception
# ============================================================================

def test_transaction_logging_failure_preserves_original_exception(tmp_path):
    """When record_transaction fails, CriticalRestoreError is not masked, and both are recorded."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("initial_state", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    # Corrupt backup to force CriticalRestoreError
    bak_path = Path(backup.backup_path)
    os.chmod(bak_path, stat.S_IWRITE | stat.S_IREAD)
    bak_path.write_text("corrupt", encoding="utf-8")

    record = TransactionRecord(game_name="TestGame", file_path=str(orig), backup=backup.to_dict())

    with patch("travelready.optimiser.transaction.record_transaction", side_effect=OSError("Log disk full")):
        with pytest.raises(CriticalRestoreError):
            _rollback(record, backup, log_path=tmp_path / "tx.log")

    assert record.restored is False
    assert record.restore_failed is True
    assert "CRITICAL:" in record.error
    assert "LOG_FAILURE: Log disk full" in record.error
    assert record.log_error == "Log disk full"


# ============================================================================
# 10. Rollback failure propagation from apply_plan
# ============================================================================

def test_rollback_failure_propagates_from_apply_plan(tmp_path):
    """When post-write verification fails and rollback fails, CriticalRestoreError propagates."""
    # Under AppData so the safety gate accepts it wherever the temp folder is.
    cfg = tmp_path / "AppData" / "Local" / "GameUserSettings.ini"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(SAMPLE_INI, encoding="utf-8")

    entry = GameEntry(name="TestGame", install_dir=str(tmp_path))
    entry.engine = "unreal"

    profile = GameProfile(
        game_name="TestGame", device="rog_ally_x", source="ROG Ally Life",
        source_url="https://rogallylife.com/test",
    )
    change = ProposedChange(
        key="shadow_quality",
        current=SettingValue("shadow_quality", "Low", present=True),
        recommended="Medium",
        safety=SAFE,
        category="game",
        file_path=str(cfg),
        section="ScalabilityGroups",
        config_key="sg.ShadowQuality",
        approved=True,
    )
    plan = ChangePlan(game_name=entry.name, profile=profile, changes=[change], config_files=[str(cfg)])

    # Patch _verify_written to simulate failure, and patch restore_backup to simulate restore failure
    with patch("travelready.optimiser.transaction._verify_written", return_value=["Verification failed"]):
        with patch("travelready.optimiser.transaction.restore_backup", side_effect=CriticalRestoreError("Catastrophic disk loss")):
            with pytest.raises(CriticalRestoreError) as exc_info:
                apply_plan(entry, plan, str(cfg), [change], backup_dir=tmp_path / "backups")

            assert "Catastrophic disk loss" in str(exc_info.value)


# ============================================================================
# 11. Repeated restore attempts
# ============================================================================

def test_repeated_restore_attempts(tmp_path):
    """Restoring a backup repeatedly succeeds and leaves file verified without leaks."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("clean_original", encoding="utf-8")
    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    for i in range(3):
        orig.write_text(f"dirty_iteration_{i}", encoding="utf-8")
        record = restore_game_settings(backup, log_path=tmp_path / "tx.log")
        assert record.succeeded is True
        assert record.restored is True
        assert orig.read_text(encoding="utf-8") == "clean_original"
        assert backup.verify()
        staging = orig.with_name(orig.name + ".restore.tmp")
        assert not staging.exists()


# ============================================================================
# 12. Windows-specific attribute behaviour
# ============================================================================

def test_windows_specific_attribute_behaviour(tmp_path):
    """Explicitly verify Windows FILE_ATTRIBUTE_READONLY bit behavior before and after restore."""
    orig = tmp_path / "game_config.ini"
    orig.write_text("windows_config", encoding="utf-8")

    # Set read-only
    os.chmod(orig, stat.S_IREAD)

    if sys.platform == "win32":
        import ctypes
        FILE_ATTRIBUTE_READONLY = 0x1
        attrs_before = ctypes.windll.kernel32.GetFileAttributesW(str(orig))
        assert bool(attrs_before & FILE_ATTRIBUTE_READONLY), "Windows read-only attribute must be set"

    backup = create_backup(str(orig), game_name="TestGame", directory=tmp_path / "backups")

    # Make writable and modify
    os.chmod(orig, stat.S_IWRITE | stat.S_IREAD)
    orig.write_text("modified_on_windows", encoding="utf-8")

    try:
        restore_backup(backup)
        assert orig.read_text(encoding="utf-8") == "windows_config"

        if sys.platform == "win32":
            attrs_after = ctypes.windll.kernel32.GetFileAttributesW(str(orig))
            assert bool(attrs_after & FILE_ATTRIBUTE_READONLY), "Windows read-only attribute must be preserved after restore"
    finally:
        os.chmod(orig, stat.S_IWRITE | stat.S_IREAD)


def test_restore_logging_failure_does_not_mask_critical_restore_error(tmp_path):
    """A backup that cannot be verified is critical even when the log cannot be written."""
    corrupt_backup = Backup(
        backup_path=str(tmp_path / "nonexistent.bak"), original_path=str(tmp_path / "orig.ini"),
        sha256="badhash", created_at="2026-11-10T12:00:00Z", game_name="Corrupt Game", size=100)

    with patch("travelready.optimiser.transaction.record_transaction",
               side_effect=OSError("Disk full")):
        with pytest.raises(CriticalRestoreError):
            restore_game_settings(corrupt_backup, log_path=tmp_path / "tx.log")
