# TravelReady — Audit 1: Initial Design & Overhaul Architecture

**Date:** 2026-11-17  
**Baseline:** TravelReady `0.5.0` (`D:\AI\GameReady-Windows`, `1109 passed, 11 deselected` non-hardware tests)  
**Policy:** Audit 1 of 3 (Initial Design). Followed immediately by implementation.

---

## 1. Existing Product Assessment

### Working Subsystems (Preserved)
- **Launcher Discovery & Grouping** (`discovery.py`, `launchers.py`, `identity.py`, `classification.py`): Discovers Steam, Epic, EA, Ubisoft, Xbox/Game Pass, GOG, Battle.net, shortcuts, and custom folders; groups installations into `GameIdentity`.
- **Launch Verification & Travel Readiness** (`launch_tester.py`, `preparation.py`, `prepare_run.py`, `readiness.py`): Multi-signal process verification, guarded process termination (`processes.py`), resumable `Prepare-for-Travel` runs.
- **Hardware Detection (G1)** (`hardware.py`): Detects host CPU/GPU/RAM/UMA/display/battery and classifies processor/device family with explicit `UNKNOWN` honesty.
- **Knowledge Base, Config Inspector, Recommender, Safe Transaction (G2–G4)** (`optimiser/kb.py`, `inspector.py`, `recommender.py`, `schemas.py`, `transaction.py`, `safety.py`):
  - `transaction.py` enforces pre-write hash/process checks, verified backups, atomic writes, read-back verification, and automatic rollback.
  - `safety.py` enforces extension whitelist, anti-cheat/DRM blacklist, and zero `force` bypasses.
- **Offline Artwork** (`artwork.py`): Exact-ID cover art extraction from Steam, Xbox, Epic, and executable icons.

### Key Limitations & Defects Identified
1. **Single-Source Optimisation Bottleneck:** Only `rogallylife` is wired as an online source. Live probes show `rogallylife.com` returns `HTTP 403` to automated clients, leaving most games with `NO PROFILE` and no fallback discovery.
2. **Game Identity & Edition Isolation:** No dedicated resolver to disambiguate titles/editions/sequels (e.g., *Battlefield 6* vs *Battlefield 2042*) across Steam AppIDs and non-Steam launchers before querying external sources.
3. **Crowded Monolithic GUI & Disabled Safe Apply:** `gui_app.py` (133 KB) + `vault_widgets.py` (65 KB) mix everything into a dense technical layout, and `OptimisationView` currently leaves `Apply` and `Restore` disabled (`Read-Only`).
4. **Open Discovery Defects (`G6_DEFECT_REGISTER.md`):**
   - `DEF-003`: `auto_scan()` picks tool/console exes (`scc.exe`, `vconsole2.exe`) over game exes.
   - `DEF-004`: Xbox discovery classifies OEM utilities (`HP`, `HP Smart`) as `GAME`.
   - `DEF-008`: `games.json` drops `version` / `version_source` across reload.
   - `DEF-009`: DLC/mod tools (`REDmod`, `Phantom Liberty`) appear as duplicate game cards.

---

## 2. Live Source Research (Verified 2026-11-17)

Probed from this environment with Python `urllib.request` (zero external dependencies, no API keys):
- **PCGamingWiki Cargo API** (`https://www.pcgamingwiki.com/w/api.php`) — `HTTP 200`: Queries by `Steam_AppID` or title; provides engine, config locations, FPS/upscaling/display metadata.
- **DeckSettings / Deck Verified API** (`https://deckverified.games/deck-verified/api/v1/game_details?appid=<id>`) — `HTTP 200`: Structured JSON reports with target framerate, TDP, display & graphics settings, and GitHub issue provenance.
- **SteamDeckHQ WordPress REST API** (`https://steamdeckhq.com/wp-json/wp/v2/game-reviews?search=<title>`) — `HTTP 200`: Structured `acf` fields (`steam_app_id`, `steamos_settings`, `other_settings`, `last_revised_date`).
- **Steam Store Search & AppDetails** (`https://store.steampowered.com/api/storesearch/` & `appdetails`) — `HTTP 200`: Canonical title, exact AppID resolution, and Steam Community Guides link/lookup.
- **GitHub Community Repos** (`https://api.github.com/search/repositories` / `DeckSettings/game-reports-steamos`) — `HTTP 200`: Open-source handheld config repositories.
- **ROG Ally Life** (`https://rogallylife.com/wp-json/wp/v2/posts`) — `HTTP 403` (Cloudflare); retained as local cache + optional live adapter when accessible.

---

## 3. Target Architecture

### A. Multi-Source Optimisation Discovery (`src/travelready/optimiser/sources/`)
- `identity_resolver.py`: Resolves `GameIdentity` -> `ResolvedGameIdentity` (canonical title, Steam AppID via local manifest or Steam Store API, edition/sequel tokens, strict title-match guard to prevent cross-title contamination).
- `models.py`: Common internal model (`DiscoveredProfile`, `SourceCheckStatus`, `DiscoveryReport`) with strict hierarchy tiers:
  1. `VERIFIED` (exact game + exact device)
  2. `COMMUNITY_HANDHELD` (exact game + similar handheld hardware)
  3. `GAME_PC_RECOMMENDATION` (game-specific PC guidance: PCGamingWiki / Steam)
  4. `GENERAL_HARDWARE_GUIDANCE` (analytical Battery / Balanced / Performance fallback)
- `adapters.py`: Independent, fault-isolated adapters (`RogAllyLifeAdapter`, `DeckVerifiedAdapter`, `SteamDeckHQAdapter`, `PCGamingWikiAdapter`, `SteamCommunityAdapter`, `GitHubCommunityAdapter`) with per-source timeouts, TTL disk cache, and graceful failure.
- `aggregator.py`: Runs discovery across enabled adapters, deduplicates by source URL/content, ranks by hierarchy & freshness, converts into G2 `EvidenceRecord`s for G4 `recommend_for_mode()`, and records every source checked + any limitations.

### B. 5-Section Modern Handheld GUI (`src/travelready/ui/`)
Modular UI package wired into `TravelReadyGUI` (`gui_app.py`):
1. **Home / Dashboard**: Overall readiness meter, games needing attention, detected device card, recent activity, quick actions.
2. **Game Library**: Cover-art cards + table view, launcher filters, search/sort, clear readiness & optimisation badges.
3. **Game Optimisation**: Game hero, Multi-Source Discovery status & provenance, **Battery / Balanced / Performance** tabs, separated **In-Game Settings** vs **Handheld Hardware Settings**, and **Preview Diff -> Confirm -> Apply -> Verify -> Rollback** backed by `transaction.py`.
4. **Travel Preparation**: Selected travel games, readiness checklist, outstanding actions, storage/battery guidance, resumable Prepare-for-Travel runner.
5. **Settings**: Detected hardware, launcher integrations, optimisation sources & cache, backup/rollback manager, appearance & navigation.
