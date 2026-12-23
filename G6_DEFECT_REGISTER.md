# TravelReady — G6 Defect Register

**Date:** 2026-11-13  
**Baseline:** `D:\AI\GameReady-Windows` (`feature/gaming-gui-redesign` @ `5ad19f237a893ef296519915d3af95e2768c1f44`)  
**Policy:** Audit pass only. No broad fixes applied; only `G6.1-D1` (unit fallback bug) was fixed earlier in G6.1. All items below await review/approval before implementation.

---

## Summary by Priority

| Priority | Count | IDs |
|---|---|---|
| **P0** | 0 | None observed |
| **P1** | 4 | `DEF-001`, `DEF-002`, `DEF-003`, `DEF-004` |
| **P2** | 5 | `DEF-005`, `DEF-006`, `DEF-007`, `DEF-008`, `DEF-009` |
| **P3** | 5 | `DEF-010`, `DEF-011`, `DEF-012`, `DEF-013`, `DEF-014` |
| **P4** | 2 | `DEF-015`, `DEF-016` |

---

## P1 — Core Functionality Broken

### `DEF-001` — GUI is completely disconnected from G1–G5 backend (Hardware, KB, Recommender, Benchmarks)
- **Page / Workflow:** Main GUI (`Details & Telemetry`, `Game settings`, `Optimisation` workspace).
- **Reproduce:** Launch TravelReady GUI, select `Cyberpunk 2077`, open `Details & Telemetry` (`02_details_tab.png`) or `Optimisation` (`12_optimisation_workspace.png`).
- **Expected:** GUI displays G1 `detect_device_context()` hardware (`Desktop PC (NVIDIA GeForce RTX 4080 SUPER)`), G2–G4 `recommend_for_mode()` recommendations, and G5 benchmark capability/runs.
- **Actual:** `gui_app.py` has zero references to `hardware` or `benchmark`; shows legacy `"Host is Generic PC"` and `Target: rog_ally_x` from `rogallylife`.
- **Source:** `src/travelready/gui_app.py`.
- **Suggested Fix:** Wire G1 `detect_device_context()`, G2 `KnowledgeBase`, G4 `recommend_for_mode()`, and a read-only G5 benchmark panel into `gui_app.py`.
- **Prevents Acceptance:** Yes (for G6 GUI acceptance).

### `DEF-002` — Table view `Game settings` tab stays stuck on `NO PROFILE` when switching views
- **Page / Workflow:** Table View -> `Game settings` tab (`11_table_game_settings.png`).
- **Reproduce:** Select `Cyberpunk 2077` in Card view -> click `View: [Table]` -> select `Game settings` tab on right pane.
- **Expected:** `Game settings` tab shows `Cyberpunk 2077` profile & 5 settings (matching `12_optimisation_workspace.png`).
- **Actual:** Right pane stays on `"Select a game to inspect optimisation"` / `NO PROFILE`.
- **Source:** `src/travelready/gui_app.py` (view toggle / `_on_select` sync to `opt_view`).
- **Suggested Fix:** Sync current selection to `opt_view` when toggling to Table view or switching to the `Game settings` tab.
- **Prevents Acceptance:** Yes.

### `DEF-003` — `auto_scan()` selects wrong executables (`scc.exe` for Cyberpunk 2077, `vconsole2.exe` for CS2)
- **Page / Workflow:** Game Discovery (`discovery.py`).
- **Reproduce:** Run `auto_scan()` on desktop with GOG Cyberpunk 2077 and Steam Counter-Strike 2 installed.
- **Expected:** `D:\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe` and `...\win64\cs2.exe` (both verified present on disk).
- **Actual:** Selected `D:\Cyberpunk 2077\tools\redmod\bin\scc.exe` and `...\win64\vconsole2.exe`.
- **Source:** `src/travelready/discovery.py` (`largest_game_exe` / `discover_steam` / `discover_gog`).
- **Suggested Fix:** Deprioritise tool/console executables (`scc.exe`, `vconsole2.exe`) and prefer matching game-named/root-bin executables.
- **Prevents Acceptance:** Yes (breaks process ownership and smoke tests).

### `DEF-004` — Xbox discovery classifies `HP` and `HP Smart` UWP apps as `GAME`
- **Page / Workflow:** Game Discovery & Library (`01_main_launch.png`, `Xbox (6)` tab).
- **Reproduce:** Launch GUI or run `auto_scan()` on a PC with `AD2F1837.myHP_*` / `AD2F1837.HPPrinterControl_*` installed.
- **Expected:** Printer/OEM companion utilities excluded (`UTILITY` / `EXCLUDED`), not shown as Xbox games.
- **Actual:** Both classified `GAME` (`"verified Store/Xbox game package ..."`).
- **Source:** `src/travelready/discovery.py` (`xbox_app_is_game`) / `src/travelready/classification.py`.
- **Suggested Fix:** Filter OEM utility PFNs/names (`HP`, `HP Smart`, `AD2F1837.*`) in `xbox_app_is_game` / classification rules.
- **Prevents Acceptance:** Yes.

---

## P2 — Important Feature Incomplete or Unreliable

