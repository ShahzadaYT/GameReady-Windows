"""Tests for the multi-source optimisation discovery engine."""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path

from travelready.library import GameEntry
from travelready.optimiser.sources import (
    HIERARCHY_COMMUNITY_HANDHELD,
    HIERARCHY_GAME_PC,
    HIERARCHY_VERIFIED_DEVICE,
    discover_optimisation_sources,
    resolve_game_identity,
    titles_match_strict,
)
from travelready.optimiser.sources.adapters import (
    DeckVerifiedAdapter,
    GitHubCommunityAdapter,
    PCGamingWikiAdapter,
    RogAllyLifeAdapter,
    SteamCommunityAdapter,
    SteamDeckHQAdapter,
)
from travelready.optimiser.sources.aggregator import deduplicate_and_rank
from travelready.optimiser.sources.models import DiscoveredProfile


def test_strict_title_matching_prevents_sequel_contamination():
    assert titles_match_strict("Battlefield 6", "Battlefield 6")
    assert not titles_match_strict("Battlefield 6", "Battlefield 2042")
    assert not titles_match_strict("Battlefield 6", "Battlefield V")
    assert not titles_match_strict("Forza Horizon 5", "Forza Horizon 6")
    assert titles_match_strict("Cyberpunk 2077", "Cyberpunk 2077: Ultimate Edition")
    assert not titles_match_strict(
        "Cyberpunk 2077",
        "Cyberpunk 2077",
        query_appid="1091500",
        candidate_appid="999999",
    )


def test_resolve_game_identity_extracts_steam_appid_and_edition():
    entry = GameEntry(
        name="Cyberpunk 2077: Ultimate Edition",
        launcher="steam",
        launch_target="steam://rungameid/1091500",
    )
    resolved = resolve_game_identity(entry, online_steam_lookup=False)
    assert resolved.steam_appid == "1091500"
    assert resolved.base_title == "Cyberpunk 2077"
    assert "Ultimate" in resolved.edition


def test_resolve_game_identity_online_steam_lookup():
    def fake_fetcher(url: str, timeout: float):
        assert "storesearch" in url
        return {
            "items": [
                {"id": 1517290, "name": "Battlefield 2042"},
                {"id": 2807960, "name": "Battlefield 6"},
            ]
        }

    resolved = resolve_game_identity(
        "Battlefield 6",
        online_steam_lookup=True,
        fetcher=fake_fetcher,
    )
    assert resolved.steam_appid == "2807960"
    assert resolved.canonical_title == "Battlefield 6"


def test_deckverified_adapter_parses_reports():
    def fake_fetcher(url: str, timeout: float):
        assert "appid=1091500" in url
        return {
            "reports": [
                {
                    "id": 1,
                    "title": 'name="Cyberpunk 2077" appid="1091500"',
                    "html_url": "https://github.com/DeckSettings/game-reports-steamos/issues/403",
                    "updated_at": "2026-03-01T12:00:00Z",
                    "data": {
                        "summary": "40 FPS Balanced Handheld",
                        "device": "Steam Deck OLED",
                        "target_framerate": "40",
                        "tdp_limit": "15",
                        "display_resolution": "1280x800",
                        "game_graphics_settings": {
                            "Texture Quality": "Medium",
                            "FSR": "Quality",
                        },
                    },
                }
            ]
        }

    adapter = DeckVerifiedAdapter(fetcher=fake_fetcher)
    ident = resolve_game_identity(
        GameEntry(name="Cyberpunk 2077", launcher="steam", launch_target="steam://rungameid/1091500")
    )
    profiles, status = adapter.discover(ident)
    assert status.status == "found"
    assert len(profiles) == 1
    p = profiles[0]
    assert p.hierarchy_tier == HIERARCHY_COMMUNITY_HANDHELD
    assert p.target_fps == 40
    assert p.tdp_watts == 15
    assert p.in_game_settings["texture_quality"] == "Medium"
    assert p.in_game_settings["fsr_mode"] == "Quality"
    assert p.hardware_settings["tdp_watts"] == "15W"


def test_steamdeckhq_adapter_filters_wrong_sequels():
    def fake_fetcher(url: str, timeout: float):
        return [
            {
                "title": {"rendered": "Battlefield 2042"},
                "link": "https://steamdeckhq.com/game-reviews/battlefield-2042/",
                "modified_gmt": "2025-01-01T00:00:00",
                "acf": {
                    "steam_app_id": "1517290",
                    "steamos_settings": [
                        {"steamos_setting": {"device": "Steam Deck", "game_settings": "Textures: Low"}}
                    ],
                },
            },
            {
                "title": {"rendered": "Battlefield 6"},
                "link": "https://steamdeckhq.com/game-reviews/battlefield-6/",
                "modified_gmt": "2026-10-01T00:00:00",
                "acf": {
                    "steam_app_id": "2807960",
                    "last_revised_date": "2026-10-01",
                    "steamos_settings": [
                        {
                            "steamos_setting": {
                                "device": "Steam Deck",
                                "fps_cap": "45",
                                "fps_refresh_rate": 90,
                                "tdp_limit": "15",
                                "game_settings": "1280x800<br />Texture Quality: Medium<br />Shadows: Low",
                            }
                        }
                    ],
                },
            },
        ]

    adapter = SteamDeckHQAdapter(fetcher=fake_fetcher)
    ident = resolve_game_identity("Battlefield 6")
    profiles, status = adapter.discover(ident)
    assert status.status == "found"
    assert len(profiles) == 1
    assert profiles[0].matched_title == "Battlefield 6"
    assert profiles[0].in_game_settings["texture_quality"] == "Medium"
    assert profiles[0].in_game_settings["shadow_quality"] == "Low"


