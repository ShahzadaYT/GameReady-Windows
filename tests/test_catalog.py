"""Phase 4: per-game JSON, the three presets and the three-step choice."""

import json
from pathlib import Path

import pytest

from travelready.library import GameEntry
from travelready.optimiser import catalog as C
from travelready.optimiser import transaction as tx
from helpers import FakeProcessTable
from travelready.preferences import Preferences

FIXTURES = Path(__file__).parent / "fixtures"
DECK = json.loads((FIXTURES / "deck_verified_1091500.json").read_text(encoding="utf-8"))
ORIGINAL = (b"; keep me\r\n[Video]\r\nVSync=True\r\nFrameLimit=0\r\nShadows=3\r\n"
            b"Width=2560\r\nHeight=1440\r\nUntouched=1\r\n")


def game_dict(**config_extra):
    return {
        "id": "test-game", "title": "Test Game", "store_ids": {"steam": "1091500"},
        "config": {
            "path": "%LOCALAPPDATA%\\TestGame\\settings.ini", "format": "ini",
            "keys": {
                "vsync": {"key": "VSync", "section": "Video",
                          "values": {"on": "True", "off": "False"}},
                "frame_rate_limit": {"key": "FrameLimit",
                                     "values": {"30": "30", "40": "40", "60": "60"}},
                "shadow_quality": {"key": "Shadows",
                                   "values": {"low": "1", "medium": "2", "high": "3"}},
                "resolution_width": {"key": "Width", "values": {"1280": "1280", "1920": "1920"}},
                "resolution_height": {"key": "Height", "values": {"720": "720", "1080": "1080"}},
                **config_extra,
            },
        },
    }


@pytest.fixture
def world(tmp_path, monkeypatch):
    local = tmp_path / "AppData" / "Local"
    (local / "TestGame").mkdir(parents=True)
    ini = local / "TestGame" / "settings.ini"
    ini.write_bytes(ORIGINAL)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    games = tmp_path / "games"
    games.mkdir()
    (games / "test-game.json").write_text(json.dumps(game_dict()), encoding="utf-8")
    install = tmp_path / "install"
    install.mkdir()
    (install / "game.exe").write_bytes(b"MZ")
    entry = GameEntry(name="Test Game", launcher="steam", install_dir=str(install),
                      launch_target="steam://rungameid/1091500")

    class World:
        pass
    w = World()
    w.ini, w.games, w.entry, w.tmp = ini, games, entry, tmp_path
    w.table = FakeProcessTable()
    return w


def preview(world, preset="balanced", device="rog_ally_x", **kw):
    kw.setdefault("reports", [])
    return C.preview(world.entry, preset, device=device, games_dir=world.games,
                     refresh_hz=120, **kw)


def rows(p):
    return {r.setting: r for r in p.rows}


# -- the three-step choice -------------------------------------------------

def test_estimate_is_labelled_and_applied_only_to_verified_keys(world):
    p = preview(world)
    assert p.source == C.ESTIMATE and p.can_apply
    r = rows(p)
    assert (r["frame_rate_limit"].current, r["frame_rate_limit"].proposed) == ("0", "40")
    assert r["shadow_quality"].current == "high" and r["shadow_quality"].proposed == "medium"
    assert r["motion_blur"].applicable is False          # no key: menu advice


@pytest.mark.parametrize("preset,fps,shadows", [("battery", "30", "low"),
                                                ("performance", "60", "medium")])
def test_presets_set_the_frame_cap(world, preset, fps, shadows):
    r = rows(preview(world, preset))
    assert r["frame_rate_limit"].proposed == fps and r["shadow_quality"].proposed == shadows


def test_balanced_falls_back_to_30_when_40_is_not_offered(world):
    data = game_dict(frame_rate_limit={"key": "FrameLimit", "values": {"30": "30", "60": "60"}})
    (world.games / "test-game.json").write_text(json.dumps(data), encoding="utf-8")
    assert rows(preview(world))["frame_rate_limit"].proposed == "30"


def test_low_chip_starts_at_720p(world):
    r = rows(preview(world, device="rog_xbox_ally"))
    assert (r["resolution_width"].proposed, r["resolution_height"].proposed) == ("1280", "720")
    r = rows(preview(world, device="rog_xbox_ally_x"))
    assert r["resolution_height"].proposed == "1080"


def test_no_frame_cap_says_so(world):
    data = game_dict()
    del data["config"]["keys"]["frame_rate_limit"]
    (world.games / "test-game.json").write_text(json.dumps(data), encoding="utf-8")
    assert any("frame cap" in n for n in preview(world).notes)


def test_bundled_preset_wins_over_a_report(world):
    data = game_dict()
    data["presets"] = {"z2e": {"balanced": {
        "settings": {"shadow_quality": "low"}, "target_fps": 40, "tested_on": "ROG Xbox Ally X",
        "source_url": "https://example.com/x", "verified": "2026-12-23"}}}
    (world.games / "test-game.json").write_text(json.dumps(data), encoding="utf-8")
    p = preview(world, device="rog_xbox_ally_x", reports=C.parse_reports(DECK))
    assert "Tested" in p.source and rows(p)["shadow_quality"].proposed == "low"


def test_deck_report_is_used_credited_and_capped_by_the_preset(world):
    p = preview(world, "battery", reports=C.parse_reports(DECK))
    assert "Deck Verified" in p.source and p.source_url.startswith("https://github.com/")
    r = rows(p)
    assert r["vsync"].proposed == "off" and r["frame_rate_limit"].proposed == "30"


