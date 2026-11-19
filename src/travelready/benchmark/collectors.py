"""collectors.py — Stage G5.3 pluggable Windows-native benchmark collectors.

All collectors use Python standard library + Windows ``ctypes`` / built-in
tools only (zero external runtime dependencies). Each collector is independent:
failure in one collector never invalidates unrelated collectors, and unsupported
or blocked metrics are represented with ``MEASUREMENT_STATUS_UNAVAILABLE``.
"""

from __future__ import annotations

import ctypes
import statistics
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from ..hardware import UNKNOWN, DeviceContext, detect_device_context
from .models import (
    MEASUREMENT_STATUS_MEASURED,
    MEASUREMENT_STATUS_UNAVAILABLE,
    BenchmarkMeasurement,
)
from .stats import BenchmarkStatsError, analyze_within_run_frame_times


@dataclass(frozen=True)
class CollectorAvailability:
    """Availability probe result for one collector."""

    available: bool
    reason: str = ""


class MetricCollector(ABC):
    """Pluggable collector interface for G5.3."""

    collector_id: str = ""
    metric_names: Tuple[str, ...] = ()
    source_name: str = ""
    calculation_method: str = ""

    def __init__(self) -> None:
        self.last_error: str = ""
        self._running: bool = False

    @abstractmethod
    def is_available(self) -> CollectorAvailability:
        """Return whether this collector can operate on the current system."""

    @abstractmethod
    def start(self, pid: Optional[int] = None) -> None:
        """Initialise collection for an optional target process ``pid``."""

    @abstractmethod
    def sample(self) -> Dict[str, BenchmarkMeasurement]:
        """Capture one sample tick during the measurement window."""

    @abstractmethod
    def stop(self) -> Dict[str, BenchmarkMeasurement]:
        """Stop collection and return final run-level ``BenchmarkMeasurement``s."""


def _unavailable(
    metric_name: str,
    unit: str,
    source: str,
    reason: str,
) -> BenchmarkMeasurement:
    return BenchmarkMeasurement(
        metric_name=metric_name,
        status=MEASUREMENT_STATUS_UNAVAILABLE,
        unit=unit,
        source=source,
        reason_unavailable=reason,
    )


# --------------------------------------------------------------------------
# Win32 ctypes helpers (guarded for cross-platform unit testing)
# --------------------------------------------------------------------------

class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def _ft_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def _win32_get_system_times() -> Optional[Tuple[int, int, int]]:
    if sys.platform != "win32":
        return None
    idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
    ok = ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    )
    if not ok:
        return None
    return _ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user)


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _win32_read_memory(pid: Optional[int] = None) -> Optional[Dict[str, Optional[float]]]:
    if sys.platform != "win32":
        return None
    stat = _MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return None
    out: Dict[str, Optional[float]] = {
        "system_physical_ram_mb": stat.ullTotalPhys / (1024.0 * 1024.0),
        "system_available_ram_mb": stat.ullAvailPhys / (1024.0 * 1024.0),
        "system_commit_mb": (stat.ullTotalPageFile - stat.ullAvailPageFile) / (1024.0 * 1024.0),
        "process_working_set_mb": None,
        "process_commit_mb": None,
    }
    if pid is not None and pid > 0:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        PROCESS_VM_READ = 0x0010
        handle = ctypes.windll.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, int(pid)
        )
        if handle:
            try:
                pmc = _PROCESS_MEMORY_COUNTERS()
                pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
                if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                    out["process_working_set_mb"] = pmc.WorkingSetSize / (1024.0 * 1024.0)
                    out["process_commit_mb"] = pmc.PagefileUsage / (1024.0 * 1024.0)
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
    return out


# --------------------------------------------------------------------------
# Concrete collectors
# --------------------------------------------------------------------------

