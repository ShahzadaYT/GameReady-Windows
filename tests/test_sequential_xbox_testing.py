"""tests/test_sequential_xbox_testing.py — Stage B regression tests for strict
sequential Microsoft/Xbox game testing, ownership, exit confirmation, and
cancellation.
"""
from __future__ import annotations

import threading
from typing import Dict, List

import pytest

from travelready import launch_tester as lt
from travelready.library import GameEntry
from travelready.processes import FakeProcessTable, ProcInfo


def _xbox_entry(name: str, app_id: str, proc_name: str, install_dir: str) -> GameEntry:
    return GameEntry(
        name=name,
        launcher="xbox",
        exe_path=rf"{install_dir}\{proc_name}",
        install_dir=install_dir,
        expected_process=proc_name,
        launch_method=lt.METHOD_SHELL,
        launch_target=rf"shell:AppsFolder\{app_id}",
    )


class _SimClock:
    def __init__(self, step: float = 0.5) -> None:
        self.t = 1000.0
        self.step = step

    def now(self) -> float:
        return self.t

    def sleep(self, _dt: float) -> None:
        self.t += self.step


def test_sequential_xbox_queue_enforces_max_one_concurrent_session():
    """Multiple Xbox games run strictly one-at-a-time; max concurrent == 1."""
    clock = _SimClock(step=0.5)
    # Pre-existing user game/process must NEVER be touched
    pre_user = ProcInfo(pid=999, name="notepad.exe", exe_path=r"C:\Windows\notepad.exe")
    table = FakeProcessTable([pre_user])

    games = [
        _xbox_entry("Forza Horizon 5", "Microsoft.624F8B84B80_8wekyb3d8bbwe!ForzaHorizon5", "ForzaHorizon5.exe", r"C:\XboxGames\Forza Horizon 5\Content"),
        _xbox_entry("Halo Infinite", "Microsoft.254428597CFE2_8wekyb3d8bbwe!HaloInfinite", "HaloInfinite.exe", r"C:\XboxGames\Halo Infinite\Content"),
        _xbox_entry("Starfield", "BethesdaSoftworks.ProjectGold_3275kfvn8vcwc!Starfield", "Starfield.exe", r"C:\XboxGames\Starfield\Content"),
    ]
    pid_map = {
        "Forza Horizon 5": (2001, "ForzaHorizon5.exe", r"C:\XboxGames\Forza Horizon 5\Content\ForzaHorizon5.exe"),
        "Halo Infinite": (2002, "HaloInfinite.exe", r"C:\XboxGames\Halo Infinite\Content\HaloInfinite.exe"),
        "Starfield": (2003, "Starfield.exe", r"C:\XboxGames\Starfield\Content\Starfield.exe"),
    }

    active_games: set[int] = set()
    max_concurrent = 0
    launch_order: List[str] = []

    def starter(entry: GameEntry, _cmd):
        nonlocal max_concurrent
        # Before starting a new game, ZERO previously started test games may be alive
        assert not active_games, f"Overlap detected before launching {entry.name}: {active_games}"
        launch_order.append(entry.name)
        pid, img, path = pid_map[entry.name]
        table._rows[pid] = ProcInfo(pid=pid, name=img, exe_path=path)
        active_games.add(pid)
        max_concurrent = max(max_concurrent, len(active_games))
        return None, None, "", ""

    orig_kill = table._kill

    def tracked_kill(pid: int, force: bool) -> bool:
        ok = orig_kill(pid, force)
        if ok:
            active_games.discard(pid)
        return ok

    table._kill = tracked_kill  # type: ignore[method-assign]

    phases: List[str] = []
    state = lt.run_sequential_queue(
        games,
        cleanup=True,
        launch_timeout=5.0,
        validation_time=1.0,
        exit_timeout=5.0,
        table=table,
        clock=clock.now,
        sleep=clock.sleep,
        starter=starter,
        on_queue_update=lambda s: phases.append(s.phase),
    )

    assert max_concurrent == 1
    assert launch_order == ["Forza Horizon 5", "Halo Infinite", "Starfield"]
    assert state.phase == "completed"
    assert len(state.completed) == 3
    assert all(r.status == lt.STATUS_PASS for _, r in state.completed)
    assert table.alive(999)  # Pre-existing user process untouched
    assert "launching" in phases and "verifying" in phases and "closing" in phases


def test_delayed_asynchronous_gaming_services_launch():
    """AppsFolder launch where Gaming Services spawns the game PID after several ticks."""
    clock = _SimClock(step=0.5)
    table = FakeProcessTable([])
    entry = _xbox_entry(
        "Sea of Thieves",
        "Microsoft.SeaofThieves_8wekyb3d8bbwe!AthenaClientShipping",
        "SoTGame.exe",
        r"C:\XboxGames\Sea of Thieves\Content",
    )
    ticks = {"n": 0}

    def starter(_entry, _cmd):
        return None, None, "", ""  # shell handoff returns no PID

    def delayed_sleep(_dt: float) -> None:
        clock.sleep(_dt)
        ticks["n"] += 1
        if ticks["n"] == 3:
            table._rows[3010] = ProcInfo(
                pid=3010, name="SoTGame.exe",
                exe_path=r"C:\XboxGames\Sea of Thieves\Content\SoTGame.exe",
            )

    res = lt.run_test(
        entry, cleanup=True, launch_timeout=10.0, validation_time=1.0,
        exit_timeout=5.0, table=table, clock=clock.now, sleep=delayed_sleep,
        starter=starter,
    )
    assert res.status == lt.STATUS_PASS
    assert res.pid == 3010
    assert res.cleanup_ok is True
    assert not table.alive(3010)


