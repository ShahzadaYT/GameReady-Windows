"""tests/test_gui_g2_g3_g4_integration.py — P1.3 Step 2: G2/G3/G4 Read-Only GUI tests.

All tests use mocked Knowledge Base, G3 Inspection, G4 RecommendationSet, or
DeviceContext objects (distinct from live desktop verification).
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from conftest import FIXTURES
from travelready import hardware
from travelready.optimiser import inspector as opt_inspector
from travelready.optimiser import kb as opt_kb
from travelready.optimiser import model as opt_model
from travelready.optimiser import recommender as opt_recommender
from travelready.optimiser import transaction as opt_tx
from travelready.vault_widgets import format_g2_g3_g4_report


def _desktop_ctx() -> hardware.DeviceContext:
    return hardware.DeviceContext(
        device_id="desktop_nvidia",
        device_label="Desktop PC (NVIDIA GeForce RTX 4080 SUPER)",
        manufacturer="ASUS",
        product_name="ROG STRIX X870E",
        form_factor="desktop",
        processor_name="AMD Ryzen 9 9900X 12-Core Processor",
        processor_family=hardware.PROCESSOR_FAMILIES["nvidia_dgpu"],
        memory=hardware.MemoryContext(physical_ram_mb=31928, available_ram_mb=20480, dedicated_vram_mb=16376),
        gpus=(hardware.GpuAdapterInfo(name="NVIDIA GeForce RTX 4080 SUPER", vendor="nvidia", adapter_type="discrete", dedicated_vram_mb=16376),),
        display=hardware.DisplayContext(width=2560, height=1440, refresh_hz=165),
        battery=hardware.BatteryContext(present=False, power_source="ac"),
    )


def _make_gui(tmp_path, monkeypatch, **kwargs):
    tk = pytest.importorskip("tkinter")
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    shutil.copy(FIXTURES / "games_2026-09-26.json", tmp_path / "games.json")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    from travelready.gui_app import TravelReadyGUI

    gui = TravelReadyGUI(root, **kwargs)
    root.geometry("1440x820+20+20")
    root.update()
    return root, gui


def test_bundled_and_local_kb_loading_and_corrupt_local_graceful(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    shutil.copy(FIXTURES / "games_2026-09-26.json", tmp_path / "games.json")
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir(parents=True, exist_ok=True)
    # Write invalid JSON to local_verified.json to verify GUI recovers gracefully
    (kb_dir / "local_verified.json").write_text("{not valid json", encoding="utf-8")

    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    from travelready.gui_app import TravelReadyGUI

    gui = TravelReadyGUI(root, device_ctx=_desktop_ctx(), synchronous_opt=True)
    try:
        assert gui.kb is not None
        assert len(gui.kb.games) > 0  # Bundled KB still loaded
        assert gui._kb_error is not None
    finally:
        root.destroy()


def test_default_balanced_and_all_three_modes_switch_cleanly(tmp_path, monkeypatch):
    root, gui = _make_gui(tmp_path, monkeypatch, device_ctx=_desktop_ctx(), synchronous_opt=True)
    try:
        assert gui.settings.operating_mode == "balanced"
        assert gui.mode_var.get() == "balanced"

        # Find a game present in bundled KB (Cyberpunk 2077 or Counter-Strike 2)
        target_iid = None
        for iid in gui.tree.get_children():
            txt = gui.tree.item(iid, "text").lower()
            if "cyberpunk 2077" == txt or "counter-strike 2" in txt:
                target_iid = iid
                break
        assert target_iid is not None
        gui.tree.selection_set(target_iid)

        seen_modes = []
        for ui_mode, expected_g4 in (
            ("balanced", opt_recommender.MODE_BALANCED),
            ("performance", opt_recommender.MODE_MAX_PERFORMANCE),
            ("battery", opt_recommender.MODE_MAX_BATTERY),
        ):
            gui.mode_var.set(ui_mode)
            gui._on_mode_changed()
            assert gui._current_g234 is not None
            assert gui._current_g234["g4_mode"] == expected_g4
            rec_set = gui._current_g234["rec_set"]
            assert rec_set is not None
            assert rec_set.mode == expected_g4
            seen_modes.append(rec_set.mode)
        assert seen_modes == ["balanced", "max_performance", "max_battery"]
    finally:
        root.destroy()


def test_evidence_tiers_preserved_and_provisional_schema_shown_read_only():
    schema = opt_inspector.ConfigSchema(
        name="Cyberpunk 2077 JSON",
        filename="UserSettings.json",
        mappings=(),
    )
    insp = opt_inspector.Inspection(
        game_name="Cyberpunk 2077",
        files=[
            opt_inspector.InspectedFile(
                path=r"C:\Users\Test\UserSettings.json",
                schema=schema,
                readable=True,
                values={"resolution": opt_model.SettingValue("resolution", "1920x1080", True)},
                editable=False,
                candidate_schema_id="cyberpunk2077_json",
                authoritative_schema_id="",
                note="Provisional schema; read-only.",
            )
        ],
    )
    cat = opt_kb.GameCatalogEntry(
        game_id="cyberpunk_2077",
        title="Cyberpunk 2077",
        known_versions=("2.13",),
        engine="REDengine 4",
        supported_schemas=("cyberpunk2077_json",),
    )
    report = format_g2_g3_g4_report(
        entry_name="Cyberpunk 2077",
        catalog_entry=cat,
        inspection=insp,
        rec_set=None,
        g4_mode="balanced",
    )
    assert "provisional/candidate (cyberpunk2077_json)" in report
    assert "read-only" in report
    assert "Known Versions: 2.13" in report


def test_unknown_hardware_and_inspection_failure_handled_explicitly(tmp_path, monkeypatch):
    def _failing_inspect(entry, catalog_entry):
        raise OSError("Simulated config read failure")

    root, gui = _make_gui(
        tmp_path,
        monkeypatch,
        device_ctx=hardware.DeviceContext(
            device_id=hardware.UNKNOWN,
            device_label="Unknown",
            manufacturer=hardware.UNKNOWN,
            product_name=hardware.UNKNOWN,
            form_factor=hardware.UNKNOWN,
            processor_name=hardware.UNKNOWN,
            processor_family=hardware.PROCESSOR_FAMILIES[hardware.UNKNOWN],
            memory=hardware.MemoryContext(),
        ),
        inspect_fn=_failing_inspect,
        synchronous_opt=True,
    )
    try:
        assert gui.tree.get_children()
        first = gui.tree.get_children()[0]
        gui.tree.selection_set(first)
        gui._on_select()
        text = gui.settings_text.get("1.0", "end")
        assert "Simulated config read failure" in text
        assert str(gui.apply_button.cget("state")) == "disabled"
        assert str(gui.desktop_opt_view.restore_button.cget("state")) == "disabled"
    finally:
        root.destroy()


def test_async_selection_race_discards_stale_game_result(tmp_path, monkeypatch):
    gate = threading.Event()
    calls = []

    def _slow_inspect(entry, catalog_entry):
        calls.append(entry.name)
        if len(calls) == 1:
            gate.wait(timeout=2.0)
        return opt_inspector.Inspection(game_name=entry.name)

    root, gui = _make_gui(
        tmp_path,
        monkeypatch,
        device_ctx=_desktop_ctx(),
        inspect_fn=_slow_inspect,
        synchronous_opt=False,
    )
    try:
        children = gui.tree.get_children()
        assert len(children) >= 2
        first_name = gui.tree.item(children[0], "text")
        second_name = gui.tree.item(children[1], "text")

        gui.tree.selection_set(children[0])
        gui._on_select()
        # Switch immediately to second game before first finishes
        gui.tree.selection_set(children[1])
        gui._on_select()
        gate.set()

        deadline = time.monotonic() + 3.0
        while gui._opt_inspecting and time.monotonic() < deadline:
            root.update()
            time.sleep(0.05)
        root.update()

        assert gui._current_g234 is not None
        assert gui._current_g234["entry_name"] == second_name
        assert gui._current_g234["entry_name"] != first_name
    finally:
        gate.set()
        root.destroy()


def test_no_config_writes_or_apply_plan_calls(tmp_path, monkeypatch):
    with patch.object(opt_tx, "apply_plan", side_effect=AssertionError("apply_plan must not be called")) as mock_apply:
        root, gui = _make_gui(tmp_path, monkeypatch, device_ctx=_desktop_ctx(), synchronous_opt=True)
        try:
            first = gui.tree.get_children()[0]
            gui.tree.selection_set(first)
            gui._on_select()
            assert str(gui.apply_button.cget("state")) == "disabled"
            assert mock_apply.call_count == 0
        finally:
            root.destroy()
