# TravelReady — G6.1 Desktop Live Collector Validation Audit

**Date:** 2026-11-13  
**Repository:** `D:\AI\GameReady-Windows`  
**Branch:** `feature/gaming-gui-redesign`  
**HEAD:** `5ad19f237a893ef296519915d3af95e2768c1f44`  
**Scope:** Stage G6.1 only — desktop live collector validation, `BenchmarkRunner` lifecycle & `BenchmarkStore` verification, and safe minimal defect remediation. No games launched, no elevated commands, no config/power changes, no G6.2/G7 work.

---

## 1. Desktop Environment Verified (`detect_device_context()`)

| Field | Observed Desktop Value |
|---|---|
| `device_id` | `desktop_nvidia` |
| `device_label` | `Desktop PC (NVIDIA GeForce RTX 4080 SUPER)` |
| `manufacturer` / `product_name` | `SCAN Computers` / `3XS Custom AM5` |
| `form_factor` | `desktop` |
| `processor_name` | `AMD Ryzen 9 9900X 12-Core Processor` |
| `processor_family` | `nvidia_dgpu` (`NVIDIA Discrete GPU`, `is_apu: false`) |
| `memory.physical_ram_mb` | `31928` (~32 GB DDR5) |
| `memory.available_ram_mb` | `19594` (at initial probe) |
| `memory.dedicated_vram_mb` | `16376` (16 GB) |
| Primary GPU | `NVIDIA GeForce RTX 4080 SUPER` (`discrete`, driver `32.0.16.2114`, `16376 MB`) |
| Secondary iGPU | `AMD Radeon(TM) Graphics` (`integrated`, driver `32.0.21042.62`) |
| Display | `3840x2160` (`refresh_hz: 32`, `is_primary: true`) |
| Battery | `present: false`, `power_source: "ac"`, `charge_percent: null`, `discharge_rate_mw: null` |

---

## 2. Collector Capability Matrix

| Collector | Metric(s) | Backend / Source | Desktop Live Classification | `is_available()` on Desktop | Notes |
|---|---|---|---|---|---|
| `CpuUtilisationCollector` | `cpu_utilisation_percent` | Win32 `ctypes.windll.kernel32.GetSystemTimes` (`win32_getsystemtimes`) | `LIVE_MEASURED` | `True` | Real system-wide CPU % via idle/kernel/user FILETIME deltas |
| `MemoryCollector` | `system_physical_ram_mb`, `system_available_ram_mb`, `system_commit_mb`, `process_working_set_mb`, `process_commit_mb` | Win32 `GlobalMemoryStatusEx` + `OpenProcess(0x1010)` + `psapi.GetProcessMemoryInfo` (`win32_memory_status`) | `LIVE_MEASURED` | `True` | Real system RAM/commit + per-PID working set & commit |
| `GpuUtilisationCollector` | `gpu_utilisation_percent` | Pluggable `gpu_reader` (`win32_gpu_counter`, default `None`) | `UNAVAILABLE` | `False` (`"GPU performance counter backend not configured/available."`) | No default Windows GPU counter backend implemented yet |
| `BatteryCollector` | `battery_discharge_mw` | G1 `detect_device_context().battery` (`g1_battery_context`) | `UNAVAILABLE` | `False` (`"No battery present on this system."`) | Expected on desktop AC; cleanly reports unavailable |
| `FrameTimeCollector` | `avg_fps`, `median_frame_time_ms`, `frame_time_p95_ms`, `frame_time_p99_ms`, `frame_time_p99_9_ms`, `fps_1_percent_low`, `fps_0_1_percent_low` | Pluggable `frame_time_provider` (`frame_time_backend`, default `None`) | `UNAVAILABLE` | `False` (`"Frame-time ETW/PresentMon/log backend unavailable without elevation or benchmark log."`) | No default ETW/PresentMon/log backend implemented yet |
| `TemperaturePowerCollector` | `package_power_w`, `apu_temperature_c` | Pluggable `sensor_reader` (`windows_sensor`, default `None`) | `UNAVAILABLE` | `False` (`"No supported package-power or temperature sensor exposed."`) | No default unprivileged Windows thermal/power sensor reader implemented yet |

