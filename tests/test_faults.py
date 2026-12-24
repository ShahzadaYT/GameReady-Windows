"""Things going wrong during and around a run. Nothing real is started, filled or unplugged.

After each fault: nothing lost or corrupt, no wrong "ready", and the rest still run.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from helpers import VirtualClock, clean_install_dir, launcher_started
from travelready import apppaths, checks, environment, history, launch_tester as lt
from travelready import offline, prepare_run, textnorm
from travelready.apppaths import data_file
from travelready.identity import build_identities
from travelready.library import GameEntry, load_library, save_library
from travelready.preferences import Preferences
from travelready.processes import FakeProcessTable, ProcInfo


def entry(name: str, **kw) -> GameEntry:
    kw.setdefault("launcher", "steam")
    kw.setdefault("launch_target", f"steam://rungameid/{abs(hash(name)) % 10**6}")
    kw.setdefault("expected_process", f"{name}.exe")
    kw.setdefault("install_dir", clean_install_dir())
    return GameEntry(name=name, **kw)


class World:
    """A fake PC: each game's process appears two seconds after its start."""

    def __init__(self) -> None:
        self.table = FakeProcessTable()
        self.clock = VirtualClock(self.table)
        self.pid = 100
        self.started: list = []
        self.never_window: set = set()
        self.crashes: set = set()
        self.raises: set = set()
        self.on_start = None            # (name) -> None, for faults at a moment

    def starter(self, game, command):
        self.started.append(game.name)
        if self.on_start:
            self.on_start(game.name)
        if game.name in self.raises:
            raise RuntimeError("the store went away")
        self.pid += 1
        pid, name = self.pid, game.expected_process
        self.table.add_at(self.table.clock + 2.0, ProcInfo(pid=pid, name=name))
        if game.name in self.crashes:
            self.table.remove_at(self.table.clock + 4.0, pid)
        if game.name in self.never_window:
            self.table.no_window.add(pid)
        return object(), 900, "", ""

    def queue(self, entries, **kw):
        done = {}
        state = lt.run_sequential_queue(
            entries, mode=lt.MODE_SMOKE, table=self.table, clock=self.clock.time,
            sleep=self.clock.sleep, starter=self.starter,
            on_result=lambda e, r: done.__setitem__(e.name, r), **kw)
        return state, done


def statuses(done):
    return {name: getattr(result, "status", None) for name, result in done.items()}


# -- games that misbehave -----------------------------------------------------

@pytest.mark.parametrize("fault, expected", [
    ("never_window", lt.STATUS_NEEDS_YOU),
    ("crashes", lt.STATUS_FAIL),
    ("raises", None),
])
def test_one_bad_game_does_not_stop_the_rest(fault, expected):
    world = World()
    getattr(world, fault).add("Bad")
    state, done = world.queue([entry("Bad"), entry("Good"), entry("Also")])
    assert state.phase == "completed"
    assert statuses(done) == {"Bad": expected, "Good": "PASS", "Also": "PASS"}


def test_a_check_that_raises_waits_for_what_it_may_have_started():
    world = World()
    seen = []

    def runner(game):
        if game.name == "Bad":
            world.table.add_at(0.0, ProcInfo(pid=5, name="Bad.exe")).advance(0)
            raise OSError("lost track")
        seen.append(world.table.pids_by_name("Bad.exe"))
        return None

    messages = []

    def say(message):
        messages.append(message)
        if "still open" in message:
            world.table.remove_at(0.0, 5).advance(0)    # the user closes it

    lt.run_sequential_queue([entry("Bad"), entry("Next")], runner=runner, table=world.table,
                            clock=world.clock.time, sleep=world.clock.sleep, on_progress=say)
    assert seen == [[]] and any("'Bad' is still open" in m for m in messages)


def test_a_steam_game_waiting_for_an_update_does_not_block_the_store(monkeypatch):
    world = World()
    waiting = {"One", "Two"}
    monkeypatch.setattr(checks, "steam_state",
                        lambda e: "update" if e.name in waiting else "ok")
    monkeypatch.setattr(lt, "_store_waiting", lambda e, t: "Steam")
    real = world.starter

    def starter(game, command):
        if game.name in waiting:            # Steam shows its update window instead
            world.started.append(game.name)
            return object(), 900, "", ""
        return real(game, command)

    world.starter = starter
    state, done = world.queue([entry("One"), entry("Two"), entry("Three")])
    assert statuses(done)["Three"] == "PASS"
    assert done["One"].cause == "Steam has an update or download waiting"


