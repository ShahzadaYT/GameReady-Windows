"""End-to-end tests for the TravelReady 5-section UI overhaul & safe apply/rollback."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
import tkinter as tk

from travelready.library import GameEntry, save_library
from travelready.optimiser import model as opt_model
from travelready.optimiser import transaction as opt_tx
from travelready.optimiser.sources import (
    HIERARCHY_COMMUNITY_HANDHELD,
    DiscoveredProfile,
    DiscoveryReport,
    SourceCheckStatus,
)


def test_launch_tester_closes_preexisting_and_secondary_processes():
    from travelready import launch_tester as lt
    from travelready.processes import FakeProcessTable, ProcInfo

    entry = GameEntry(
        name="MultiProc Game",
        launcher="steam",
        launch_target="steam://rungameid/12345",
        expected_process="game_main.exe",
        install_dir=r"C:\Games\MultiProc",
    )
    # Already-running older copy (PID 100) before test starts
    table = FakeProcessTable([
        ProcInfo(pid=100, name="game_main.exe", ppid=1, exe_path=r"C:\Games\MultiProc\game_main.exe")
    ])

    def fake_starter(_entry, _cmd):
        # Spawns primary process (PID 200) and a secondary sibling (PID 201)
        table._rows[200] = ProcInfo(pid=200, name="game_main.exe", ppid=1, exe_path=r"C:\Games\MultiProc\game_main.exe")
        table._rows[201] = ProcInfo(pid=201, name="game_main.exe", ppid=1, exe_path=r"C:\Games\MultiProc\game_main.exe")
        return None, None, "", ""

    t = [0.0]

    def fake_clock():
        t[0] += 0.5
        return t[0]

    res = lt.run_test(
        entry,
        mode=lt.MODE_SMOKE,
        cleanup=True,
        smoke_duration=0.5,
        launch_timeout=2.0,
        table=table,
        starter=fake_starter,
        clock=fake_clock,
        sleep=lambda _s: None,
    )
    assert res.cleanup_ok is True
    assert table.alive(100), "Pre-existing unrelated process must not be touched by run_test"
    assert not table.alive(200), "Primary game instance must be closed"
    assert not table.alive(201), "Secondary spawned game instance must be closed"
