"""Phase 4: per-game JSON, the three presets and the three-step choice."""

import json
import urllib.error
from pathlib import Path

import pytest

from travelready import device as D
from travelready.hardware import classify_gpu_vendor_and_type
from travelready.library import GameEntry
from travelready.optimiser import catalog as C
from travelready.optimiser import transaction as tx
from travelready.optimiser.deckverified import lookup_steam_appid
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


@pytest.fixture(autouse=True)
def _network_up():
    C.retry_network()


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


# -- the two machines --------------------------------------------------------

#: The travel device and the development mini PC, as detection sees them.
ALLY_X = {"Model": "ROG Xbox Ally X RC73XA", "Cpu": "AMD Ryzen AI Z2 Extreme"}
MINI_PC = {"Model": "NucBox K8 Plus", "Cpu": "AMD Ryzen 7 8845HS w/ Radeon 780M Graphics"}


def detect(machine, gpu="AMD Radeon 780M Graphics"):
    spec = D.parse_cim({**machine, "Gpus": [{"Name": gpu}]})
    return D.classify(spec).device_class, spec.cpu


@pytest.mark.parametrize("gpu", ["AMD Radeon 890M Graphics", "AMD Radeon 870M",
                                 "AMD Radeon(TM) Graphics", ""])
def test_ally_x_is_z2e_whatever_the_graphics_are_called(gpu):
    device, cpu = detect(ALLY_X, gpu)
    assert (device, C.chip_class(device, cpu)) == ("rog_xbox_ally_x", "z2e")


def test_the_780m_mini_pc_is_z1e(world):
    device, cpu = detect(MINI_PC)
    assert (device, C.chip_class(device, cpu)) == ("unknown", "z1e")
    p = C.preview(world.entry, "balanced", device=device, cpu=cpu, refresh_hz=60,
                  games_dir=world.games, reports=[])
    assert rows(p)["frame_rate_limit"].proposed == "30"        # 60 Hz screen
    # An unrecognised device is still never written to (docs/SAFETY.md).
    assert not p.can_apply and "not recognised" in p.reason
    world.entry.launcher = "xbox"
    p = C.preview(world.entry, "balanced", device=device, cpu=cpu,
                  games_dir=world.games, reports=[])
    assert "Default Game Profile" not in p.reason


@pytest.mark.parametrize("cpu,chip", [
    ("AMD Ryzen 7 7840U w/ Radeon 780M Graphics", "z1e"), ("AMD Ryzen Z1 Extreme", "z1e"),
    ("AMD Ryzen 7 8840U", "z1e"), ("AMD Ryzen Z2 Extreme", "z2e"),
    ("AMD Ryzen Z1", "low"), ("AMD Ryzen Z2 A", "low"),
    ("AMD Ryzen 5 7600X 6-Core Processor", ""), ("", ""),
])
def test_chip_class_from_the_processor(cpu, chip):
    assert C.chip_class("unknown", cpu) == chip


def test_a_preset_tested_on_780m_reaches_the_ally_x_marked_slower(world):
    data = game_dict()
    data["presets"] = {"z1e": {"balanced": {
        "settings": {"shadow_quality": "low"}, "target_fps": 30, "tested_on": "780M",
        "source_url": "https://example.com/x", "verified": "2026-12-23"}}}
    (world.games / "test-game.json").write_text(json.dumps(data), encoding="utf-8")
    p = preview(world, device="rog_xbox_ally_x")
    assert "780M" in p.source and "Tested on a slower chip" in p.source
    assert rows(p)["shadow_quality"].proposed == "low"
    assert rows(p)["frame_rate_limit"].proposed == "40"       # this screen's Balanced cap
    device, cpu = detect(MINI_PC)
    p = C.preview(world.entry, "balanced", device=device, cpu=cpu, refresh_hz=60,
                  games_dir=world.games, reports=[])
    assert "slower" not in p.source and rows(p)["frame_rate_limit"].proposed == "30"


def test_a_slower_chips_report_is_marked(world):
    report = [C.Report(chip="z1e", device="ROG Ally X", settings={"vsync": "on"},
                       target_fps=40, url="https://example.com/r")]
    assert "Tested on a slower chip" in preview(world, device="rog_xbox_ally_x",
                                                reports=report).source
    assert "slower" not in preview(world, device="rog_ally_x", reports=report).source


@pytest.mark.parametrize("name,kind", [
    ("AMD Radeon 870M", "integrated"), ("AMD Radeon 890M Graphics", "integrated"),
    ("AMD Radeon(TM) 860M", "integrated"), ("AMD Radeon 610M", "integrated"),
    ("AMD Radeon RX 7600M XT", "discrete"), ("AMD Radeon RX 6800M", "discrete"),
    ("AMD Radeon Pro 560M", "discrete"), ("AMD Radeon PRO W6600M", "discrete"),
])
def test_radeon_integrated_names_follow_a_rule(name, kind):
    assert classify_gpu_vendor_and_type(name) == ("amd", kind)


# -- finding a report for a game from another store ---------------------------

def payload(fps="60 FPS", shadows="High"):
    return {"reports": [{"html_url": "https://example.com/r", "data": {
        "device": "Valve Steam Deck OLED", "target_framerate": fps,
        "game_graphics_settings": f"- **SHADOW QUALITY:** {shadows}"}}]}