def test_a_store_that_is_not_there_is_said_and_the_rest_run():
    world = World()
    real = world.starter

    def starter(game, command):
        if game.launcher == "gog":
            return None, None, lt.STATUS_FAIL, "GOG Galaxy is not installed."
        return real(game, command)

    world.starter = starter
    state, done = world.queue([entry("Gone", launcher="gog", launch_method="uri",
                                     launch_target="goggalaxy://openGameView/1"),
                               entry("Good")])
    assert state.phase == "completed" and done["Good"].status == "PASS"
    assert done["Gone"].status == lt.STATUS_FAIL
    assert done["Gone"].error_message == "GOG Galaxy is not installed."


# -- sleep and the clock ------------------------------------------------------

def napping(world, times: int):
    """Sleep the fake PC for an hour during the first ``times`` starts."""
    left = [times]
    real = world.clock.sleep

    def sleep(seconds):
        if left[0] and world.started:
            left[0] -= 1
            seconds += 3600
        real(seconds)

    world.clock.sleep = sleep


def test_sleep_during_a_check_runs_it_again_and_records_nothing_from_it():
    world = World()
    napping(world, 1)
    state, done = world.queue([entry("A"), entry("B")])
    assert world.started.count("A") == 2 and statuses(done) == {"A": "PASS", "B": "PASS"}
    assert not done["A"].slept


def test_a_pc_that_keeps_sleeping_is_never_reported_as_started():
    world = World()
    real = world.clock.sleep
    world.clock.sleep = lambda s: real(s + 3600 if world.started[-1:] == ["A"] else s)
    state, done = world.queue([entry("A"), entry("B")])
    assert statuses(done) == {"A": lt.STATUS_NEEDS_YOU, "B": "PASS"}
    assert done["A"].cause == "The device slept while it started"
    game = entry("A")
    lt.record(game, done["A"])
    assert game.online_launch_at == "" and game.last_ready == ""


def test_a_changed_date_does_not_move_the_waits(monkeypatch):
    """The waits run on the steady clock, so setting the date back cannot hang them."""
    import inspect

    for function in (lt.run_test, lt.run_sequential_queue):
        assert inspect.signature(function).parameters["clock"].default is __import__(
            "time").monotonic


@pytest.mark.parametrize("launcher", ["steam", "ea", "xbox"])
def test_a_launch_dated_after_today_is_not_ready(launcher):
    ahead = (datetime.now(timezone.utc) + timedelta(days=40)).isoformat()
    game = GameEntry(name="G", launcher=launcher, online_launch_at=ahead, last_result="PASS")
    trip = offline.Trip(today=datetime.now().date(),
                        xbox_offline_since="2020-01-01T00:00:00+00:00")
    status = offline.evaluate(game, trip)
    assert status.status == offline.NEEDS_YOU and status.short == "check the date"


def test_a_time_zone_flight_does_not_raise_the_date_warning():
    ahead = (datetime.now(timezone.utc) + timedelta(hours=14)).isoformat()
    game = GameEntry(name="G", launcher="steam", online_launch_at=ahead, last_result="PASS")
    assert offline.evaluate(game).status == offline.LAUNCHED


# -- the network --------------------------------------------------------------

def test_network_lost_for_good_stops_and_records_nothing_more(monkeypatch):
    world = World()
    up = [True]
    monkeypatch.setattr(environment, "internet_ok", lambda *a: up[0])
    world.on_start = lambda name: up.__setitem__(0, name != "B")
    games = [entry("A"), entry("B"), entry("C")]
    state, done = world.queue(games)
    assert state.phase == "halted" and "internet was lost" in state.halted_reason
    assert statuses(done) == {"A": "PASS"} and "C" not in world.started


# -- the app is killed --------------------------------------------------------

class Killed(BaseException):
    """The process ending: nothing catches it, and nothing after it runs."""


def library():
    return [entry(n) for n in ("Alpha", "Bravo", "Charlie")]