class CpuUtilisationCollector(MetricCollector):
    """Measures total CPU utilisation via Win32 ``GetSystemTimes`` deltas."""

    collector_id = "cpu_utilisation"
    metric_names = ("cpu_utilisation_percent",)
    source_name = "win32_getsystemtimes"
    calculation_method = "100.0 * (1.0 - delta_idle / (delta_kernel + delta_user))"

    def __init__(
        self,
        *,
        sample_interval_ms: int = 1000,
        times_reader: Optional[Callable[[], Optional[Tuple[int, int, int]]]] = None,
    ) -> None:
        super().__init__()
        self.sample_interval_ms = sample_interval_ms
        self._reader = times_reader or _win32_get_system_times
        self._prev: Optional[Tuple[int, int, int]] = None
        self._samples: List[float] = []

    def is_available(self) -> CollectorAvailability:
        reading = self._reader()
        if reading is None:
            return CollectorAvailability(False, "GetSystemTimes unavailable on this platform.")
        return CollectorAvailability(True)

    def start(self, pid: Optional[int] = None) -> None:
        self.last_error = ""
        self._samples = []
        self._prev = self._reader()
        if self._prev is None:
            self.last_error = "Failed to capture initial GetSystemTimes baseline."
            raise RuntimeError(self.last_error)
        self._running = True

    def sample(self) -> Dict[str, BenchmarkMeasurement]:
        if not self._running:
            return {}
        curr = self._reader()
        if curr is None or self._prev is None:
            self.last_error = "GetSystemTimes returned None during sampling."
            return {}
        idle0, kern0, user0 = self._prev
        idle1, kern1, user1 = curr
        self._prev = curr

        d_idle = max(0, idle1 - idle0)
        d_total = (kern1 - kern0) + (user1 - user0)
        if d_total <= 0:
            return {}
        pct = max(0.0, min(100.0, 100.0 * (1.0 - (d_idle / float(d_total)))))
        self._samples.append(pct)
        return {
            "cpu_utilisation_percent": BenchmarkMeasurement(
                metric_name="cpu_utilisation_percent",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="%",
                source=self.source_name,
                value=pct,
                sample_interval_ms=self.sample_interval_ms,
                calculation_method=self.calculation_method,
            )
        }

    def stop(self) -> Dict[str, BenchmarkMeasurement]:
        self._running = False
        if not self._samples:
            return {
                "cpu_utilisation_percent": _unavailable(
                    "cpu_utilisation_percent", "%", self.source_name,
                    self.last_error or "No CPU delta samples captured.",
                )
            }
        return {
            "cpu_utilisation_percent": BenchmarkMeasurement(
                metric_name="cpu_utilisation_percent",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="%",
                source=self.source_name,
                value=statistics.fmean(self._samples),
                samples=tuple(self._samples),
                sample_interval_ms=self.sample_interval_ms,
                sample_count=len(self._samples),
                calculation_method=self.calculation_method,
            )
        }


class GpuUtilisationCollector(MetricCollector):
    """Collects GPU 3D engine / total GPU utilisation when exposed by counters."""

    collector_id = "gpu_utilisation"
    metric_names = ("gpu_utilisation_percent",)
    source_name = "win32_gpu_counter"
    calculation_method = "mean of sampled GPU 3D engine utilisation readings"

    def __init__(
        self,
        *,
        sample_interval_ms: int = 1000,
        gpu_reader: Optional[Callable[[], Optional[float]]] = None,
    ) -> None:
        super().__init__()
        self.sample_interval_ms = sample_interval_ms
        self._reader = gpu_reader
        self._samples: List[float] = []

    def is_available(self) -> CollectorAvailability:
        if self._reader is None:
            return CollectorAvailability(
                False, "GPU performance counter backend not configured/available."
            )
        val = self._reader()
        if val is None:
            return CollectorAvailability(False, "GPU counter returned no reading.")
        return CollectorAvailability(True)

    def start(self, pid: Optional[int] = None) -> None:
        self.last_error = ""
        self._samples = []
        avail = self.is_available()
        if not avail.available:
            self.last_error = avail.reason
            raise RuntimeError(avail.reason)
        self._running = True

    def sample(self) -> Dict[str, BenchmarkMeasurement]:
        if not self._running or self._reader is None:
            return {}
        val = self._reader()
        if val is None:
            return {}
        pct = max(0.0, min(100.0, float(val)))
        self._samples.append(pct)
        return {
            "gpu_utilisation_percent": BenchmarkMeasurement(
                metric_name="gpu_utilisation_percent",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="%",
                source=self.source_name,
                value=pct,
                sample_interval_ms=self.sample_interval_ms,
                calculation_method=self.calculation_method,
            )
        }

    def stop(self) -> Dict[str, BenchmarkMeasurement]:
        self._running = False
        if not self._samples:
            return {
                "gpu_utilisation_percent": _unavailable(
                    "gpu_utilisation_percent", "%", self.source_name,
                    self.last_error or "GPU utilisation counter unavailable or returned no samples.",
                )
            }
        return {
            "gpu_utilisation_percent": BenchmarkMeasurement(
                metric_name="gpu_utilisation_percent",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="%",
                source=self.source_name,
                value=statistics.fmean(self._samples),
                samples=tuple(self._samples),
                sample_interval_ms=self.sample_interval_ms,
                sample_count=len(self._samples),
                calculation_method=self.calculation_method,
            )
        }


