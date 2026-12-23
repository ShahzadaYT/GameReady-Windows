"""Unit tests for G2 canonical settings vocabulary, knowledge base, and provenance."""

from __future__ import annotations

import copy
import json

from travelready.library import GameEntry
from travelready.optimiser import model as opt_model
from travelready.optimiser.kb import (
    DEFAULT_MODE,
    MODE_BALANCED,
    MODE_MAX_BATTERY,
    MODE_MAX_PERFORMANCE,
    OUTCOME_NEGATIVE,
    OUTCOME_POSITIVE,
    OUTCOME_UNTESTED,
    PROVENANCE_BENCHMARK_BACKED,
    PROVENANCE_COMMUNITY_RECOMMENDED,
    PROVENANCE_ESTIMATED,
    PROVENANCE_VERIFIED,
    SOURCE_ANALYTICAL_ESTIMATE,
    SOURCE_COMMUNITY_GUIDE,
    SOURCE_FIRST_PARTY_TEST,
    SOURCE_THIRD_PARTY_BENCHMARK,
    KnowledgeBase,
    bundled_kb_path,
    evidence_records_from_source_game,
    validate_kb_dict,
)
from travelready.optimiser.rogallylife.model import (
    DEVICE_ROG_ALLY_FAMILY,
    SourceGame,
    SourceProfile,
    SourceSetting,
)
from travelready.optimiser.vocab import CANONICAL_GAME_SETTINGS

# Frozen verbatim from pre-G2 model.KNOWN_GAME_SETTINGS (never derived dynamically).
FROZEN_ORIGINAL_19_GAME_SETTINGS = frozenset({
    "resolution",
    "resolution_width",
    "resolution_height",
    "display_mode",
    "graphics_quality",
    "texture_quality",
    "shadow_quality",
    "effects_quality",
    "anti_aliasing",
    "upscaling_mode",
    "fsr_mode",
    "fsr_sharpness",
    "frame_rate_limit",
    "vsync",
    "view_distance",
    "post_processing",
    "motion_blur",
    "ambient_occlusion",
    "reflection_quality",
})


def _base_valid_kb() -> dict:
    return {
        "schema_version": "1",
        "games": [
            {
                "game_id": "steam:1145360",
                "title": "Hades",
                "steam_appid": "1145360",
                "launcher_ids": {"steam": "1145360"},
                "executables": ["Hades.exe"],
                "known_versions": ["1.38290"],
                "engine": "custom",
                "demand_tier": "light_indie",
                "supported_schemas": [],
                "supported_settings": ["resolution", "display_mode", "vsync", "frame_rate_limit"],
                "unsupported_settings": ["upscaling_mode", "frame_generation", "volumetric_effects"],
                "mode_profiles": {
                    MODE_BALANCED: {
                        "evidence_ids": ["ev_1"],
                        "settings": {"resolution": "1920x1080", "vsync": "on"},
                    },
                },
            }
        ],
        "evidence": [
            {
                "evidence_id": "ev_1",
                "game_id": "steam:1145360",
                "provenance": PROVENANCE_COMMUNITY_RECOMMENDED,
                "outcome": OUTCOME_UNTESTED,
                "source_type": SOURCE_COMMUNITY_GUIDE,
                "source": "PCGamingWiki",
                "source_url": "https://www.pcgamingwiki.com/wiki/Hades",
                "recorded_at": "",
                "game_version": "",
                "mode": MODE_BALANCED,
                "hardware": {
                    "processor_family_id": "amd_ryzen_z1_extreme",
                    "device_model": "ROG Ally (RC71L)",
                    "ram_gb": None,
                    "configured_uma_mb": None,
                    "dedicated_vram_mb": None,
                    "display_resolution": None,
                    "display_hz": None,
                    "battery_wh": None,
                },
                "settings": {"resolution": "1920x1080", "vsync": "on"},
                "test_conditions": None,
                "measured_results": None,
            }
        ],
    }


def test_canonical_vocabulary_preserves_all_original_19_and_single_source_of_truth():
    assert FROZEN_ORIGINAL_19_GAME_SETTINGS.issubset(set(opt_model.KNOWN_GAME_SETTINGS))
    assert opt_model.KNOWN_GAME_SETTINGS == tuple(CANONICAL_GAME_SETTINGS.keys())
    for extra in ("render_scale", "frame_generation", "volumetric_effects"):
        assert extra in opt_model.KNOWN_GAME_SETTINGS

    valid_types = {"enum", "integer", "float", "boolean", "resolution_pair", "string"}
    for key, spec in CANONICAL_GAME_SETTINGS.items():
        assert spec.key == key and key
        assert spec.value_type in valid_types
        assert isinstance(spec.description, str) and spec.description.strip()
        assert spec.category == "game"
        assert spec.unit is None or (isinstance(spec.unit, str) and spec.unit.strip() != "")

    for dev_key in opt_model.KNOWN_DEVICE_SETTINGS:
        assert opt_model.category_of(dev_key) == opt_model.CATEGORY_DEVICE
        assert dev_key not in CANONICAL_GAME_SETTINGS


def test_default_mode_and_valid_kb():
    assert DEFAULT_MODE == MODE_BALANCED
    assert validate_kb_dict(_base_valid_kb()) == []