def test_a_stronger_chips_report_is_not_used(world):
    report = [C.Report(chip="z2e", device="ROG Xbox Ally X", settings={"vsync": "on"},
                       target_fps=40, url="https://example.com/r")]
    assert preview(world, device="rog_xbox_ally", reports=report).source == C.ESTIMATE


def test_saved_real_response_parses(world):
    reports = C.parse_reports(DECK)
    english = reports[0]
    assert english.chip and english.settings["vsync"] == "off"
    assert english.settings["texture_quality"] == "high"
    assert len(english.settings) >= 6


def test_fetch_caches_and_serves_offline(tmp_path):
    calls = []

    def fetch(url, timeout):
        calls.append(url)
        return DECK
    assert C.fetch_reports("1091500", fetcher=fetch, cache_dir=tmp_path)
    assert C.fetch_reports("1091500", fetcher=None, cache_dir=tmp_path, online=False)
    assert len(calls) == 1
    assert C.fetch_reports("1", fetcher=None, cache_dir=tmp_path, online=False) == []


# -- refusals ---------------------------------------------------------------

def test_game_without_a_file_is_advice_only(world):
    data = game_dict()
    del data["config"]
    (world.games / "test-game.json").write_text(json.dumps(data), encoding="utf-8")
    p = preview(world)
    assert not p.can_apply and "menu" in p.reason and p.rows


def test_xbox_game_on_a_xbox_ally_is_left_alone(world):
    world.entry.launcher = "xbox"
    p = preview(world, device="rog_xbox_ally")
    assert not p.can_apply and "Default Game Profile" in p.reason


def test_protected_game_is_never_edited(world):
    (Path(world.entry.install_dir) / "EasyAntiCheat").mkdir()
    p = preview(world)
    assert not p.can_apply and "anti-cheat" in p.reason.lower()
    with pytest.raises(tx.TransactionError):
        C.apply(world.entry, p, table=world.table, backup_dir=world.tmp / "b",
                log_path=world.tmp / "log.json")
    assert world.ini.read_bytes() == ORIGINAL


def test_unrecognised_device_applies_nothing(world):
    p = preview(world, device="unknown")
    assert not p.can_apply and p.source == C.ESTIMATE


# -- apply and undo ---------------------------------------------------------

def test_apply_then_undo_is_byte_identical(world):
    kw = dict(table=world.table, backup_dir=world.tmp / "b", log_path=world.tmp / "log.json")
    C.apply(world.entry, preview(world), **kw)
    text = world.ini.read_bytes()
    assert b"FrameLimit=40\r\n" in text and b"Untouched=1\r\n" in text and b"; keep me" in text
    C.apply(world.entry, preview(world, "battery"), **kw)     # same second: two backups
    assert b"FrameLimit=30\r\n" in world.ini.read_bytes()
    C.undo(world.entry, games_dir=world.games, **kw)
    assert b"FrameLimit=40\r\n" in world.ini.read_bytes()
    C.undo(world.entry, games_dir=world.games, **kw)
    assert world.ini.read_bytes() == ORIGINAL


def test_values_are_written_as_the_file_spells_them(world):
    """A .ini in an Unreal schema location must not be re-encoded by that schema."""
    ue = world.ini.parent / "GameUserSettings.ini"
    ue.write_bytes(b"[ScalabilityGroups]\r\nsg.ShadowQuality=3\r\n")
    data = game_dict()
    data["config"] = {"path": "%LOCALAPPDATA%\\TestGame\\GameUserSettings.ini", "format": "ini",
                      "keys": {"shadow_quality": {"key": "sg.ShadowQuality",
                                                  "section": "ScalabilityGroups",
                                                  "values": {"medium": "1", "high": "3"}}}}
    (world.games / "test-game.json").write_text(json.dumps(data), encoding="utf-8")
    C.apply(world.entry, preview(world), table=world.table, backup_dir=world.tmp / "b",
            log_path=world.tmp / "log.json")
    assert b"sg.ShadowQuality=1\r\n" in ue.read_bytes()


# -- the catalogue ----------------------------------------------------------

def test_every_shipped_game_file_is_valid():
    assert C.check() == []


@pytest.mark.parametrize("change,word", [
    ({"id": "other"}, "id"),
    ({"surprise": 1}, "surprise"),
    ({"store_ids": {}}, "store_ids"),
    ({"config": {"path": "C:\\Windows\\x.ini", "format": "ini", "keys": {}}}, "path"),
    ({"config": {"path": "%APPDATA%\\a\\x.exe", "format": "ini", "keys": {}}}, "path"),
    ({"config": {"path": "%APPDATA%\\a\\x.ini", "format": "exe", "keys": {}}}, "format"),
    ({"config": {"path": "%APPDATA%\\a\\x.ini", "format": "ini",
                 "keys": {"disable_eac": {"key": "a", "values": {"1": "1"}}}}}, "disable_eac"),
    ({"presets": {"z9": {}}}, "z9"),
    ({"presets": {"z1e": {"balanced": {"settings": {"vsync": "off"}}}}}, "source_url"),
])
def test_check_rejects_bad_files(tmp_path, change, word):
    (tmp_path / "test-game.json").write_text(json.dumps({**game_dict(), **change}),
                                             encoding="utf-8")
    assert any(word in problem for problem in C.check(tmp_path))


# -- preferences ------------------------------------------------------------

def test_one_preset_for_the_library_with_a_per_game_override(world):
    prefs = Preferences(preset="battery", game_presets={world.entry.id: "performance"})
    assert C.preset_for(world.entry, prefs) == "performance"
    assert C.preset_for(GameEntry(name="Other"), prefs) == "battery"
    assert C.preset_for(GameEntry(name="Other"), Preferences()) == "balanced"
