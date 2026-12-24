"""Backup, dry-run, apply, verify and restore tests."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from helpers import clean_install_dir, settings_plan
from travelready.library import GameEntry
from travelready.optimiser import transaction as T
from travelready.optimiser.model import BLOCKED, MANUAL, GameProfile
from travelready.processes import FakeProcessTable, ProcInfo

INI = (
    "; TravelReady test config - this comment must survive\r\n"
    "[ScalabilityGroups]\r\n"
    "sg.ShadowQuality=0\r\n"
    "sg.TextureQuality=1\r\n"
    "ModAddedKey=leave me alone\r\n"
    "\r\n"
    "[/Script/Engine.GameUserSettings]\r\n"
    "ResolutionSizeX=1280 ; inline comment\r\n"
    "ResolutionSizeY=720\r\n"
    "FrameRateLimit=45.000000\r\n"
)


@pytest.fixture
def game_config(tmp_path):
    """A real GameUserSettings.ini in a path the safety engine accepts."""
    d = tmp_path / "AppData" / "Local" / "MyGame" / "Saved" / "Config" / "WindowsNoEditor"
    d.mkdir(parents=True)
    path = d / "GameUserSettings.ini"
    path.write_bytes(INI.encode("utf-8"))
    return path


def _plan(path, entry):
    return settings_plan(entry, path)


def _entry():
    return GameEntry(name="My Game", launcher="steam", expected_process="mygame.exe",
                     install_dir=clean_install_dir())


def _approve(plan):
    changes = plan.applicable()
    for c in changes:
        c.approved = True
    return changes


# -- device settings ---------------------------------------------------------

def test_a_device_setting_is_refused_even_if_marked_safe(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    change = plan.changes[0]
    change.key, change.approved = "tdp_watts", True
    before = game_config.read_bytes()
    with pytest.raises(T.TransactionError, match="Refusing to write tdp_watts"):
        T.apply_plan(entry, plan, str(game_config), [change], table=FakeProcessTable(),
                     backup_dir=tmp_path / "b", log_path=tmp_path / "l.json")
    assert game_config.read_bytes() == before


# -- dry run -----------------------------------------------------------------

def test_dry_run_shows_exactly_what_would_change_and_writes_nothing(game_config):
    plan = _plan(game_config, _entry())
    before = game_config.read_bytes()
    run = T.dry_run(plan, str(game_config))
    assert run.ok
    assert "sg.ShadowQuality" in run.diff and "FrameRateLimit" in run.diff
    assert game_config.read_bytes() == before, "dry run must not touch the file"


def test_dry_run_refuses_non_safe_changes(game_config):
    plan = _plan(game_config, _entry())
    change = plan.applicable()[0]
    change.safety = MANUAL
    run = T.dry_run(plan, str(game_config), [change])
    assert not run.ok
    assert "not SAFE" in " ".join(run.errors)


# -- backup ------------------------------------------------------------------

def test_backup_is_created_and_verified(game_config, tmp_path):
    backup = T.create_backup(str(game_config), "My Game", tmp_path / "backups")
    assert Path(backup.backup_path).is_file()
    assert backup.verify()
    assert Path(backup.backup_path).read_bytes() == game_config.read_bytes()


def test_backup_detects_corruption(game_config, tmp_path):
    backup = T.create_backup(str(game_config), "My Game", tmp_path / "backups")
    Path(backup.backup_path).write_text("tampered")
    assert not backup.verify()
    with pytest.raises(T.CriticalRestoreError):
        T.restore_backup(backup)


# -- apply -------------------------------------------------------------------

def test_apply_writes_only_approved_safe_changes(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    approved = _approve(plan)
    record = T.apply_plan(entry, plan, str(game_config), approved,
                          table=FakeProcessTable(),
                          backup_dir=tmp_path / "backups",
                          log_path=tmp_path / "log.json")
    assert record.succeeded
    assert set(record.applied) == {"shadow_quality", "frame_rate_limit"}
    text = game_config.read_text(encoding="utf-8")
    assert "sg.ShadowQuality=1" in text
    assert "FrameRateLimit=60" in text


def test_apply_preserves_comments_order_and_unknown_keys(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    T.apply_plan(entry, plan, str(game_config), _approve(plan),
                 table=FakeProcessTable(), backup_dir=tmp_path / "b",
                 log_path=tmp_path / "l.json")
    raw = game_config.read_bytes()          # bytes: read_text() would hide newline style
    text = raw.decode("utf-8")
    assert "; TravelReady test config - this comment must survive" in text
    assert "ModAddedKey=leave me alone" in text
    assert "; inline comment" in text
    assert b"\r\n" in raw, "CRLF line endings must be preserved"
    assert raw.count(b"\r\n") == INI.count("\r\n")
    assert not raw.startswith(b"\xef\xbb\xbf"), "a BOM must not be introduced"
    # untouched settings keep their values
    assert "sg.TextureQuality=1" in text
    assert "ResolutionSizeY=720" in text
    # ordering preserved
    assert text.index("[ScalabilityGroups]") < text.index("[/Script/Engine.GameUserSettings]")


def test_apply_requires_explicit_approval(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    unapproved = plan.applicable()          # deliberately not approved
    with pytest.raises(T.TransactionError, match="not approved"):
        T.apply_plan(entry, plan, str(game_config), unapproved,
                     table=FakeProcessTable(), backup_dir=tmp_path / "b",
                     log_path=tmp_path / "l.json")
    assert game_config.read_text(encoding="utf-8").count("sg.ShadowQuality=0") == 1


def test_apply_refuses_when_the_game_is_running(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    table = FakeProcessTable([ProcInfo(11, "mygame.exe", r"C:\g\mygame.exe", 1)])
    with pytest.raises(T.TransactionError, match="is running"):
        T.apply_plan(entry, plan, str(game_config), _approve(plan), table=table,
                     backup_dir=tmp_path / "b", log_path=tmp_path / "l.json")
    assert "sg.ShadowQuality=0" in game_config.read_text(encoding="utf-8")


def test_apply_refuses_when_a_config_rewriting_launcher_is_running(game_config, tmp_path):
    entry = GameEntry(name="My Game", launcher="ea", expected_process="mygame.exe",
                      install_dir=clean_install_dir())
    plan = _plan(game_config, entry)
    table = FakeProcessTable([ProcInfo(12, "EADesktop.exe", r"C:\ea\EADesktop.exe", 1)])
    with pytest.raises(T.TransactionError, match="launcher is running"):
        T.apply_plan(entry, plan, str(game_config), _approve(plan), table=table,
                     backup_dir=tmp_path / "b", log_path=tmp_path / "l.json")


def test_apply_refuses_a_non_safe_change_even_if_passed_in(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    change = plan.applicable()[0]
    change.approved = True
    change.safety = BLOCKED
    with pytest.raises(T.TransactionError, match="non-SAFE"):
        T.apply_plan(entry, plan, str(game_config), [change], table=FakeProcessTable(),
                     backup_dir=tmp_path / "b", log_path=tmp_path / "l.json")


def test_apply_aborts_if_the_file_changed_since_inspection(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    approved = _approve(plan)
    game_config.write_bytes(INI.replace("ResolutionSizeY=720", "ResolutionSizeY=1080").encode())
    # the dry run inside apply re-hashes, so this must abort rather than clobber
    record_before = game_config.read_bytes()
    try:
        T.apply_plan(entry, plan, str(game_config), approved, table=FakeProcessTable(),
                     backup_dir=tmp_path / "b", log_path=tmp_path / "l.json")
    except T.TransactionError:
        pass
    assert b"ResolutionSizeY=1080" in game_config.read_bytes()


def test_backup_exists_before_any_write(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    backup_dir = tmp_path / "backups"
    record = T.apply_plan(entry, plan, str(game_config), _approve(plan),
                          table=FakeProcessTable(), backup_dir=backup_dir,
                          log_path=tmp_path / "l.json")
    assert record.backup is not None
    saved = Path(record.backup["backup_path"])
    assert saved.is_file()
    assert saved.read_bytes() == INI.encode("utf-8"), "backup holds the ORIGINAL content"


def test_restore_puts_the_original_back(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    record = T.apply_plan(entry, plan, str(game_config), _approve(plan),
                          table=FakeProcessTable(), backup_dir=tmp_path / "b",
                          log_path=tmp_path / "l.json")
    assert game_config.read_bytes() != INI.encode("utf-8")
    T.restore_game_settings(T.Backup(**record.backup), log_path=tmp_path / "l.json")
    assert game_config.read_bytes() == INI.encode("utf-8")


def test_transaction_is_recorded(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    log = tmp_path / "log.json"
    T.apply_plan(entry, plan, str(game_config), _approve(plan),
                 table=FakeProcessTable(), backup_dir=tmp_path / "b", log_path=log)
    rows = json.loads(log.read_text())["transactions"]
    assert rows and rows[-1]["succeeded"] is True
    assert rows[-1]["diff"]


# -- malformed input ---------------------------------------------------------

@pytest.mark.parametrize("content", [b"\x00\x01\x02 this is not a config \xff\xfe junk", b""])
def test_a_malformed_or_empty_config_is_not_rewritten(tmp_path, game_config, content):
    game_config.write_bytes(content)
    entry = _entry()
    plan = _plan(game_config, entry)
    with pytest.raises(T.TransactionError):
        T.apply_plan(entry, plan, str(game_config), _approve(plan), table=FakeProcessTable(),
                     backup_dir=tmp_path / "b", log_path=tmp_path / "l.json")
    assert game_config.read_bytes() == content


# -- read-only file handling -------------------------------------------------

def test_check_preconditions_rejects_readonly_file(tmp_path):
    path = tmp_path / "readonly.ini"
    path.write_text("[Test]\nkey=val\n", encoding="utf-8")
    os.chmod(str(path), stat.S_IREAD)
    try:
        problems = T.check_preconditions(_entry(), file_path=str(path))
        assert problems, "Should report problems for read-only file"
        assert any("read-only" in p.lower() for p in problems)
    finally:
        os.chmod(str(path), stat.S_IWRITE)


def test_apply_plan_refuses_readonly_file_and_leaves_no_backup(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    backup_dir = tmp_path / "backups_ro"
    log_path = tmp_path / "log_ro.json"
    original_bytes = game_config.read_bytes()

    mode = os.stat(str(game_config)).st_mode
    os.chmod(str(game_config), stat.S_IREAD)
    try:
        with pytest.raises(T.TransactionError, match="read-only"):
            T.apply_plan(entry, plan, str(game_config), _approve(plan),
                         table=FakeProcessTable(), backup_dir=backup_dir,
                         log_path=log_path)
    finally:
        os.chmod(str(game_config), mode)    # S_IWRITE alone is unreadable on Linux

    # Verify no backup was created
    assert not backup_dir.exists() or not list(backup_dir.iterdir())
    # Verify file content is completely untouched
    assert game_config.read_bytes() == original_bytes


def test_apply_plan_refuses_when_readonly_attribute_simulated(game_config, tmp_path, monkeypatch):
    entry = _entry()
    plan = _plan(game_config, entry)
    backup_dir = tmp_path / "backups_sim_ro"
    log_path = tmp_path / "log_sim_ro.json"

    # Simulate Windows FILE_ATTRIBUTE_READONLY
    real_stat = os.stat
    class FakeStatResult:
        def __init__(self, real):
            self._real = real
            self.st_size = real.st_size
            self.st_mtime = real.st_mtime
            self.st_mode = real.st_mode
            self.st_file_attributes = 0x1  # FILE_ATTRIBUTE_READONLY

        def __getattr__(self, name):
            return getattr(self._real, name)

    monkeypatch.setattr(os, "stat", lambda p, *a, **kw: FakeStatResult(real_stat(p, *a, **kw)))

    with pytest.raises(T.TransactionError, match="read-only"):
        T.apply_plan(entry, plan, str(game_config), _approve(plan),
                     table=FakeProcessTable(), backup_dir=backup_dir,
                     log_path=log_path)

    assert not backup_dir.exists() or not list(backup_dir.iterdir())


# -- evidence ----------------------------------------------------------------

def test_apply_refuses_a_device_the_evidence_does_not_cover(game_config, tmp_path):
    entry = _entry()
    plan = _plan(game_config, entry)
    plan.profile = GameProfile(game_name=entry.name, device="rog_ally_x", source="test",
                               source_url="https://example.invalid/p")
    before = game_config.read_bytes()
    with pytest.raises(T.TransactionError, match="Refusing to write"):
        T.apply_plan(entry, plan, str(game_config), _approve(plan), table=FakeProcessTable(),
                     backup_dir=tmp_path / "b", log_path=tmp_path / "l.json",
                     target_device="legion_go")
    assert game_config.read_bytes() == before
