"""Milestone M1: device identity and evidence-aware recommendations.

Covers the device probe and classifier, how a profile's evidence is matched to
the device in hand, the battery-mode wattage fix, and the rule that GameReady
makes no request to ROG Ally Life until the user records permission.

The CIM payloads for ROG Ally models below are SYNTHETIC: shaped like the
probe's JSON, with model codes from ASUS's specification pages, but not
captured from a device. Real captures belong next to them once the hardware
validation run has produced them. The NucBox payload IS a real capture, taken
from the development machine on 2026-10-26.
"""
from __future__ import annotations

import pytest

from conftest import FIXTURES
from travelready import device as D
from travelready.library import GameEntry
from travelready.optimiser import evidence as E
from travelready.optimiser.diff import build_plan, render_plan
from travelready.optimiser.inspector import Inspection, read_config_file
from travelready.optimiser.model import (
    CAUTION, MANUAL, RESEARCH_REQUIRED, SAFE,
)
from travelready.optimiser.rogallylife.bridge import SourceResolver, to_game_profile
from travelready.optimiser.rogallylife.cache import ProfileCache
from travelready.optimiser.rogallylife.parser import parse_post
from travelready.optimiser.rogallylife.select import (
    MODE_BALANCED, MODE_BATTERY, MODE_PERFORMANCE, select_profile, wattage_for,
)
from travelready.optimiser.rogallylife.model import SourceGame, SourceProfile
from travelready.preferences import Preferences, set_device_override, set_rogallylife_sync

RAL = FIXTURES / "rogallylife"
ALLY_URL = "https://rogallylife.com/2026/02/27/example-adventure-rog-ally-game-settings/"
XBOX_URL = "https://rogallylife.com/2026/02/27/example-adventure-rog-xbox-ally-x/"


def cim(model, cpu, *, baseboard=None, gpu="AMD Radeon(TM) Graphics", **extra):
    payload = {
        "Manufacturer": "ASUSTeK COMPUTER INC.", "Model": model,
        "BaseBoard": baseboard if baseboard is not None else model, "SKU": "",
        "Bios": "", "Cpu": cpu, "Cores": 8, "Threads": 16,
        "RamInstalled": 17179869184, "RamVisible": 12884901888,
        "Gpus": [{"Name": gpu, "Vendor": "Advanced Micro Devices, Inc.",
                  "DriverVersion": "32.0.0.0", "Width": 1920, "Height": 1080,
                  "RefreshHz": 120}],
    }
    payload.update(extra)
    return payload


#: Real capture from the development machine (a mini PC, not a handheld).
NUCBOX = {
    "Manufacturer": "GMKtec", "Model": "NucBox K8 Plus", "SKU": "K8 Plus-001",
    "RamVisible": 27750674432, "RamInstalled": 34359738368,
    "BaseBoard": "NucBox K8 Plus", "Bios": "NucBox K8 Plus 1.01",
    "Cpu": "AMD Ryzen 7 8845HS w/ Radeon 780M Graphics", "Cores": 8, "Threads": 16,
    "Gpus": [{"Name": "AMD Radeon 780M Graphics", "Vendor": "Advanced Micro Devices, Inc.",
              "DriverVersion": "32.0.32015.7029", "Width": 3840, "Height": 2160,
              "RefreshHz": 60}],
}


# -- classification ------------------------------------------------------------

@pytest.mark.parametrize("model,cpu,expected", [
    ("ROG Ally X RC72LA_RC72LA", "AMD Ryzen Z1 Extreme", "rog_ally_x"),
    ("ROG Ally RC71L_RC71L", "AMD Ryzen Z1 Extreme", "rog_ally"),
    ("ROG Ally RC71L_RC71L", "AMD Ryzen Z1", "rog_ally_z1"),
    ("ROG Xbox Ally X RC73XA_RC73XA", "AMD Ryzen AI Z2 Extreme", "rog_xbox_ally_x"),
    ("ROG Xbox Ally RC73YA_RC73YA", "AMD Ryzen Z2 A", "rog_xbox_ally"),
    ("RC73", "AMD Ryzen AI Z2 Extreme", "rog_xbox_ally_x"),
    ("RC73", "AMD Ryzen Z2 A", "rog_xbox_ally"),
])
def test_model_code_and_cpu_decide_the_class(model, cpu, expected):
    assert D.classify(D.parse_cim(cim(model, cpu))).device_class == expected


