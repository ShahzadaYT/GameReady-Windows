# TravelReady — G6.3 P1 Defect Remediation Report

**Repository:** `D:\AI\GameReady-Windows`  
**Branch:** `feature/gaming-gui-redesign`  
**Baseline HEAD:** `5ad19f237a893ef296519915d3af95e2768c1f44`  
**Scope:** P1.1 (Game discovery & executable selection), P1.2 (Table view `Game settings` sync), P1.3 (G1–G5 GUI integration **plan only**).

---

## 1. Changed Files

| File | Change |
|---|---|
| `src/travelready/discovery.py` | **P1.1:** Added `import json`; added `vconsole2?` to `_EXE_BLACKLIST`; added `"ad2f1837"`, `"myhp"`, `"hpprintercontrol"`, `"hpsmart"` to `_XBOX_SKIP`; added `_TOOL_SUBDIR_TOKENS` & `_is_tool_subdir()` deprioritisation in `largest_game_exe()`; added `_gog_manifest_exe_and_version()` & dedicated `discover_gog()` reading authoritative `goggame-*.info` `playTasks` (`category == "game"`) and `buildId`. |
| `src/travelready/gui_app.py` | **P1.2:** Extracted `_sync_optimisation_for_selection(self, *, reload_store: bool = False) -> bool` using read-only `opt_diff.plan_for_game()` and wired it into `_on_select()`, `_on_review_settings()`, and both branches of `_toggle_view_mode()`. |
| `tests/test_discovery_p1_remediation.py` | **P1.1 tests:** Added 3 regression tests covering GOG `Cyberpunk 2077` vs `scc.exe`, Steam `Counter-Strike 2` (`cs2.exe`) vs `vconsole2.exe` / legacy app, and HP / HP Smart UWP exclusion with `ManualClassificationStore` override preservation. |
| `tests/test_handheld_gui_redesign.py` | **P1.2 test:** Added `test_table_view_syncs_optimisation_across_repeated_toggles`. |
| `G6_3_P1_REMEDIATION_REPORT.md` | This remediation report and P1.3 technical integration plan. |

---

## 2. Root Causes & Before/After Behaviour

### P1.1 — Game Discovery and Executable Selection (`DEF-003`, `DEF-004`)