class MemoryCollector(MetricCollector):
    """Measures system physical/available/commit memory and process working set/commit."""

    collector_id = "memory"
    metric_names = (
        "system_physical_ram_mb",
        "system_available_ram_mb",
        "system_commit_mb",
        "process_working_set_mb",
        "process_commit_mb",
    )
    source_name = "win32_memory_status"
    calculation_method = "GlobalMemoryStatusEx + GetProcessMemoryInfo"

    def __init__(
        self,
        *,
        sample_interval_ms: int = 1000,
        memory_reader: Optional[Callable[[Optional[int]], Optional[Dict[str, Optional[float]]]]] = None,
    ) -> None:
        super().__init__()
        self.sample_interval_ms = sample_interval_ms
        self._reader = memory_reader or _win32_read_memory
        self._pid: Optional[int] = None
        self._series: Dict[str, List[float]] = {k: [] for k in self.metric_names}

    def is_available(self) -> CollectorAvailability:
        reading = self._reader(None)
        if reading is None:
            return CollectorAvailability(False, "Windows memory status API unavailable.")
        return CollectorAvailability(True)

    def start(self, pid: Optional[int] = None) -> None:
        self.last_error = ""
        self._pid = pid
        self._series = {k: [] for k in self.metric_names}
        self._running = True

    def sample(self) -> Dict[str, BenchmarkMeasurement]:
        if not self._running:
            return {}
        reading = self._reader(self._pid)
        if not reading:
            return {}
        tick: Dict[str, BenchmarkMeasurement] = {}
        for k in self.metric_names:
            val = reading.get(k)
            if val is not None:
                fval = float(val)
                self._series[k].append(fval)
                tick[k] = BenchmarkMeasurement(
                    metric_name=k,
                    status=MEASUREMENT_STATUS_MEASURED,
                    unit="MB",
                    source=self.source_name,
                    value=fval,
                    sample_interval_ms=self.sample_interval_ms,
                    calculation_method=self.calculation_method,
                )
        return tick

    def stop(self) -> Dict[str, BenchmarkMeasurement]:
        self._running = False
        out: Dict[str, BenchmarkMeasurement] = {}
        for k in self.metric_names:
            vals = self._series[k]
            if vals:
                out[k] = BenchmarkMeasurement(
                    metric_name=k,
                    status=MEASUREMENT_STATUS_MEASURED,
                    unit="MB",
                    source=self.source_name,
                    value=statistics.fmean(vals),
                    samples=tuple(vals),
                    sample_interval_ms=self.sample_interval_ms,
                    sample_count=len(vals),
                    calculation_method=self.calculation_method,
                )
            else:
                out[k] = _unavailable(
                    k, "MB", self.source_name,
                    "Process memory unavailable (no PID or insufficient access)."
                    if k.startswith("process_") else "No memory samples captured.",
                )
        return out


class BatteryCollector(MetricCollector):
    """Collects battery discharge rate only when on battery and firmware exposes it."""

    collector_id = "battery"
    metric_names = ("battery_discharge_mw",)
    source_name = "g1_battery_context"
    calculation_method = "mean of WMI BatteryStatus.DischargeRate on battery power"

    def __init__(
        self,
        *,
        sample_interval_ms: int = 2000,
        device_reader: Optional[Callable[[], DeviceContext]] = None,
    ) -> None:
        super().__init__()
        self.sample_interval_ms = sample_interval_ms
        self._reader = device_reader or detect_device_context
        self._samples: List[float] = []
        self._unavail_reason: str = ""

    def is_available(self) -> CollectorAvailability:
        ctx = self._reader()
        bat = ctx.battery
        if bat.present is False:
            return CollectorAvailability(False, "No battery present on this system.")
        if bat.power_source != "battery":
            return CollectorAvailability(
                False, f"Discharge rate unavailable when power_source='{bat.power_source}'."
            )
        if bat.discharge_rate_mw is None:
            return CollectorAvailability(
                False, "Firmware did not expose battery discharge_rate_mw."
            )
        return CollectorAvailability(True)

    def start(self, pid: Optional[int] = None) -> None:
        self.last_error = ""
        self._samples = []
        self._unavail_reason = ""
        avail = self.is_available()
        if not avail.available:
            self._unavail_reason = avail.reason
            self.last_error = avail.reason
            raise RuntimeError(avail.reason)
        self._running = True

    def sample(self) -> Dict[str, BenchmarkMeasurement]:
        if not self._running:
            return {}
        ctx = self._reader()
        bat = ctx.battery
        if bat.power_source != "battery" or bat.discharge_rate_mw is None:
            self._unavail_reason = (
                f"Battery discharge unavailable (power_source='{bat.power_source}', "
                f"discharge_rate_mw={bat.discharge_rate_mw})."
            )
            return {}
        mw = float(bat.discharge_rate_mw)
        self._samples.append(mw)
        return {
            "battery_discharge_mw": BenchmarkMeasurement(
                metric_name="battery_discharge_mw",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="mW",
                source=self.source_name,
                value=mw,
                sample_interval_ms=self.sample_interval_ms,
                calculation_method=self.calculation_method,
            )
        }

    def stop(self) -> Dict[str, BenchmarkMeasurement]:
        self._running = False
        if not self._samples:
            return {
                "battery_discharge_mw": _unavailable(
                    "battery_discharge_mw", "mW", self.source_name,
                    self._unavail_reason or "No battery discharge samples captured.",
                )
            }
        return {
            "battery_discharge_mw": BenchmarkMeasurement(
                metric_name="battery_discharge_mw",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="mW",
                source=self.source_name,
                value=statistics.fmean(self._samples),
                samples=tuple(self._samples),
                sample_interval_ms=self.sample_interval_ms,
                sample_count=len(self._samples),
                calculation_method=self.calculation_method,
            )
        }


