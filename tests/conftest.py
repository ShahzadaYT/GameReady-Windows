import gc
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

FIXTURES = Path(__file__).parent / "fixtures"


# --------------------------------------------------------------------------
# The device and the data folder are explicit
# --------------------------------------------------------------------------
#
# TravelReady judges every recommendation against the device it runs on, which
# it detects. The suite must not depend on whichever machine runs it, so it
# names the device once, here: an ROG Ally X, the device the existing tests
# were written for. Tests about detection itself clear this with monkeypatch.
#
# Every test also gets its own empty data folder, so nothing reads or writes
# the real one (preferences such as the ROG Ally Life sync decision live there).

SUITE_DEVICE = "rog_ally_x"


@pytest.fixture(autouse=True)
def _old_windows_die_on_this_thread():
    """A destroyed Tk root is garbage in a cycle. If a later test's worker thread
    is the one to collect it, Tcl aborts the whole run (seen on CI's Windows)."""
    gc.collect()
    yield


@pytest.fixture(autouse=True)
def _isolated_device_and_data(monkeypatch, tmp_path_factory):
    monkeypatch.setenv("TRAVELREADY_DEVICE", SUITE_DEVICE)
    monkeypatch.setenv("TRAVELREADY_DATA_DIR",
                       str(tmp_path_factory.mktemp("travelready-data")))


# --------------------------------------------------------------------------
# Make an incomplete run say so
# --------------------------------------------------------------------------
#
# The GUI regressions in this project reached a user's desktop while the suite
# was green, because tkinter is missing from the default interpreter here and
# the whole GUI module was skipped — reported as a single quiet "1 skipped".
#
# A summary that says "750 passed" when the user interface was never exercised
# is not a true account of the run, so an unexercised GUI is reported loudly,
# with the command that fixes it.

_GUI_MODULES = ("test_gui.py", "test_gui_regressions.py", "test_gui_scaling.py")


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    skipped = terminalreporter.stats.get("skipped", [])
    missed = sorted({
        name
        for report in skipped
        for name in _GUI_MODULES
        if name in str(getattr(report, "nodeid", ""))
    })
    if not missed:
        return
    write = terminalreporter.write_line
    write("")
    write("=" * 70, yellow=True)
    write("THE USER INTERFACE WAS NOT TESTED IN THIS RUN", yellow=True, bold=True)
    write("=" * 70, yellow=True)
    write(f"Skipped: {', '.join(missed)}")
    write("")
    write("tkinter or a display is unavailable, so every GUI test was skipped.")
    write("A green run above does NOT mean the interface works — this is exactly")
    write("how the scan-refresh and sync regressions reached a desktop.")
    write("")
    write("Run them with:")
    write("    PYTHONPATH=src xvfb-run -a python3.12 -m pytest tests/")
    write("")


@pytest.fixture(autouse=True)
def _no_remembered_probes():
    """Probe answers are cached for seconds; one test must not answer another."""
    from travelready.discovery import clear_start_apps_cache
    from travelready.launchers import forget_presence

    clear_start_apps_cache()
    forget_presence()
    yield


@pytest.fixture(autouse=True)
def _no_network_in_launch_runs(monkeypatch):
    """A launch run asks Windows' connectivity test; tests must not."""
    from travelready import environment

    monkeypatch.setattr(environment, "internet_ok", lambda: True)
    monkeypatch.setattr(environment, "network_answers", lambda: True)
    monkeypatch.setattr(environment, "keep_awake", lambda on: None)