def test_rc71l_without_a_readable_cpu_is_unknown_not_guessed():
    found = D.classify(D.parse_cim(cim("ROG Ally RC71L_RC71L", "")))
    assert found.device_class == "unknown"
    assert "Z1 or a Z1 Extreme" in found.reason


def test_a_z1_extreme_in_another_handheld_is_not_an_ally():
    """A CPU name alone is never enough: the Legion Go has a Z1 Extreme too."""
    payload = cim("83E1", "AMD Ryzen Z1 Extreme", Manufacturer="LENOVO")
    assert D.classify(D.parse_cim(payload)).device_class == "unknown"


def test_the_real_development_machine_is_unknown():
    spec = D.parse_cim(NUCBOX)
    found = D.classify(spec)
    assert found.device_class == "unknown"
    assert "NucBox K8 Plus" in found.reason
    assert spec.gpu.display_mode.startswith("3840")
    assert spec.ram_installed_gb == 32


def test_an_unreadable_model_is_unknown():
    assert D.classify(D.DeviceSpec()).device_class == "unknown"


def test_one_gpu_serialised_as_an_object_or_a_wrapper_still_parses():
    gpu = {"Name": "AMD Radeon(TM) Graphics", "Width": 1920, "Height": 1080}
    for shape in (gpu, {"value": [gpu], "Count": 1}):
        spec = D.parse_cim(dict(cim("RC72LA", "AMD Ryzen Z1 Extreme"), Gpus=shape))
        assert spec.gpu.width == 1920


# -- probing -------------------------------------------------------------------

@pytest.mark.parametrize("ac,flag,percent,source,battery,pct", [
    (0, 1, 80, "battery", True, 80),
    (1, 8, 100, "ac", True, 100),
    (1, 128, 255, "ac", False, None),      # desktop: no system battery
    (255, 255, 255, "unknown", None, None),
])
def test_power_status_is_interpreted(ac, flag, percent, source, battery, pct):
    state = D.parse_power(ac, flag, percent)
    assert (state["power_source"], state["has_battery"], state["battery_percent"]) \
        == (source, battery, pct)


def test_probe_records_what_it_could_not_read():
    spec = D.probe(cim=lambda: None, gpu_memory=lambda: {}, power=lambda: None)
    assert spec.model == ""
    assert any("CIM" in p for p in spec.problems)
    assert any("power" in p for p in spec.problems)
    assert D.classify(spec).device_class == "unknown"


def test_probe_attaches_gpu_memory_by_adapter_name():
    spec = D.probe(cim=lambda: cim("RC72LA", "AMD Ryzen Z1 Extreme"),
                   gpu_memory=lambda: {"AMD Radeon(TM) Graphics": 8 * 1024 ** 3},
                   power=lambda: D.parse_power(0, 1, 55))
    assert spec.gpu_memory_gb == 8
    assert spec.power_source == "battery" and spec.battery_percent == 55
    assert not spec.problems


def test_describe_never_turns_missing_into_absent():
    spec = D.probe(cim=lambda: None, gpu_memory=lambda: {}, power=lambda: None)
    text = D.describe(spec, D.classify(spec))
    assert "could not be read" in text
    assert "Could not determine:" in text


def test_spec_round_trips_through_a_dict():
    spec = D.parse_cim(NUCBOX)
    assert D.DeviceSpec.from_dict(spec.to_dict()).gpu.name == "AMD Radeon 780M Graphics"


# -- which device decisions use -------------------------------------------------

ALLY_X = D.parse_cim(cim("ROG Ally X RC72LA_RC72LA", "AMD Ryzen Z1 Extreme"))


