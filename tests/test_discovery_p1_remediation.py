"""Regression tests for G6.3 P1.1 discovery and executable selection fixes."""
from __future__ import annotations

import json
from pathlib import Path

from travelready import classification
from travelready.discovery import (
    _gog_manifest_exe_and_version,
    discover_gog,
    largest_game_exe,
    xbox_app_is_game,
)
from travelready.library import GameEntry


def test_gog_cyberpunk_prefers_authoritative_playtask_over_redmod_scc(tmp_path, monkeypatch):
    """Cyberpunk 2077 must select Cyberpunk2077.exe from goggame-*.info, never tools/redmod/bin/scc.exe."""
    game_dir = tmp_path / "Cyberpunk 2077"
    (game_dir / "bin" / "x64").mkdir(parents=True)
    (game_dir / "tools" / "redmod" / "bin").mkdir(parents=True)
    cp_exe = game_dir / "bin" / "x64" / "Cyberpunk2077.exe"
    scc_exe = game_dir / "tools" / "redmod" / "bin" / "scc.exe"
    cp_exe.write_bytes(b"MZ" + b"\x00" * 100)
    scc_exe.write_bytes(b"MZ" + b"\x00" * 2000)

    (game_dir / "goggame-1423049311.info").write_text(json.dumps({
        "gameId": "1423049311",
        "rootGameId": "1423049311",
        "name": "Cyberpunk 2077",
        "buildId": "60152385347545148",
        "playTasks": [
            {"category": "launcher", "isPrimary": True, "path": "REDprelauncher.exe", "type": "FileTask"},
            {"category": "game", "isHidden": True, "path": "bin\\x64\\Cyberpunk2077.exe", "type": "FileTask"},
        ],
    }), encoding="utf-8")
    (game_dir / "goggame-1597316373.info").write_text(json.dumps({
        "gameId": "1597316373",
        "rootGameId": "1423049311",
        "name": "Cyberpunk 2077 REDmod",
        "buildId": "60152385347545148",
        "playTasks": [],
    }), encoding="utf-8")

    # Authoritative manifest lookup
    exe, build_id, ver_src = _gog_manifest_exe_and_version(str(game_dir), "Cyberpunk 2077")
    assert exe == str(cp_exe)
    assert build_id == "60152385347545148"
    assert ver_src == "gog_buildid"

    # DLC/mod tool with empty playTasks fails closed rather than picking scc.exe
    redmod_exe, _, _ = _gog_manifest_exe_and_version(str(game_dir), "Cyberpunk 2077 REDmod")
    assert redmod_exe == ""

    # Fallback largest_game_exe also deprioritises tools/redmod
    assert largest_game_exe(str(game_dir)) == str(cp_exe)

    monkeypatch.setattr(
        "travelready.discovery._uninstall_entries",
        lambda _pred: [
            ("Cyberpunk 2077", str(game_dir)),
            ("Cyberpunk 2077 REDmod", str(game_dir)),
        ],
    )
    entries = {e.name: e for e in discover_gog()}
    assert entries["Cyberpunk 2077"].exe_path == str(cp_exe)
    assert entries["Cyberpunk 2077"].game_version == "60152385347545148"
    assert entries["Cyberpunk 2077 REDmod"].exe_path == ""


def test_cs2_excludes_vconsole2_and_legacy_app():
    """Counter-Strike 2 must pick cs2.exe over larger vconsole2.exe and legacy binaries."""
    root = r"C:\Program Files (x86)\Steam\steamapps\common\Counter-Strike Global Offensive"
    rows = [
        (rf"{root}\game\bin\win64\vconsole2.exe", 5_105_816),
        (rf"{root}\game\bin\win64\cs2.exe", 2_967_704),
        (rf"{root}\game\csgo\bin\legacy\csgo_legacy_app.exe", 4_000_000),
    ]
    picked = largest_game_exe(root, lister=lambda _d: rows)
    assert picked == rf"{root}\game\bin\win64\cs2.exe"


def test_hp_and_hp_smart_uwp_excluded_while_manual_override_preserved(tmp_path):
    """HP and HP Smart Store packages must be excluded as system/utility apps."""
    assert xbox_app_is_game("HP", "AD2F1837.myHP_v10z8vjag6ke6!App") is False
    assert xbox_app_is_game("HP Smart", "AD2F1837.HPPrinterControl_v10z8vjag6ke6!App") is False

    hp = GameEntry(
        name="HP",
        launcher="xbox",
        source="xbox",
        launch_method="uri",
        launch_target="shell:AppsFolder\\AD2F1837.myHP_v10z8vjag6ke6!App",
    )
    hp_smart = GameEntry(
        name="HP Smart",
        launcher="xbox",
        source="xbox",
        launch_method="uri",
        launch_target="shell:AppsFolder\\AD2F1837.HPPrinterControl_v10z8vjag6ke6!App",
    )
    assert classification.classify_entry(hp).state == classification.EXCLUDED
    assert classification.classify_entry(hp_smart).state == classification.EXCLUDED

    # Manual override must still be respected if a user explicitly overrides a Store app
    ov = classification.ManualClassificationStore({}, tmp_path / "cls.json")
    ov.set_state(hp, classification.VERIFIED_GAME)
    manual = classification.classify_entry(hp, manual_store=ov)
    assert manual.state == classification.VERIFIED_GAME
