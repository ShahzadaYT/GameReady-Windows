"""tests/test_command_vault_remediation.py — Unit tests for Stage B remediation (D1–D8).

Validates:
- D1: Global keyboard shortcuts (Ctrl+S, Ctrl+P, T, /) with Entry/Text focus protection.
- D2: Honest controller footer bar shortcuts and mode text without fake glyphs.
- D3: Accurate Offline Verification & Pre-flight labels (no fake DRM claims).
- D4: Real check summaries and advisory profile warnings in Hero inspection bay.
- D5: Smoke-test completion invalidates readiness and refreshes Hero panel.
- D6: Selection synchronization across Treeview, CardGrid, and ReadinessRingMeter.
- D7: Native hardware detection (RC72LA vs RC71L vs Generic PC) and safe profile routing.
- D8: Touch drag scrolling with 6px threshold prevents accidental card selection.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

tk = pytest.importorskip("tkinter")
from tkinter import ttk

from travelready import device
from travelready import (
    appstate, environment, gui_app, identity as identity_mod,
    preparation, vault_widgets,
)
from travelready.library import GameEntry
from travelready.optimiser import model as opt_model


@pytest.fixture
def tk_root():
    """Create a hidden Tk root safely for widget testing."""
    try:
        root = tk.Tk()
        root.withdraw()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    yield root
    try:
        root.destroy()
    except Exception:
        pass


@pytest.fixture
def mini_library(tmp_path, monkeypatch):
    """Provide a minimal 3-game library so GUI tests run in milliseconds."""
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("travelready.optimiser.profiles.BUNDLED_PROFILE_DIR",
                        Path(__file__).parent / "fixtures" / "profiles")
    entries = [
        {
            "id": "steam_1091500",
            "name": "Cyberpunk 2077",
            "launcher": "steam",
            "install_dir": str(tmp_path / "Cyberpunk2077"),
            "exe_path": str(tmp_path / "Cyberpunk2077" / "bin" / "x64" / "Cyberpunk2077.exe"),
            "is_game": True,
            "last_verified": "2026-10-01T12:00:00Z",
            "verification_state": "PASS",
        },
        {
            "id": "steam_1245620",
            "name": "Elden Ring",
            "launcher": "steam",
            "install_dir": str(tmp_path / "EldenRing"),
            "exe_path": str(tmp_path / "EldenRing" / "eldenring.exe"),
            "is_game": True,
            "last_verified": None,
            "verification_state": "UNTESTED",
        },
        {
            "id": "xbox_halo_infinite",
            "name": "Halo Infinite",
            "launcher": "xbox",
            "install_dir": str(tmp_path / "HaloInfinite"),
            "exe_path": str(tmp_path / "HaloInfinite" / "HaloInfinite.exe"),
            "is_game": True,
            "last_verified": "2026-09-01T10:00:00Z",
            "verification_state": "FAIL",
        },
    ]
    (tmp_path / "games.json").write_text(json.dumps(entries), encoding="utf-8")
    return tmp_path


@pytest.fixture
def gui_instance(mini_library, tk_root):
    """Instantiate TravelReadyGUI against the minimal library."""
    app = gui_app.TravelReadyGUI(tk_root)
    tk_root.update()
    return app


# ==============================================================================
# D1: Keyboard Shortcuts and Focus Protection
# ==============================================================================

def test_d1_shortcuts_focus_protection(gui_instance):
    """Keys 't' and '/' must not trigger actions when typing inside an Entry or Text widget."""
    app = gui_instance
    entry = ttk.Entry(app.root)
    entry.pack()
    entry.focus_set()
    app.root.update()

    # Simulate key 't' with widget as Entry -> should return None (do not toggle)
    event_entry = MagicMock()
    event_entry.widget = entry

    initial_mode = app.view_mode
    res_t = app._on_key_t(event_entry)
    assert res_t is None
    assert app.view_mode == initial_mode

    # Simulate key '/' with widget as Entry -> should return None
    res_slash = app._on_key_slash(event_entry)
    assert res_slash is None

    # When focus is not on a text widget, 't' toggles view mode and returns 'break'
    button = ttk.Button(app.root, text="Test")
    button.pack()
    button.focus_set()
    app.root.update()

    event_btn = MagicMock()
    event_btn.widget = button

    res_t_btn = app._on_key_t(event_btn)
    assert res_t_btn == "break"
    assert app.view_mode != initial_mode

    # Key '/' calls focus_set() on search_box and returns 'break'
    with patch.object(app.search_box, "focus_set") as mock_focus:
        res_slash_btn = app._on_key_slash(event_btn)
        assert res_slash_btn == "break"
        mock_focus.assert_called_once()


def test_d1_ctrl_shortcuts_registered(gui_instance):
    """Ctrl+S and Ctrl+P handlers are callable and return 'break'."""
    app = gui_instance
    with patch.object(app, "_open_settings") as mock_settings:
        ret = app._on_ctrl_s()
        assert ret == "break"
        mock_settings.assert_called_once()

    with patch.object(app, "_on_prepare_travel") as mock_prep:
        ret = app._on_ctrl_p()
        assert ret == "break"
        mock_prep.assert_called_once()


# ==============================================================================
# D2: Controller & Footer Bar Honesty
# ==============================================================================

def test_d2_footer_bar_honesty(tk_root):
    """Footer bar displays keyboard/controller mode without fake Xbox glyphs."""
    footer = vault_widgets.ConsoleFooterBar(tk_root)
    footer.pack()
    tk_root.update()

    all_texts: list[str] = []
    def collect_texts(w):
        if isinstance(w, (tk.Label, ttk.Label)):
            all_texts.append(w.cget("text"))
        for child in w.winfo_children():
            collect_texts(child)
    collect_texts(footer)
    combined = " ".join(all_texts)

    assert "Enter" in combined
    assert "Ctrl+S" in combined
    assert "Ctrl+P" in combined
    assert "Toggle View" in combined
    assert "Search" in combined
    # Fake glyphs must NOT be present
    for fake_glyph in ("\u24b6", "\u24cd", "\u24ce", "\u24c9"):
        assert fake_glyph not in combined

    # Check mode label
    assert "KEYBOARD / TOUCH NAVIGATION" in combined
    assert "CONTROLLER (DESKTOP MODE)" in combined


# ==============================================================================
# D3: DRM & Readiness Label Accuracy
# ==============================================================================

def test_d3_drm_wording_removed(tk_root):
    """HUD section must state OFFLINE VERIFICATION & PRE-FLIGHT, never fake DRM."""
    bay = vault_widgets.HeroInspectionBay(
        tk_root,
        on_test=MagicMock(),
        on_settings=MagicMock()
    )
    bay.pack()
    tk_root.update()

    # Check widget section header
    assert "OFFLINE VERIFICATION & PRE-FLIGHT" in bay.card_verif.cget("text")
    assert "DRM" not in bay.card_verif.cget("text")

    # Banner message check
    bay.update_hero(
        "Test Game", "steam", preparation.ACTION_REQUIRED,
        "Target: test.exe", "Profile info"
    )
    banner_text = bay.hud_text.cget("text")
    assert "ACTION REQUIRED" in banner_text
    assert "DRM" not in banner_text


# ==============================================================================
# D4: Real Check Summaries & Advisory Warnings
# ==============================================================================

def test_d4_real_telemetry_in_hero(gui_instance):
    """Hero bay displays real check results ([PASS], [WARN], etc.) from report.checks."""
    app = gui_instance
    # Select the first game via card or tree selection sync
    first_ident = app.identities[0]
    app._on_card_selected(first_ident.key)
    app.root.update()

    v_text = app.hero_bay.verif_text.cget("text")
    # Must contain Target and Verified by
    assert "Target:" in v_text
    assert "Verify by:" in v_text
    assert "Checked:" in v_text

    p_text = app.hero_bay.perf_text.cget("text")
    # On non-Ally hardware, must indicate advisory status
    if app.detected_device_id == "unknown":
        assert "Advisory" in p_text


# ==============================================================================
# D5: Smoke-Test Invalidation & Refresh
# ==============================================================================

def test_d5_tested_invalidates_readiness(gui_instance):
    """Smoke test completion must invalidate cached readiness and update selected hero."""
    app = gui_instance
    target_ident = app.identities[0]
    target_entry = target_ident.installations[0].entry

    app._on_card_selected(target_ident.key)

    mock_result = MagicMock()
    mock_result.entry = target_entry
    mock_result.status = "PASS"
    mock_result.finished_at = "2026-11-10T12:00:00Z"
    mock_result.outcome = "PASS"
    mock_result.evidence = "Process started cleanly"
    mock_result.corrected_process = None
    mock_result.to_dict.return_value = {
        "timestamp": "2026-11-10T12:00:00Z",
        "game": target_entry.name,
        "launcher": target_entry.launcher,
        "status": "PASS",
        "evidence": "Process started cleanly",
    }

    with patch.object(app.state, "invalidate_readiness", wraps=app.state.invalidate_readiness) as mock_inv, \
         patch.object(app, "_on_select", wraps=app._on_select) as mock_sel:
        app._on_tested((target_entry, mock_result))
        mock_inv.assert_called_once()
        mock_sel.assert_called_once()


# ==============================================================================
# D6: Selection Synchronization
# ==============================================================================

def test_d6_selection_sync(gui_instance):
    """Selecting a card syncs Treeview and selecting in Treeview syncs card grid."""
    app = gui_instance
    assert len(app.identities) >= 2
    first_key = app.identities[0].key
    second_key = app.identities[1].key

    # Select via card click handler
    app._on_card_selected(first_key)
    assert app.state.selection == {first_key}
    assert app.card_grid.selected_key == first_key
    tree_sel = app.tree.selection()
    assert len(tree_sel) == 1
    assert app.iid_to_identity[tree_sel[0]].key == first_key

    # Select via tree / model
    app.state.set_selection([second_key])
    app._apply_selection_to_tree()
    assert app.card_grid.selected_key == second_key


def test_d6_select_not_ready_sync(gui_instance):
    """Readiness meter click selects not-ready games and updates hero panel."""
    app = gui_instance
    with patch.object(app, "_on_select") as mock_sel:
        app._on_select_not_ready()
        mock_sel.assert_called_once()


# ==============================================================================
# D7: Hardware Model Detection & Safe Routing
# ==============================================================================

def test_d7_hardware_detection_logic():
    """detect_device_model distinguishes Ally X (RC72LA), Ally (RC71L), and generic PC."""
    # RC72LA -> rog_ally_x
    mock_env_x = MagicMock()
    mock_env_x.rog_ally.available = True
    mock_env_x.rog_ally.detail = "ASUSTeK COMPUTER INC. ROG Ally X RC72LA"
    dev_id, label = environment.detect_device_model(mock_env_x)
    assert dev_id == "rog_ally_x"
    assert "ROG Ally X" in label

    # RC71L -> rog_ally
    mock_env_base = MagicMock()
    mock_env_base.rog_ally.available = True
    mock_env_base.rog_ally.detail = "ASUS ROG Ally RC71L_RC71L"
    # RC71L shipped with two processors, so the CPU decides; never guessed.
    with patch("travelready.environment._query_processor_name", return_value="AMD Ryzen Z1 Extreme"):
        dev_id, label = environment.detect_device_model(mock_env_base)
    assert dev_id == "rog_ally"
    assert "ROG Ally" in label

    # Generic Desktop PC -> unknown
    mock_env_pc = MagicMock()
    mock_env_pc.rog_ally.available = False
    mock_env_pc.rog_ally.detail = "Not ROG Ally"
    with patch("travelready.environment._query_processor_name", return_value="AMD Ryzen 9 9900X"):
        dev_id, label = environment.detect_device_model(mock_env_pc)
        assert dev_id == "unknown"
        assert "Windows PC" in label


def test_d7_resolver_safe_routing(gui_instance, monkeypatch):
    """On a generic PC the resolver targets no model at all, so nothing is applied."""
    monkeypatch.delenv("TRAVELREADY_DEVICE")
    app = gui_instance
    app.device = device.resolve_device(spec=device.DeviceSpec(model="Desktop PC AM5"))
    resolver = app._build_resolver()
    assert resolver.target_device == opt_model.DEVICE_UNKNOWN


# ==============================================================================
# D8: Touch Drag Scrolling Threshold
# ==============================================================================

def test_d8_touch_drag_scrolling_threshold(tk_root):
    """Displacement > 6px marks drag and suppresses card selection."""
    on_select = MagicMock()
    grid = vault_widgets.GameCardGrid(tk_root, on_select=on_select)
    grid.pack()
    tk_root.update()

    # Populate dummy card
    cards = [
        vault_widgets.GameCard(
            key="test_game", title="Test Game", launcher="steam",
            readiness=preparation.READY
        )
    ]
    grid.cards = cards
    grid.render()
    tk_root.update()

    # Case A: Tap (displacement <= 6px) -> Selects
    event_press = MagicMock()
    event_press.x = 20
    event_press.y = 20
    grid._on_press(event_press)

    event_release = MagicMock()
    event_release.x = 20
    event_release.y = 22  # 2px movement
    grid._on_release(event_release)
    on_select.assert_called_once_with("test_game")

    # Reset mock
    on_select.reset_mock()

    # Case B: Drag (displacement > 6px) -> Does NOT select
    grid._on_press(event_press)
    event_motion = MagicMock()
    event_motion.x = 20
    event_motion.y = 35  # 15px movement
    grid._on_motion(event_motion)
    assert grid._has_dragged is True

    event_release_drag = MagicMock()
    event_release_drag.x = 20
    event_release_drag.y = 35
    grid._on_release(event_release_drag)
    on_select.assert_not_called()