class FrameTimeCollector(MetricCollector):
    """Optional frame-time collector delegating percentile math to G5.2 stats."""

    collector_id = "frame_time"
    metric_names = (
        "avg_fps",
        "median_frame_time_ms",
        "frame_time_p95_ms",
        "frame_time_p99_ms",
        "frame_time_p99_9_ms",
        "fps_1_percent_low",
        "fps_0_1_percent_low",
    )
    source_name = "frame_time_backend"
    calculation_method = "G5.2 analyze_within_run_frame_times"

    def __init__(
        self,
        *,
        frame_time_provider: Optional[Callable[[Optional[int]], Sequence[float]]] = None,
    ) -> None:
        super().__init__()
        self._provider = frame_time_provider
        self._pid: Optional[int] = None
        self._frame_times_ms: List[float] = []

    def is_available(self) -> CollectorAvailability:
        if self._provider is None:
            return CollectorAvailability(
                False,
                "Frame-time ETW/PresentMon/log backend unavailable without elevation or benchmark log.",
            )
        return CollectorAvailability(True)

    def start(self, pid: Optional[int] = None) -> None:
        self.last_error = ""
        self._pid = pid
        self._frame_times_ms = []
        avail = self.is_available()
        if not avail.available:
            self.last_error = avail.reason
            raise RuntimeError(avail.reason)
        self._running = True

    def sample(self) -> Dict[str, BenchmarkMeasurement]:
        if not self._running or self._provider is None:
            return {}
        batch = self._provider(self._pid)
        if batch:
            self._frame_times_ms.extend(float(x) for x in batch)
        return {}

    def stop(self) -> Dict[str, BenchmarkMeasurement]:
        self._running = False
        if not self._frame_times_ms:
            reason = self.last_error or "No frame-time samples captured."
            return {
                name: _unavailable(
                    name, "fps" if "fps" in name else "ms", self.source_name, reason
                )
                for name in self.metric_names
            }
        try:
            stats = analyze_within_run_frame_times(
                self._frame_times_ms, source=self.source_name
            )
            return stats.measurements
        except BenchmarkStatsError as exc:
            self.last_error = str(exc)
            return {
                name: _unavailable(
                    name, "fps" if "fps" in name else "ms", self.source_name, str(exc)
                )
                for name in self.metric_names
            }


