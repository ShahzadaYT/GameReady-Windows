# TravelReady — G6 GUI Acceptance Matrix

**Date:** 2026-11-13  
**Tested Build:** `feature/gaming-gui-redesign` @ `5ad19f237a893ef296519915d3af95e2768c1f44` (`TravelReady 0.5.0`)  
**Evidence Basis:** Live Tkinter GUI execution on Windows 11 desktop + `PrintWindow` screenshots (`01`–`13`).

| # | Page / Tab / Dialog / Control | Classification | Observed Behaviour | Evidence |
|---|---|---|---|---|
| 1 | **App Launch (`launch_gui`)** | `WORKING` | Launches in `2.28–2.46 s`, DPI-aware, dark theme, `0` exceptions | `01_main_launch.png` |
| 2 | **Window Sizing & Resize** | `WORKING` | Cleanly resizes across `1024x700`, `1280x800`, `1600x920`, `1921x1081` | `gui_audit.py` |
| 3 | **Top Launcher Nav Tabs** | `WORKING` | Filters `All (29)`, `Xbox (6)`, `EA (1)`, `Steam (19)`, `GOG (3)`, empty tabs (`Ubisoft`, `Epic`, `Battle.net`, `Other`) | `01_main_launch.png` |
| 4 | **Search & Selection Bar** | `WORKING` | Search box, `Show`, `Sort`, `All`/`None`/`Invert`/`Not ready` work without error | `gui_audit.py` |
| 5 | **Game Cards Grid (Card View)** | `PARTIALLY_WORKING` | Cards, artwork, status badges render cleanly; however includes `HP` & `HP Smart` as Xbox games and duplicate DLC/REDmod/CSGO entries | `01_main_launch.png` |
| 6 | **Bottom Drawer (`Details & Telemetry`)** | `PARTIALLY_WORKING` | Opens/closes cleanly, shows verification checks & ROG Ally Life summary; `[PASS] Installed:` has blank value after colon; ignores G1 hardware label (`Host is Generic PC`) | `02_details_tab.png` |
| 7 | **Table View (`View: [Table]`)** | `PARTIALLY_WORKING` | Lists all 29 games; columns `Launcher`, `Travel readiness`, `Can verify`, `Settings`, `Last checked` are clipped even at 1921px width | `10_table_view.png` |
| 8 | **Right Pane — `Details` Tab (Table View)** | `WORKING` | Displays selected game details when row selected in Table view | `gui_audit.py` |
| 9 | **Right Pane — `Game settings` Tab (Table View)** | `BROKEN` | Remains stuck on `"Select a game to inspect optimisation"` / `NO PROFILE` when switching to Table view with `Cyberpunk 2077` already selected | `11_table_game_settings.png` |
| 10 | **Right Pane — `Find in ROG Ally Life` Tab** | `NOT_TESTABLE` (Live) / `WORKING` (UI) | Tab switches cleanly; live web sync not triggered to avoid modifying local profile cache | `gui_audit.py` |
| 11 | **Right Pane — `Diagnostics` Tab** | `PARTIALLY_WORKING` | `Copy log`, `Open data folder`, `Save log...`, `Clear` present; log prints `"Loaded 135 games."` immediately after `"106 entries are not games"` | `10_table_view.png` |
| 12 | **Optimisation Workspace (`Optimisation` button)** | `PARTIALLY_WORKING` | Renders `Cyberpunk 2077` ROG Ally Life profile (`TDP: 25`, `FPS: 60`, `1920x1080`, `Quality`), 5 settings, and inspection summary; disconnected from G1–G4 (`Target: rog_ally_x` instead of G1 hardware/recommender) | `12_optimisation_workspace.png` |
| 13 | **Optimisation Mode Switch (`Performance`/`Balanced`/`Battery`)** | `PARTIALLY_WORKING` | Modes switch in UI (`Operating mode set to ...` logged); ROG Ally Life view does not integrate G4 3-mode policy differentiation | `10_table_view.png`, `12_optimisation_workspace.png` |
| 14 | **Settings Dialog (`Settings` / `Ctrl+S`)** | `PARTIALLY_WORKING` | Controls & checkboxes work; Spinbox inputs (`7`, `10`) render **white text on white background** (unreadable); footer says `Smoke Test (15s)` while Settings defaults to `10s` | `13_settings_dialog.png` |
| 15 | **Tools -> `Launchers` Dialog** | `PARTIALLY_WORKING` | Capability matrix renders, but columns wrap awkwardly (`Offline` wraps to next line) and `"Installed on this machine:"` section is empty | `06_launchers_dialog.png` |
| 16 | **Tools -> `Test history` Dialog** | `WORKING` | Opens cleanly with `Game | When | Status | Outcome` table (empty as no games have been smoke-tested) | `07_history_dialog.png` |
| 17 | **Tools -> `Trip report` Dialog** | `MISLEADING_UI` | Displays `"Games: 0"` despite 29 discovered games in library | `08_trip_report_dialog.png` |
| 18 | **Tools -> `Classification & Exclusions` Dialog** | `PARTIALLY_WORKING` | Shows 135 entries + radio filters; columns `Launcher`, `Classification`, `Reason` are clipped | `09_classification_dialog.png` |
| 19 | **Footer Status Bar** | `MISLEADING_UI` | Displays `CONTROLLER (DESKTOP MODE)` even with no controller connected and `Loaded 135 games.` when only 29 are games | `01_main_launch.png` |
| 20 | **Benchmarking / Hardware UI** | `NOT_IMPLEMENTED` | No GUI tab, panel, or button exists for G1 hardware summary or G5 benchmark execution/results | `rg` on `gui_app.py` |
| 21 | **Apply Safe / Restore / Smoke Test** | `NOT_TESTED` | Intentionally skipped per audit stop conditions (no game launches or config writes) | Stop conditions |
| 22 | **Application Shutdown (`_on_close`)** | `WORKING` | Closes cleanly with exit code `0` and no dangling dialogs | `gui_audit.py` |