def test_provenance_and_outcome_enforcement():
    # 1. COMMUNITY_RECOMMENDED cannot claim outcome='positive'
    bad_comm = copy.deepcopy(_base_valid_kb())
    bad_comm["evidence"][0]["outcome"] = OUTCOME_POSITIVE
    assert any("COMMUNITY_RECOMMENDED" in e for e in validate_kb_dict(bad_comm))

    # 2. VERIFIED requires first_party_test, version, date, test_conditions, measured_results, and positive/negative outcome
    bad_ver = copy.deepcopy(_base_valid_kb())
    bad_ver["evidence"][0].update({
        "provenance": PROVENANCE_VERIFIED,
        "source_type": SOURCE_COMMUNITY_GUIDE,  # third-party rejected for VERIFIED
        "outcome": OUTCOME_UNTESTED,
    })
    errs = validate_kb_dict(bad_ver)
    assert any("VERIFIED" in e for e in errs)

    # Valid first-party VERIFIED test passes
    good_ver = copy.deepcopy(_base_valid_kb())
    good_ver["evidence"][0].update({
        "provenance": PROVENANCE_VERIFIED,
        "source_type": SOURCE_FIRST_PARTY_TEST,
        "source": "TravelReady Local Benchmark",
        "source_url": "",
        "recorded_at": "2026-11-13",
        "game_version": "1.38290",
        "outcome": OUTCOME_POSITIVE,
        "test_conditions": {"resolution": "1920x1080", "scene": "Tartarus"},
        "measured_results": {"avg_fps": 118.4, "low_1pct_fps": 96.2},
    })
    assert validate_kb_dict(good_ver) == []

    # 3. BENCHMARK_BACKED requires third_party_benchmark + test_conditions + measured_results
    bad_bench = copy.deepcopy(_base_valid_kb())
    bad_bench["evidence"][0].update({
        "provenance": PROVENANCE_BENCHMARK_BACKED,
        "source_type": SOURCE_THIRD_PARTY_BENCHMARK,
        "outcome": OUTCOME_POSITIVE,
    })
    assert any("BENCHMARK_BACKED" in e for e in validate_kb_dict(bad_bench))

    # 4. Placeholder URLs rejected
    bad_url = copy.deepcopy(_base_valid_kb())
    bad_url["evidence"][0]["source_url"] = "https://example.com/hades"
    assert any("source_url" in e for e in validate_kb_dict(bad_url))


def test_mode_consistency_and_supported_settings_enforcement():
    # Mode mismatch between mode_profile and referenced EvidenceRecord
    mismatch_mode = copy.deepcopy(_base_valid_kb())
    mismatch_mode["evidence"][0]["mode"] = MODE_MAX_BATTERY
    errs = validate_kb_dict(mismatch_mode)
    assert any("expected 'balanced'" in e for e in errs)

    # Dangling evidence_id
    dangling = copy.deepcopy(_base_valid_kb())
    dangling["games"][0]["mode_profiles"][MODE_BALANCED]["evidence_ids"] = ["does_not_exist"]
    assert any("missing evidence_id" in e for e in validate_kb_dict(dangling))

    # Evidence pointing to unknown game
    orphan_ev = copy.deepcopy(_base_valid_kb())
    orphan_ev["evidence"][0]["game_id"] = "steam:9999999"
    assert any("unknown game_id" in e for e in validate_kb_dict(orphan_ev))

    # Unsupported setting in mode_profile
    unsup = copy.deepcopy(_base_valid_kb())
    unsup["games"][0]["mode_profiles"][MODE_BALANCED]["settings"]["upscaling_mode"] = "fsr"
    assert any("unsupported setting 'upscaling_mode'" in e for e in validate_kb_dict(unsup))

    # Non-canonical / device setting in mode_profile
    dev_key = copy.deepcopy(_base_valid_kb())
    dev_key["games"][0]["mode_profiles"][MODE_BALANCED]["settings"]["tdp_watts"] = "18"
    assert any("non-canonical key 'tdp_watts'" in e for e in validate_kb_dict(dev_key))


def test_rog_ally_life_conversion_defaults_to_community_and_untested():
    sg = SourceGame(
        title="Hades",
        source_url="https://rogallylife.com/2023/06/15/hades-rog-ally-game-settings/",
        published_at="2023-06-15",
        device_family=DEVICE_ROG_ALLY_FAMILY,
        profiles=[
            SourceProfile(
                name="10W • 1080p",
                tdp_watts=[10],
                settings=[
                    SourceSetting(label="Resolution", value="1920x1080", canonical="resolution"),
                    SourceSetting(label="V-Sync", value="On", canonical="vsync"),
                ],
            ),
            SourceProfile(
                name="25W • 1080p",
                tdp_watts=[25],
                settings=[
                    SourceSetting(label="FPS Limit", value="120", canonical="frame_rate_limit"),
                ],
            ),
        ],
    )
    records = evidence_records_from_source_game(sg, game_id="steam:1145360")
    assert len(records) == 2
    assert records[0].mode == MODE_MAX_BATTERY
    assert records[1].mode == MODE_MAX_PERFORMANCE
    for rec in records:
        assert rec.provenance == PROVENANCE_COMMUNITY_RECOMMENDED
        assert rec.outcome == OUTCOME_UNTESTED
        assert rec.hardware.processor_family_id == "amd_ryzen_z1_extreme"
        # Unknown device fields stay None (never guessed)
        assert rec.hardware.ram_gb is None
        assert rec.hardware.battery_wh is None
        assert rec.measured_results is None


def test_bundled_kb_loads_offline_and_matches_game_entries():
    path = bundled_kb_path()
    assert path.is_file()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert validate_kb_dict(raw) == []

    kb = KnowledgeBase.load()
    cp_entry = GameEntry(
        name="Cyberpunk 2077",
        launcher="steam",
        launch_method="uri",
        launch_target="steam://rungameid/1091500",
    )
    matched = kb.find_for_entry(cp_entry)
    assert matched is not None
    assert matched.game_id == "steam:1091500"
    assert matched.engine == "redengine4"
    assert len(kb.evidence_for_game("steam:1091500", mode=MODE_BALANCED)) >= 1