def test_pcgamingwiki_and_steam_community_adapters():
    def pcgw_fetcher(url: str, timeout: float):
        if "action=opensearch" in url:
            return ["Cyberpunk 2077", ["Cyberpunk 2077"], [""], ["https://www.pcgamingwiki.com/wiki/Cyberpunk_2077"]]
        return {
            "parse": {
                "title": "Cyberpunk 2077",
                "wikitext": {
                    "*": (
                        "{{Infobox game/row/engine|REDengine 4}}\n"
                        "|steam appid = 1091500\n"
                        "|upscaling = AMD FSR 2.1, Intel XeSS\n"
                        "|60 fps = true\n"
                    )
                },
            }
        }

    def steam_fetcher(url: str, timeout: float):
        return {
            "1091500": {
                "success": True,
                "data": {
                    "name": "Cyberpunk 2077",
                    "controller_support": "full",
                    "release_date": {"date": "Dec 9, 2020"},
                },
            }
        }

    ident = resolve_game_identity(
        GameEntry(name="Cyberpunk 2077", launcher="steam", launch_target="steam://rungameid/1091500")
    )
    pcgw_profs, pcgw_st = PCGamingWikiAdapter(fetcher=pcgw_fetcher).discover(ident)
    assert pcgw_st.status == "found"
    assert pcgw_profs[0].hierarchy_tier == HIERARCHY_GAME_PC
    # A feature list is not a tested setting.
    assert pcgw_profs[0].in_game_settings == {}

    sc_profs, sc_st = SteamCommunityAdapter(fetcher=steam_fetcher).discover(ident)
    assert sc_st.status == "found"
    assert "steamcommunity.com/app/1091500/guides" in sc_profs[0].source_url


def test_aggregator_graceful_failure_ranking_and_cache(tmp_path: Path):
    def failing_ral(url: str, timeout: float):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)

    def ok_sdhq(url: str, timeout: float):
        return [
            {
                "title": {"rendered": "Battlefield 6"},
                "link": "https://steamdeckhq.com/game-reviews/battlefield-6/",
                "acf": {
                    "steam_app_id": "",
                    "steamos_settings": [
                        {
                            "steamos_setting": {
                                "device": "Steam Deck",
                                "fps_cap": "40",
                                "tdp_limit": "15",
                                "game_settings": "Texture Quality: Medium",
                            }
                        }
                    ],
                },
            }
        ]

    def ok_pcgw(url: str, timeout: float):
        if "action=opensearch" in url:
            return ["Battlefield 6", ["Battlefield 6"], [""], ["https://www.pcgamingwiki.com/wiki/Battlefield_6"]]
        return {"parse": {"title": "Battlefield 6", "wikitext": {"*": "{{Infobox game/row/engine|Frostbite}}"}}}

    adapters = [
        RogAllyLifeAdapter(resolver=None, fetcher=failing_ral),
        SteamDeckHQAdapter(fetcher=ok_sdhq),
        PCGamingWikiAdapter(fetcher=ok_pcgw),
    ]
    ident = resolve_game_identity("Battlefield 6")
    report = discover_optimisation_sources(
        ident,
        device_family="rog_ally_x",
        adapters=adapters,
        cache_dir=tmp_path,
        use_cache=True,
    )
    assert len(report.profiles) == 2
    assert report.profiles[0].hierarchy_tier == HIERARCHY_COMMUNITY_HANDHELD
    assert report.profiles[1].hierarchy_tier == HIERARCHY_GAME_PC
    assert not report.has_exact_device_profile
    assert report.has_game_specific_profile
    assert any("ROG Ally Life" in lim for lim in report.limitations)
    assert len(report.to_evidence_records("bf6")) == 2

    # Second call hits disk cache even if adapters would fail
    cached_report = discover_optimisation_sources(
        ident,
        device_family="rog_ally_x",
        adapters=[],
        cache_dir=tmp_path,
        use_cache=True,
    )
    assert len(cached_report.profiles) == 2


def test_deduplication_prefers_richer_profile():
    p1 = DiscoveredProfile(
        source_id="deckverified",
        source_name="Deck Verified",
        source_url="https://example.com/1",
        hierarchy_tier=HIERARCHY_COMMUNITY_HANDHELD,
        confidence="medium",
        matched_title="Hades",
        device_label="Steam Deck",
        profile_label="60 FPS",
        in_game_settings={"resolution": "1280x800"},
    )
    p2 = DiscoveredProfile(
        source_id="deckverified",
        source_name="Deck Verified",
        source_url="https://example.com/1/",
        hierarchy_tier=HIERARCHY_COMMUNITY_HANDHELD,
        confidence="medium",
        matched_title="Hades",
        device_label="Steam Deck",
        profile_label="60 FPS",
        in_game_settings={"resolution": "1280x800", "vsync": "on"},
    )
    ranked = deduplicate_and_rank([p1, p2])
    assert len(ranked) == 1
    assert len(ranked[0].in_game_settings) == 2


def test_rog_ally_life_is_not_contacted_while_sync_is_off(monkeypatch):
    """The live search is a download from the site, so it needs permission."""
    from travelready.optimiser.sources import adapters
    from travelready.preferences import set_rogallylife_sync

    calls = []
    monkeypatch.setattr(adapters.urllib.request, "urlopen",
                        lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(OSError("x")))
    identity = resolve_game_identity("Hades", online_steam_lookup=False)

    _, status = RogAllyLifeAdapter(resolver=None).discover(identity)
    assert calls == []
    assert status.status == "skipped"

    set_rogallylife_sync(True, note="test")
    RogAllyLifeAdapter(resolver=None).discover(identity)
    assert len(calls) == 1
