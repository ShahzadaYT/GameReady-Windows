# TravelReady — G6 Hardware & Live Collector Report

**Date:** 2026-11-13  
**Target Environment:** Windows 11 Desktop (`SCAN Computers 3XS Custom AM5`), `AMD Ryzen 9 9900X 12-Core Processor`, `NVIDIA GeForce RTX 4080 SUPER` (16 GB), `32 GB` DDR5 RAM.  
**Note:** Desktop validation only. Does **not** constitute ROG Ally / Ally X / Z1 Extreme / Z2 Extreme handheld verification.

---

## 1. Stage C — G1 Hardware Detection (`detect_device_context()`)

| Field | TravelReady G1 Output | Comparison with Windows Hardware | Status |
|---|---|---|---|
| `device_id` | `desktop_nvidia` | Matches discrete NVIDIA desktop | `WORKING` |
| `device_label` | `Desktop PC (NVIDIA GeForce RTX 4080 SUPER)` | Accurate | `WORKING` |
| `manufacturer` / `product_name` | `SCAN Computers` / `3XS Custom AM5` | Matches SMBIOS/registry | `WORKING` |
| `form_factor` | `desktop` | Accurate | `WORKING` |
| `processor_name` | `AMD Ryzen 9 9900X 12-Core Processor` | Accurate | `WORKING` |
| `processor_family` | `nvidia_dgpu` (`NVIDIA Discrete GPU`, `is_apu: false`, `tier: extensible`) | Accurate for discrete GPU desktop (`cpu_arch: unknown` minor) | `WORKING` |
| `gpus[0]` | `NVIDIA GeForce RTX 4080 SUPER` (`discrete`, driver `32.0.16.2114`, `16376 MB`) | Accurate | `WORKING` |
| `gpus[1]` | `AMD Radeon(TM) Graphics` (`integrated`, driver `32.0.21042.62`, `512 MB` reported) | Accurate Ryzen 9900X iGPU | `WORKING` |
| `gpus[2..10]` | `9x Microsoft Remote Display Adapter` (`unknown`) | Noisy virtual/RDP adapter entries | `PARTIALLY_WORKING` |
| `memory.physical_ram_mb` | `31928` | Matches 32 GB DDR5 | `WORKING` |
| `memory.available_ram_mb` | `19594`–`20465` | Live `GlobalMemoryStatusEx` | `WORKING` |
| `memory.dedicated_vram_mb` | `16376` | Matches 16 GB RTX 4080 SUPER | `WORKING` |
| `memory.configured_uma_mb` / `shared_gpu_memory_mb` | `null` / `null` | Expected on discrete GPU desktop | `WORKING` |
| `display` | `3840x2160`, `refresh_hz: 32`, `is_primary: true` | `refresh_hz: 32` reflects virtual/RDP display mode; G4 `max_battery` uses `32` as `frame_rate_limit` | `PARTIALLY_WORKING` |
| `battery` | `present: false`, `power_source: "ac"`, `charge_percent: null`, `discharge_rate_mw: null` | Accurate desktop AC / no-battery | `WORKING` |

---

## 2. Stage F — Live Collectors (Windows Desktop Measurements)

| Collector | Metric(s) | Classification | Live Measurement / Unavailable Reason |
|---|---|---|---|
| `CpuUtilisationCollector` | `cpu_utilisation_percent` | `LIVE_MEASURED` | **Idle:** `8.2344%` (`[12.62, 4.89, 8.33, 7.10]`, `200 ms`, `win32_getsystemtimes`)<br>**Load:** `10.4412%` (`[8.68, 12.27, 9.61, 11.20]`, single-thread Python load) |
| `MemoryCollector` | `system_physical_ram_mb`, `system_available_ram_mb`, `system_commit_mb`, `process_working_set_mb`, `process_commit_mb` | `LIVE_MEASURED` | `31928.60 MB` physical, `19246.93 MB` available, `27805.63 MB` system commit, `26.98 MB` probe WS / `10.40 MB` child WS, `18.20 MB` probe commit / `5.55 MB` child commit (`win32_memory_status`) |
| `GpuUtilisationCollector` | `gpu_utilisation_percent` | `UNAVAILABLE` | `is_available() == False`: `"GPU performance counter backend not configured/available."` (no default Windows backend) |
| `BatteryCollector` | `battery_discharge_mw` | `UNAVAILABLE` | `is_available() == False`: `"No battery present on this system."` (expected on desktop AC) |
| `FrameTimeCollector` | `avg_fps`, `median_frame_time_ms`, `frame_time_p95_ms`, `frame_time_p99_ms`, `frame_time_p99_9_ms`, `fps_1_percent_low`, `fps_0_1_percent_low` | `UNAVAILABLE` | `is_available() == False`: `"Frame-time ETW/PresentMon/log backend unavailable without elevation or benchmark log."` |
| `TemperaturePowerCollector` | `package_power_w`, `apu_temperature_c` | `UNAVAILABLE` | `is_available() == False`: `"No supported package-power or temperature sensor exposed."` |

---

## 3. Stage G — `BenchmarkRunner` & Evidence Lifecycle (Live Temp-Store Verification)

1. **Full Session (`sess-b80a4a6fc266`, 3 runs):**
   - Executed `PREPARE -> WARMUP (1s) -> MEASURE (1s) -> FINALISE` targeting a benign child `python.exe` PID.
   - All 3 runs completed (`status="completed"`), saved to temporary `BenchmarkStore`, and reloaded intact (`reloaded_count=3`).
   - G5.2 `aggregate_runs()` computed stats across 3 runs for all 6 live metrics (`cpu_utilisation_percent` mean `30.75%`, CV `0.7182`; `process_working_set_mb` mean `10.40 MB`, CV `0.0032`).
   - G5.4 `validate_runs_and_aggregation()` returned `passed=False` (missing `game_version`, CPU CV `0.7182 > 0.10`, no primary FPS metric) — **zero auto-promotion**.
2. **Collector Failure Isolation (`_FailingCollector` raising in `start()`):**
   - Run completed (`status="completed"`), `cpu_utilisation_percent` stayed `measured`, while `broken_metric_w` was isolated as `unavailable` (`"Simulated collector start failure"`).
3. **Cancellation (`is_cancelled` returning `True` mid-measurement):**
   - Run stopped cleanly with `status="aborted"` (`"Benchmark cancelled by user during measurement."`), persisted partial state in `BenchmarkStore`, and terminated only the test probe child process.
4. **Safety Invariants:** Zero game config modifications, zero profile applications, zero unrelated process terminations.
