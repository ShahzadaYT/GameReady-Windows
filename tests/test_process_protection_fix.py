"""Regression tests for Fix 3: Running-Game Detection & Configuration Write Protection.

Covers 12 verified scenarios:
1. Known game process name.
2. Alternate executable name at exact game path.
3. Helper process under game installation directory.
4. Launcher infrastructure without running game (no false positive).
5. Child-process detection (game process children + launcher child processes).
6. Inaccessible process information (is_incomplete = True).
7. Failed process snapshot (snapshot() raises Exception).
8. Missing executable path (entry.exe_path = "").
9. Game starting between initial assessment and write (race condition blocked in apply_plan).
10. No false-positive detection against unrelated processes (EA running does not block Epic).
11. Consistent diagnostics reporting affected game, detection method, and PID.
12. Configuration file on disk remains unchanged when blocked.
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from helpers import clean_install_dir
from travelready.library import GameEntry
from travelready.optimiser import transaction as T
from travelready.optimiser.diff import build_plan
from travelready.optimiser.inspector import Inspection, read_config_file
from travelready.optimiser.model import GameProfile, Recommendation
from travelready.processes import FakeProcessTable, ProcInfo, ProcessTable

INI_CONTENT = (
    "; TravelReady test config\r\n"
    "[ScalabilityGroups]\r\n"
    "sg.ShadowQuality=0\r\n"
    "sg.TextureQuality=1\r\n"
    "\r\n"
    "[/Script/Engine.GameUserSettings]\r\n"
    "ResolutionSizeX=1280\r\n"
    "ResolutionSizeY=720\r\n"
    "FrameRateLimit=45.000000\r\n"
)


@pytest.fixture
def test_config(tmp_path):
    """Real configuration file located in safe AppData path."""
    cfg_dir = tmp_path / "AppData" / "Local" / "TestGame" / "Saved" / "Config" / "WindowsNoEditor"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "GameUserSettings.ini"
    cfg_path.write_bytes(INI_CONTENT.encode("utf-8"))
    return cfg_path


@pytest.fixture
def test_profile():
    return GameProfile(
        game_name="TestGame",
        device="rog_ally_x",
        source="ROG Ally Life",
        source_url="https://rogallylife.com/test-game",
        source_date="2026-02-01",
        recommendations=[
            Recommendation("shadow_quality", "Medium"),
            Recommendation("frame_rate_limit", "60"),
        ],
    )


def _make_plan(cfg_path, profile, entry):
    inspection = Inspection(game_name=entry.name, files=[read_config_file(str(cfg_path))])
    plan = build_plan(entry, profile, inspection)
    for c in plan.applicable():
        c.approved = True
    return plan


# -----------------------------------------------------------------------------
# 1. Known game process name
# -----------------------------------------------------------------------------
def test_known_game_process_name_blocks():
    entry = GameEntry(name="Cyberpunk 2077", expected_process="Cyberpunk2077.exe")
    table = FakeProcessTable([
        ProcInfo(pid=5050, name="Cyberpunk2077.exe", exe_path=r"C:\Games\Cyberpunk\bin\x64\Cyberpunk2077.exe")
    ])

    problems = T.check_preconditions(entry, table=table)
    assert len(problems) == 1
    assert "'Cyberpunk 2077' is running" in problems[0]
    assert "Cyberpunk2077.exe" in problems[0]
    assert "PID 5050" in problems[0]
    assert "matched by process name" in problems[0]


# -----------------------------------------------------------------------------
# 2. Alternate executable name at exact game path
# -----------------------------------------------------------------------------
def test_alternate_executable_name_at_exact_game_path_blocks():
    # Process name differs from expected_process, but exact exe_path matches
    game_exe = r"C:\Games\MyGame\Binaries\Win64\Shipping_Custom.exe"
    entry = GameEntry(name="MyGame", expected_process="MyGame.exe", exe_path=game_exe)
    table = FakeProcessTable([
        ProcInfo(pid=6060, name="Shipping_Custom.exe", exe_path=game_exe)
    ])

    problems = T.check_preconditions(entry, table=table)
    assert len(problems) == 1
    assert "'MyGame' is running" in problems[0]
    assert "executable match 'Shipping_Custom.exe'" in problems[0]
    assert "PID 6060" in problems[0]
    assert "matched by executable path" in problems[0]


# -----------------------------------------------------------------------------
# 3. Helper process under game installation directory
# -----------------------------------------------------------------------------
def test_helper_process_under_game_installation_directory_blocks(tmp_path):
    # Directory at least 3 parts deep so safe_install_dir accepts it
    install_dir = tmp_path / "Games" / "MyGame"
    install_dir.mkdir(parents=True)
    helper_path = install_dir / "SubProcess" / "Helper64.exe"
    helper_path.parent.mkdir(parents=True)
    helper_path.write_text("bin", encoding="utf-8")

    entry = GameEntry(
        name="MyGame",
        expected_process="Main.exe",
        install_dir=str(install_dir),
    )
    table = FakeProcessTable([
        ProcInfo(pid=7070, name="Helper64.exe", exe_path=str(helper_path))
    ])

    problems = T.check_preconditions(entry, table=table)
    assert len(problems) == 1
    assert "'MyGame' is running" in problems[0]
    assert "helper64.exe, pid 7070 under install folder" in problems[0].lower()
    assert "matched under install directory" in problems[0]


# -----------------------------------------------------------------------------
# 4. Launcher infrastructure without running game (no false positive)
# -----------------------------------------------------------------------------
def test_launcher_infrastructure_without_running_game_does_not_block(tmp_path):
    # Steam game: Steam itself is running, and Steam overlay helper is running
    entry = GameEntry(
        name="Portal",
        launcher="steam",
        expected_process="hl2.exe",
        install_dir=str(tmp_path / "SteamLibrary" / "common" / "Portal"),
    )
    table = FakeProcessTable([
        ProcInfo(pid=1000, name="steam.exe", exe_path=r"C:\Program Files (x86)\Steam\steam.exe"),
        ProcInfo(pid=1001, name="steamwebhelper.exe", exe_path=r"C:\Program Files (x86)\Steam\bin\steamwebhelper.exe"),
    ])

    problems = T.check_preconditions(entry, table=table)
    assert problems == [], "Steam infrastructure alone must not block settings modifications"


# -----------------------------------------------------------------------------
# 5. Child-process detection
# -----------------------------------------------------------------------------
def test_child_process_detection_for_game_process():
    # Game parent process spawns a child worker
    entry = GameEntry(name="MultiProcessGame", expected_process="Game.exe")
    table = FakeProcessTable([
        ProcInfo(pid=2000, name="Game.exe", exe_path=r"C:\Games\MPG\Game.exe"),
        ProcInfo(pid=2001, name="GameRenderer.exe", exe_path=r"C:\Games\MPG\GameRenderer.exe", ppid=2000),
    ])

    problems = T.check_preconditions(entry, table=table)
    assert len(problems) == 1
    assert "MultiProcessGame" in problems[0]
    assert "PID 2000" in problems[0]
    assert "active child PIDs: [2001]" in problems[0]


def test_child_process_detection_for_launcher_spawning_game():
    # EA game with empty exe_path and expected_process: EA App spawns game binary
    entry = GameEntry(name="Battlefield 3", launcher="ea", expected_process="", exe_path="")
    table = FakeProcessTable([
        ProcInfo(pid=3000, name="EADesktop.exe", exe_path=r"C:\EA\EADesktop.exe"),
        ProcInfo(pid=3005, name="bf3.exe", exe_path=r"C:\Games\BF3\bf3.exe", ppid=3000),
    ])

    problems = T.check_preconditions(entry, table=table)
    assert len(problems) == 1
    assert "'Battlefield 3' is running" in problems[0]
    assert "bf3.exe, PID 3005" in problems[0]
    assert "child of ea launcher PID 3000" in problems[0]
    assert "matched by launcher child process" in problems[0]


# -----------------------------------------------------------------------------
# 6. Inaccessible process information (is_incomplete = True)
# -----------------------------------------------------------------------------
def test_inaccessible_process_information_blocks():
    entry = GameEntry(name="GuardedGame", expected_process="guarded.exe")
    table = FakeProcessTable()
    table.is_incomplete = True

    problems = T.check_preconditions(entry, table=table)
    assert len(problems) == 1
    assert "Process table query is incomplete or inaccessible for 'GuardedGame'" in problems[0]
    assert "blocked for safety" in problems[0]


# -----------------------------------------------------------------------------
# 7. Failed process snapshot (snapshot() raises Exception)
# -----------------------------------------------------------------------------
def test_failed_process_snapshot_blocks():
    entry = GameEntry(name="CrashedQueryGame", expected_process="game.exe")
    mock_table = MagicMock(spec=ProcessTable)
    mock_table.snapshot.side_effect = OSError("WMI service unavailable")

    problems = T.check_preconditions(entry, table=mock_table)
    assert len(problems) == 1
    assert "Unable to query running processes: WMI service unavailable" in problems[0]
    assert "Close running games before applying settings" in problems[0]


# -----------------------------------------------------------------------------
# 8. Missing executable path (entry.exe_path = "")
# -----------------------------------------------------------------------------
def test_missing_executable_path_does_not_crash_or_false_match():
    entry = GameEntry(
        name="UriOnlyGame",
        launcher="steam",
        expected_process="",
        exe_path="",
        install_dir="",
    )
    table = FakeProcessTable([
        ProcInfo(pid=4000, name="explorer.exe", exe_path=r"C:\Windows\explorer.exe"),
        ProcInfo(pid=4001, name="cmd.exe", exe_path=r"C:\Windows\System32\cmd.exe"),
    ])

    # Must complete safely without error and without false-matching empty path
    problems = T.check_preconditions(entry, table=table)
    assert problems == []


# -----------------------------------------------------------------------------
# 9. Game starting between initial assessment and write (race condition blocked in apply_plan)
# -----------------------------------------------------------------------------
class RaceConditionProcessTable(ProcessTable):
    """Table that reports no processes on initial check, but spawns the game before write."""
    def __init__(self, target_entry: GameEntry):
        self.target_entry = target_entry
        self.game_started = False
        self.is_incomplete = False

    def snapshot(self) -> list[ProcInfo]:
        if self.game_started:
            # Game launches dynamically during plan preparation
            return [
                ProcInfo(
                    pid=9999,
                    name=self.target_entry.expected_process,
                    exe_path=r"C:\Games\TestGame\game.exe",
                )
            ]
        return []

    def pids_by_name(self, name: str) -> list[int]:
        leaf = name.lower()
        if not leaf.endswith(".exe"):
            leaf += ".exe"
        return [p.pid for p in self.snapshot() if p.key == leaf]

    def children(self, pid: int) -> list[int]:
        return []

    def is_launcher_infra(self, pid: int) -> bool:
        return False

    def is_protected(self, pid: int) -> bool:
        return False


def test_race_condition_blocked_before_write(test_config, test_profile, tmp_path, monkeypatch):
    entry = GameEntry(name="TestGame", launcher="steam", expected_process="testgame.exe",
                      install_dir=clean_install_dir())
    plan = _make_plan(test_config, test_profile, entry)
    table = RaceConditionProcessTable(entry)
    backup_dir = tmp_path / "backups_race"
    log_path = tmp_path / "log_race.json"

    original_bytes = test_config.read_bytes()
    original_mtime = test_config.stat().st_mtime_ns

    real_create_backup = T.create_backup

    def fake_create_backup(*args, **kwargs):
        res = real_create_backup(*args, **kwargs)
        # Game launches while preparing settings
        table.game_started = True
        return res

    monkeypatch.setattr(T, "create_backup", fake_create_backup)

    with pytest.raises(T.TransactionError) as exc_info:
        T.apply_plan(
            entry, plan, str(test_config), plan.applicable(),
            table=table, backup_dir=backup_dir, log_path=log_path,
        )

    # Verify exception specifically notes late launch
    assert "Game started while preparing settings" in str(exc_info.value)
    assert "testgame.exe, PID 9999" in str(exc_info.value)

    # Crucial safety check: configuration file on disk was NEVER modified!
    assert test_config.read_bytes() == original_bytes
    assert test_config.stat().st_mtime_ns == original_mtime


# -----------------------------------------------------------------------------
# 10. No false-positive detection against unrelated processes
# -----------------------------------------------------------------------------
def test_ea_running_does_not_block_epic_game():
    # Epic game should NOT be blocked just because EA Desktop is running
    epic_entry = GameEntry(name="Hades", launcher="epic", expected_process="Hades.exe")
    table = FakeProcessTable([
        ProcInfo(pid=8888, name="EADesktop.exe", exe_path=r"C:\EA\EADesktop.exe"),
        ProcInfo(pid=8889, name="EABackgroundService.exe", exe_path=r"C:\EA\EABackgroundService.exe"),
    ])

    problems = T.check_preconditions(epic_entry, table=table)
    assert problems == [], "EA Desktop running must NOT block an Epic game!"


def test_epic_running_does_not_block_ea_game():
    # EA game should NOT be blocked just because Epic launcher is running
    ea_entry = GameEntry(name="Dead Space", launcher="ea", expected_process="DeadSpace.exe")
    table = FakeProcessTable([
        ProcInfo(pid=7777, name="EpicGamesLauncher.exe", exe_path=r"C:\Epic\Launcher.exe"),
    ])

    problems = T.check_preconditions(ea_entry, table=table)
    assert problems == [], "Epic Games Launcher running must NOT block an EA game!"


# -----------------------------------------------------------------------------
# 11. Consistent diagnostics reporting affected game, detection method, and PID
# -----------------------------------------------------------------------------
def test_consistent_diagnostics_formatting():
    entry = GameEntry(
        name="TargetTitle",
        launcher="steam",
        expected_process="target.exe",
        exe_path=r"C:\Games\Target\target.exe",
    )
    table = FakeProcessTable([
        ProcInfo(pid=1234, name="target.exe", exe_path=r"C:\Games\Target\target.exe"),
    ])

    problems = T.check_preconditions(entry, table=table)
    assert len(problems) == 1
    diag = problems[0]
    # Check all 3 required elements
    assert "'TargetTitle'" in diag, "Must report game title"
    assert "target.exe" in diag and "PID 1234" in diag, "Must report process name and PID"
    assert "matched by process name" in diag, "Must report detection method"


# -----------------------------------------------------------------------------
# 12. Configuration file on disk remains unchanged when blocked
# -----------------------------------------------------------------------------
@pytest.mark.parametrize("blocking_scenario", [
    "running_by_name",
    "running_by_exe",
    "incomplete_table",
])
def test_config_file_on_disk_remains_unchanged_when_blocked(
    blocking_scenario, test_config, test_profile, tmp_path
):
    entry = GameEntry(
        name="TestGame",
        launcher="steam",
        expected_process="testgame.exe",
        exe_path=r"C:\Games\Test\testgame.exe",
    )
    plan = _make_plan(test_config, test_profile, entry)
    backup_dir = tmp_path / f"backups_{blocking_scenario}"
    log_path = tmp_path / f"log_{blocking_scenario}.json"

    original_bytes = test_config.read_bytes()
    original_mtime = test_config.stat().st_mtime_ns

    if blocking_scenario == "running_by_name":
        table = FakeProcessTable([ProcInfo(pid=1111, name="testgame.exe")])
    elif blocking_scenario == "running_by_exe":
        table = FakeProcessTable([ProcInfo(pid=2222, name="alt_name.exe", exe_path=r"C:\Games\Test\testgame.exe")])
    elif blocking_scenario == "incomplete_table":
        table = FakeProcessTable()
        table.is_incomplete = True

    with pytest.raises(T.TransactionError):
        T.apply_plan(
            entry, plan, str(test_config), plan.applicable(),
            table=table, backup_dir=backup_dir, log_path=log_path,
        )

    # In every scenario, config file is 100% pristine and unmodified
    assert test_config.read_bytes() == original_bytes
    assert test_config.stat().st_mtime_ns == original_mtime