def test_environment_override_wins(monkeypatch):
    found = D.resolve_device(spec=ALLY_X, override="rog_ally_z1",
                             env={D.ENV_OVERRIDE: "rog_xbox_ally"})
    assert found.device_class == "rog_xbox_ally" and found.origin == "environment"


def test_saved_choice_beats_detection():
    found = D.resolve_device(spec=ALLY_X, override="rog_ally_z1", env={})
    assert found.device_class == "rog_ally_z1" and found.origin == "override"


def test_detection_is_used_without_a_choice():
    found = D.resolve_device(spec=ALLY_X, override="", env={})
    assert found.device_class == "rog_ally_x" and found.origin == "detected"


def test_an_unknown_saved_choice_is_ignored_with_a_reason():
    found = D.resolve_device(spec=ALLY_X, override="toaster", env={})
    assert found.device_class == "rog_ally_x"
    assert "ignored" in found.reason


def test_the_saved_choice_comes_from_preferences(monkeypatch):
    monkeypatch.delenv(D.ENV_OVERRIDE)
    set_device_override("rog_ally_z1")
    assert D.resolve_device(spec=ALLY_X).device_class == "rog_ally_z1"


# -- evidence tiers --------------------------------------------------------------

ALLY_FAMILY = ("rog_ally", "rog_ally_x")


@pytest.mark.parametrize("target,tier,status,safety", [
    ("rog_ally_x", E.TIER_SAME_DEVICE, E.STATUS_COMMUNITY_TESTED, SAFE),
    ("rog_ally", E.TIER_SAME_DEVICE, E.STATUS_COMMUNITY_TESTED, SAFE),
    ("rog_ally_z1", E.TIER_SAME_FAMILY, E.STATUS_UNVERIFIED, MANUAL),
    ("rog_xbox_ally_x", E.TIER_OTHER, E.STATUS_UNVERIFIED, MANUAL),
    ("legion_go", E.TIER_OTHER, E.STATUS_UNVERIFIED, MANUAL),
    ("unknown", E.TIER_OTHER, E.STATUS_UNVERIFIED, MANUAL),
])
def test_ally_family_evidence_against_each_device(target, tier, status, safety):
    match = E.match_device(ALLY_FAMILY, target)
    assert (match.tier, match.status, match.safety) == (tier, status, safety)


def test_a_sibling_with_the_same_chip_is_an_estimate():
    match = E.match_device("rog_ally_x", "rog_ally")
    assert match.tier == E.TIER_SAME_APU
    assert match.status == E.STATUS_COMPATIBLE_ESTIMATE
    assert match.safety == CAUTION
    assert "80 Wh" in match.reason and "40 Wh" in match.reason


def test_a_different_chip_in_the_same_line_says_which_chips():
    match = E.match_device("rog_xbox_ally_x", "rog_xbox_ally")
    assert match.tier == E.TIER_SAME_FAMILY
    assert "Ryzen AI Z2 Extreme" in match.reason and "Ryzen Z2 A" in match.reason


def test_no_stated_device_needs_research():
    assert E.match_device([], "rog_ally_x").safety == RESEARCH_REQUIRED
    assert E.match_device("mystery", "rog_ally_x").safety == RESEARCH_REQUIRED


def test_badges_are_plain_words_without_percentages():
    for target in ("rog_ally_x", "rog_ally_z1", "unknown"):
        badge = E.match_device(ALLY_FAMILY, target).badge("ROG Ally Life")
        assert "%" not in badge
    assert E.match_device(ALLY_FAMILY, "rog_ally_x").badge("ROG Ally Life") \
        == "Tested by ROG Ally Life on ROG Ally X"


# -- the bridge and plans ----------------------------------------------------------

INI = (
    "[ScalabilityGroups]\r\nsg.TextureQuality=0\r\nsg.ShadowQuality=0\r\n"
    "[/Script/Engine.GameUserSettings]\r\nResolutionSizeX=1280\r\nResolutionSizeY=720\r\n"
    "FrameRateLimit=45.000000\r\nbUseVSync=False\r\n"
)


