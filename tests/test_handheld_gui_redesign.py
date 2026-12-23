"""tests/test_handheld_gui_redesign.py — Regression tests for the TravelReady
handheld-first 5-section GUI redesign (1280x720 ROG Ally / Ally X + DPI scaling).
"""
from __future__ import annotations

import json
import shutil
from unittest.mock import patch

import pytest

from conftest import FIXTURES

tk = pytest.importorskip("tkinter")


@pytest.fixture
def handheld_app(tmp_path, monkeypatch):
    """Create TravelReadyGUI sized to a 1280x720 handheld viewport."""
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    shutil.copy(FIXTURES / "games_2026-09-26.json", tmp_path / "games.json")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    from travelready.gui_app import TravelReadyGUI

    gui = TravelReadyGUI(root, synchronous_opt=True)
    root.maxsize(1280, 720)      # a CI screen is narrower, and Tk would clamp to it
    root.geometry("1280x720+20+20")
    root.update()
    yield gui
    try:
        root.destroy()
    except Exception:
        pass


def test_handheld_1280x720_five_section_shell_budget(handheld_app):
    """At 1280x720 handheld default, ModernShell sidebar + stage fit cleanly."""
    app = handheld_app
    assert app.shell.winfo_ismapped()
    assert app.shell.sidebar.winfo_width() <= 250
    assert app.shell.stage.winfo_width() >= 900
    assert app.shell.stage.winfo_height() >= 600


def test_preserved_backend_and_shell_references(handheld_app):
    """TravelReadyGUI exposes both ModernShell views and G1-G4 compat attributes."""
    app = handheld_app
    for attr in ("shell", "tree", "card_grid", "search_var", "sort_var", "status_label", "progress"):
        assert hasattr(app, attr), f"Missing GUI attribute: {attr}"
    for view_attr in ("home_view", "library_view", "optimisation_view", "travel_view", "settings_view"):
        assert hasattr(app.shell, view_attr), f"Missing shell view: {view_attr}"


def test_five_section_switching_at_1280x720(handheld_app):
    """All 5 sections mount cleanly inside the 1280x720 stage without clipping."""
    app = handheld_app
    for sec in ("home", "library", "optimisation", "travel", "settings"):
        app.shell.show_section(sec)
        app.root.update()
        assert app.shell.active_section == sec


def test_game_card_grid_dpi_normalized_columns(tmp_path):
    """GameCardGrid calculates DPI-normalized columns cleanly across 100%-200% DPI."""
    from travelready import vault_widgets

    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")

    try:
        grid = vault_widgets.GameCardGrid(root, on_select=lambda _k: None)
        grid.pack()
        root.update()

        evt = type("Evt", (), {"width": 1260})()
        expected = [(1.0, 4), (1.25, 4), (1.5, 3), (2.0, 3)]
        for scale, want_cols in expected:
            with patch("travelready.vault_widgets.get_dpi_scale", return_value=scale):
                grid._on_configure(evt)
                assert grid.cols == want_cols, f"scale={scale} expected {want_cols} got {grid.cols}"
    finally:
        root.destroy()


def test_per_card_profile_hint_isolated_per_game(tmp_path, monkeypatch):
    """Each card derives its own profile_hint instead of leaking the last game's label."""
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("travelready.optimiser.profiles.BUNDLED_PROFILE_DIR",
                        FIXTURES / "profiles")
    entries = [
        {
            "id": "steam_1091500",
            "name": "Cyberpunk 2077",
            "launcher": "steam",
            "install_dir": str(tmp_path / "CP77"),
            "exe_path": str(tmp_path / "CP77" / "Cyberpunk2077.exe"),
            "is_game": True,
        },
        {
            "id": "steam_unknown_999999",
            "name": "ZZZ Unknown Indie Game",
            "launcher": "steam",
            "install_dir": str(tmp_path / "UnknownIndie"),
            "exe_path": str(tmp_path / "UnknownIndie" / "game.exe"),
            "is_game": True,
        },
    ]
    (tmp_path / "games.json").write_text(json.dumps(entries), encoding="utf-8")

    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")

    try:
        from travelready.gui_app import TravelReadyGUI

        gui = TravelReadyGUI(root, synchronous_opt=True)
        root.update()
        hints = {c.title: c.profile_hint for c in gui.card_grid.cards}
        assert "advisory" in hints["Cyberpunk 2077"]
        assert hints["ZZZ Unknown Indie Game"] == ""
    finally:
        root.destroy()


def test_readiness_ring_meter_compact_mode():
    """ReadinessRingMeter supports compact header sizing cleanly."""
    from travelready import vault_widgets

    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")

    try:
        meter = vault_widgets.ReadinessRingMeter(root, size=48)
        meter.render(75, 3, 4)
        texts = [meter.itemcget(i, "text") for i in meter.find_all() if meter.type(i) == "text"]
        assert texts == ["75%"]

        meter.set_size(140)
        texts_full = [meter.itemcget(i, "text") for i in meter.find_all() if meter.type(i) == "text"]
        assert "75%" in texts_full and "3/4 Ready" in texts_full
    finally:
        root.destroy()


def test_settings_persists_layout_mode(tmp_path, monkeypatch):
    """Settings.layout_mode persists cleanly across save/load."""
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    from travelready.gui_app import Settings

    s = Settings(layout_mode="desktop")
    s.save()
    loaded = Settings.load()
    assert loaded.layout_mode == "desktop"
