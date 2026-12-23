"""Unit tests for G1 game version extraction across launchers."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from travelready import discovery
from travelready.identity import Installation
from travelready.library import GameEntry


def test_steam_acf_extracts_buildid_and_tolerates_missing(tmp_path):
    acf_with_build = '''"AppState"
{
    "appid"      "1091500"
    "name"       "Cyberpunk 2077"
    "installdir" "Cyberpunk 2077"
    "buildid"    "15987654"
}'''
    parsed = discovery.parse_acf(acf_with_build)
    assert parsed["buildid"] == "15987654"

    acf_without_build = '''"AppState"
{
    "appid"      "413150"
    "name"       "Stardew Valley"
    "installdir" "Stardew Valley"
}'''
    parsed_missing = discovery.parse_acf(acf_without_build)
    assert parsed_missing["appid"] == "413150"
    assert "buildid" not in parsed_missing


def test_discover_steam_populates_buildid_and_discovers_without_version(tmp_path):
    steam_root = tmp_path / "Steam"
    steamapps = steam_root / "steamapps"
    steamapps.mkdir(parents=True)
    (steamapps / "appmanifest_1091500.acf").write_text(
        '"AppState"\n{\n  "appid" "1091500"\n  "name" "Cyberpunk 2077"\n  "installdir" "CP77"\n  "buildid" "16123456"\n}\n',
        encoding="utf-8",
    )
    (steamapps / "appmanifest_413150.acf").write_text(
        '"AppState"\n{\n  "appid" "413150"\n  "name" "Stardew Valley"\n  "installdir" "Stardew"\n}\n',
        encoding="utf-8",
    )

    with patch("travelready.discovery._steam_install_path", return_value=str(steam_root)), \
         patch("travelready.discovery.largest_game_exe", return_value=""), \
         patch("travelready.discovery.read_exe_file_version", return_value=""):
        entries = discovery.discover_steam()

    by_name = {e.name: e for e in entries}
    assert by_name["Cyberpunk 2077"].game_version == "16123456"
    assert by_name["Cyberpunk 2077"].version_source == "steam_buildid"
    # Missing version must not prevent discovery
    assert "Stardew Valley" in by_name
    assert by_name["Stardew Valley"].game_version == ""


def test_xbox_manifest_parses_package_identity_and_version_backwards_compatible():
    out = (
        "Bethesda.Starfield_3275kfvn8vcwc|Starfield.exe|"
        "Bethesda.Starfield_1.14.70.0_x64__3275kfvn8vcwc|1.14.70.0\n"
        "Legacy.Game_12345|Game.exe\n"
    )
    exes = discovery.parse_store_executables(out)
    assert exes == {
        "Bethesda.Starfield_3275kfvn8vcwc": "Starfield.exe",
        "Legacy.Game_12345": "Game.exe",
    }

    meta = discovery.parse_store_package_metadata(out)
    assert meta == {
        "Bethesda.Starfield_3275kfvn8vcwc": (
            "Bethesda.Starfield_1.14.70.0_x64__3275kfvn8vcwc",
            "1.14.70.0",
        )
    }


def test_epic_manifest_extracts_app_version_string(tmp_path):
    manifest_dir = tmp_path / "Manifests"
    manifest_dir.mkdir()
    (manifest_dir / "game1.item").write_text(
        json.dumps({
            "DisplayName": "Alan Wake 2",
            "InstallLocation": str(tmp_path / "AW2"),
            "AppName": "AW2App",
            "LaunchExecutable": "AlanWake2.exe",
            "AppVersionString": "1.2.4",
        }),
        encoding="utf-8",
    )
    (manifest_dir / "game2.item").write_text(
        json.dumps({
            "DisplayName": "Hades II",
            "InstallLocation": str(tmp_path / "Hades2"),
            "AppName": "Hades2App",
            "LaunchExecutable": "Hades2.exe",
        }),
        encoding="utf-8",
    )

    real_path_cls = Path

    def _patched_path(p):
        if str(p) == r"C:\ProgramData\Epic\EpicGamesLauncher\Data\Manifests":
            return real_path_cls(manifest_dir)
        return real_path_cls(p)

    with patch("travelready.discovery.Path", side_effect=_patched_path), \
         patch("travelready.discovery.read_exe_file_version", return_value=""):
        entries = discovery.discover_epic()

    by_name = {e.name: e for e in entries}
    assert by_name["Alan Wake 2"].game_version == "1.2.4"
    assert by_name["Alan Wake 2"].version_source == "epic_manifest"
    assert "Hades II" in by_name
    assert by_name["Hades II"].game_version == ""


def test_read_exe_file_version_missing_file_returns_empty(tmp_path):
    assert discovery.read_exe_file_version(str(tmp_path / "missing.exe")) == ""
    assert discovery.read_exe_file_version("") == ""


def test_merge_entries_adopts_version_and_installation_exposes_it():
    launchable = GameEntry(
        name="Clair Obscur: Expedition 33",
        launcher="xbox",
        launch_method="shell",
        launch_target="shell:AppsFolder\\SandFall.Game!App",
    )
    verifiable = GameEntry(
        name="Clair Obscur- Expedition 33",
        launcher="xbox",
        exe_path=r"C:\XboxGames\Clair\SandFall.exe",
        expected_process="SandFall.exe",
        game_version="1.0.2.0",
        version_source="appx_manifest",
        package_full_name="SandFall.Game_1.0.2.0_x64__abc",
    )
    merged = discovery.merge_entries([launchable, verifiable])
    assert len(merged) == 1
    inst = Installation(entry=merged[0])
    assert inst.version == "1.0.2.0"
    assert inst.version_source == "appx_manifest"
    assert inst.package_full_name == "SandFall.Game_1.0.2.0_x64__abc"


def test_legacy_v3_game_entry_loads_without_version_fields():
    legacy = GameEntry.from_dict({
        "name": "Hades",
        "launcher": "steam",
        "launch_method": "uri",
        "launch_target": "steam://rungameid/1145360",
    })
    assert legacy.game_version == ""
    assert legacy.version_source == ""
    assert legacy.package_full_name == ""