@pytest.fixture
def cache(tmp_path):
    c = ProfileCache(tmp_path / "cache")
    html = (RAL / "two_profiles_table.html").read_text()
    c.put(parse_post(html, url=ALLY_URL, title="Example Adventure ROG Ally Game Settings"))
    c.put(parse_post(html, url=XBOX_URL, title="Example Adventure ROG Xbox Ally X Game Settings"))
    c.save_index()
    return c


@pytest.fixture
def inspection(tmp_path):
    d = tmp_path / "AppData" / "Local" / "G" / "Saved" / "Config" / "WindowsNoEditor"
    d.mkdir(parents=True)
    path = d / "GameUserSettings.ini"
    path.write_bytes(INI.encode("utf-8"))
    return Inspection(game_name="Example Adventure", files=[read_config_file(str(path))])


ENTRY = GameEntry(name="Example Adventure", launcher="steam")


def plan_for(cache, inspection, device, mode=MODE_BATTERY):
    resolver = SourceResolver(cache, target_device=device, mode=mode)
    resolution = resolver.resolve(ENTRY)
    plan = build_plan(ENTRY, resolution.profile, inspection, target_device=device)
    plan.resolution = resolution
    return plan


def test_a_synced_profile_records_what_the_source_tested_on(cache):
    ally = SourceResolver(cache, target_device="rog_ally_x").resolve(ENTRY).profile
    xbox = SourceResolver(cache, target_device="rog_xbox_ally_x").resolve(ENTRY).profile
    assert ally.evidence_devices == ["rog_ally", "rog_ally_x"]
    assert xbox.evidence_devices == ["rog_xbox_ally_x"]


@pytest.mark.parametrize("device", ["rog_ally_x", "rog_ally", "rog_xbox_ally_x"])
def test_tested_devices_get_safe_changes(cache, inspection, device):
    plan = plan_for(cache, inspection, device)
    assert plan.device_match.exact
    assert plan.safe, "an exact device match keeps the existing SAFE path"


@pytest.mark.parametrize("device", ["rog_ally_z1", "rog_xbox_ally", "unknown", "legion_go"])
def test_untested_devices_get_no_safe_change(cache, inspection, device):
    """The M1 acceptance check: no Ally X advice is applied as exact elsewhere."""
    plan = plan_for(cache, inspection, device)
    assert plan.profile is not None, "the post is still shown for reference"
    assert not plan.device_match.exact
    assert plan.safe == []
    assert plan.applicable() == []
    assert any(plan.device_match.reason == w for w in plan.warnings)


def test_the_rendered_plan_names_the_device_and_the_evidence(cache, inspection):
    text = render_plan(plan_for(cache, inspection, "rog_ally_z1"))
    assert "Tested on:          ROG Ally (Ryzen Z1 Extreme) and ROG Ally X" in text
    assert "Your device:        ROG Ally (Ryzen Z1)" in text
    assert "Evidence:           Unverified" in text
    assert "%" not in text.split("Evidence:")[1].splitlines()[0]


def test_a_plan_without_a_device_uses_the_running_device(cache, inspection):
    """No silent default model: unset means the detected (here, pinned) device."""
    profile = SourceResolver(cache).resolve(ENTRY).profile
    plan = build_plan(ENTRY, profile, inspection)
    assert plan.target_device == "rog_ally_x"


# -- the battery-mode wattage fix ------------------------------------------------

def _game():
    return SourceGame(title="X", source_url=ALLY_URL, device_family="rog_ally_family",
                      profiles=[SourceProfile(name="900P 15/18W"),
                                SourceProfile(name="1080P 18/25/30W")])


@pytest.mark.parametrize("mode,watts", [
    (MODE_BATTERY, 15), (MODE_BALANCED, 18), (MODE_PERFORMANCE, 30),
])
def test_the_selection_carries_the_wattage_its_rule_chose(mode, watts):
    assert select_profile(_game(), mode).watts == watts


def test_the_recommended_tdp_is_the_selected_wattage_not_the_highest():
    """Bug: a 15/18W profile chosen for battery used to recommend 18 W."""
    selection = select_profile(_game(), MODE_BATTERY)
    profile = to_game_profile(_game(), selection)
    tdp = next(r for r in profile.recommendations if r.key == "tdp_watts")
    assert tdp.value == "15"
    assert "15/18W" in tdp.note


