"""Phase 1 gate: anti-cheat games are never edited and never force-closed.

Temporary folders and stand-in processes only. No real game, config or
anti-cheat file is touched; the "anti-cheat files" here are empty stand-ins.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import sys
import time
from pathlib import Path

import pytest

from travelready import anticheat as ac
from travelready import launch_tester as lt
from travelready.library import GameEntry
from travelready.optimiser import transaction as T
from travelready.optimiser.diff import build_plan
from travelready.optimiser.inspector import Inspection, read_config_file
from travelready.optimiser.profiles import GameProfile, Recommendation
from travelready.processes import FakeProcessTable, ProcInfo, WindowsProcessTable

INI = b"[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n"


def game_folder(tmp_path, *files, name="MyGame"):
    """A stand-in install folder holding one harmless file plus ``files``."""
    root = tmp_path / "library" / "common" / name
    for rel in ("game.exe",) + files:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    return root


def config_file(tmp_path, project="MyGame"):
    path = tmp_path / "AppData" / "Local" / project / "Saved" / "Config" / "WindowsClient" / "GameUserSettings.ini"
    path.parent.mkdir(parents=True)
    path.write_bytes(INI)
    return path


def apply(tmp_path, entry, config):
    profile = GameProfile(
        game_name=entry.name, device="rog_ally_x", source="test",
        source_url="https://example.invalid/p", source_date="2026-02-01",
        recommendations=[Recommendation("shadow_quality", "Medium")])
    plan = build_plan(entry, profile, Inspection(game_name=entry.name,
                                                 files=[read_config_file(str(config))]))
    approved = plan.applicable()
    assert approved, "the plan must offer a change, or the refusal proves nothing"
    for change in approved:
        change.approved = True
    return T.apply_plan(entry, plan, str(config), approved, table=FakeProcessTable(),
                        backup_dir=tmp_path / "backups", log_path=tmp_path / "log.json")


def refused(tmp_path, entry, config):
    with pytest.raises(T.TransactionError) as error:
        apply(tmp_path, entry, config)
    assert config.read_bytes() == INI, "a refused game's config was changed"
    assert not (tmp_path / "backups").exists()
    return str(error.value)


# -- gate: refusals through apply_plan ---------------------------------------

def test_a_fortnite_config_is_refused_by_apply_plan(tmp_path):
    entry = GameEntry(name="Fortnite", launcher="epic",
                      install_dir=str(game_folder(tmp_path, name="Fortnite")))
    why = refused(tmp_path, entry, config_file(tmp_path, "FortniteGame"))
    assert "Easy Anti-Cheat" in why


@pytest.mark.parametrize("marker", [
    "EasyAntiCheat/EasyAntiCheat_x64.dll",
    "Binaries/Win64/BattlEye/BEClient_x64.dll",
    "bin/vgc.exe",
])
def test_an_unlisted_game_with_anticheat_files_is_refused(tmp_path, marker):
    entry = GameEntry(name="Nobody Has Heard Of This", launcher="steam",
                      install_dir=str(game_folder(tmp_path, marker)))
    assert "anti-cheat" in refused(tmp_path, entry, config_file(tmp_path)).lower()


def test_an_unreadable_folder_is_refused(tmp_path, monkeypatch):
    root = game_folder(tmp_path, "data/level.pak")
    real = os.scandir

    def scandir(path="."):
        if str(path).endswith("data"):
            raise PermissionError(13, "Access is denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    entry = GameEntry(name="My Game", launcher="steam", install_dir=str(root))
    assert "could not read" in refused(tmp_path, entry, config_file(tmp_path)).lower()


@pytest.mark.parametrize("install_dir", ["", "missing"])
def test_a_game_with_no_folder_to_scan_is_refused(tmp_path, install_dir):
    where = str(tmp_path / "library" / "common" / install_dir) if install_dir else ""
    entry = GameEntry(name="My Game", launcher="steam", install_dir=where)
    refused(tmp_path, entry, config_file(tmp_path))


def test_a_plan_for_another_game_is_refused(tmp_path):
    """A clean game's identity must not carry a protected game's plan through."""
    config = config_file(tmp_path, "FortniteGame")
    profile = GameProfile(
        game_name="Fortnite", device="rog_ally_x", source="test",
        source_url="https://example.invalid/p", source_date="2026-02-01",
        recommendations=[Recommendation("shadow_quality", "Medium")])
    fortnite = GameEntry(name="Fortnite", launcher="epic")
    plan = build_plan(fortnite, profile, Inspection(game_name="Fortnite",
                                                    files=[read_config_file(str(config))]))
    for change in plan.applicable():
        change.approved = True
    other = GameEntry(name="My Game", launcher="steam", install_dir=str(game_folder(tmp_path)))
    with pytest.raises(T.TransactionError):
        T.apply_plan(other, plan, str(config), plan.applicable(), table=FakeProcessTable(),
                     backup_dir=tmp_path / "backups", log_path=tmp_path / "log.json")
    assert config.read_bytes() == INI


# -- gate: a clean game still works ------------------------------------------

def test_a_clean_unlisted_game_can_be_edited_and_undone(tmp_path):
    entry = GameEntry(name="My Game", launcher="steam",
                      install_dir=str(game_folder(tmp_path, "data/level.pak", "steam_api64.dll")))
    config = config_file(tmp_path)
    record = apply(tmp_path, entry, config)
    assert record.succeeded and config.read_bytes() != INI
    T.restore_game_settings(T.Backup(**record.backup), log_path=tmp_path / "log.json")
    assert config.read_bytes() == INI


def test_undo_still_works_after_the_game_gains_anticheat(tmp_path):
    root = game_folder(tmp_path)
    entry = GameEntry(name="My Game", launcher="steam", install_dir=str(root))
    config = config_file(tmp_path)
    record = apply(tmp_path, entry, config)
    (root / "EasyAntiCheat").mkdir()
    T.restore_game_settings(T.Backup(**record.backup), log_path=tmp_path / "log.json")
    assert config.read_bytes() == INI


# -- assessment --------------------------------------------------------------

@pytest.mark.parametrize("entry", [
    GameEntry(name="Some Local Name", launcher="steam", launch_target="steam://rungameid/1172470"),
    GameEntry(name="Some Local Name", launcher="steam", notes="Steam AppID 1172470"),
    GameEntry(name="Some Local Name", launcher="epic",
              launch_target="com.epicgames.launcher://apps/fn%3Aabc%3AFortnite?action=launch"),
    GameEntry(name="APEX LEGENDS\u2122", launcher="ea"),
])
def test_the_list_matches_by_store_id_then_exact_title(entry):
    verdict = ac.assess(entry)
    assert verdict.status == ac.PROTECTED and "Anti-Cheat" in verdict.reason


def test_a_title_that_only_resembles_a_listed_one_is_not_matched(tmp_path):
    entry = GameEntry(name="Fortnite Fan Puzzle", launcher="steam",
                      install_dir=str(game_folder(tmp_path)))
    assert ac.assess(entry).status == ac.CLEAR


def test_a_scan_that_hits_its_limit_is_unknown(tmp_path):
    root = game_folder(tmp_path, "a", "b", "c")
    assert ac.scan_folder(str(root), limit=2).status == ac.UNKNOWN


def test_an_empty_folder_is_unknown(tmp_path):
    empty = tmp_path / "library" / "common" / "Gone"
    empty.mkdir(parents=True)
    assert ac.scan_folder(str(empty)).status == ac.UNKNOWN


@pytest.mark.parametrize("where", ["Project/Binaries/Win64", "bin/x64"])
def test_a_program_folder_is_scanned_from_the_game_root(tmp_path, where):
    root = game_folder(tmp_path, "EasyAntiCheat/readme.txt", where + "/game.exe")
    entry = GameEntry(name="My Game", launcher="steam", install_dir=str(root / where))
    assert ac.assess(entry).status == ac.PROTECTED


@pytest.mark.parametrize("source", ["shortcut", "folder"])
def test_a_guessed_install_folder_is_never_clear(tmp_path, source):
    entry = GameEntry(name="My Game", launcher="other", source=source,
                      install_dir=str(game_folder(tmp_path)))
    assert ac.assess(entry).status == ac.UNKNOWN


def test_a_missing_list_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(ac, "DATA_FILE", tmp_path / "gone.json")
    ac._snapshot.cache_clear()
    entry = GameEntry(name="My Game", launcher="steam", install_dir=str(game_folder(tmp_path)))
    try:
        assert ac.assess(entry).status == ac.UNKNOWN
    finally:
        ac._snapshot.cache_clear()


def test_the_snapshot_ships_with_its_licence_and_origin():
    folder = ac.DATA_FILE.parent
    assert "Permission is hereby granted" in (folder / "LICENSE-AreWeAntiCheatYet.txt").read_text(encoding="utf-8")
    meta = ac._snapshot()["meta"]
    assert len(meta["commit"]) == 40 and meta["commit_date"]
    root = Path(__file__).resolve().parents[1]
    assert "data/anticheat/*" in (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "travelready/data/anticheat" in (root / "travelready.spec").read_text(encoding="utf-8")


# -- gate: never force a protected game --------------------------------------

class StubbornTable(FakeProcessTable):
    """Ignores a close request, and late-spawns a second matching process."""

    def _kill(self, pid, force):
        if not force:
            self.killed.append((pid, force))
            return False
        return super()._kill(pid, force)


class Clock:
    def __init__(self, table):
        self.now, self.table = 0.0, table

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.table.advance(seconds)


def run_queue(entries, table, **kwargs):
    clock = Clock(table)

    def starter(entry, command):
        table.add_at(table.clock, ProcInfo(100, "game.exe", ppid=1))
        table.advance(0)
        return None, None, "", ""

    return lt.run_sequential_queue(
        entries, table=table, clock=clock.time, sleep=clock.sleep, starter=starter,
        validation_time=2, launch_timeout=10, exit_timeout=2, **kwargs)


def protected_entry(tmp_path, name="My Game"):
    return GameEntry(name=name, launcher="steam", expected_process="game.exe",
                     launch_method="uri", launch_target="steam://rungameid/1",
                     install_dir=str(game_folder(tmp_path, "EasyAntiCheat/x.dll")))


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch):
    monkeypatch.setattr(lt, "GRACEFUL_WAIT", 0.3)
    monkeypatch.setattr(lt, "FORCE_WAIT", 0.3)


def stop_when_named():
    """Stop arguments: end the run once it says a game is still open."""
    stop = threading.Event()
    return {"stop_event": stop,
            "on_progress": lambda m: "still open" in m and stop.set()}


def test_a_protected_game_that_ignores_close_is_not_forced_and_blocks_the_queue(tmp_path):
    table = StubbornTable()
    first = protected_entry(tmp_path)
    state = run_queue([first, protected_entry(tmp_path / "2", "Second")], table,
                      **stop_when_named())

    assert not [k for k in table.killed if k[1]], f"force used: {table.killed}"
    assert table.alive(100)
    assert state.phase == "stopped" and len(state.completed) == 1
    assert "close it yourself" in state.completed[0][1].halt_reason.lower()
    assert state.completed[0][1].survivors == [100]


@pytest.mark.parametrize("when", ["late_start", "stop", "respawn"])
def test_no_cleanup_path_forces_a_protected_game(tmp_path, when):
    table = StubbornTable()
    entry = protected_entry(tmp_path)
    clock = Clock(table)

    class Stop:
        def is_set(self):
            return when == "stop" and clock.now >= 1

    def starter(e, command):
        if when == "late_start":
            table.add_at(11, ProcInfo(100, "game.exe", ppid=1))
        else:
            table.add_at(0, ProcInfo(100, "game.exe", ppid=1))
        if when == "respawn":                  # found only by the exit check
            table.add_at(2.5, ProcInfo(200, "game.exe", ppid=1))
        table.advance(0)
        return None, None, "", ""

    result = lt.run_test(entry, table=table, clock=clock.time, sleep=clock.sleep,
                         starter=starter, stop_event=Stop(), cleanup=True,
                         validation_time=2, launch_timeout=10, exit_timeout=3)
    assert table.killed, "the game was never even asked to close"
    assert not [k for k in table.killed if k[1]], f"force used: {table.killed}"
    assert result.survivors and not result.cleanup_ok


def test_a_clear_game_is_still_forced(tmp_path):
    table = StubbornTable([ProcInfo(100, "game.exe")])
    ok, _ = table.terminate_tree(100, 0.1, 0.1, assessment=ac.Assessment(ac.CLEAR, ""))
    assert ok and (100, True) in table.killed


@pytest.mark.parametrize("assessment", [
    None, ac.Assessment(ac.UNKNOWN, ""), ac.Assessment(ac.PROTECTED, "")])
def test_without_a_clear_verdict_nothing_is_forced(assessment):
    table = StubbornTable([ProcInfo(100, "game.exe")])
    ok, _ = table.terminate_tree(100, 0.1, 0.1, assessment=assessment)
    assert not ok and table.killed == [(100, False)]


def test_an_anticheat_process_in_the_tree_stops_force_for_a_clear_game():
    table = StubbornTable([ProcInfo(100, "game.exe"),
                           ProcInfo(101, "beservice.exe", ppid=100)])
    table.terminate_tree(100, 0.1, 0.1, assessment=ac.Assessment(ac.CLEAR, ""))
    assert table.killed == [(100, False)]


STAND_IN = (
    "import tkinter as tk\n"
    "r = tk.Tk(); r.title('TravelReady test stand-in'); r.geometry('240x80+40+40')\n"
    "r.protocol('WM_DELETE_WINDOW', lambda: None)\n"
    "r.after(100, lambda: print('ready', flush=True)); r.mainloop()\n")


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="real taskkill")
@pytest.mark.parametrize("script", [
    STAND_IN,
    "import time; print('ready', flush=True); time.sleep(60)\n",
], ids=["window-ignoring-close", "no-window"])
def test_a_real_process_that_ignores_close_is_left_running(script):
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE)
    try:
        assert proc.stdout.readline().strip() == b"ready"
        time.sleep(0.5)
        table = WindowsProcessTable()
        ok, log = table.terminate_tree(proc.pid, 1.5, 1.5,
                                       assessment=ac.Assessment(ac.PROTECTED, ""))
        time.sleep(0.5)
        assert proc.poll() is None, f"the process was killed: {log}"
        assert not ok
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="real processes")
def test_a_whole_test_run_leaves_a_real_protected_process_running(tmp_path):
    """The real process table end to end: what survives, not what the log says."""
    root = game_folder(tmp_path, "EasyAntiCheat/x.dll")
    # A uniquely named copy of ping stands in for the game, so that nothing
    # else on this PC can be matched by name.
    exe = root / "travelready-standin.exe"
    shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "ping.exe", exe)
    entry = GameEntry(name="My Game", launcher="steam", exe_path=str(exe),
                      install_dir=str(root), launch_method="exe")
    started = []

    def starter(e, command):
        started.append(subprocess.Popen([str(exe), "-n", "60", "127.0.0.1"],
                                        stdout=subprocess.DEVNULL))
        return started[-1], started[-1].pid, "", ""

    try:
        state = lt.run_sequential_queue([entry, entry], table=WindowsProcessTable(),
                                        starter=starter, validation_time=2,
                                        launch_timeout=15, exit_timeout=2,
                                        **stop_when_named())
        assert started[0].poll() is None, state.completed[0][1].notes
        assert len(started) == 1 and state.phase == "stopped"
    finally:
        for proc in started:
            proc.kill()
            proc.wait()


# -- PR 9 review -------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "Call of Duty\u00ae: Modern Warfare\u00ae III",
    "Call of Duty\u00ae: Modern Warfare\u00ae II",
    "Call of Duty\u00ae: Modern Warfare\u00ae",
])
def test_a_listed_title_with_a_year_matches_without_it(tmp_path, name):
    entry = GameEntry(name=name, launcher="ubisoft", source="ubisoft",
                      install_dir=str(game_folder(tmp_path)))
    assert ac.assess(entry).status == ac.PROTECTED


@pytest.mark.parametrize("marker", [
    "BEClient_x64.dll", "BEService_x64.exe", "start_protected_game.exe",
    "eac_server64.dll", "ACE-Guard/a.bin", "ACE-Base64.dll", "AceAntibotClient/a.bin",
    "HoYoKProtect.sys", "NeacSafe64.sys", "NEP2.dll", "equ8.dll", "equ8_conf.json",
    "client.x64.equ8.dll", "randgrid.sys", "atvi-randgrid_sr.sys", "xigncode/x3.xem",
    "xhunter1.sys", "npggNT.des", "GameGuard.des", "nProtect.ini", "XTrap/a.bin",
    "XTrapVa.dll", "HShield/HSInst.dll", "BlackCall64.aes", "BlackCat64.sys",
    "BlackCipher/a.bin", "TP3Helper.exe", "TenSafe.exe", "PnkBstrA.exe", "pbsvc.exe",
    "pbsv.dll", "anybrainSDK.dll", "Cerebro.dll", "FredaikisAntiCheat/a.bin",
    "EAAntiCheat.Installer.exe",
])
def test_each_anticheat_marker_is_found(tmp_path, marker):
    found = ac.scan_folder(str(game_folder(tmp_path, marker)))
    assert found.status == ac.PROTECTED, found.reason


@pytest.mark.parametrize("innocent", [
    "InformationProtectionStrings0.js", "BoxTrap.png", "replace-guard.dll",
    "surface-base.dll", "sequ80.pak",
])
def test_an_innocent_file_is_not_a_marker(tmp_path, innocent):
    assert ac.scan_folder(str(game_folder(tmp_path, innocent))).status == ac.CLEAR


def test_an_unlisted_battlenet_game_is_never_clear(tmp_path):
    entry = GameEntry(name="Hearthstone", launcher="battlenet", source="battlenet",
                      install_dir=str(game_folder(tmp_path)))
    verdict = ac.assess(entry)
    assert verdict.status == ac.UNKNOWN and "Warden" in verdict.reason