1. **Cyberpunk 2077 (`scc.exe` vs `Cyberpunk2077.exe`):**
   - **Root cause:** `discover_gog()` previously relied on generic `_registry_launcher_discoverer()` + largest-exe fallback without parsing GOG's authoritative `goggame-*.info` manifest (`playTasks` / `buildId`), allowing helper/tool executables (`scc.exe` in REDmod/modkit paths) to win.
   - **After:** `_gog_manifest_exe_and_version()` reads `goggame-*.info`, selects the `playTasks` entry with `category == "game"` and `buildId` (`gog_buildid`), and fails closed (`""`) when `playTasks` is empty (e.g. `REDmod`, `Phantom Liberty`). `largest_game_exe()` also deprioritises `_TOOL_SUBDIR_TOKENS` (`\tools\`, `\redmod\`, `\modkit\`, `\sdk\`, `\legacy\`).
   - **Live verification (`auto_scan(['gog'])`):** `Cyberpunk 2077` -> `D:\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe` (`60152385347545148`, `gog_buildid`); `Phantom Liberty` -> `""`; `REDmod` -> `""`.

2. **Counter-Strike 2 (`vconsole2.exe` vs `cs2.exe`):**
   - **Root cause:** `vconsole2.exe` (Source 2 console tool) was missing from `_EXE_BLACKLIST`.
   - **After:** Added `vconsole2?` to `_EXE_BLACKLIST` and deprioritised tool/legacy subdirectories in `largest_game_exe()`.
   - **Live verification (`auto_scan(['steam', 'xbox'])`):** `Counter-Strike 2` -> `cs2.exe`.

3. **HP / HP Smart UWP apps classified as Xbox games:**
   - **Root cause:** Store package filter `_XBOX_SKIP` did not exclude HP OEM / printer utility Store packages (`AD2F1837.myHP_v10z8vjag6ke6`, `AD2F1837.HPPrinterControl_v10z8vjag6ke6`).
   - **After:** Added `"ad2f1837"`, `"myhp"`, `"hpprintercontrol"`, `"hpsmart"` to `_XBOX_SKIP` while keeping `ManualClassificationStore` overrides intact in `classify_entry(entry, manual_store=...)`.
   - **Live verification (`auto_scan(['steam', 'xbox'])` & GUI):** `hp_in_xbox` -> `[]`; `xbox_games` -> `["Beast of Reincarnation", "Forza Horizon 6", "Forza Motorsport", "Mistfall Hunter"]`. GUI top bar updated to `All 27` and `Xbox 4`.

### P1.2 — Table View `Game settings` Sync (`DEF-002`)

- **Root cause:** `_toggle_view_mode()` switched between Card Grid and Table view without re-synchronising the right-hand `desktop_opt_view` / `handheld_opt_view` (`OptimisationView`) for the active selection, leaving `Game settings` stuck on `NO PROFILE` when entering Table view.
- **After:** Extracted `_sync_optimisation_for_selection(self, *, reload_store: bool = False) -> bool` and invoked it from `_on_select()`, `_on_review_settings()`, and both branches of `_toggle_view_mode()`.
- **Screenshot evidence:** `C:\Users\SHAHZ\.gemini\antigravity\brain\93453469-14f6-41d6-b4e8-4b0d7d51f650\scratch\screenshots\11_table_game_settings.png` — shows `All 27`, `Xbox 4`, Table view with `Cyberpunk 2077` selected, and `Game settings` populated with `Cyberpunk 2077`, `ROG ALLY LIFE · AVAILABLE`, `TDP / Power: 25`, `FPS Target: 60`, `Resolution: 1920x1080`, `Upscaling / FG: Quality`, `3. GRAPHICS (VERIFIED VS ADVISORY)`, and `4. SETTINGS MANAGEMENT & ROLLBACK`.

---

## 3. P1.3 — G1–G5 GUI Technical Integration Plan (`DEF-001` — Plan Only)

### Current Gap in `gui_app.py` & `vault_widgets.py`
- `gui_app.py` has **0 imports** of `travelready.hardware` (G1), `travelready.optimiser.kb` (G2), `travelready.optimiser.recommender` (G4), or `travelready.benchmark` (G5).
- Lines 137–139 call legacy `environment.detect_device_model(environment.current(check_network=False))`, yielding `detected_device_id = "unknown"` (`"Host is Generic PC"` at lines 1557–1558).
- Optimisation panels (`desktop_opt_view`, `handheld_opt_view` — `vault_widgets.OptimisationView`) only consume `opt_profiles.ProfileStore` + `rogallylife.bridge.SourceResolver` targeting `rog_ally_x` with legacy mode names (`"performance"`, `"balanced"`, `"battery"`).

### Component Mapping: Extend vs Replace

| Layer | Existing GUI Symbol | Action | G1–G5 Backend Source |
|---|---|---|---|
| Host identity & banner | `gui_app.detected_device_id` / `detected_device_label` (`environment.detect_device_model`) | **Replace** primary detection with G1 `DeviceContext` (keep `environment.current()` only for Windows/network availability checks) | `travelready.hardware.detect_device_context()` -> `DeviceContext` (`device_id`, `display_name`, `cpu_model`, `ram_mb`, `vram_mb`, `power_state`) |
| Knowledge Base | `opt_profiles.ProfileStore` + `rogallylife.bridge.SourceResolver` | **Extend** (keep ROG Ally Life as `COMMUNITY_RECOMMENDED` / advisory source; layer G2 KB on top) | `travelready.optimiser.kb.KnowledgeBase.load()` (bundled + `data_subdir("kb") / "local_verified.json"`) |
| Config inspection | `opt_diff.plan_for_game()` | **Extend** with G3 catalog config inspection so UI shows actual parsed game settings vs recommended values | `travelready.optimiser.inspector.inspect_catalog_game(entry, catalog_entry)` |
| Recommendations & modes | `OptimisationView.render_plan()` | **Extend** to accept a G4 `RecommendationSet` alongside or wrapped in the existing plan model; map UI mode selector to G4 modes (`max_performance`, `balanced`, `max_battery`) and render provenance badges (`VERIFIED`, `BENCHMARK_BACKED`, `COMMUNITY_RECOMMENDED`, `ESTIMATED`, `UNAVAILABLE`) | `travelready.optimiser.recommender.recommend_for_mode(identity, catalog_entry, device_ctx, kb, mode=..., inspection=...)` |
| Device-aware ROG Ally Life | `dev_adv` advisory logic (`gui_app.py` L1556–1560) | **Replace** `"unknown"` / `"Generic PC"` fallback with `DeviceContext.device_id` comparison; mark `rog_ally_x` profiles as **cross-device advisory** on non-Ally hosts (`desktop_nvidia`, etc.) and disable blind auto-apply | `DeviceContext.device_id` vs `EvidenceRecord` / profile `device` |
| Benchmarks & evidence | Not present in GUI | **Extend** `HeroInspectionBay` / `Game settings` (or add a read-only Benchmark & Evidence drawer/tab) using G5 APIs; **never** auto-promote to `VERIFIED` | `travelready.benchmark` (`BenchmarkStore`, `BenchmarkRunner`, `CollectorSuite`, `aggregate_runs`, `validate_runs_and_aggregation`, `refinement.assess_refinement`) |

### Incremental Implementation Sequence (Pending Approval)
1. **Step 1 — G1 Host Context Wiring:** Initialize `self.device_ctx = hardware.detect_device_context()` in `gui_app.py`, populate `detected_device_id` / `detected_device_label` from `device_ctx`, and replace `"Host is Generic PC"` in `HeroInspectionBay` and `OptimisationView`.
2. **Step 2 — G2/G3/G4 Read-Only Recommendation Rendering:** Load `KnowledgeBase.load()` once (cached/refreshable), call `inspect_catalog_game()` + `recommend_for_mode()` in `_sync_optimisation_for_selection()`, and display provenance tiers (`VERIFIED` .. `UNAVAILABLE`) plus explicit cross-device advisory warnings when `rog_ally_x` profiles are viewed on `desktop_nvidia`.
3. **Step 3 — G5 Benchmark Status & Manual Promotion Gate:** Surface `BenchmarkStore` run/candidate/validation status per `(game, mode, device_id)` in the UI with explicit user-triggered validation/promotion actions (preserving G5.7 store-authoritative promotion guards).

---

## 4. Verification Test Results (Post-Final Edit)

1. **Targeted P1 + G1–G5 + Packaging Suite:**
   - Command: `uv --directory D:\AI\GameReady-Windows run pytest -v tests/test_discovery_p1_remediation.py tests/test_classification.py tests/test_discovery_classification_stage_d.py tests/test_xbox_discovery_performance.py tests/test_handheld_gui_redesign.py tests/test_hardware_detection_g1.py tests/test_knowledge_base_g2.py tests/test_config_adapters_g3.py tests/test_recommender_g4.py tests/test_benchmark_g5.py tests/test_benchmark_stats_g5.py tests/test_benchmark_runner_g5.py tests/test_benchmark_validator_g5.py tests/test_benchmark_refinement_g5.py tests/test_packaging.py`
   - Result: **192 passed, 1 skipped, 1 deselected in 12.57s** (`test_game_card_grid_dpi_normalized_columns` skipped: `no display: invalid command name "tcl_findLibrary"`).

2. **Full Non-Hardware Suite:**
   - Command: `uv --directory D:\AI\GameReady-Windows run pytest -q -m "not hardware"`
   - Result: **1094 passed, 1 skipped, 11 deselected in 71.91s** (`tests\test_command_vault_remediation.py:191` skipped: `no display: invalid command name "tcl_findLibrary"`).

---

## 5. Remaining Open Issues (Outside G6.3 P1.1/P1.2 Scope)

From `G6_DEFECT_REGISTER.md`:
- **P1 (Planned only):** `DEF-001` — G1–G5 GUI integration (implementation awaiting approval of Section 3).
- **P2:** `DEF-005` (`GpuUtilisationCollector` Windows backend), `DEF-006` (`FrameTimeCollector` Windows backend), `DEF-007` (`TemperaturePowerCollector` Windows backend), `DEF-008` (GUI `games.json` version metadata loss), `DEF-009` (duplicate DLC/mod/legacy cards such as `REDmod`, `Phantom Liberty`, `WINGS OF THEVE`, `CS:GO`).
- **P3:** `DEF-010` (Spinbox text contrast), `DEF-011` (`Tools -> Launchers` dialog), `DEF-012` (clipped Table / Classification columns), `DEF-013` (`Tools -> Trip report` `"Games: 0"`), `DEF-014` (footer & diagnostics wording mismatch).
- **P4:** `DEF-015` (blank `[PASS] Installed:` in Details drawer), `DEF-016` (duplicate `Microsoft Remote Display Adapter` entries in `DeviceContext.gpus`).

---

## 6. Working-Tree Preservation Confirmation

- Confirmed via `git -C D:\AI\GameReady-Windows status --short`: all pre-existing uncommitted files and untracked G1–G6 modules/tests/reports remain intact. No `git reset`, `git clean`, commit, push, tag, or release was performed.
