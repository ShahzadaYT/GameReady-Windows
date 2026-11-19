# TravelReady — G6 Desktop Reality Test Report

**Date:** 2026-11-13  
**Repository:** `D:\AI\GameReady-Windows`  
**Branch:** `feature/gaming-gui-redesign`  
**HEAD:** `5ad19f237a893ef296519915d3af95e2768c1f44`  
**Audit Scope:** Real-world desktop launch, full GUI walkthrough, hardware detection, game/version/launcher discovery, optimisation workflow, config inspection, live benchmark collectors, and `BenchmarkRunner` stability.  
**Safety Compliance:** Zero games launched, zero elevated commands, zero config writes, zero `apply_plan()` / `restore_backup()` calls, zero unrelated process terminations, zero package installs, zero git commits/resets.

---

## 1. Executive Summary — Honest Operational State

TravelReady's **backend architecture (G1–G5)** and **Tkinter desktop GUI (`gui_app.py`)** are currently at **two different stages of integration**:

- **What Works Well:**
  - The GUI launches cleanly (`2.28–2.46 s`), renders a responsive dark-mode Tkinter interface (`TravelReady 0.5.0`), handles resizing (`1024x700` to `1921x1081`), search, filtering, and closes cleanly with zero unhandled exceptions.
  - **G1 Hardware Detection (`detect_device_context()`)** accurately identifies the desktop PC (`desktop_nvidia`, `AMD Ryzen 9 9900X 12-Core Processor`, `NVIDIA GeForce RTX 4080 SUPER` 16,376 MB VRAM, `31,928 MB` RAM, AC / no battery).
  - **Steam / GOG / EA / Xbox discovery** finds installed titles (`30` entries / `29` identities via `auto_scan()`, `27/29` with Steam build IDs).
  - **G5 Live Collectors & Runner:** `CpuUtilisationCollector` (`win32_getsystemtimes`) and `MemoryCollector` (`win32_memory_status`) measure real Windows metrics; `BatteryCollector` honestly reports `UNAVAILABLE` on desktop AC; `BenchmarkRunner` executes `PREPARE -> WARMUP -> MEASURE -> FINALISE`, isolates collector failures, supports cancellation, persists/reloads runs in `BenchmarkStore`, and never auto-promotes evidence.
- **What Is Broken / Incomplete / Disconnected:**
  - **P1 — GUI is disconnected from G1–G5:** `gui_app.py` does not import or use G1 `hardware.py`, G2 `kb.py`, G4 `recommender.py`, or G5 `benchmark/`. The GUI still presents legacy `ROG Ally Life` (`rog_ally_x`, `"Host is Generic PC"`) profiles and has **no Benchmark tab or Hardware Detection view**.
  - **P1 — Table-view `Game settings` tab fails to bind selected game:** Switching to Table view with a game selected leaves `Game settings` stuck on `"Select a game to inspect optimisation"` / `NO PROFILE`.
  - **P1 — Discovery exe-selection & Xbox false positives:** `auto_scan()` selects `scc.exe` instead of `Cyberpunk2077.exe`, `vconsole2.exe` instead of `cs2.exe`, and classifies `HP` and `HP Smart` UWP apps as `GAME` under Xbox.
  - **P2 — Missing live GPU, Frame-Time, and Thermal/Power backends:** `GpuUtilisationCollector`, `FrameTimeCollector`, and `TemperaturePowerCollector` have no default Windows implementations (`None` pluggable readers) and report `UNAVAILABLE`.
  - **P2 — Version data lost in GUI `games.json`:** `auto_scan()` detects `27/29` versions, but the GUI's persisted `games.json` loaded `0/29` versions.
  - **P3 — UI/Dialog polish & clipping:** White-on-white Spinbox text in Settings, clipped columns in Table view and Classification Manager, wrapped/empty `Installed on this machine:` in Launchers dialog, and `"Games: 0"` in Trip Report.

---