class TemperaturePowerCollector(MetricCollector):
    """Sensor-only temperature/package-power collector (never guesses from TDP)."""

    collector_id = "temperature_power"
    metric_names = ("package_power_w", "apu_temperature_c")
    source_name = "win32_sensor"
    calculation_method = "direct sensor reading only (never inferred from TDP)"

    def __init__(
        self,
        *,
        sensor_reader: Optional[Callable[[], Dict[str, Optional[float]]]] = None,
    ) -> None:
        super().__init__()
        self._reader = sensor_reader
        self._power_samples: List[float] = []
        self._temp_samples: List[float] = []

    def is_available(self) -> CollectorAvailability:
        if self._reader is None:
            return CollectorAvailability(
                False, "No supported package-power or temperature sensor exposed."
            )
        reading = self._reader()
        if reading.get("package_power_w") is None and reading.get("apu_temperature_c") is None:
            return CollectorAvailability(False, "Sensor returned no temperature or power readings.")
        return CollectorAvailability(True)

    def start(self, pid: Optional[int] = None) -> None:
        self.last_error = ""
        self._power_samples = []
        self._temp_samples = []
        avail = self.is_available()
        if not avail.available:
            self.last_error = avail.reason
            raise RuntimeError(avail.reason)
        self._running = True

    def sample(self) -> Dict[str, BenchmarkMeasurement]:
        if not self._running or self._reader is None:
            return {}
        reading = self._reader()
        if reading.get("package_power_w") is not None:
            self._power_samples.append(float(reading["package_power_w"]))
        if reading.get("apu_temperature_c") is not None:
            self._temp_samples.append(float(reading["apu_temperature_c"]))
        return {}

    def stop(self) -> Dict[str, BenchmarkMeasurement]:
        self._running = False
        out: Dict[str, BenchmarkMeasurement] = {}
        if self._power_samples:
            out["package_power_w"] = BenchmarkMeasurement(
                metric_name="package_power_w",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="W",
                source=self.source_name,
                value=statistics.fmean(self._power_samples),
                samples=tuple(self._power_samples),
                sample_count=len(self._power_samples),
                calculation_method=self.calculation_method,
            )
        else:
            out["package_power_w"] = _unavailable(
                "package_power_w", "W", self.source_name,
                self.last_error or "Package power sensor unavailable.",
            )
        if self._temp_samples:
            out["apu_temperature_c"] = BenchmarkMeasurement(
                metric_name="apu_temperature_c",
                status=MEASUREMENT_STATUS_MEASURED,
                unit="C",
                source=self.source_name,
                value=statistics.fmean(self._temp_samples),
                samples=tuple(self._temp_samples),
                sample_count=len(self._temp_samples),
                calculation_method=self.calculation_method,
            )
        else:
            out["apu_temperature_c"] = _unavailable(
                "apu_temperature_c", "C", self.source_name,
                self.last_error or "Temperature sensor unavailable.",
            )
        return out


def _infer_metric_unit(metric_name: str) -> str:
    """Infer standard measurement unit from a metric name."""
    if "fps" in metric_name:
        return "fps"
    if metric_name.endswith("_ms"):
        return "ms"
    if "percent" in metric_name:
        return "%"
    if metric_name.endswith("_mb"):
        return "MB"
    if metric_name.endswith("_mw"):
        return "mW"
    if metric_name.endswith("_w"):
        return "W"
    if metric_name.endswith("_c"):
        return "C"
    return ""


class CollectorSuite:
    """Coordinates independent collectors so one failure never breaks others."""

    def __init__(self, collectors: Sequence[MetricCollector]) -> None:
        self.collectors: Tuple[MetricCollector, ...] = tuple(collectors)
        self.active_collectors: List[MetricCollector] = []
        self.errors: Dict[str, str] = {}
        self.unavailable_metrics: Dict[str, BenchmarkMeasurement] = {}

    def start(self, pid: Optional[int] = None) -> None:
        self.active_collectors = []
        self.errors = {}
        self.unavailable_metrics = {}
        for col in self.collectors:
            try:
                avail = col.is_available()
                if not avail.available:
                    self.errors[col.collector_id] = avail.reason
                    for m in col.metric_names:
                        self.unavailable_metrics[m] = _unavailable(
                            m, _infer_metric_unit(m), col.source_name, avail.reason
                        )
                    continue
                col.start(pid=pid)
                self.active_collectors.append(col)
            except Exception as exc:
                self.errors[col.collector_id] = str(exc)
                for m in col.metric_names:
                    self.unavailable_metrics[m] = _unavailable(
                        m, _infer_metric_unit(m), col.source_name, str(exc)
                    )

    def sample(self) -> None:
        for col in list(self.active_collectors):
            try:
                col.sample()
            except Exception as exc:
                col.last_error = str(exc)
                self.errors[col.collector_id] = str(exc)

    def stop(self) -> Dict[str, BenchmarkMeasurement]:
        results: Dict[str, BenchmarkMeasurement] = dict(self.unavailable_metrics)
        for col in self.active_collectors:
            try:
                stopped = col.stop()
                results.update(stopped)
            except Exception as exc:
                self.errors[col.collector_id] = str(exc)
                for m in col.metric_names:
                    if m not in results:
                        results[m] = _unavailable(m, _infer_metric_unit(m), col.source_name, str(exc))
        self.active_collectors = []
        return results