def run_all(world, games, resume=False, saved=None):
    def save(_e=None):
        save_library(games, data_file("games.json"))

    def launch(identity, options, note, stop, **_):
        return lt.run_test(identity.best_installation().entry, mode=lt.MODE_SMOKE,
                           cleanup=True, table=world.table, clock=world.clock.time,
                           sleep=world.clock.sleep, starter=world.starter)

    return prepare_run.run_preparation(
        build_identities(games), prepare_run.PrepareOptions(resume=resume), launcher=launch,
        table=world.table, clock=world.clock.time, sleep=world.clock.sleep, on_game=save)


def writes_so_far(monkeypatch):
    count = [0]
    real = textnorm._replace

    def replace(tmp, target):
        count[0] += 1
        real(tmp, target)

    monkeypatch.setattr(textnorm, "_replace", replace)
    return count


def test_killed_at_every_write_of_a_run_then_resumed(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path / "count"))
    count = writes_so_far(monkeypatch)
    run_all(World(), library())
    total = count[0]
    assert total > 9
    for when in range(1, total + 1):
        folder = tmp_path / f"kill{when}"
        monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(folder))
        games = library()
        save_library(games, data_file("games.json"))
        real = textnorm.os.replace
        done = [0]

        def replace(tmp, target, real=real):
            done[0] += 1
            if done[0] == when:
                raise Killed
            real(tmp, target)

        with monkeypatch.context() as patch:
            patch.setattr(textnorm.os, "replace", replace)
            with pytest.raises(Killed):
                run_all(World(), games)
        # Back again: only what reached the disk exists.
        games, message = load_library(data_file("games.json"))
        assert len(games) == 3, (when, message)
        record = prepare_run.load_run()
        if record is not None and record.status != prepare_run.STATUS_COMPLETE:
            # A game the record calls done is saved as launched.
            for game in games:
                if any(i.key in record.done for i in build_identities([game])):
                    assert game.online_launch_at, (when, game.name)
        world = World()
        run_all(world, games, resume=True)
        games, _ = load_library(data_file("games.json"))
        assert all(g.online_launch_at for g in games), when


# -- the disk -----------------------------------------------------------------

@pytest.mark.parametrize("error, words", [
    (OSError(28, "No space left on device"),
     "The disk is full. Free some space and try again."),
    (PermissionError(13, "Access is denied"),
     "Windows did not allow that file to be opened or changed."),
], ids=["full disk", "read-only folder"])
def test_a_folder_that_cannot_be_written_keeps_the_old_files_and_the_run_going(
        monkeypatch, error, words):
    def full(*_a, **_k):
        raise error

    games = library()
    save_library(games, data_file("games.json"))
    before = data_file("games.json").read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(textnorm.os, "replace", full)
        patch.setattr(prepare_run.PrepareRun, "save", full)
        patch.setattr(history, "append_results", full)
        world = World()
        run = prepare_run.run_preparation(
            build_identities(games), prepare_run.PrepareOptions(),
            launcher=lambda *a, **k: None, table=world.table, on_game=lambda e: None)
    assert run.status == prepare_run.STATUS_COMPLETE and len(run.done) == 3
    assert set(run.unsaved) == {"run progress"}
    assert data_file("games.json").read_bytes() == before
    assert not list(apppaths.data_dir().glob("*.tmp"))
    assert textnorm.plain_error(error) == words


def test_two_writers_at_once_use_their_own_temporary_files(tmp_path):
    import threading

    target, errors = tmp_path / "games.json", []

    def write(n):
        try:
            for _ in range(40):
                textnorm.atomic_write(target, json.dumps({"by": n, "pad": "x" * 2000}))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and json.loads(target.read_text())["by"] in range(4)
    assert list(tmp_path.iterdir()) == [target]


# -- damaged, empty and older files -------------------------------------------

@pytest.mark.parametrize("content", [
    b"", b"\x00" * 50, b"[1, 2", b"{}", b'{"version": 3}', b'{"games": "none"}',
    b'{"games": {"a": 1}}', b"42", b'{"games": [{"name": "Kept"}, "junk", {"id": "x"}]}',
])
def test_a_damaged_game_list_is_never_lost(content):
    path = data_file("games.json")
    path.write_bytes(content)
    games, message = load_library(path)
    copies = [p for p in path.parent.iterdir() if p.name.startswith("games.json.")]
    assert [p.read_bytes() for p in copies] == [content], message
    assert [g.name for g in games] in ([], ["Kept"])