def test_a_cap_limits_the_wattage_within_a_profile():
    profile = SourceProfile(name="1080P 18/25/30W")
    assert wattage_for(profile, MODE_PERFORMANCE, max_watts=25) == 25
    assert wattage_for(profile, MODE_PERFORMANCE, max_watts=10) == 18


def test_a_profile_without_wattages_recommends_no_tdp():
    game = SourceGame(title="X", source_url=ALLY_URL, device_family="rog_ally_family",
                      profiles=[SourceProfile(name="Recommended")])
    selection = select_profile(game, MODE_BATTERY)
    assert selection.watts is None


# -- ROG Ally Life is not contacted without permission ------------------------------

def test_sync_is_off_by_default():
    assert Preferences.load().rogallylife_sync_allowed is False


def test_a_damaged_or_loose_preference_never_turns_sync_on(tmp_path):
    path = tmp_path / "prefs.json"
    path.write_text('{"rogallylife_sync_allowed": "yes"}', encoding="utf-8")
    assert Preferences.load(path).rogallylife_sync_allowed is False
    path.write_text("{not json", encoding="utf-8")
    assert Preferences.load(path).rogallylife_sync_allowed is False


def test_a_live_client_refuses_before_any_request(monkeypatch):
    from travelready.optimiser.rogallylife import client as C

    def no_network(*args, **kwargs):
        raise AssertionError("a request was attempted")

    monkeypatch.setattr(C.urllib.request, "urlopen", no_network)
    live = C.RogAllyLifeClient(delay=0, permitted=lambda: False)
    assert live.live and not live.permitted()
    with pytest.raises(C.SourceNotPermitted):
        live.get("")
    with pytest.raises(C.SourceNotPermitted):
        live.robots()
    assert live.requests_made == 0


def test_an_injected_opener_is_not_gated():
    from travelready.optimiser.rogallylife.client import RogAllyLifeClient

    client = RogAllyLifeClient(opener=lambda *a, **k: None, permitted=lambda: False)
    assert not client.live and client.permitted()


def test_sync_without_permission_requests_nothing_and_writes_nothing(tmp_path):
    from travelready.optimiser.rogallylife import client as C
    from travelready.optimiser.rogallylife.sync import sync

    cache = ProfileCache(tmp_path / "cache")
    before = sorted(p.name for p in (tmp_path / "cache").rglob("*"))
    report = sync(C.RogAllyLifeClient(delay=0, permitted=lambda: False), cache)
    assert report.not_permitted and not report.ok
    assert "sync is off" in report.describe()
    assert sorted(p.name for p in (tmp_path / "cache").rglob("*")) == before


def test_the_network_probe_does_not_contact_the_site_while_sync_is_off():
    from travelready.environment import probe_network

    capability = probe_network(permitted=False)
    assert not capability.available
    assert "not checked" in capability.detail


def test_fetching_a_page_is_refused_without_permission():
    from travelready.optimiser.profiles import fetch_profile_source
    from travelready.optimiser.rogallylife.client import SourceNotPermitted

    with pytest.raises(SourceNotPermitted):
        fetch_profile_source("Example Adventure")


def test_recording_permission_is_dated_and_reversible():
    prefs = set_rogallylife_sync(True, note="site owner agreed by email")
    assert prefs.rogallylife_sync_allowed and prefs.rogallylife_decided_at
    assert Preferences.load().rogallylife_note == "site owner agreed by email"
    assert set_rogallylife_sync(False).rogallylife_sync_allowed is False


# -- detection and matching write nothing ---------------------------------------------

def test_detection_and_matching_perform_no_writes():
    from test_readonly import WriteGuard

    with WriteGuard() as guard:
        spec = D.probe(cim=lambda: NUCBOX, gpu_memory=lambda: {}, power=lambda: None)
        D.resolve_device(spec=spec)
        D.describe(spec, D.classify(spec))
        E.match_device(ALLY_FAMILY, "rog_ally_z1")
    assert not guard.violations
