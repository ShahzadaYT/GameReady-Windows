"""A process is identified by more than its PID.

The regression (D2): Windows reuses process IDs. After a game exited during
the validation window, an unrelated program given the same PID looked like the
game still running, a child of that program looked like the game respawning,
the test reported PASS, and cleanup terminated the unrelated program and its
child. A process is now matched by PID, image name and start time, a child
must have started after its parent, and cleanup closes only processes it can
prove are the ones the test started or identified.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys

import pytest

from helpers import VirtualClock, executables_exist
from travelready.anticheat import CLEAR, Assessment
from travelready import launch_tester as lt, processes
from travelready.library import GameEntry
from travelready.processes import (
    IS_WINDOWS, FakeProcessTable, ProcInfo, WindowsProcessTable,
)

GAME = r"C:\Games\Demo\demo.exe"


def _run(table, monkeypatch, *, launch_method="exe", launcher_pid=4300, **kw):
    executables_exist(monkeypatch, GAME)
    entry = GameEntry(name="Demo", launcher="steam", launch_method=launch_method,
                      exe_path=GAME, **kw)
    clock = VirtualClock(table)
    return lt.run_test(entry, table=table, clock=clock.time, sleep=clock.sleep,
                       cleanup=True,
                       starter=lambda e, c: (object(), launcher_pid, "", ""))


# -- the reproduction -----------------------------------------------------------

def test_a_reused_pid_is_not_the_game_and_is_never_terminated(monkeypatch):
    table = FakeProcessTable()
    table.add_at(1, ProcInfo(4300, "demo.exe", GAME, 900))           # the game we started
    table.remove_at(8, 4300)                                         # it crashes
    table.add_at(9, ProcInfo(4300, "notepad.exe", r"C:\Windows\notepad.exe", 1234))
    table.add_at(9, ProcInfo(5100, "child.exe", r"C:\Windows\child.exe", 4300))
    result = _run(table, monkeypatch)

    assert result.status != lt.STATUS_PASS, "a crashed game must not pass"
    assert result.game_survived is False
    killed = {pid for pid, _ in table.killed}
    assert 4300 not in killed, "the unrelated program holding the PID was terminated"
    assert 5100 not in killed, "the unrelated program's child was terminated"
    assert table.alive(4300) and table.alive(5100)


def test_a_reused_pid_with_the_same_image_name_is_still_another_process(monkeypatch):
    """Same PID, same exe name, but started later: a different process."""
    table = FakeProcessTable()
    table.add_at(1, ProcInfo(4300, "demo.exe", GAME, 900))
    table.remove_at(8, 4300)
    table.add_at(9, ProcInfo(4300, "demo.exe", GAME, 777))           # a later copy
    result = _run(table, monkeypatch)

    assert result.status != lt.STATUS_PASS
    assert 4300 not in {pid for pid, _ in table.killed}


def test_the_game_still_running_passes_and_is_closed(monkeypatch):
    """The fix must not break the normal case."""
    table = FakeProcessTable()
    table.add_at(1, ProcInfo(4300, "demo.exe", GAME, 900))
    table.add_at(2, ProcInfo(4400, "demo_helper.exe", r"C:\Games\Demo\h.exe", 4300))
    result = _run(table, monkeypatch)

    assert result.status == lt.STATUS_PASS
    killed = {pid for pid, _ in table.killed}
    assert {4300, 4400} <= killed, "what the test started is still closed"


def test_a_genuine_respawn_is_still_followed(monkeypatch):
    """A game that restarts itself under a new PID is still the game."""
    table = FakeProcessTable()
    table.add_at(1, ProcInfo(4300, "demo.exe", GAME, 900))
    table.remove_at(5, 4300)
    table.add_at(6, ProcInfo(4500, "demo.exe", GAME, 900))
    result = _run(table, monkeypatch)

    assert result.status == lt.STATUS_PASS
    assert result.outcome == lt.OUTCOME_RESPAWNED
    assert result.pid == 4500


# -- the process table ------------------------------------------------------------

def test_same_process_needs_pid_name_and_start_time():
    table = FakeProcessTable([ProcInfo(10, "game.exe", started="100")])
    ref = table.info(10)
    assert table.same_process(ref)
    assert not table.same_process(ProcInfo(10, "other.exe", started="100"))
    assert not table.same_process(ProcInfo(10, "game.exe", started="999"))
    assert not table.same_process(ProcInfo(11, "game.exe", started="100"))
    assert not table.same_process(None)


def test_an_unknown_start_time_falls_back_to_the_name():
    """tasklist, the fallback, reports no start time."""
    table = FakeProcessTable([ProcInfo(10, "game.exe")])
    assert table.same_process(ProcInfo(10, "game.exe"))
    assert not table.same_process(ProcInfo(10, "other.exe"))


def test_a_child_cannot_have_started_before_its_parent():
    """A process listing a reused PID as its parent is not that process's child."""
    table = FakeProcessTable([
        ProcInfo(20, "old_orphan.exe", ppid=10, started="50"),       # older than 10
        ProcInfo(10, "parent.exe", started="100"),
        ProcInfo(30, "real_child.exe", ppid=10, started="150"),
    ])
    assert table.children(10) == [30]