def test_launcher_only_shell_handoff_is_recorded_and_the_run_goes_on():
    """A shell launch that shows no process fails that game, not the whole run (E5)."""
    clock = _SimClock(step=2.0)
    table = FakeProcessTable([])
    games = [
        _xbox_entry("Game A", "App.A!Id", "GameA.exe", r"C:\XboxGames\GameA"),
        _xbox_entry("Game B", "App.B!Id", "GameB.exe", r"C:\XboxGames\GameB"),
    ]
    launched: List[str] = []

    def starter(entry, _cmd):
        launched.append(entry.name)
        return None, None, "", ""

    state = lt.run_sequential_queue(
        games, cleanup=True, launch_timeout=4.0, validation_time=1.0,
        exit_timeout=2.0, table=table, clock=clock.now, sleep=clock.sleep,
        starter=starter,
    )
    assert launched == ["Game A", "Game B"]
    assert state.phase == "completed"
    assert [r.status for _, r in state.completed] == [lt.STATUS_TIMEOUT] * 2


def test_nothing_starts_while_a_surviving_process_is_open():
    """If a game refuses to exit, the run waits; it never starts the next one."""
    clock = _SimClock(step=1.0)
    table = FakeProcessTable([])
    games = [
        _xbox_entry("Stubborn Game", "App.S!Id", "Stubborn.exe", r"C:\XboxGames\Stubborn"),
        _xbox_entry("Next Game", "App.N!Id", "Next.exe", r"C:\XboxGames\Next"),
    ]
    launched: List[str] = []

    def starter(entry, _cmd):
        launched.append(entry.name)
        table._rows[4001] = ProcInfo(
            pid=4001, name="Stubborn.exe",
            exe_path=r"C:\XboxGames\Stubborn\Stubborn.exe",
        )
        return None, None, "", ""

    table._kill = lambda _pid, _force: False  # type: ignore[method-assign]

    stop = threading.Event()
    state = lt.run_sequential_queue(
        games, cleanup=True, launch_timeout=5.0, validation_time=1.0,
        exit_timeout=2.0, table=table, clock=clock.now, sleep=clock.sleep,
        starter=starter, stop_event=stop,
        on_progress=lambda m: "still open" in m and stop.set(),
    )
    assert launched == ["Stubborn Game"]
    assert state.phase == "stopped"
    assert table.alive(4001)
    assert state.completed[0][1].cleanup_ok is False
    assert 4001 in state.completed[0][1].survivors
    assert state.pending == ["Next Game"]


def test_incomplete_process_enumeration_halts_immediately():
    """Incomplete ProcessTable prevents launch and halts queue safely."""
    clock = _SimClock(step=0.5)
    table = FakeProcessTable([])
    table.is_incomplete = True
    games = [_xbox_entry("Game 1", "App.1!Id", "Game1.exe", r"C:\XboxGames\G1")]
    launched: List[str] = []

    state = lt.run_sequential_queue(
        games, cleanup=True, table=table, clock=clock.now, sleep=clock.sleep,
        starter=lambda e, _c: (launched.append(e.name), (None, None, "", ""))[1],
    )
    assert launched == []
    assert state.phase == "halted"
    assert "incomplete" in state.halted_reason.lower()


def test_cancellation_during_launch_and_verification():
    """Stop event cancels cleanly during launch and during verification."""
    clock = _SimClock(step=0.5)
    table = FakeProcessTable([])
    stop = threading.Event()
    games = [
        _xbox_entry("Game 1", "App.1!Id", "Game1.exe", r"C:\XboxGames\G1"),
        _xbox_entry("Game 2", "App.2!Id", "Game2.exe", r"C:\XboxGames\G2"),
    ]

    # 1. Cancel during launch
    def sleep_cancel_launch(_dt: float) -> None:
        clock.sleep(_dt)
        stop.set()

    state1 = lt.run_sequential_queue(
        games, cleanup=True, stop_event=stop, launch_timeout=10.0,
        validation_time=2.0, table=table, clock=clock.now,
        sleep=sleep_cancel_launch, starter=lambda _e, _c: (None, None, "", ""),
    )
    assert state1.stopped is True
    assert state1.phase == "stopped"
    assert len(state1.completed) == 1
    assert state1.completed[0][1].status == lt.STATUS_STOPPED

    # 2. Cancel during verification
    stop.clear()
    table2 = FakeProcessTable([])

    def starter2(_e, _c):
        table2._rows[5001] = ProcInfo(
            pid=5001, name="Game1.exe", exe_path=r"C:\XboxGames\G1\Game1.exe"
        )
        return None, None, "", ""

    def sleep_cancel_verify(_dt: float) -> None:
        clock.sleep(_dt)
        stop.set()

    state2 = lt.run_sequential_queue(
        games, cleanup=True, stop_event=stop, launch_timeout=5.0,
        validation_time=10.0, exit_timeout=2.0, table=table2,
        clock=clock.now, sleep=sleep_cancel_verify, starter=starter2,
    )
    assert state2.stopped is True
    assert state2.completed[0][1].status == lt.STATUS_STOPPED
    assert not table2.alive(5001)


def test_concurrent_session_lock_blocks_overlapping_run_test():
    """A second run_test call cannot start while a session lock is already held."""
    entry = _xbox_entry("Game 1", "App.1!Id", "Game1.exe", r"C:\XboxGames\G1")
    acquired = lt._ACTIVE_SESSION_LOCK.acquire(blocking=False)
    assert acquired
    try:
        res = lt.run_test(entry, table=FakeProcessTable([]))
        assert res.status == lt.STATUS_FAIL
        assert res.outcome == lt.OUTCOME_CONCURRENT_SESSION
        assert res.halt_queue is True
    finally:
        lt._ACTIVE_SESSION_LOCK.release()
