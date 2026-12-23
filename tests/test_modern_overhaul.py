"""End-to-end tests for the TravelReady 5-section UI overhaul & safe apply/rollback."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
import tkinter as tk
from tkinter import messagebox

from test_gui_g1_host_context import _ally_x_ctx
from travelready.gui_app import TravelReadyGUI
from travelready.library import GameEntry, save_library
from travelready.optimiser import model as opt_model
from travelready.optimiser import transaction as opt_tx
from travelready.optimiser.sources import (
    HIERARCHY_COMMUNITY_HANDHELD,
    DiscoveredProfile,
    DiscoveryReport,
    SourceCheckStatus,
)


def _make_overhaul_gui(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    save_library(
        [
            GameEntry(
                name="Cyberpunk 2077",
                launcher="steam",
                launch_target="steam://rungameid/1091500",
                last_result="PASS",
                install_dir=str(tmp_path),
            ),
            GameEntry(
                name="Battlefield 6",
                launcher="ea",
                launch_target="link2ea://launch/bf6",
                last_result="",
            ),
        ],
        tmp_path / "games.json",
    )
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    gui = TravelReadyGUI(root, device_ctx=_ally_x_ctx(), synchronous_opt=True)
    root.update_idletasks()
    return root, gui


def test_overhaul_five_sections_discovery_and_safe_apply_rollback(tmp_path, monkeypatch):
    root, gui = _make_overhaul_gui(tmp_path, monkeypatch)
    try:
        # 1. Five-section navigation
        assert gui.shell.active_section == "home"
        for section in ("library", "optimisation", "travel", "settings", "home"):
            gui.shell.show_section(section)
            assert gui.shell.active_section == section

        assert len(gui.shell.library_view.tree.get_children()) == 2

        travel_rows = gui.shell.travel_view.tree.get_children()
        assert len(travel_rows) == 2
        gui._on_toggle_travel_game(travel_rows[0])
        assert len(gui.settings.travel_selected_keys) == 1

        # 2. Multi-source discovery populates OptimisationView without ROG Ally Life
        bf6_ident = next(i for i in gui.identities if i.canonical_title == "Battlefield 6")
        gui._discovery_reports[bf6_ident.key] = DiscoveryReport(
            game_title="Battlefield 6",
            profiles=[
                DiscoveredProfile(
                    source_id="steamdeckhq",
                    source_name="Steam Deck HQ",
                    source_url="https://steamdeckhq.com/game-reviews/battlefield-6/",
                    hierarchy_tier=HIERARCHY_COMMUNITY_HANDHELD,
                    confidence="medium",
                    matched_title="Battlefield 6",
                    device_label="Steam Deck",
                    profile_label="40 FPS Balanced",
                    target_fps=40,
                    tdp_watts=15,
                    in_game_settings={"texture_quality": "Medium", "shadow_quality": "Low"},
                    hardware_settings={"tdp_watts": "15W", "target_fps": "40 FPS"},
                    last_verified="2026-10-01",
                )
            ],
            sources_checked=[
                SourceCheckStatus("rogallylife", "ROG Ally Life", "unavailable", 0, 120, "HTTP 403"),
                SourceCheckStatus("steamdeckhq", "Steam Deck HQ", "found", 1, 210, "Found 1 profile"),
            ],
            limitations=["No exact device-verified profile was found for this game."],
        )

        gui._on_card_selected(bf6_ident.key)
        gui.shell.show_section("optimisation")

        opt_view = gui.shell.optimisation_view
        assert opt_view.game_title_lbl.cget("text") == "Battlefield 6"
        for mode in ("battery", "performance", "balanced"):
            opt_view.set_mode(mode)
            assert gui.settings.operating_mode == mode

        src_text = opt_view.sources_text.get("1.0", "end")
        assert "Steam Deck HQ" in src_text
        assert "ROG Ally Life" in src_text
        assert "LIMITATIONS" in src_text
        assert len(opt_view.in_game_tree.get_children()) >= 2
        assert len(opt_view.hw_tree.get_children()) >= 1

        # 3. Safe Apply -> Backup -> Verify -> Rollback
        cfg_file = tmp_path / "GameUserSettings.ini"
        cfg_file.write_text("[ScalabilityGroups]\nsg.ShadowQuality=0\n", encoding="utf-8")

        cp_ident = next(i for i in gui.identities if i.canonical_title == "Cyberpunk 2077")
        gui._on_card_selected(cp_ident.key)
        entry = gui._selected_entries()[0]
        entry.launcher = "other"
        entry.launch_target = ""
        entry.engine = "unreal"

        change = opt_model.ProposedChange(
            key="shadow_quality",
            config_key="sg.ShadowQuality",
            current=opt_model.SettingValue(
                "shadow_quality",
                "Low",
                raw="0",
                location="GameUserSettings.ini [ScalabilityGroups] sg.ShadowQuality",
                present=True,
            ),
            recommended="1",
            safety=opt_model.SAFE,
            category=opt_model.CATEGORY_GAME,
            file_path=str(cfg_file),
            section="ScalabilityGroups",
            reason="Balanced handheld target",
        )
        gui.current_plan = opt_model.ChangePlan(
            game_name=entry.name,
            profile=None,
            changes=[change],
        )

        with (
            patch.object(messagebox, "askyesno", return_value=True),
            patch.object(messagebox, "showinfo"),
            patch.object(messagebox, "showwarning") as mock_warn,
            patch.object(messagebox, "showerror") as mock_err,
        ):
            gui._on_apply_settings()
            mock_warn.assert_not_called()
            mock_err.assert_not_called()

        assert "sg.ShadowQuality=1" in cfg_file.read_text(encoding="utf-8")
        assert len(opt_tx.list_backups()) >= 1

        with (
            patch.object(messagebox, "askyesno", return_value=True),
            patch.object(messagebox, "showinfo"),
        ):
            gui._on_restore_backup()

        assert "sg.ShadowQuality=0" in cfg_file.read_text(encoding="utf-8")
    finally:
        root.destroy()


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


def test_dlc_folding_and_new_schemas_and_gamepad_and_batch_sync(tmp_path):
    from travelready.identity import build_identities
    from travelready.optimiser.schemas import SCHEMA_REGISTRY
    from travelready.optimiser.sources import batch_discover_sources
    from travelready.ui.gamepad import BTN_RB, GamepadPoller

    # 1. DLC / expansion folding (DEF-009)
    idents = build_identities([
        GameEntry(name="ACE COMBAT 8", launcher="steam"),
        GameEntry(name="ACE COMBAT 8: WINGS OF THEVE", launcher="steam"),
        GameEntry(name="Cyberpunk 2077", launcher="gog"),
        GameEntry(name="Cyberpunk 2077: Phantom Liberty", launcher="gog"),
        GameEntry(name="Cyberpunk 2077 REDmod", launcher="gog"),
    ], fold_dlc=True)
    titles = [i.canonical_title for i in idents]
    assert titles == ["ACE COMBAT 8", "Cyberpunk 2077"]
    assert len(idents[1].installations) == 3

    # 2. Expanded engine schemas present
    assert "re_engine_config_ini_v1" in SCHEMA_REGISTRY
    assert "frostbite_profsave_v1" in SCHEMA_REGISTRY

    # 3. Batch source sync caches all games
    prog = []
    reps = batch_discover_sources(
        idents,
        enabled_sources=[],
        use_cache=True,
        cache_dir=tmp_path,
        on_progress=lambda i, n, t: prog.append((i, n, t)),
    )
    assert len(reps) == 2
    assert len(prog) == 2

    # 4. GamepadPoller edge trigger
    class _FakeDll:
        def __init__(self):
            self.calls = 0

        def XInputGetState(self, idx, state_ptr):
            if idx != 0:
                return 1
            self.calls += 1
            state_ptr._obj.Gamepad.wButtons = BTN_RB if self.calls == 1 else 0
            return 0

    gp = GamepadPoller(dll=_FakeDll())
    assert "RB" in gp.poll_pressed()
    assert gp.poll_pressed() == set()


def test_device_and_sync_settings_are_reachable_from_the_shell(tmp_path, monkeypatch):
    """The device choice and the sync permission live in the Settings dialog."""
    root, gui = _make_overhaul_gui(tmp_path, monkeypatch)

    def walk(widget):
        for child in widget.winfo_children():
            yield child
            yield from walk(child)

    def labelled(widget, text):
        try:
            return str(widget.cget("text")) == text
        except tk.TclError:
            return False

    try:
        button = next(w for w in walk(gui.shell.settings_view) if labelled(w, "Device & Sync"))
        button.invoke()
        dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel)
                      and w.title() == "Settings")
        assert any(labelled(w, "This device") for w in walk(dialog))
    finally:
        root.destroy()