def test_numbers_where_text_belongs_do_not_crash():
    path = data_file("games.json")
    path.write_text('{"version": 3, "games": [{"name": 2048, "exe_path": 5, '
                    '"launch_target": 7, "notes": null, "launch_timeout": "soon"}]}')
    games, _ = load_library(path)
    build_identities(games)
    assert games[0].name == "2048" and offline.evaluate(games[0]).status == offline.NEEDS_YOU
    assert lt.can_auto_close(games[0])[0] in (True, False)


@pytest.mark.parametrize("content", [
    "", "nonsense", "[]", '{"planned": 5}', '{"version": "x"}', '{"version": 1, "done": []}',
    '{"version": 1, "causes": 3}', '{"version": 0, "planned": ["a"]}',
])
def test_a_damaged_or_older_run_record_is_ignored(content):
    data_file("prepare_run.json").write_text(content)
    run = prepare_run.load_run()
    assert run is None or not run.resumable


@pytest.mark.parametrize("name, save", [
    ("preferences.json", lambda: Preferences(preset="battery").save()),
    ("history.json", lambda: history.append_results([{"name": "A"}],
                                                    data_file("history.json"))),
])
def test_a_damaged_file_is_kept_before_it_is_written_over(name, save):
    data_file(name).write_text("{half a fi")
    save()
    assert data_file(name + ".damaged").read_text() == "{half a fi"
    json.loads(data_file(name).read_text())


def test_odd_names_survive_saving_and_reading():
    names = ["大神 " * 60, "Ключ\U0001F3AE", "bad\ud800name", "x" * 500]
    save_library([GameEntry(name=n) for n in names], data_file("games.json"))
    games, _ = load_library(data_file("games.json"))
    assert [g.name for g in games] == names
    lt._append_log([names[2]])                      # a lone surrogate in a log line


@pytest.mark.parametrize("count", [0, 1, 150])
def test_a_library_of_any_size_runs_to_the_end(count):
    world = World()
    games = [entry(f"G{n}") for n in range(count)]
    run = prepare_run.run_preparation(
        build_identities(games), prepare_run.PrepareOptions(),
        launcher=lambda *a, **k: None, table=world.table)
    assert run.status == prepare_run.STATUS_COMPLETE and len(run.done) == count


# -- settings writes ----------------------------------------------------------

def test_killed_at_every_write_of_a_settings_change_keeps_a_whole_file(monkeypatch, tmp_path):
    from helpers import settings_plan
    from travelready.optimiser import transaction as tx

    original = ("[ScalabilityGroups]\nsg.ShadowQuality=3\n\n"
                "[/Script/Engine.GameUserSettings]\nFrameRateLimit=0\n").encode()
    changed = None
    for when in range(0, 12):
        folder = tmp_path / str(when) / "AppData" / "Local" / "Game"
        folder.mkdir(parents=True)
        config = folder / "GameUserSettings.ini"
        config.write_bytes(original)
        monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path / str(when) / "data"))
        game = entry("Writer")
        seen = [0]
        real = os.replace

        def replace(src, dst, *a, real=real):
            seen[0] += 1
            if seen[0] == when:
                raise Killed
            real(src, dst, *a)

        killed = False
        plan = settings_plan(game, config)
        for change in plan.changes:
            change.approved = True
        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", replace)
            try:
                tx.apply_plan(game, plan, str(config), approved=list(plan.changes),
                              table=FakeProcessTable(), target_device="rog_ally_x")
            except Killed:
                killed = True
        if when == 0:
            changed = config.read_bytes()
            assert changed != original
        assert config.read_bytes() in (original, changed), when
        if config.read_bytes() != original:
            backup = tx.list_backups()[0]
            tx.restore_game_settings(backup)
            assert config.read_bytes() == original, when
        if when and not killed:
            break


# -- two copies ---------------------------------------------------------------