### `DEF-005` — No default Windows backend for `GpuUtilisationCollector`
- **Page / Workflow:** Benchmark Collectors (`collectors.py`).
- **Expected:** Live GPU utilisation % on RTX 4080 SUPER.
- **Actual:** `gpu_reader=None` -> `UNAVAILABLE` (`"GPU performance counter backend not configured/available."`).
- **Suggested Fix:** Implement G6.2 PDH/DXGI GPU Engine counter reader with safe `UNAVAILABLE` fallback.

### `DEF-006` — No default Windows backend for `FrameTimeCollector`
- **Page / Workflow:** Benchmark Collectors (`collectors.py`).
- **Expected:** Real FPS / frame-time percentiles when PresentMon/ETW or log source is configured.
- **Actual:** `frame_time_provider=None` -> `UNAVAILABLE`.
- **Suggested Fix:** Implement G6.2 PresentMon/ETW/benchmark-log backend.

### `DEF-007` — No default Windows backend for `TemperaturePowerCollector`
- **Page / Workflow:** Benchmark Collectors (`collectors.py`).
- **Expected:** Package power (W) and temperature (C) where unprivileged sensors exist.
- **Actual:** `sensor_reader=None` -> `UNAVAILABLE`.
- **Suggested Fix:** Investigate unprivileged WMI/NVML/ADL sensor options in G6.2; retain `UNAVAILABLE` when elevation is required.

### `DEF-008` — GUI `games.json` loses game version metadata (`0/29` vs `27/29` in `auto_scan()`)
- **Page / Workflow:** Library persistence (`library.py` / `gui_app.py`).
- **Reproduce:** Compare `auto_scan()` (`27/29` `steam_buildid` versions) vs loaded GUI `identities` (`0/29` versions).
- **Suggested Fix:** Persist/restore `version` and `version_source` in `games.json` (or populate on load).

### `DEF-009` — Duplicate DLC/mod/legacy cards in library (`REDmod`, `Phantom Liberty`, `WINGS OF THEVE`, `CS:GO`)
- **Page / Workflow:** Card/Table Library (`01_main_launch.png`).
- **Actual:** `Cyberpunk 2077`, `Cyberpunk 2077 REDmod`, and `Cyberpunk 2077: Phantom Liberty` appear as 3 separate games; `CS2` and `CS:GO` appear as 2.
- **Suggested Fix:** Group DLC/mod tools under parent installation or classify `REDmod` as tool/DLC.

---

## P3 — UI Defect or Usability Problem

### `DEF-010` — White-on-white Spinbox text in `Settings` dialog
- **Page / Workflow:** `Settings` dialog (`13_settings_dialog.png`).
- **Actual:** Spinbox values (`7`, `10`) are white text on a white background, nearly invisible.
- **Source:** `src/travelready/gui_app.py` (`_build_style` / Settings dialog).
- **Suggested Fix:** Style `tk.Spinbox` / `ttk.Spinbox` `background`/`foreground` to match the dark theme.

### `DEF-011` — `Tools -> Launchers` dialog wraps columns and leaves `"Installed on this machine:"` empty
- **Page / Workflow:** `Tools -> Launchers` (`06_launchers_dialog.png`).
- **Actual:** `Offline` column wraps onto a second line; `"Installed on this machine:"` has nothing below it.
- **Suggested Fix:** Widen dialog / format fixed-width columns cleanly and populate installed launchers list.

### `DEF-012` — Clipped columns in Table view and `Classification & Exclusions` dialog
- **Page / Workflow:** Table view (`10_table_view.png`), Classification dialog (`09_classification_dialog.png`).
- **Actual:** Headers/values (`Launche...`, `Travel readin...`, `VERIFIED_GAM...`) are truncated even at 1921px width.
- **Suggested Fix:** Rebalance `Treeview` column widths / `minwidth` and enable horizontal scrolling.

### `DEF-013` — `Tools -> Trip report` shows `"Games: 0"` despite 29 discovered games
- **Page / Workflow:** `Tools -> Trip report` (`08_trip_report_dialog.png`).
- **Suggested Fix:** Clarify `"Selected / Tested Games: 0 (Library: 29)"` or include library summary.

### `DEF-014` — Footer & Diagnostics wording mismatch (`Loaded 135 games`, `CONTROLLER (DESKTOP MODE)`, `Smoke Test (15s)` vs `10s`)
- **Page / Workflow:** Footer & Diagnostics (`01_main_launch.png`, `10_table_view.png`, `13_settings_dialog.png`).
- **Actual:** Footer says `Loaded 135 games` (106 are non-games) and `CONTROLLER (DESKTOP MODE)` with no controller; footer button says `Smoke Test (15s)` while Settings defaults to `10s`.
- **Suggested Fix:** Sync button label with `settings.smoke_test_duration`, report `29 games (106 utilities hidden)`, and detect controller presence before showing controller mode.

---

## P4 — Cosmetic Improvement

### `DEF-015` — Blank `[PASS] Installed:` value in Details drawer
- **Page / Workflow:** Bottom drawer (`02_details_tab.png`).
- **Actual:** Line reads `[PASS] Installed:` with nothing after the colon.

### `DEF-016` — 9 duplicate `Microsoft Remote Display Adapter` entries in `DeviceContext.gpus`
- **Page / Workflow:** `hardware.py` (`_win_read_gpu_adapters()`).
- **Actual:** Enumerates 9 identical virtual/RDP display adapters alongside RTX 4080 SUPER and Radeon iGPU.