---

## 3. Live Measurement Results (Desktop)

### 3.1 `CpuUtilisationCollector` — Idle vs Pure-Python Load
- **Idle** (`4` samples at `200 ms`):
  - `value`: `8.2344 %`
  - `samples`: `[12.6214, 4.8860, 8.3333, 7.0968]`
  - `status`: `"measured"`, `unit`: `"%"`, `source`: `"win32_getsystemtimes"`
- **Loaded** (single-threaded pure-Python loop across `4` samples):
  - `value`: `10.4412 %` (+2.21% measurable increase over idle on 12-core/24-thread Ryzen 9 9900X)
  - `samples`: `[8.6849, 12.2715, 9.6104, 11.1979]`
  - `status`: `"measured"`, `unit`: `"%"`, `source`: `"win32_getsystemtimes"`

### 3.2 `MemoryCollector` — System + Self Process (`os.getpid()`)
All 5 metrics returned `status="measured"`, `unit="MB"`, `source="win32_memory_status"` across `3` samples at `200 ms`:
- `system_physical_ram_mb`: `31928.6016 MB`
- `system_available_ram_mb`: `19246.9310 MB` (samples `[19256.71, 19117.50, 19366.58]`)
- `system_commit_mb`: `28142.7809 MB` (runner session) / `27805.6302 MB` (direct probe)
- `process_working_set_mb`: `26.9766 MB` (probe process) / `10.3958 MB` (target child Python process)
- `process_commit_mb`: `18.1992 MB` (probe process) / `5.5495 MB` (target child Python process)

---

## 4. Unavailable Metrics & Honest Reporting

When `GpuUtilisationCollector`, `BatteryCollector`, `FrameTimeCollector`, and `TemperaturePowerCollector` were run without external backends:
- None fabricated, estimated, or simulated values (`value: null`, `samples: []`, `status: "unavailable"`).
- Exact `reason_unavailable` strings preserved:
  - `gpu_utilisation_percent`: `"GPU performance counter backend not configured/available."`
  - `battery_discharge_mw`: `"No battery present on this system."`
  - Frame-time metrics (`avg_fps`, `median_frame_time_ms`, `frame_time_p95_ms`, `frame_time_p99_ms`, `frame_time_p99_9_ms`, `fps_1_percent_low`, `fps_0_1_percent_low`): `"Frame-time ETW/PresentMon/log backend unavailable without elevation or benchmark log."`
  - `package_power_w`, `apu_temperature_c`: `"No supported package-power or temperature sensor exposed."`

---

## 5. `BenchmarkRunner` End-to-End Trace & `BenchmarkStore` Verification

- **Session:** `sess-b80a4a6fc266` (3 runs: `-r1`, `-r2`, `-r3`) in a temporary `BenchmarkStore` directory targeting a benign child `python.exe` process (`warmup_seconds=1`, `measurement_seconds=1`, `sample_interval_ms=250`).
- **Lifecycle:** All 3 runs completed `PREPARE -> WARMUP -> MEASURE -> FINALISE` with `status="completed"`, `power_source="ac"`, `resolution="3840x2160"`, zero config writes, and clean child termination.
- **Collector isolation:** `CpuUtilisationCollector` and `MemoryCollector` captured `measured` metrics while the 4 unavailable collectors were isolated into `unavailable_metrics` without aborting the run.
- **Persistence & reload:** `store.list_runs(session_id="sess-b80a4a6fc266")` reloaded all 3 runs intact (`reloaded_count=3`).
- **G5.2 Aggregation (`aggregate_runs`):**
  - `valid_run_count: 3`, `comparability.comparable: true`.
  - All 6 live-measured metrics aggregated (`cpu_utilisation_percent` mean `30.7512%`, CV `0.7182`; `system_physical_ram_mb` CV `0.0`; `system_available_ram_mb` CV `0.0558`; `system_commit_mb` CV `0.0391`; `process_working_set_mb` CV `0.0032`; `process_commit_mb` CV `0.0057`).
  - `repeatability.repeatable: false` (CPU CV `0.7182 > 0.1000`, and no primary frame-time metric available).