class Net:
    """Stands in for both services and remembers what was asked."""

    def __init__(self, reports=None, items=(), error=None):
        self.urls, self.reports, self.items, self.error = [], reports, list(items), error

    def __call__(self, url, timeout):
        self.urls.append(url)
        if self.error:
            raise self.error
        if "storesearch" in url:
            return {"items": self.items}
        return self.reports or {"reports": []}


def epic(name="Test Game"):
    return GameEntry(name=name, launcher="epic", launch_target="com.epicgames.launcher://apps/x")


def look(entry, net, world, preset="balanced", **kw):
    return C.preview(entry, preset, device="rog_ally_x", games_dir=world.games,
                     fetcher=net, **kw)


def test_another_stores_copy_uses_the_game_files_steam_id(world):
    net = Net(payload())
    p = look(epic(), net, world)
    assert "Deck Verified" in p.source and not p.can_apply        # path is Steam's
    assert len(net.urls) == 1 and net.urls[0].endswith("appid=1091500")


def test_without_a_game_file_the_exact_title_is_looked_up_once(world):
    net = Net(payload(), items=[{"id": 1, "name": "Some Game II"},
                                {"id": 2, "name": "Some Game Remastered"},
                                {"id": 77, "name": "Some Game\u2122"}])
    for _ in range(2):
        assert "Deck Verified" in look(epic("Some Game"), net, world).source
    assert "storesearch" in net.urls[0]
    assert len(net.urls) == 2 and net.urls[1].endswith("appid=77")


def test_a_near_title_is_not_a_match(world):
    net = Net(payload(), items=[{"id": 5, "name": "The Witcher 3: Wild Hunt"}])
    assert look(epic("The Witcher 3"), net, world).source == C.ESTIMATE
    assert look(epic("The Witcher 3"), net, world).source == C.ESTIMATE
    assert len(net.urls) == 1                                     # "none" is remembered


# -- a report only serves the frame rate it reached ---------------------------

@pytest.mark.parametrize("stated,used", [
    ("30 FPS", {"battery"}), ("<30 FPS", set()), ("60+ FPS", {"battery", "balanced",
                                                              "performance"}),
    ("", {"battery", "balanced"}), ("40 FPS", {"battery", "balanced"}),
])
def test_report_serves_only_presets_it_reached(world, stated, used):
    reports = C.parse_reports(payload(stated))
    got = {name for name in C.PRESETS
           if "Deck Verified" in preview(world, name, reports=reports).source}
    assert got == used


def test_source_states_the_frame_rate(world):
    p = preview(world, "battery", reports=C.parse_reports(payload("30 FPS")))
    assert "Steam Deck OLED, 30 fps" in p.source
    p = preview(world, "battery", reports=C.parse_reports(payload("")))
    assert "frame rate not stated" in p.source


@pytest.mark.parametrize("shadows", ["Ultra", "High", "Low"])
@pytest.mark.parametrize("stated", ["30 FPS", "40 FPS", "60 FPS", ""])
def test_battery_is_never_heavier_than_performance(world, shadows, stated):
    reports = C.parse_reports(payload(stated, shadows))
    rank = ["off", "low", "medium", "high", "ultra"].index
    got = [rank(rows(preview(world, name, reports=reports))["shadow_quality"].proposed)
           for name in C.PRESETS]
    assert got == sorted(got)


# -- not asking again ----------------------------------------------------------

def test_a_game_with_no_report_is_asked_about_once(world):
    for error in (None, urllib.error.HTTPError("u", 404, "no", {}, None)):
        net = Net(error=error)
        for _ in range(3):
            C.fetch_reports("12" if error else "11", fetcher=net, cache_dir=world.tmp)
        assert len(net.urls) == 1


def test_after_a_connection_failure_nothing_more_is_tried(world):
    net = Net(error=urllib.error.URLError("down"))
    look(world.entry, net, world)
    look(epic("Another"), net, world)
    assert len(net.urls) == 1
    C.retry_network()
    look(epic("Another"), net, world)
    assert len(net.urls) == 2


@pytest.mark.parametrize("presets", [("balanced", "battery", "performance"),
                                     ("balanced", "battery", "balanced")])
def test_undo_walks_back_one_change_at_a_time_and_then_stops(world, presets):
    kw = dict(table=world.table, backup_dir=world.tmp / "b", log_path=world.tmp / "log.json")
    history = [world.ini.read_bytes()]
    for name in presets:
        C.apply(world.entry, preview(world, name), **kw)
        history.append(world.ini.read_bytes())
    for earlier in reversed(history[:-1]):
        C.undo(world.entry, games_dir=world.games, **kw)
        assert world.ini.read_bytes() == earlier
    with pytest.raises(tx.TransactionError):
        C.undo(world.entry, games_dir=world.games, **kw)
    assert world.ini.read_bytes() == ORIGINAL


@pytest.mark.parametrize("found", ["Battlefield 2042", "Battlefield V", "Battlefield 6 Demo"])
def test_a_sequel_or_other_edition_is_not_the_same_game(found):
    fetch = lambda url, timeout: {"items": [{"id": 9, "name": found}]}
    assert lookup_steam_appid("Battlefield 6", fetch) == ""
