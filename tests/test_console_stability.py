"""Tests for console stability, encoding safety (CP1252/CP437), and console attachment."""
from __future__ import annotations

import io
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from conftest import FIXTURES
from travelready import doctor as doctor_mod
from travelready import main as main_mod
from travelready.cli import cmd_doctor
from travelready.environment import offline_environment
from travelready.optimiser.diff import render_plan
from travelready.optimiser.model import ChangePlan, ProposedChange, SettingValue, SAFE, CAUTION


def test_doctor_output_is_pure_ascii():
    """Diagnostic doctor output must be 100% ASCII-encodable on any Windows codepage."""
    report = doctor_mod.run_doctor(
        env=offline_environment(),
        library_path=FIXTURES / "games_2026-09-26.json",
        check_network=False,
    )
    text = report.describe()
    assert text
    # Must encode cleanly to 7-bit ASCII
    encoded = text.encode("ascii")
    assert b"[OK]" in encoded or b"[WARN]" in encoded or b"[FAIL]" in encoded
    # No non-ASCII characters anywhere in description
    assert all(ord(c) < 128 for c in text)


@pytest.mark.parametrize("encoding", ["cp1252", "cp437", "ascii", "utf-8"])
def test_doctor_output_encodes_to_legacy_windows_codepages(encoding):
    """Doctor report must write to CP1252 (default Windows GUI) and CP437 (CMD/OEM) without error."""
    report = doctor_mod.run_doctor(
        env=offline_environment(),
        library_path=FIXTURES / "games_2026-09-26.json",
        check_network=False,
    )
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding=encoding, errors="strict")
    stream.write(report.describe())
    stream.flush()
    assert raw.getvalue()


@pytest.mark.parametrize("encoding", ["cp1252", "cp437"])
def test_cli_doctor_fix_repairs_ascii(encoding, monkeypatch):
    """'travelready doctor --fix' prints ASCII indicators [OK] on CP1252 and CP437 streams."""
    class DummyArgs:
        library = str(FIXTURES / "games_2026-09-26.json")
        offline = True
        fix = True

    monkeypatch.setattr(doctor_mod, "apply_fixes", lambda report: ["Repaired test item"])

    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding=encoding, errors="strict")
    monkeypatch.setattr(sys, "stdout", stream)

    code = cmd_doctor(DummyArgs())
    stream.flush()
    output = raw.getvalue().decode(encoding)
    assert "[OK] Repaired test item" in output
    assert "✓" not in output


def test_diff_render_plan_ascii_clean():
    """Optimiser plan output must use ASCII arrows and markers, safe for CP1252 and CP437."""
    profile = MagicMock()
    profile.source = "ROG Ally Life"
    profile.source_url = "https://rogallylife.com"
    profile.source_date = "2026-10-01"
    profile.source_version = "1.0"
    profile.device = "rog_ally_x"

    plan = ChangePlan(
        game_name="Cyberpunk 2077",
        profile=profile,
        changes=[
            ProposedChange("Resolution", SettingValue("720p"), "1080p", SAFE, "Supported"),
            ProposedChange("VRAM", SettingValue("4G"), "6G", CAUTION, "Review carefully"),
        ],
    )

    rendered = render_plan(plan)
    # Must encode cleanly to ASCII and CP437
    assert rendered.encode("ascii")
    assert "->" in rendered
    assert "[OK]" in rendered
    assert "[WARN]" in rendered
    assert "✓" not in rendered
    assert "→" not in rendered


def test_gui_startup_never_attaches_console(monkeypatch):
    """When argv is empty (GUI launch), _attach_console_for_cli must NEVER be invoked."""
    attach_mock = MagicMock()
    monkeypatch.setattr(main_mod, "_attach_console_for_cli", attach_mock)
    launch_mock = MagicMock(return_value=0)

    # Patch gui_app.launch_gui
    with patch.dict("sys.modules", {"travelready.gui_app": MagicMock(launch_gui=launch_mock)}):
        result = main_mod.main([])

    assert result == 0
    attach_mock.assert_not_called()
    launch_mock.assert_called_once()


def test_cli_startup_invokes_attach_console(monkeypatch):
    """When argv is provided (CLI launch), _attach_console_for_cli MUST be invoked."""
    attach_mock = MagicMock()
    monkeypatch.setattr(main_mod, "_attach_console_for_cli", attach_mock)
    cli_mock = MagicMock(return_value=0)

    with patch.dict("sys.modules", {"travelready.cli": MagicMock(main=cli_mock)}):
        result = main_mod.main(["doctor"])

    assert result == 0
    attach_mock.assert_called_once()
    cli_mock.assert_called_once_with(["doctor"])


def test_attach_console_preserves_redirection(monkeypatch):
    """When stdout/stderr are redirected to disk or pipes, do not rebind to CONOUT$."""
    if sys.platform != "win32":
        pytest.skip("Windows-specific test")

    import ctypes

    dummy_kernel32 = MagicMock()
    # Mock GetStdHandle to return dummy handles
    dummy_kernel32.GetStdHandle.return_value = 1234
    # FILE_TYPE_DISK = 1, FILE_TYPE_PIPE = 3
    dummy_kernel32.GetFileType.return_value = 1  # redirected to disk
    dummy_kernel32.AttachConsole.return_value = 1

    monkeypatch.setattr(ctypes.windll, "kernel32", dummy_kernel32)

    fake_stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdout", fake_stdout)

    main_mod._attach_console_for_cli()

    # sys.stdout must remain the redirected stream, not replaced by CONOUT$
    assert sys.stdout is fake_stdout


def test_attach_console_handles_absent_and_invalid_handles(monkeypatch):
    """When handles are absent or invalid, _attach_console_for_cli does not raise."""
    if sys.platform != "win32":
        pytest.skip("Windows-specific test")

    import ctypes

    dummy_kernel32 = MagicMock()
    dummy_kernel32.GetStdHandle.return_value = 0
    dummy_kernel32.GetFileType.return_value = 0  # FILE_TYPE_UNKNOWN
    dummy_kernel32.AttachConsole.return_value = 0  # Attach failed (no parent console)

    monkeypatch.setattr(ctypes.windll, "kernel32", dummy_kernel32)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    # Must execute safely without raising
    main_mod._attach_console_for_cli()

    # sys.stdout and sys.stderr should be safely initialized (e.g. devnull fallback)
    assert sys.stdout is not None
    assert sys.stderr is not None
    # Writing to them must succeed
    sys.stdout.write("test output\n")
    sys.stderr.write("test error\n")
