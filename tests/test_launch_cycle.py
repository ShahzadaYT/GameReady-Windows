"""Phase 2: one game at a time, started, checked and really closed (E1-E6, A2).

Everything runs on a fake process table and a fake clock: no real game is
launched, and no test uses the network or the real library.
"""
from __future__ import annotations

import subprocess
import sys
import threading

import pytest

from travelready import discovery, environment, launch_tester as lt, prepare_run
from travelready.anticheat import Assessment, CLEAR, UNKNOWN
from travelready.identity import build_identities
from travelready.library import GameEntry, load_library, save_library
from travelready.processes import FakeProcessTable, ProcInfo, WindowsProcessTable

PFN = "RawFury.MonstersareComingRockRoad_9s0pnehqffj7t"
CONFIG = """\ufeff<?xml version="1.0" encoding="utf-8"?>
<Game configVersion="1">
  <ExecutableList>
    <Executable Name="MonstersComing.exe" Id="Game" />
  </ExecutableList>
</Game>
"""


class Sim:
    """A clock that moves the fake table with it."""

    def __init__(self, table):
        self.t = 0.0
        self.table = table
        self.events = []  # (time, callable)

    def clock(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(seconds, 1.0)
        assert self.t < 500_000, "the run never ended"
        self.table.advance(self.t - self.table.clock)
        for when, action in [e for e in self.events if e[0] <= self.t]:
            self.events.remove((when, action))
            action()


class Table(FakeProcessTable):
    """A table where chosen programs ignore the close request."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stubborn = set()

    def _kill(self, pid, force):
        if pid in self.stubborn and not force:
            self.killed.append((pid, force))
            return False
        return super()._kill(pid, force)


def game(name="Game", pid_dir=None, **extra):
    folder = pid_dir or rf"C:\Games\Lib\{name}"
    fields = dict(name=name, launcher="steam", install_dir=folder,
                  expected_process=f"{name}.exe", launch_method="uri",
                  launch_target="steam://rungameid/1")
    fields.update(extra)
    return GameEntry(**fields)


def starting(table, sim, rows, after=2.0):
    """A starter that makes ``rows[game name]`` appear a moment later."""
    started = []

    def starter(entry, _command):
        running = [p for p in table.snapshot() if p.pid >= 100]
        assert not running, f"{entry.name} started while {running} was still open"
        started.append(entry.name)
        for row in rows.get(entry.name, []):
            table.add_at(sim.t + after, row)
        return None, None, "", ""

    starter.started = started
    return starter


def proc(pid, name, folder=None, **extra):
    folder = folder or "C:\\Games\\Lib\\" + name[:-4]
    path = f"{folder}\\{name}"
    extra.setdefault("exe_path", path)
    return ProcInfo(pid=pid, name=name, **extra)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(environment, "internet_ok", lambda: True)
    monkeypatch.setattr(lt.anticheat, "assess",
                        lambda entry: Assessment(UNKNOWN if "Shy" in entry.name else CLEAR, "test"))


def queue(entries, table, sim, starter, **kwargs):
    kwargs.setdefault("mode", lt.MODE_SMOKE)
    return lt.run_sequential_queue(entries, table=table, clock=sim.clock,
                                   sleep=sim.sleep, starter=starter, **kwargs)


# -- E1: Xbox games are watched under the wrong name --------------------------

def xbox_folder(tmp_path):
    content = tmp_path / "XboxGames" / "Monsters are Coming! Rock & Road" / "Content"
    content.mkdir(parents=True)
    (content / "MicrosoftGame.Config").write_text(CONFIG, encoding="utf-8")
    return content


def stored_xbox(**extra):
    fields = dict(name="Monsters are Coming! Rock & Road", launcher="xbox",
                  expected_process="GameLaunchHelper.exe", package_family_name=PFN,
                  launch_method="shell",
                  launch_target=rf"shell:AppsFolder\{PFN}!Game")
    fields.update(extra)
    return GameEntry(**fields)


def test_stored_launch_helper_is_repaired(tmp_path):
    content = xbox_folder(tmp_path)
    entry = stored_xbox()
    assert discovery.repair_xbox_entry(entry, str(tmp_path / "XboxGames"))
    assert entry.expected_process == "MonstersComing.exe"
    assert entry.install_dir == str(content)


def test_loading_the_library_repairs_saved_entries(tmp_path, monkeypatch):
    xbox_folder(tmp_path)
    monkeypatch.setattr(discovery, "XBOX_ROOT", str(tmp_path / "XboxGames"))
    path = tmp_path / "games.json"
    save_library([stored_xbox()], path)
    entries, _ = load_library(path)
    assert entries[0].expected_process == "MonstersComing.exe"


def test_the_launch_helper_is_never_a_game_name():
    assert stored_xbox().process_names() == []


def test_folder_scan_takes_the_name_from_the_game_config(tmp_path):
    xbox_folder(tmp_path)
    found = discovery.scan_xbox_games_folder(str(tmp_path / "XboxGames"))
    assert [v["expected_process"] for v in found.values()] == ["MonstersComing.exe"]


@pytest.mark.parametrize("path", [
    r"C:\Program Files\WindowsApps\RawFury_1.9.7.0_x64__9s0\MonstersComing.exe",
    "",  # Windows would not say where it runs from
])
def test_game_is_matched_by_package_family_and_closed(path):
    table = Table()
    sim = Sim(table)
    entry = stored_xbox()
    row = ProcInfo(pid=100, name="Unexpected-Shipping.exe", exe_path=path, package=PFN)
    state = queue([entry], table, sim, starting(table, sim, {entry.name: [row]}))
    result = state.completed[0][1]
    assert result.status == lt.STATUS_PASS
    assert result.verified_by == lt.VERIFIED_BY_PACKAGE
    assert not table.alive(100)


# -- E2/E5 and closing --------------------------------------------------------

def test_slow_exit_is_not_a_survivor_and_the_request_is_repeated():
    table = Table()
    sim = Sim(table)
    table.stubborn.add(100)
    entry = game("Shy")  # anti-cheat unknown: may only be asked
    starter = starting(table, sim, {"Shy": [proc(100, "Shy.exe")]})
    # Gone 30 s after the first request to close it.
    real_kill = table._kill

    def kill(pid, force):
        if not table.killed:
            table.remove_at(sim.t + 30, pid)
        return real_kill(pid, force)

    table._kill = kill
    state = queue([entry], table, sim, starter)
    result = state.completed[0][1]
    assert not table.alive(100)
    assert result.survivors == [] and result.cleanup_ok
    assert len(table.killed) > 1
    assert not any(force for _pid, force in table.killed)


def test_run_waits_for_a_game_that_will_not_close_then_carries_on():
    table = Table()
    sim = Sim(table)
    table.stubborn.add(100)
    seen = []
    starter = starting(table, sim, {"Shy": [proc(100, "Shy.exe")],
                                    "Shy2": [proc(101, "Shy2.exe")]})
    # The user closes it twenty minutes later.
    sim.events.append((1200.0, lambda: table._rows.pop(100)))
    state = queue([game("Shy"), game("Shy2")], table, sim, starter,
                  on_progress=seen.append)
    assert state.phase == "completed"
    assert starter.started == ["Shy", "Shy2"]
    assert any("still open" in m.lower() and "Shy" in m for m in seen)
    assert not any(force for _pid, force in table.killed)


def test_late_starting_process_of_a_failed_launch_is_closed_first():
    table = Table()
    sim = Sim(table)
    # Appears long after every timeout, while nothing else is expected.
    starter = starting(table, sim, {"Slow": [proc(100, "Slow.exe")]}, after=200)
    state = queue([game("Slow"), game("Next")], table, sim, starter)
    assert starter.started == ["Slow", "Next"]
    assert not table.alive(100)
    assert state.phase == "completed"


def test_order_is_clean_closers_then_clear_then_unknown():
    entries = [game("ShyA"), game("Clear"), game("Clean", last_close="asked")]
    assert [e.name for e in lt.safest_first(entries)] == ["Clean", "Clear", "ShyA"]


# -- E3: "started" means a window ---------------------------------------------

@pytest.mark.parametrize("setup", ["no_window", "hung"])
def test_a_process_without_a_responding_window_is_not_started(setup):
    table = Table()
    sim = Sim(table)
    getattr(table, setup).add(100)
    state = queue([game("Blank")], table, sim,
                  starting(table, sim, {"Blank": [proc(100, "Blank.exe")]}))
    result = state.completed[0][1]
    assert result.status == lt.STATUS_NEEDS_YOU
    assert not result.game_survived
    assert not table.alive(100)


def test_sign_in_window_instead_of_the_game_needs_you():
    table = Table()
    sim = Sim(table)
    table.add_at(0, ProcInfo(pid=50, name="eadesktop.exe"))
    entry = game("Fifa", launcher="ea", launch_target="link2ea://launch/x")
    state = queue([entry], table, sim, starting(table, sim, {}))
    assert state.completed[0][1].cause == "Sign in to EA"


def test_two_sign_in_stops_in_a_row_skip_the_rest_of_the_store():
    table = Table()
    sim = Sim(table)
    table.add_at(0, ProcInfo(pid=50, name="eadesktop.exe"))
    entries = [game(f"Ea{i}", launcher="ea", launch_target="link2ea://launch/x")
               for i in range(4)]
    skipped = {}
    starter = starting(table, sim, {})
    queue(entries, table, sim, starter,
          on_skip=lambda e, why: skipped.__setitem__(e.name, why))
    assert starter.started == ["Ea0", "Ea1"]
    assert skipped == {"Ea2": "Sign in to EA", "Ea3": "Sign in to EA"}


# -- A2: a first launch gets time ----------------------------------------------

@pytest.mark.parametrize("last_ready,minimum", [("", 90), ("2026-01-01T00:00:00+00:00", 30)])
def test_game_stays_up_long_enough(last_ready, minimum):
    table = Table()
    sim = Sim(table)
    state = queue([game("Long", last_ready=last_ready)], table, sim,
                  starting(table, sim, {"Long": [proc(100, "Long.exe")]}),
                  smoke_duration=10)
    assert state.completed[0][1].validation_duration == minimum
    assert sim.t >= minimum


# -- E4 and the internet -------------------------------------------------------

def test_keep_awake_is_released_however_the_run_ends(monkeypatch):
    calls = []
    monkeypatch.setattr(environment, "keep_awake", calls.append)
    table = Table()
    sim = Sim(table)
    queue([game()], table, sim, starting(table, sim, {}))

    def boom(*_args):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        queue([game()], table, sim, boom)
    assert calls == [True, False, True, False]


def test_internet_lost_mid_run_stops_after_15_minutes_and_records_no_pass(monkeypatch):
    table = Table()
    sim = Sim(table)
    monkeypatch.setattr(environment, "internet_ok", lambda: sim.t < 20)
    starter = starting(table, sim, {"One": [proc(100, "One.exe")]})
    state = queue([game("One"), game("Two")], table, sim, starter)
    assert starter.started == ["One"]
    assert state.phase == "halted" and "internet" in state.halted_reason.lower()
    assert [r.status for _e, r in state.completed] == []
    assert sim.t >= 900


def test_game_is_tried_again_when_the_internet_returns(monkeypatch):
    table = Table()
    sim = Sim(table)
    monkeypatch.setattr(environment, "internet_ok", lambda: not 20 < sim.t < 200)
    starter = starting(table, sim, {"One": [proc(100, "One.exe")],
                                    "Two": [proc(101, "Two.exe")]})
    state = queue([game("One"), game("Two")], table, sim, starter)
    assert starter.started == ["One", "One", "Two"]
    assert [r.status for _e, r in state.completed] == [lt.STATUS_PASS] * 2


# -- the overnight run ---------------------------------------------------------

def test_hundred_games_with_failures_in_the_middle_reach_the_end():
    table = Table()
    sim = Sim(table)
    names = [f"G{i:03}" for i in range(100)]
    rows = {n: [proc(1000 + i, f"{n}.exe")] for i, n in enumerate(names)}
    rows["G040"] = []                       # never starts
    table.no_window.add(1050)               # never shows a window
    table.stubborn.add(1060)                # ignores close; clear, so forced
    state = queue([game(n) for n in names], table, sim, starting(table, sim, rows))
    assert state.phase == "completed"
    assert len(state.completed) == 100
    bad = {e.name for e, r in state.completed if r.status != lt.STATUS_PASS}
    assert bad == {"G040", "G050"}
    assert not [p for p in table.snapshot() if p.pid >= 100]


def test_resume_after_a_crash_waits_for_the_game_left_open():
    entries = [game("Left"), game("After")]
    identities = build_identities(entries)
    keys = [i.key for i in identities]
    current = next(i.key for i in identities if i.canonical_title == "Left")
    prepare_run.PrepareRun(planned=keys, current=current).save()
    table = Table([proc(100, "Left.exe")])
    sim = Sim(table)
    sim.events.append((600.0, lambda: table._rows.pop(100)))
    starter = starting(table, sim, {"Left": [proc(101, "Left.exe")],
                                    "After": [proc(102, "After.exe")]})
    run = prepare_run.run_preparation(
        identities, prepare_run.PrepareOptions(resume=True), table=table,
        clock=sim.clock, sleep=sim.sleep, starter=starter)
    assert run.status == prepare_run.STATUS_COMPLETE
    assert sorted(starter.started) == ["After", "Left"]
    assert 100 not in [pid for pid, _force in table.killed]  # not ours to close


def test_log_has_what_windows_reported_and_no_account_name(tmp_path):
    table = Table()
    sim = Sim(table)
    folder = r"C:\Users\Someone\Games\Lib\Home"
    entry = game("Home", pid_dir=folder)
    queue([entry], table, sim,
          starting(table, sim, {"Home": [proc(100, "Home.exe", folder, package=PFN)]}))
    text = (tmp_path / "data" / "launch.log").read_text(encoding="utf-8")
    assert "Someone" not in text
    for wanted in ("Home.exe", PFN, "window", "closed"):
        assert wanted in text


# -- E6 ------------------------------------------------------------------------

def test_the_program_named_by_the_uninstaller_beats_the_largest(tmp_path):
    (tmp_path / "Game.exe").write_bytes(b"MZ")
    (tmp_path / "Bundled.exe").write_bytes(b"MZ" * 500)
    icon = f'"{tmp_path / "Game.exe"}",0'
    assert discovery.game_exe(str(tmp_path), icon) == str(tmp_path / "Game.exe")
    assert discovery.game_exe(str(tmp_path), "").endswith("Bundled.exe")
    assert discovery.game_exe(str(tmp_path), r"C:\Other\x.exe").endswith("Bundled.exe")


def test_a_prepare_run_records_no_pass_without_internet(monkeypatch):
    table = Table()
    sim = Sim(table)
    monkeypatch.setattr(environment, "internet_ok", lambda: sim.t < 20)
    entry = game("One")
    run = prepare_run.run_preparation(
        build_identities([entry]), prepare_run.PrepareOptions(), table=table,
        clock=sim.clock, sleep=sim.sleep,
        starter=starting(table, sim, {"One": [proc(100, "One.exe")]}))
    assert run.status == prepare_run.STATUS_INTERRUPTED
    assert entry.last_result == "" and entry.last_ready == ""
    assert run.done == {}


def test_a_stopped_game_is_checked_again_on_resume():
    table = Table()
    sim = Sim(table)
    stop = threading.Event()
    sim.events.append((10.0, stop.set))
    identities = build_identities([game("One")])
    run = prepare_run.run_preparation(
        identities, prepare_run.PrepareOptions(), table=table, clock=sim.clock,
        sleep=sim.sleep, stop_event=stop,
        starter=starting(table, sim, {"One": [proc(100, "One.exe")]}))
    assert run.done == {} and run.remaining == [identities[0].key]


# -- the real Windows calls, on stand-ins -------------------------------------

STAND_IN = (
    "import tkinter as tk\n"
    "r = tk.Tk(); r.title('TravelReady test stand-in'); r.geometry('240x80+40+40')\n"
    "r.after(60000, r.destroy); r.mainloop()\n")


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="real Windows")
def test_a_real_window_is_seen_and_the_program_really_closes(tmp_path):
    """Real process table, real window check, real polite close."""
    started = []

    def starter(_entry, _command):
        started.append(subprocess.Popen([sys.executable, "-c", STAND_IN]))
        return started[-1], started[-1].pid, "", ""

    entry = GameEntry(name="Stand-in", launcher="other", exe_path=sys.executable,
                      install_dir=str(tmp_path), launch_method="exe")
    try:
        result = lt.run_test(entry, table=WindowsProcessTable(), starter=starter,
                             cleanup=True, launch_timeout=30, validation_time=2)
        assert result.status == lt.STATUS_PASS, result.notes
        assert result.window_seen and result.close_method == "asked", result.notes
        assert started[0].wait(timeout=10) is not None
    finally:
        for process in started:
            process.kill()


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="real Windows")
def test_windows_reports_package_families():
    """Read-only. Windows' own shell always runs some packaged programs."""
    families = [p.package for p in WindowsProcessTable().snapshot() if p.package]
    if not families:
        pytest.skip("no packaged program is running")
    assert all("_" in family for family in families)


def test_one_per_store_picks_a_clear_game_where_there_is_one():
    entries = [game("ShyA"), game("SteamB"), game("Ea", launcher="ea"),
               game("ShyEpic", launcher="epic")]
    assert [e.name for e in lt.one_per_store(entries)] == ["SteamB", "Ea", "ShyEpic"]


# -- PR 10 review: store apps and anti-cheat helpers are not the game ---------

HELPERS = ["EAAntiCheat.GameServiceLauncher.exe", "EAAntiCheat.GameService.exe",
           "start_protected_game.exe", "BEService_x64.exe", "G_BE.exe", "ACE-Tray.exe",
           "SGuard64.exe", "SGuardSvc64.exe", "BEClient_x64.exe", "EasyAntiCheat_EOS.exe"]


@pytest.mark.parametrize("name", ["G", "ShyG"])          # clear, and unknown
def test_a_store_app_started_by_the_game_is_left_alone(name):
    table = Table()
    sim = Sim(table)
    table.stubborn.add(200)                               # stays in the tray
    entry = game(name, exe_path=rf"C:\Games\Lib\{name}\{name}.exe")
    rows = [proc(100, f"{name}.exe"),
            ProcInfo(pid=200, name="EADesktop.exe", ppid=100),
            ProcInfo(pid=201, name="EACefSubProcess.exe", ppid=200)]
    state = queue([entry], table, sim, starting(table, sim, {name: rows}))
    result = state.completed[0][1]
    assert result.close_method == "asked" and result.survivors == []
    assert result.status == lt.STATUS_PASS
    assert {pid for pid, _force in table.killed} == {100}
    assert table.alive(200) and table.alive(201)


@pytest.mark.parametrize("helper", HELPERS)
def test_an_anti_cheat_helper_is_never_asked_waited_for_or_picked(helper):
    table = Table()
    sim = Sim(table)
    table.stubborn.add(101)
    folder = r"C:\Games\Lib\G"
    rows = [proc(100, "G.exe"), proc(101, helper, folder, ppid=100)]
    state = queue([game("G")], table, sim, starting(table, sim, {"G": rows}))
    result = state.completed[0][1]
    assert state.phase == "completed" and result.survivors == []
    assert result.pid == 100
    assert 101 not in {pid for pid, _force in table.killed}
    assert table.alive(101)
    assert table.terminate(101, force=True)[0] is False and table.alive(101)


@pytest.mark.parametrize("helper", ["UnityCrashHandler64.exe", "InformationProtection.exe",
                                    "AdobeService.exe", "GlobeClient.exe",
                                    "Zombie Vanguard.exe", "RicochetKills.exe"])
def test_an_ordinary_program_is_still_closed(helper):
    table = Table()
    sim = Sim(table)
    rows = [proc(100, "G.exe"), proc(101, helper, r"C:\Games\Lib\G", ppid=100)]
    queue([game("G")], table, sim, starting(table, sim, {"G": rows}))
    assert not table.alive(100) and not table.alive(101)


@pytest.mark.parametrize("count,waits", [(1, False), (2, True)])
def test_no_internet_waits_only_for_a_run_of_several(monkeypatch, count, waits):
    table = Table()
    sim = Sim(table)
    monkeypatch.setattr(environment, "internet_ok", lambda: False)
    starter = starting(table, sim, {})
    state = queue([game(f"G{i}") for i in range(count)], table, sim, starter)
    assert state.phase == "halted" and "internet" in state.halted_reason.lower()
    assert starter.started == [] and state.completed == []
    assert (sim.t >= 900) if waits else (sim.t == 0)


def test_a_single_check_that_loses_the_internet_stops_at_once(monkeypatch):
    table = Table()
    sim = Sim(table)
    monkeypatch.setattr(environment, "internet_ok", lambda: sim.t < 20)
    state = queue([game("One")], table, sim,
                  starting(table, sim, {"One": [proc(100, "One.exe")]}))
    assert state.phase == "halted" and state.completed == []
    assert sim.t < 300


def test_the_package_family_comes_from_the_launch_target_when_not_stored():
    table = Table()
    sim = Sim(table)
    entry = stored_xbox(package_family_name="")
    row = ProcInfo(pid=100, name="Unexpected.exe", package=PFN,
                   exe_path=r"C:\Program Files\WindowsApps\x\Unexpected.exe")
    state = queue([entry], table, sim, starting(table, sim, {entry.name: [row]}))
    assert state.completed[0][1].status == lt.STATUS_PASS
    assert not table.alive(100)
