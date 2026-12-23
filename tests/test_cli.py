"""CLI end-to-end tests against the real shipped library."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from conftest import FIXTURES, ROOT
from travelready.cli import main


@pytest.fixture(autouse=True)
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path / "data"))
    yield


@pytest.fixture
def library(tmp_path):
    path = tmp_path / "games.json"
    shutil.copy(FIXTURES / "games_2026-09-26.json", path)
    return str(path)


def run(capsys, *argv):
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_list_shows_the_whole_library_with_all(capsys, library):
    code, out, _ = run(capsys, "--library", library, "-q", "list", "--all")
    assert code == 0
    assert "Mafia: Definitive Edition" in out
    assert "All:162" in out


def test_list_excludes_non_game_shortcuts_by_default(capsys, library):
    code, out, _ = run(capsys, "--library", library, "-q", "list")
    assert code == 0
    assert "Mafia: Definitive Edition" in out
    assert "Bitwarden" not in out
    assert "Microsoft Edge" not in out
    assert "OneDrive" not in out
    assert "All:135" in out


def test_list_filters_by_launcher(capsys, library):
    _, out, _ = run(capsys, "--library", library, "-q", "list", "--launcher", "ea")
    assert "EA:13" in out
    assert "Mafia: Definitive Edition" not in out


def test_list_json_is_machine_readable(capsys, library):
    _, out, _ = run(capsys, "--library", library, "-q", "list", "--json", "--all")
    rows = json.loads(out)
    assert len(rows) == 162
    assert {"id", "name", "launcher", "install_dir", "verification"} <= set(rows[0])


def test_list_json_excludes_non_games_by_default(capsys, library):
    _, out, _ = run(capsys, "--library", library, "-q", "list", "--json")
    rows = json.loads(out)
    assert len(rows) == 135


def test_status_reports_unverifiable_games_honestly(capsys, library):
    _, out, _ = run(capsys, "--library", library, "-q", "status")
    assert "cannot be verified automatically" in out
    assert "Needs you" in out and "READY" not in out


def test_report_groups_by_readiness(capsys, library):
    _, out, _ = run(capsys, "--library", library, "-q", "report")
    assert "TRAVELREADY TRIP REPORT" in out
    assert "Needs you (" in out


def test_export_and_reimport(capsys, library, tmp_path):
    target = tmp_path / "exported.csv"
    run(capsys, "--library", library, "-q", "export", str(target))
    assert target.is_file()
    code, out, _ = run(capsys, "--library", library, "-q", "import", str(target))
    assert code == 0


def test_settings_show_estimates_for_a_game_without_a_file(capsys, library):
    code, out, _ = run(capsys, "--library", library, "-q", "settings", "show",
                       "Mafia: Definitive Edition", "--offline")
    assert code == 0
    assert "Estimate, not tested on this game" in out
    assert "set in the game's menu" in out and "Not applied:" in out


def test_settings_preset_is_saved_and_used(capsys, library):
    from travelready.preferences import Preferences

    assert run(capsys, "settings", "preset", "battery")[0] == 0
    assert Preferences.load().preset == "battery"
    _, out, _ = run(capsys, "--library", library, "-q", "settings", "apply",
                    "Mafia: Definitive Edition", "--offline", "--yes")
    assert "Battery preset" in out


def test_catalog_check(capsys, tmp_path):
    assert run(capsys, "catalog", "check")[0] == 0
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    code, _, err = run(capsys, "catalog", "check", str(tmp_path))
    assert code == 1 and "bad.json" in err


def test_settings_update_refuses_without_permission(capsys):
    code, _, err = run(capsys, "settings", "update")
    assert code == 4
    assert "sync is off" in err
    assert "settings permission --allow" in err


def test_settings_permission_records_and_reports_the_decision(capsys):
    code, out, _ = run(capsys, "settings", "permission")
    assert code == 0 and "sync: OFF" in out
    code, out, _ = run(capsys, "settings", "permission", "--allow",
                       "--note", "emailed the site owner")
    assert code == 0 and "sync: ON" in out and "emailed the site owner" in out
    code, out, _ = run(capsys, "settings", "permission", "--deny")
    assert code == 0 and "sync: OFF" in out


def test_device_command_reports_the_device_and_how_it_was_decided(capsys):
    code, out, _ = run(capsys, "device")
    assert code == 0
    assert "Device: ROG Ally X" in out
    assert "TRAVELREADY_DEVICE" in out


def test_device_command_saves_and_clears_a_choice(capsys, monkeypatch):
    from travelready.preferences import Preferences

    monkeypatch.delenv("TRAVELREADY_DEVICE")
    code, out, _ = run(capsys, "device", "--set", "rog_ally_z1")
    assert code == 0 and "ROG Ally (Ryzen Z1)" in out
    assert Preferences.load().device_override == "rog_ally_z1"
    code, _, _ = run(capsys, "device", "--auto")
    assert code == 0 and Preferences.load().device_override == ""
    code, _, err = run(capsys, "device", "--set", "toaster")
    assert code == 2 and "Unknown device" in err


def test_settings_show_reports_an_ambiguous_name(capsys, library):
    code, _, err = run(capsys, "--library", library, "-q", "settings", "show", "DOOM", "--offline")
    assert code == 2
    assert "matched" in err


def test_profile_template_is_empty_and_attributed(capsys):
    code, out, _ = run(capsys, "profile-template", "Cyberpunk 2077")
    template = json.loads(out)
    assert code == 0
    assert template["recommendations"] == []
    assert template["source"] == "ROG Ally Life"
    assert template["device"] == "rog_ally_x"


def test_profile_import_rejects_an_unattributed_profile(capsys, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"game_name": "X", "device": "rog_ally_x",
                               "recommendations": [{"key": "resolution", "value": "1080p"}]}))
    code, _, err = run(capsys, "profile-import", str(bad))
    assert code == 1
    assert "source" in err


def test_profile_import_then_list(capsys, tmp_path):
    good = tmp_path / "good.json"
    good.write_text(json.dumps({
        "game_name": "Test Game", "device": "rog_ally_x", "source": "ROG Ally Life",
        "source_url": "https://rogallylife.com/test-game",
        "recommendations": [{"key": "frame_rate_limit", "value": "60"}]}))
    assert run(capsys, "profile-import", str(good))[0] == 0
    _, out, _ = run(capsys, "profile-list")
    assert "Test Game" in out and "rogallylife.com" in out


def test_settings_restore_with_no_backups(capsys, library):
    code, out, _ = run(capsys, "--library", library, "-q",
                       "settings", "restore", "--list")
    assert code == 2
    assert "No backups" in out


def test_version():
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0


# -- output redirected to a file -----------------------------------------------
#
# Regression: on Windows, redirected output is encoded with the ANSI code page
# (cp1252), which has no ✓ or →, so `doctor` and `scan` stopped with
# UnicodeEncodeError, shown by the packaged build as a blocking error dialog.
# A real process with stdout redirected to a file, forced to cp1252 so the
# same failure reproduces on every host.

def _run_redirected(tmp_path, *argv):
    out = tmp_path / "out.txt"
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="cp1252",
               TRAVELREADY_DATA_DIR=str(tmp_path / "data"))
    with open(out, "wb") as stdout:
        proc = subprocess.run([sys.executable, "-m", "travelready", *argv],
                              stdout=stdout, stderr=subprocess.PIPE, env=env,
                              timeout=180)
    return (proc.returncode, out.read_bytes().decode("utf-8"),
            proc.stderr.decode("utf-8", "replace"))


def test_redirected_doctor_output_is_written_not_raised(tmp_path):
    code, out, err = _run_redirected(tmp_path, "doctor", "--offline")
    assert "UnicodeEncodeError" not in err
    assert code in (0, 1), err            # 1 means doctor found problems
    assert "[OK]" in out          # ASCII markers: see test_console_stability


def test_redirected_scan_output_is_written_not_raised(tmp_path):
    code, out, err = _run_redirected(tmp_path, "scan", "--sources", "epic")
    assert "UnicodeEncodeError" not in err
    assert code == 0, err
    assert "→" in out


def test_redirected_version_is_written(tmp_path):
    from travelready import __version__

    code, out, err = _run_redirected(tmp_path, "--version")
    assert code == 0, err
    assert out.strip() == f"TravelReady {__version__}"


# -- mark: the user's game / not-a-game decision -------------------------------

def test_mark_counts_an_unrecognised_entry_as_a_game(capsys, library):
    from travelready.library import load_library

    code, out, _ = run(capsys, "--library", library, "-q", "mark", "Play Dispatch",
                       "--as", "game")
    assert code == 0
    assert "Play Dispatch: counted as a game" in out
    entries, _ = load_library(library)
    marked = [e for e in entries if e.name == "Play Dispatch"]
    assert marked and all(e.category_override == "game" for e in marked)


def test_mark_can_hand_the_decision_back(capsys, library):
    run(capsys, "--library", library, "-q", "mark", "Play Dispatch", "--as", "game")
    code, out, _ = run(capsys, "--library", library, "-q", "mark", "Play Dispatch",
                       "--as", "auto")
    assert code == 0
    assert "not counted as a game" in out          # no game files here: unidentified


def test_mark_refuses_an_ambiguous_name_and_changes_nothing(capsys, library):
    before = open(library, "rb").read()
    code, _, err = run(capsys, "--library", library, "-q", "mark", "Windows",
                       "--as", "game")
    assert code == 2
    assert "Use the full name" in err
    assert open(library, "rb").read() == before


def test_mark_reports_an_unknown_name(capsys, library):
    code, _, err = run(capsys, "--library", library, "-q", "mark", "No Such Game",
                       "--as", "game")
    assert code == 2
    assert "scan --explain" in err


def test_scan_explain_says_how_to_mark_a_missed_game(capsys, library):
    code, out, _ = run(capsys, "--library", library, "-q", "scan", "--explain")
    assert code == 0
    assert 'travelready mark "<name>" --as game' in out
