"""Milestone M1: device identity and evidence-aware recommendations.

Covers the device probe and classifier, how a profile's evidence is matched to
the device in hand, the battery-mode wattage fix, and the rule that TravelReady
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
from travelready.optimiser.model import (
    CAUTION, MANUAL, RESEARCH_REQUIRED, SAFE,
)
from travelready.preferences import Preferences, set_device_override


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


def test_detection_and_matching_perform_no_writes():
    from test_readonly import WriteGuard

    with WriteGuard() as guard:
        spec = D.probe(cim=lambda: NUCBOX, gpu_memory=lambda: {}, power=lambda: None)
        D.resolve_device(spec=spec)
        D.describe(spec, D.classify(spec))
        E.match_device(ALLY_FAMILY, "rog_ally_z1")
    assert not guard.violations


def test_saving_keeps_what_an_older_version_wrote(tmp_path):
    path = tmp_path / "preferences.json"
    path.write_text('{"rogallylife_sync_allowed": true, "rogallylife_note": "agreed"}',
                    encoding="utf-8")
    Preferences.load(path).save(path)
    saved = Preferences.load(path)
    assert saved.rogallylife_sync_allowed is True and saved.rogallylife_note == "agreed"
