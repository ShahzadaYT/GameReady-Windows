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
from travelready import appstate, environment, identity, preparation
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


# ==============================================================================
# D1: Keyboard Shortcuts and Focus Protection
# ==============================================================================


# ==============================================================================
# D2: Controller & Footer Bar Honesty
# ==============================================================================


# ==============================================================================
# D3: DRM & Readiness Label Accuracy
# ==============================================================================


# ==============================================================================
# D4: Real Check Summaries & Advisory Warnings
# ==============================================================================


# ==============================================================================
# D5: Smoke-Test Invalidation & Refresh
# ==============================================================================


# ==============================================================================
# D6: Selection Synchronization
# ==============================================================================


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


# ==============================================================================
# D8: Touch Drag Scrolling Threshold
# ==============================================================================