@pytest.mark.skipif(os.name != "nt", reason="Windows mutex")
def test_the_command_line_refuses_while_the_window_is_open(capsys):
    import ctypes

    from travelready import cli

    assert not apppaths.window_open()
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    held = kernel32.CreateMutexW(None, False, apppaths.mutex_name())
    try:
        assert apppaths.window_open()
        save_library(library(), data_file("games.json"))
        for command in ("prepare", "rehearse"):
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(environment, "network_answers", lambda *a: False)
                assert cli.main([command]) == 1
            assert "window is open" in capsys.readouterr().err
    finally:
        kernel32.CloseHandle(held)


# -- drives that are slow or gone ---------------------------------------------

def test_the_screens_never_ask_a_games_drive(monkeypatch):
    """A game on an offline share: the Trip and Games screens must not touch it."""
    from travelready.ui.backend import EngineBackend

    save_library([GameEntry(name="Far", launcher="other", launch_method="exe",
                            exe_path=r"\\gone\share\Far\Far.exe",
                            install_dir=r"\\gone\share\Far"),
                  GameEntry(name="Steam Far", launcher="steam",
                            launch_target="steam://rungameid/5",
                            install_dir=r"\\gone\share\steamapps\common\Five")],
                 data_file("games.json"))
    asked = []

    def watch(module, name):
        real = getattr(module, name)

        def call(path, *a, **k):
            if "gone" in str(path) and threading.current_thread() is threading.main_thread():
                import traceback
                asked.append((name, str(path), "".join(traceback.format_stack()[-6:-1])))
                raise OSError("the network path was not found")
            return real(path, *a, **k)

        monkeypatch.setattr(module, name, call)

    import threading

    from travelready import classification

    classification.clear_evidence_cache()
    for name in ("stat", "scandir", "listdir"):
        watch(os, name)
    for name in ("exists", "isfile", "isdir"):
        watch(os.path, name)
    backend = EngineBackend()
    backend.trip()
    backend.library()
    assert asked == []


def test_a_folder_on_a_drive_that_does_not_answer_is_given_up(monkeypatch):
    import threading

    from travelready.ui import handheld

    release = threading.Event()

    def hang(_path):
        release.wait(5)
        raise OSError

    monkeypatch.setattr(handheld.os, "scandir", hang)
    try:
        assert handheld._listing("Q:\\", seconds=0.1) is None
    finally:
        release.set()


# -- waiting that is not sleep ------------------------------------------------

def test_a_person_who_answers_slowly_is_not_sleep():
    world = World()

    def confirm(_game):
        world.clock.sleep(1800)         # half an hour before "yes"
        return True

    done = {}
    lt.run_sequential_queue(
        [entry("A"), entry("B")], mode=lt.MODE_MANUAL, table=world.table,
        clock=world.clock.time, sleep=world.clock.sleep, starter=world.starter,
        manual_confirm=confirm, on_result=lambda e, r: done.__setitem__(e.name, r))
    assert world.started.count("A") == 1 and not done["A"].slept
    assert statuses(done) == {"A": "PASS", "B": "PASS"}


@pytest.mark.parametrize("slow", ["launch", "progress line", "process query"])
def test_something_slow_is_not_sleep(slow):
    world = World()
    real_start, real_snapshot, once = world.starter, world.table.snapshot, []

    def wait():
        if not once:
            once.append(True)
            world.clock.sleep(75)

    def starter(game, command):
        if slow == "launch":
            wait()
        return real_start(game, command)

    def say(message):
        if slow == "progress line" and "LAUNCHER_STARTED" in message:
            wait()

    def snapshot():
        if slow == "process query" and world.started and not once:
            wait()
            world.table.query_seconds += 75
        return real_snapshot()

    world.starter, world.table.snapshot = starter, snapshot
    state, done = world.queue([entry("A")], on_progress=say)
    assert once and world.started == ["A"] and not done["A"].slept


def test_a_slow_query_is_counted_and_a_very_long_one_only_in_part(monkeypatch):
    from travelready import processes

    now = [0.0]
    monkeypatch.setattr(processes.time, "monotonic", lambda: now[0])
    table = processes.WindowsProcessTable(cache_ttl=0)
    for took, total in ((75.0, 75.0), (3600.0, 165.0)):
        def answer(took=took):
            now[0] += took
            return [ProcInfo(pid=1, name="a.exe")], True

        monkeypatch.setattr(table, "_snapshot_win32", answer)
        table.snapshot()
        assert table.query_seconds == total