## 2. Stage A — Application Launch & Stability (Actual GUI Interactions)

- **Entry point tested:** `travelready.gui_app.TravelReadyGUI` (invoked via `travelready.main:launch_gui()` path with `SetProcessDpiAwareness(1)`).
- **Startup duration:** `2.456 s` (first walkthrough), `2.276 s` (second walkthrough).
- **Exceptions / console errors:** `0` Python tracebacks or console errors during launch, navigation, resizing (`1024x700`, `1280x800`, `1600x920`), search filtering, dialog open/close, or shutdown (`clean_close: true`).
- **Pre-existing user data preserved:** `C:\Users\SHAHZ\AppData\Local\TravelReady\` (`games.json`, `gui_settings.json`, `settings_transactions.json`, `artwork/`, `backups/`, `cache/`, `profiles/`).

### Captured Screenshots (Artifact Scratch Directory)
- `01_main_launch.png` — Main Card View on launch
- `02_details_tab.png` — Card View with `Cyberpunk 2077` selected & bottom `Details & Telemetry` drawer open
- `06_launchers_dialog.png` — `Tools -> Launchers` dialog
- `07_history_dialog.png` — `Tools -> Test history` dialog
- `08_trip_report_dialog.png` — `Tools -> Trip report` dialog
- `09_classification_dialog.png` — `Tools -> Classification & Exclusions` dialog
- `10_table_view.png` — Table View + right-hand `Diagnostics` tab
- `11_table_game_settings.png` — Table View + right-hand `Game settings` tab (showing stale `NO PROFILE` bug)
- `12_optimisation_workspace.png` — Full-width `Optimisation` workspace for `Cyberpunk 2077`
- `13_settings_dialog.png` — `Settings` dialog (showing white-on-white Spinbox bug)

---

## 3. Stage B — Game Discovery, Launchers & Versions

| Metric | Live `auto_scan()` (`22.515 s`) | GUI Cached `games.json` |
|---|---|---|
| Total entries | `30` | `135` (`105` `other` non-game utilities excluded from counts) |
| Unique game identities | `29` | `29` |
| Steam | `20` entries (`19` identities) | `20` entries (`19` identities) |
| Xbox / MS Store | `6` entries (`2` false-positive HP apps!) | `6` entries |
| GOG | `3` entries (base + REDmod + Phantom Liberty) | `3` entries |
| EA | `1` entry (`Battlefield 6`) | `1` entry |
| Ubisoft / Epic / Battle.net | `0` installed | `0` installed |
| Identities with version | **`27 / 29`** (`steam_buildid`) | **`0 / 29`** |

**Key Discovery Findings (Live Observation):**
1. **Xbox False Positives:** `HP` (`AD2F1837.myHP_v10z8vjag6ke6`) and `HP Smart` (`AD2F1837.HPPrinterControl_v10z8vjag6ke6`) are classified as `GAME` (`"verified Store/Xbox game package ..."`), and all 6 Xbox entries have `exe_path=""`.
2. **Wrong Executable Selection:** `auto_scan()` selected `D:\Cyberpunk 2077\tools\redmod\bin\scc.exe` instead of `D:\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe` (which exists on disk), and `...\Counter-Strike Global Offensive\game\bin\win64\vconsole2.exe` instead of `cs2.exe` (which exists on disk).
3. **DLC / Mod Tool Duplication:** `Cyberpunk 2077`, `Cyberpunk 2077 REDmod`, and `Cyberpunk 2077: Phantom Liberty` appear as 3 separate GOG game cards; `ACE COMBAT 8` and `ACE COMBAT 8: WINGS OF THEVE` appear as 2 Steam cards; `Counter-Strike 2` and `Counter-Strike Global Offensive` appear as 2 cards.

---

## 4. Stage C — Hardware Detection (G1 Live Windows Probe)

See [G6_HARDWARE_COLLECTOR_REPORT.md](file:///D:/AI/GameReady-Windows/G6_HARDWARE_COLLECTOR_REPORT.md) for full details. Summary:
- **Detected accurately:** `desktop_nvidia`, `AMD Ryzen 9 9900X 12-Core Processor`, `NVIDIA GeForce RTX 4080 SUPER` (`16376 MB` dedicated VRAM, driver `32.0.16.2114`), `31928 MB` physical RAM, `battery.present=False`, `power_source="ac"`.
- **Quirks observed:** `display.refresh_hz` reported `32` (reflecting active RDP/virtual display mode) alongside 9 `Microsoft Remote Display Adapter` entries in `gpus`.
- **GUI disconnect:** `gui_app.py` reports `"Host is Generic PC"` instead of `detect_device_context().device_label`.

---

## 5. Stage D & E — Optimisation & Config Inspection (Read-Only)

- **GUI Optimisation (`12_optimisation_workspace.png`):** Shows `ROG ALLY LIFE · AVAILABLE` for `Cyberpunk 2077` (`Target: rog_ally_x`, `TDP / Power: 25`, `FPS Target: 60`, `Resolution: 1920x1080`, `Upscaling / FG: Quality`). No G2/G4 hardware-aware recommendations are shown in the GUI.
- **Backend G2–G4 (`KnowledgeBase.load()` + `recommend_for_mode()`):**
  - Out of 10 sampled installed games, only `Cyberpunk 2077` (`steam:1091500`) matched the G2 catalog.
  - `inspect_catalog_game()` returned `config_files_found: []` (verified on disk: `%LOCALAPPDATA%\CD Projekt Red\Cyberpunk 2077\UserSettings.json` does not exist yet because the game has not been launched on this PC).
  - `recommend_for_mode()` **does** differentiate all 3 modes (`max_performance`, `balanced`, `max_battery`), honestly marking unbacked settings `ESTIMATED` (`low`, `manual`) and ROG Ally X community settings `COMMUNITY_RECOMMENDED` (`medium`, `manual`). Note `max_battery` set `frame_rate_limit=32` from the `32 Hz` virtual display refresh rate.

---

## 6. Stage F & G — Live Collectors & BenchmarkRunner

See [G6_HARDWARE_COLLECTOR_REPORT.md](file:///D:/AI/GameReady-Windows/G6_HARDWARE_COLLECTOR_REPORT.md) for full measurements.
- `CpuUtilisationCollector` & `MemoryCollector`: **LIVE_MEASURED** (`8.23%` idle -> `10.44%` load; `31928.60 MB` RAM, `26.98 MB` / `10.40 MB` process working set).
- `BatteryCollector`: **UNAVAILABLE** (`No battery present on this system.`).
- `GpuUtilisationCollector`, `FrameTimeCollector`, `TemperaturePowerCollector`: **UNAVAILABLE** (default `None` backends; no fabricated values).
- `BenchmarkRunner`: Verified `PREPARE -> WARMUP -> MEASURE -> FINALISE`, collector failure isolation (`_FailingCollector` marked `unavailable` while CPU succeeded), user cancellation (`status="aborted"`, persisted in `BenchmarkStore`), store reload (`3/3` runs), G5.2 aggregation, and G5.4 rejection without auto-promotion.

---

## 7. Evidence Method Breakdown

| Evidence Type | What Was Verified |
|---|---|
| **Actual GUI Interactions + Screenshots** | Launch (`2.46s`), Card/Table views, Details drawer, Optimisation workspace, Settings/Launchers/History/Trip Report/Classification dialogs, resize, search, nav tabs, clean close |
| **Live Windows Measurements** | `detect_device_context()`, `auto_scan()`, `CpuUtilisationCollector`, `MemoryCollector`, `BatteryCollector`, `BenchmarkRunner` live session + failure isolation + cancellation |
| **Read-Only File/Config Checks** | `%LOCALAPPDATA%\TravelReady\*`, `UserSettings.json` absence, `Cyberpunk2077.exe` & `cs2.exe` presence |
| **Automated Tests (prior/current)** | `72 passed` (G5 + packaging), `1091 passed, 11 deselected` (`-m "not hardware"`) |
| **Not Tested (Stop Conditions)** | Launching actual games, `apply_plan()`, `restore_backup()`, elevated ETW/PresentMon capture, handheld hardware (Z1E/Z2E) |

---

## 8. Recommended Next Development Phase

1. **Fix P1 defects first:**
   - Wire G1 `hardware.py`, G2–G4 `recommender.py`, and G5 `benchmark/` status/runner into `gui_app.py`.
   - Fix Table-view `Game settings` binding when switching views or selecting rows.
   - Fix `discovery.py` exe selection (`Cyberpunk2077.exe` / `cs2.exe` over `scc.exe` / `vconsole2.exe`) and Xbox UWP game filtering (`HP` / `HP Smart`).
2. **Proceed to G6.2 backend collectors:** Implement real Windows GPU counter (`GpuUtilisationCollector`) and PresentMon/ETW/log frame-time (`FrameTimeCollector`) backends on desktop before handheld testing.
3. **Preserve all 57+ baseline uncommitted files** until review & explicit commit approval.

---

## 9. Exact Commands Executed, Changed Files & Working-Tree Confirmation

### Exact Commands Executed
1. `git -C D:\AI\GameReady-Windows rev-parse --abbrev-ref HEAD; git -C D:\AI\GameReady-Windows rev-parse HEAD; git -C D:\AI\GameReady-Windows status --short`
2. `Get-Process -Name "*travelready*","python*" -ErrorAction SilentlyContinue | Select-Object Id, ProcessName, Path`
3. `Get-ChildItem "$env:LOCALAPPDATA\TravelReady","$env:APPDATA\TravelReady" -ErrorAction SilentlyContinue`
4. `uv --directory D:\AI\GameReady-Windows run python C:\Users\SHAHZ\.gemini\antigravity\brain\93453469-14f6-41d6-b4e8-4b0d7d51f650\scratch\gui_audit.py`
5. `uv --directory D:\AI\GameReady-Windows run python C:\Users\SHAHZ\.gemini\antigravity\brain\93453469-14f6-41d6-b4e8-4b0d7d51f650\scratch\gui_audit_de.py`
6. `uv --directory D:\AI\GameReady-Windows run python C:\Users\SHAHZ\.gemini\antigravity\brain\93453469-14f6-41d6-b4e8-4b0d7d51f650\scratch\backend_reality_audit.py`
7. `uv --directory D:\AI\GameReady-Windows run python -c "... recommend_for_mode(...) ..."` (3-mode G4 comparison on `Cyberpunk 2077`)
8. `Test-Path "$env:LOCALAPPDATA\CD Projekt Red\Cyberpunk 2077\UserSettings.json"; Test-Path "D:\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe"; Test-Path "c:\program files (x86)\steam\steamapps\common\Counter-Strike Global Offensive\game\bin\win64\cs2.exe"`

### Changed / Added Files in Repository
- **Code changes during this audit:** None (`0` source files modified during the reality test pass; `src/travelready/benchmark/collectors.py` and `tests/test_benchmark_runner_g5.py` were only touched in the prior G6.1 pass).
- **Added audit deliverables:**
  - `G6_DESKTOP_REALITY_TEST_REPORT.md`
  - `G6_GUI_ACCEPTANCE_MATRIX.md`
  - `G6_HARDWARE_COLLECTOR_REPORT.md`
  - `G6_DEFECT_REGISTER.md`

### Git & Working-Tree Preservation Confirmation
- Branch remains `feature/gaming-gui-redesign` at HEAD `5ad19f237a893ef296519915d3af95e2768c1f44`.
- All pre-existing uncommitted files (57 baseline paths) are preserved untouched; no `git reset`, `git clean`, commits, pushes, tags, or releases were executed.