def test_the_fake_table_records_when_a_process_appeared():
    table = FakeProcessTable()
    table.add_at(3, ProcInfo(10, "game.exe"))
    table.advance(3)
    assert table.info(10).started


class _IgnoresCloseRequests(FakeProcessTable):
    """A game that does not answer a graceful close, so cleanup has to wait."""

    def _kill(self, pid, force):
        self.killed.append((pid, force))
        if force:
            self._rows.pop(pid, None)
            return True
        return False


def test_terminate_tree_leaves_a_target_that_was_replaced_meanwhile():
    """Identity is checked again at the moment of each termination."""
    table = _IgnoresCloseRequests([ProcInfo(10, "game.exe", started="100")])

    def game_exits_and_its_pid_is_reused(_seconds):
        table._rows[10] = ProcInfo(10, "unrelated.exe", started="200")

    ref = table.info(10)
    table.terminate_tree(10, graceful_wait=0.1, force_wait=0.1,
                         sleep=game_exits_and_its_pid_is_reused, expected=ref)
    assert table.killed == [(10, False)], "only the graceful request to the game"
    assert table.info(10).name == "unrelated.exe"


def test_terminate_tree_refuses_a_pid_that_already_changed_hands():
    table = FakeProcessTable([ProcInfo(10, "unrelated.exe", started="200")])
    ok, log = table.terminate_tree(10, expected=ProcInfo(10, "game.exe", started="100"))
    assert table.killed == []
    assert any("another program" in line for line in log)


# -- the Windows snapshot ------------------------------------------------------------

def test_cim_rows_carry_the_start_time():
    from travelready.processes import parse_cim_rows

    rows = parse_cim_rows(
        "4300|demo.exe|900|638990000000000000|C:\\Games\\Demo\\demo.exe\n"
        "4|System|0||\n"
        "garbage line\n")
    assert rows[0].started == "638990000000000000"
    assert rows[0].exe_path == "C:\\Games\\Demo\\demo.exe"
    assert rows[1].pid == 4 and rows[1].started == ""
    assert len(rows) == 2


@pytest.mark.skipif(not IS_WINDOWS, reason="reads the real Windows process table")
def test_the_fast_snapshot_and_cim_agree_on_start_times():
    """A process must be the same process whichever source listed it."""
    table = WindowsProcessTable()
    fast = {p.pid: p.started for p in table._snapshot_win32()[0]}
    cim = {p.pid: p.started for p in table._snapshot_cim()[0]}
    assert fast[os.getpid()], "the fast snapshot records no start time"
    assert fast[os.getpid()] == cim[os.getpid()]


@pytest.mark.parametrize("force", [False, True])
def test_taskkill_is_never_told_to_close_the_whole_tree(monkeypatch, force):
    """``/T`` makes Windows kill every child, protected ones included."""
    monkeypatch.setattr(processes, "IS_WINDOWS", True)
    commands = []
    table = WindowsProcessTable()
    monkeypatch.setattr(table, "_run", lambda cmd, timeout=0: commands.append(cmd) or "")
    monkeypatch.setattr(table, "alive", lambda pid: False)

    table._kill(1234, force)

    assert commands and "/T" not in [part.upper() for part in commands[0]]


@pytest.mark.skipif(not IS_WINDOWS, reason="closes real Windows processes")
def test_a_protected_child_survives_its_parent_being_closed(monkeypatch):
    # ping.exe stands in for an anti-cheat child of the game.
    monkeypatch.setattr(processes, "PROTECTED_PROCESSES",
                        processes.PROTECTED_PROCESSES | {"ping.exe"})
    script = ("import subprocess, time\n"
              "child = subprocess.Popen(['ping', '-n', '60', '127.0.0.1'],"
              " stdout=subprocess.DEVNULL)\n"
              "print(child.pid, flush=True)\n"
              "time.sleep(60)\n")
    parent = subprocess.Popen([sys.executable, "-c", script],
                              stdout=subprocess.PIPE, text=True)
    table = WindowsProcessTable()
    child = None
    try:
        pid = int(parent.stdout.readline())
        table.invalidate()
        child = table.info(pid)
        assert child is not None and child.name.lower() == "ping.exe"

        # A protected child in the tree means nothing is forced, so the
        # windowless parent stays open for the user to close.
        ok, log = table.terminate_tree(parent.pid, graceful_wait=1, force_wait=1,
                                       assessment=Assessment(CLEAR, ""))

        table.invalidate()
        assert not ok, log
        assert any("REFUSED" in line for line in log)
        assert parent.poll() is None, log
        # Forcing the parent alone must still leave the child running (no /T).
        assert table._kill(parent.pid, True)
        parent.wait(timeout=10)
        assert table.same_process(child), log
    finally:
        parent.kill()
        parent.wait(timeout=10)
        table.invalidate()
        if child is not None and table.same_process(child):
            os.kill(child.pid, signal.SIGTERM)     # only the ping started here