- **G5.4 Validation (`validate_runs_and_aggregation`):**
  - `passed: false`, zero auto-promotion.
  - `qualifying_metrics`: `cpu_utilisation_percent`, `system_physical_ram_mb`, `system_available_ram_mb`, `system_commit_mb`, `process_working_set_mb`, `process_commit_mb`.
  - `non_qualifying_metrics`: the 11 unavailable GPU / battery / frame-time / sensor metrics.
  - `rejection_reasons`: `["Runs must share a single known, non-empty game_version.", "Repeatability CV 0.7182 exceeds threshold 0.1000.", "Contextual differences present across runs."]`.

---

## 6. Defects Found & Fixed

- **Defect G6.1-D1 (Fixed):** In `CollectorSuite.start()` (`src/travelready/benchmark/collectors.py`), the inline unit-inference chain omitted `"_ms"` and fell through to `"C"` (Celsius), causing unavailable frame-time metrics (`median_frame_time_ms`, `frame_time_p95_ms`, `frame_time_p99_ms`, `frame_time_p99_9_ms`) to be recorded with `unit="C"` instead of `"ms"`, and `CollectorSuite.stop()` fallback used `""`.
  - **Fix:** Extracted `_infer_metric_unit(metric_name: str) -> str` handling `fps`, `_ms`, `percent`, `_mb`, `_mw`, `_w`, `_c` uniformly, and used it across `CollectorSuite.start()` and `CollectorSuite.stop()`.
  - **Regression test:** Added unit assertions for `battery_discharge_mw` (`mW`), `avg_fps` (`fps`), `median_frame_time_ms`/`frame_time_p95_ms`/`frame_time_p99_ms`/`frame_time_p99_9_ms` (`ms`), `package_power_w` (`W`), and `apu_temperature_c` (`C`) in `tests/test_benchmark_runner_g5.py::test_collectors_parsing_and_independent_failures`.

---

## 7. Test Results

1. **Targeted G5 + packaging suite:**  
   `uv --directory D:\AI\GameReady-Windows run pytest -v tests/test_benchmark_g5.py tests/test_benchmark_stats_g5.py tests/test_benchmark_runner_g5.py tests/test_benchmark_validator_g5.py tests/test_benchmark_refinement_g5.py tests/test_packaging.py`  
   Result: **`72 passed in 0.77s`**.
2. **Live `FrameTimeCollector` unit verification in `CollectorSuite`:**  
   `{'avg_fps': 'fps', 'median_frame_time_ms': 'ms', 'frame_time_p95_ms': 'ms', 'frame_time_p99_ms': 'ms', 'frame_time_p99_9_ms': 'ms'}` (exit `0`).
3. **Full non-hardware suite:**  
   `uv --directory D:\AI\GameReady-Windows run pytest -q -m "not hardware"`  
   Result: **`1091 passed, 11 deselected in 69.83s (0:01:09)`**.

---

## 8. Changed Files

- `src/travelready/benchmark/collectors.py` (added `_infer_metric_unit`, wired into `CollectorSuite.start()` and `CollectorSuite.stop()`)
- `tests/test_benchmark_runner_g5.py` (added unavailable metric unit assertions)
- `G6_1_DESKTOP_COLLECTOR_AUDIT.md` (this audit report)

---

## 9. Working-Tree Confirmation

All pre-existing uncommitted changes on `feature/gaming-gui-redesign` (57 paths at baseline) were preserved untouched; no destructive git operations, commits, pushes, tags, or releases were performed.

---

## 10. G6.2 Requirements (Next Phase)

To move beyond CPU/RAM-only live telemetry in G6.2:
1. Implement a real Windows frame-time/FPS backend for `FrameTimeCollector` (e.g. PresentMon / ETW or benchmark-log importer) without silently fabricating values when unavailable.
2. Implement a Windows GPU utilisation reader for `GpuUtilisationCollector` (e.g. DXGI/PDH GPU Engine counters) and test against the RTX 4080 SUPER.
3. Evaluate unprivileged Windows sensor availability for `TemperaturePowerCollector` before handheld (Ryzen Z1E / Z2E) validation.
