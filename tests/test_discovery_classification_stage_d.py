"""tests/test_discovery_classification_stage_d.py — Stage D regression tests for
4-state game classification, false-positive elimination, authoritative launcher
signals, and persistent manual overrides.
"""
from __future__ import annotations

import pytest

from conftest import FIXTURES
from travelready import appstate, classification as cls
from travelready.library import GameEntry, load_library


@pytest.mark.parametrize("name,exe_path,expected_state", [
    ("AbacusAI Desktop", r"C:\Users\User\AppData\Local\Programs\AbacusAI\AbacusAI.exe", cls.UNCLASSIFIED),
    ("AbacusAI Listener", r"C:\Users\User\AppData\Local\Programs\AbacusAI\Listener.exe", cls.UNCLASSIFIED),
    ("Microsoft Access", r"C:\Program Files\Microsoft Office\root\Office16\MSACCESS.EXE", cls.EXCLUDED),
    ("Command Prompt", r"C:\Windows\System32\cmd.exe", cls.EXCLUDED),
    ("Computer Management", r"C:\Windows\System32\compmgmt.msc", cls.EXCLUDED),
    ("Blackmagic RAW Player", r"C:\Program Files\Blackmagic Design\Blackmagic RAW\Blackmagic RAW Player.exe", cls.EXCLUDED),
    ("Blackmagic Proxy Generator Lite", r"C:\Program Files\Blackmagic Design\Proxy Generator\ProxyGen.exe", cls.EXCLUDED),
    ("Character Map", r"C:\Windows\System32\charmap.exe", cls.EXCLUDED),
    ("Common Files", r"C:\Program Files\Common Files\app.exe", cls.EXCLUDED),
    ("3DMark", r"C:\Program Files\UL\3DMark\3DMark.exe", cls.EXCLUDED),
])
def test_known_false_positives_are_never_classified_as_games(name, exe_path, expected_state):
    """Ordinary apps, admin tools, creative suites, and benchmarks never become games."""
    res = cls.classify(name, exe_path=exe_path, launcher="other", source="shortcut")
    assert res.is_game is False
    assert res.state == expected_state


@pytest.mark.parametrize("name,launcher,source,exe_path,launch_target", [
    ("Cyberpunk 2077", "steam", "steam", r"C:\Program Files (x86)\Steam\steamapps\common\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe", ""),
    ("Forza Horizon 5", "xbox", "xbox", r"C:\XboxGames\Forza Horizon 5\Content\ForzaHorizon5.exe", r"shell:AppsFolder\Microsoft.624F8B84B80_8wekyb3d8bbwe!ForzaHorizon5"),
    ("Alan Wake 2", "epic", "epic", r"C:\Program Files\Epic Games\AlanWake2\AlanWake2.exe", ""),
    ("Star Wars Jedi: Survivor", "ea", "ea", r"C:\Program Files\EA Games\Jedi Survivor\SwGame\Binaries\Win64\JediSurvivor.exe", ""),
    ("Assassin's Creed Mirage", "ubisoft", "ubisoft", r"C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\games\Assassin's Creed Mirage\ACMirage.exe", ""),
    ("The Witcher 3", "gog", "gog", r"C:\GOG Games\The Witcher 3\bin\x64\witcher3.exe", ""),
    ("Diablo IV", "battlenet", "battlenet", r"C:\Program Files (x86)\Diablo IV\Diablo IV.exe", ""),
])
def test_legitimate_games_across_all_launchers_are_verified_games(
    name, launcher, source, exe_path, launch_target
):
    entry = GameEntry(
        name=name, launcher=launcher, source=source,
        exe_path=exe_path, launch_target=launch_target,
    )
    res = cls.classify_entry(entry, manual_store=cls.ManualClassificationStore())
    assert res.is_game is True
    assert res.state == cls.VERIFIED_GAME


def test_generic_shortcut_without_game_dir_is_unclassified():
    entry = GameEntry(
        name="Random App", launcher="other", source="shortcut",
        exe_path=r"C:\Apps\RandomApp\random.exe",
    )
    res = cls.classify_entry(entry, manual_store=cls.ManualClassificationStore())
    assert res.state == cls.UNCLASSIFIED
    assert res.is_game is False


def test_conflicting_evidence_game_dir_beats_launcher_dir():
    """Ubisoft game inside Ubisoft Game Launcher\\games\\ is VERIFIED_GAME."""
    entry = GameEntry(
        name="The Crew 2", launcher="ubisoft", source="ubisoft",
        exe_path=r"C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\games\The Crew 2\TheCrew2.exe",
    )
    res = cls.classify_entry(entry, manual_store=cls.ManualClassificationStore())
    assert res.state == cls.VERIFIED_GAME
    assert res.is_game is True


def test_manual_override_and_exclusion_persist_across_reloads_and_rescans(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    custom_app = GameEntry(
        name="Custom Indie Tool", launcher="other", source="shortcut",
        exe_path=r"D:\Tools\IndieTool\tool.exe",
    )
    real_game = GameEntry(
        name="Hades", launcher="steam", source="steam",
        exe_path=r"D:\SteamLibrary\steamapps\common\Hades\x64\Hades.exe",
    )

    store = cls.ManualClassificationStore.load()
    assert cls.classify_entry(custom_app, manual_store=store).state == cls.UNCLASSIFIED

    # Mark unclassified app as VERIFIED_GAME and exclude real_game
    store.set_state(custom_app, cls.VERIFIED_GAME)
    store.set_state(real_game, cls.EXCLUDED)

    # Reload from disk (simulating restart / rescan)
    reloaded = cls.ManualClassificationStore.load()
    assert cls.classify_entry(custom_app, manual_store=reloaded).state == cls.VERIFIED_GAME
    assert cls.classify_entry(real_game, manual_store=reloaded).state == cls.EXCLUDED

    # Reset restores automatic classification
    reloaded.clear_state(real_game)
    assert cls.classify_entry(real_game, manual_store=reloaded).state == cls.VERIFIED_GAME


def test_real_fixture_library_counts_after_stage_d(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    entries, _ = load_library(FIXTURES / "games_2026-09-26.json")
    games, non_games = cls.split_games(entries)
    assert len(games) + len(non_games) == len(entries)
    assert len(entries) == 162
    assert len(games) == 96              # Lossless Scaling is not a game
    assert len(non_games) == 66
    state = appstate.AppState()
    state.set_entries(entries)
    assert len(state.identities) <= len(games)
    assert len(state.non_games) == len(non_games)


def test_duplicate_game_entries_collapse_into_single_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    steam_copy = GameEntry(
        name="Hades", launcher="steam", source="steam",
        exe_path=r"D:\SteamLibrary\steamapps\common\Hades\x64\Hades.exe",
    )
    shortcut_copy = GameEntry(
        name="Hades", launcher="other", source="shortcuts",
        exe_path=r"D:\SteamLibrary\steamapps\common\Hades\x64\Hades.exe",
    )
    state = appstate.AppState()
    state.set_entries([steam_copy, shortcut_copy])
    assert len(state.identities) == 1
