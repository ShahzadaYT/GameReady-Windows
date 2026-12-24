"""device.py — which device this is, read through documented, read-only interfaces.

Recommendations are evidence about specific hardware, so TravelReady has to know
the hardware it runs on, precisely. "Is this a ROG Ally?" is not precise
enough: the 2023 ROG Ally (model RC71L) shipped with a Ryzen Z1 Extreme *or* a
Ryzen Z1 with a third of the GPU, and the ROG Xbox Ally models (RC73) come with
a Ryzen Z2 A or a Ryzen AI Z2 Extreme. The model code says which product; only
the CPU name says which of the two.

What is read, all of it read-only and all through documented interfaces:

* CIM classes ``Win32_ComputerSystem``, ``Win32_BaseBoard``, ``Win32_BIOS``,
  ``Win32_Processor``, ``Win32_PhysicalMemory`` and ``Win32_VideoController``,
  in one PowerShell call;
* the display adapter's ``HardwareInformation.qwMemorySize`` registry value,
  the memory the driver reports as dedicated to the GPU (on an APU, the
  reservation set in Armoury Crate — to be confirmed on each device);
* ``GetSystemPowerStatus`` for battery or mains.

A probe that cannot run is recorded in ``problems`` and its fields stay empty:
"could not read" is never reported as "not present".

Which class the rest of TravelReady uses is decided in one place,
:func:`resolve_device`: an explicit ``TRAVELREADY_DEVICE`` environment value,
then the user's saved choice, then detection, then ``unknown``. Unknown is the
safe answer — recommendations are then shown for reference and never applied.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Sequence

from .optimiser.model import (
    DEVICE_ROG_ALLY, DEVICE_ROG_ALLY_X, DEVICE_ROG_ALLY_Z1, DEVICE_ROG_XBOX_ALLY,
    DEVICE_ROG_XBOX_ALLY_X, DEVICE_UNKNOWN, KNOWN_DEVICES, device_name,
)

IS_WINDOWS = sys.platform.startswith("win")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_WINDOWS else 0

#: Set to a device class to force it (tests, support sessions). Takes
#: precedence over the saved preference and over detection.
ENV_OVERRIDE = "TRAVELREADY_DEVICE"

POWER_BATTERY = "battery"
POWER_AC = "ac"
POWER_UNKNOWN = "unknown"

# --------------------------------------------------------------------------
# the specification record
# --------------------------------------------------------------------------


@dataclass
class GpuInfo:
    name: str = ""
    vendor: str = ""
    driver_version: str = ""
    width: Optional[int] = None
    height: Optional[int] = None
    refresh_hz: Optional[int] = None
    memory_bytes: Optional[int] = None

    @property
    def display_mode(self) -> str:
        if self.width and self.height:
            hz = f" @ {self.refresh_hz} Hz" if self.refresh_hz else ""
            return f"{self.width}x{self.height}{hz}"    # ASCII: cp437 consoles
        return ""


@dataclass
class DeviceSpec:
    """Everything detection established about this machine."""

    manufacturer: str = ""
    model: str = ""
    sku: str = ""
    baseboard: str = ""
    bios: str = ""
    cpu: str = ""
    cpu_cores: Optional[int] = None
    cpu_threads: Optional[int] = None
    ram_installed_bytes: Optional[int] = None
    ram_visible_bytes: Optional[int] = None
    gpus: List[GpuInfo] = field(default_factory=list)
    power_source: str = POWER_UNKNOWN
    has_battery: Optional[bool] = None
    battery_percent: Optional[int] = None
    probed_at: str = ""
    problems: List[str] = field(default_factory=list)

    @property
    def gpu(self) -> GpuInfo:
        """The GPU that drives the display: one with a display mode, preferring AMD."""
        if not self.gpus:
            return GpuInfo()
        with_mode = [g for g in self.gpus if g.width and g.height]
        pool = with_mode or self.gpus
        amd = [g for g in pool if "amd" in g.vendor.lower() or "radeon" in g.name.lower()
               or "advanced micro devices" in g.vendor.lower()]
        return (amd or pool)[0]

    @property
    def ram_installed_gb(self) -> Optional[float]:
        return _gb(self.ram_installed_bytes)

    @property
    def ram_visible_gb(self) -> Optional[float]:
        return _gb(self.ram_visible_bytes)

    @property
    def gpu_memory_gb(self) -> Optional[float]:
        return _gb(self.gpu.memory_bytes)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["gpus"] = [asdict(g) for g in self.gpus]
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "DeviceSpec":
        data = dict(data or {})
        gpus = [GpuInfo(**{k: v for k, v in g.items() if k in GpuInfo.__dataclass_fields__})
                for g in data.pop("gpus", []) or [] if isinstance(g, dict)]
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(gpus=gpus, **known)


def _gb(value: Optional[int]) -> Optional[float]:
    if not value:
        return None
    return round(value / (1024 ** 3), 1)


# --------------------------------------------------------------------------
# parsing (pure, tested off Windows)
# --------------------------------------------------------------------------

def _int(value) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _text(value) -> str:
    return str(value or "").strip()


def _as_list(value) -> list:
    """PowerShell serialises a one-element array inconsistently; normalise it."""
    if value is None:
        return []
    if isinstance(value, dict) and "value" in value and isinstance(value["value"], list):
        return value["value"]
    if isinstance(value, dict):
        return [value]
    return list(value) if isinstance(value, list) else []


def parse_cim(payload: dict) -> DeviceSpec:
    """Build a :class:`DeviceSpec` from the probe's JSON object."""
    payload = payload if isinstance(payload, dict) else {}
    spec = DeviceSpec(
        manufacturer=_text(payload.get("Manufacturer")),
        model=_text(payload.get("Model")),
        sku=_text(payload.get("SKU")),
        baseboard=_text(payload.get("BaseBoard")),
        bios=_text(payload.get("Bios")),
        cpu=re.sub(r"\s+", " ", _text(payload.get("Cpu"))),
        cpu_cores=_int(payload.get("Cores")),
        cpu_threads=_int(payload.get("Threads")),
        ram_installed_bytes=_int(payload.get("RamInstalled")),
        ram_visible_bytes=_int(payload.get("RamVisible")),
    )
    for item in _as_list(payload.get("Gpus")):
        if not isinstance(item, dict):
            continue
        spec.gpus.append(GpuInfo(
            name=_text(item.get("Name")),
            vendor=_text(item.get("Vendor")),
            driver_version=_text(item.get("DriverVersion")),
            width=_int(item.get("Width")),
            height=_int(item.get("Height")),
            refresh_hz=_int(item.get("RefreshHz")),
        ))
    return spec


def parse_power(ac_line: int, battery_flag: int, percent: int) -> Dict[str, object]:
    """Interpret ``SYSTEM_POWER_STATUS``: 255 means unknown for every field."""
    no_battery = battery_flag != 255 and bool(battery_flag & 128)
    source = {0: POWER_BATTERY, 1: POWER_AC}.get(ac_line, POWER_UNKNOWN)
    return {
        "power_source": source,
        "has_battery": None if battery_flag == 255 else not no_battery,
        "battery_percent": None if (percent == 255 or no_battery) else int(percent),
    }


def attach_gpu_memory(spec: DeviceSpec, sizes: Dict[str, int]) -> None:
    """Attach registry memory sizes to GPUs by driver description."""
    for gpu in spec.gpus:
        size = sizes.get(gpu.name)
        if size:
            gpu.memory_bytes = size


# --------------------------------------------------------------------------
# classification (pure)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class DeviceClassification:
    """Which device class this is, and why TravelReady thinks so."""

    device_class: str
    reason: str
    origin: str = "detected"        # detected | override | environment | unknown
    #: A handheld line that was recognised when the exact model was not.
    family: str = ""

    @property
    def name(self) -> str:
        return device_name(self.device_class)

    @property
    def known(self) -> bool:
        return self.device_class in KNOWN_DEVICES


def _apu(cpu: str) -> str:
    """``z1e`` / ``z1`` / ``z2e`` / ``z2a`` from a CPU name, or ``''``."""
    text = cpu.upper()
    if re.search(r"\bZ1\s+EXTREME\b", text):
        return "z1e"
    if re.search(r"\bZ2\s+EXTREME\b", text):
        return "z2e"
    if re.search(r"\bZ2\s+A\b", text):
        return "z2a"
    if re.search(r"\bZ1\b", text):
        return "z1"
    return ""


def classify(spec: DeviceSpec) -> DeviceClassification:
    """Decide the device class from the model code and, where needed, the CPU.

    Deliberately narrow: only models whose codes are published by ASUS are
    recognised. A CPU name alone is never enough — a Legion Go also has a
    Ryzen Z1 Extreme.
    """
    identity = " ".join([spec.model, spec.baseboard, spec.sku]).upper()
    apu = _apu(spec.cpu)
    cpu_note = f"CPU '{spec.cpu}'" if spec.cpu else "the CPU name could not be read"
    shown = spec.model or spec.baseboard or spec.sku

    if not identity.strip():
        return DeviceClassification(DEVICE_UNKNOWN,
                                    "The system model could not be read.", "unknown")

    if "RC72LA" in identity or re.search(r"\bROG ALLY X\b", identity) and "XBOX" not in identity:
        return DeviceClassification(DEVICE_ROG_ALLY_X, f"Model '{shown}' is the ROG Ally X.")

    if "RC71L" in identity or ("ROG ALLY" in identity and "XBOX" not in identity):
        if apu == "z1e":
            return DeviceClassification(DEVICE_ROG_ALLY,
                                        f"Model '{shown}' with {cpu_note}: the Z1 Extreme ROG Ally.")
        if apu == "z1":
            return DeviceClassification(DEVICE_ROG_ALLY_Z1,
                                        f"Model '{shown}' with {cpu_note}: the Ryzen Z1 ROG Ally.")
        return DeviceClassification(
            DEVICE_UNKNOWN,
            f"Model '{shown}' is a ROG Ally, which was sold with a Ryzen Z1 or a Z1 "
            f"Extreme, and {cpu_note} does not say which.", "unknown", "ROG Ally")

    if "RC73XA" in identity:
        return DeviceClassification(DEVICE_ROG_XBOX_ALLY_X,
                                    f"Model '{shown}' is the ROG Xbox Ally X.")
    if "RC73YA" in identity:
        return DeviceClassification(DEVICE_ROG_XBOX_ALLY,
                                    f"Model '{shown}' is the ROG Xbox Ally.")
    if "RC73" in identity or "ROG XBOX ALLY" in identity:
        if apu == "z2e":
            return DeviceClassification(DEVICE_ROG_XBOX_ALLY_X,
                                        f"Model '{shown}' with {cpu_note}: the ROG Xbox Ally X.")
        if apu == "z2a":
            return DeviceClassification(DEVICE_ROG_XBOX_ALLY,
                                        f"Model '{shown}' with {cpu_note}: the ROG Xbox Ally.")
        return DeviceClassification(
            DEVICE_UNKNOWN,
            f"Model '{shown}' is a ROG Xbox Ally, and {cpu_note} does not say which "
            f"of the two models.", "unknown", "ROG Xbox Ally")

    return DeviceClassification(
        DEVICE_UNKNOWN,
        f"Model '{shown}' is not a ROG Ally model TravelReady recognises.", "unknown")


# --------------------------------------------------------------------------
# probing (Windows)
# --------------------------------------------------------------------------

_PROBE_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$cs = Get-CimInstance -ClassName Win32_ComputerSystem
$bb = Get-CimInstance -ClassName Win32_BaseBoard
$bios = Get-CimInstance -ClassName Win32_BIOS
$cpu = @(Get-CimInstance -ClassName Win32_Processor)[0]
$mem = (Get-CimInstance -ClassName Win32_PhysicalMemory | Measure-Object -Property Capacity -Sum).Sum
$gpus = @(Get-CimInstance -ClassName Win32_VideoController | ForEach-Object {
  [pscustomobject]@{ Name = $_.Name; Vendor = $_.AdapterCompatibility;
    DriverVersion = $_.DriverVersion; Width = $_.CurrentHorizontalResolution;
    Height = $_.CurrentVerticalResolution; RefreshHz = $_.CurrentRefreshRate } })
[pscustomobject]@{ Manufacturer = $cs.Manufacturer; Model = $cs.Model;
  SKU = $cs.SystemSKUNumber; RamVisible = $cs.TotalPhysicalMemory; RamInstalled = $mem;
  BaseBoard = $bb.Product; Bios = $bios.SMBIOSBIOSVersion; Cpu = $cpu.Name;
  Cores = $cpu.NumberOfCores; Threads = $cpu.NumberOfLogicalProcessors;
  Gpus = $gpus } | ConvertTo-Json -Depth 4 -Compress
"""

#: Display adapters' class key. Read-only; subkeys 0000, 0001, ... per adapter.
_DISPLAY_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


def _run_cim(timeout: int = 25) -> Optional[dict]:
    exe = os.environ.get("TRAVELREADY_POWERSHELL") or "powershell"
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", _PROBE_SCRIPT],
            capture_output=True, timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    if not text:
        return None
    try:
        data = json.loads(text[text.find("{"):])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _read_gpu_memory() -> Dict[str, int]:
    """``{adapter description: bytes}`` from the driver's registry entries."""
    try:
        import winreg
    except ImportError:
        return {}
    sizes: Dict[str, int] = {}
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS)
    except OSError:
        return sizes
    with root:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            if not name.isdigit():
                continue
            try:
                with winreg.OpenKey(root, name) as sub:
                    desc = str(winreg.QueryValueEx(sub, "DriverDesc")[0])
                    size = None
                    for value_name in ("HardwareInformation.qwMemorySize",
                                       "HardwareInformation.MemorySize"):
                        try:
                            raw = winreg.QueryValueEx(sub, value_name)[0]
                        except OSError:
                            continue
                        size = (int.from_bytes(raw[:8], "little")
                                if isinstance(raw, (bytes, bytearray)) else int(raw))
                        break
            except (OSError, ValueError):
                continue
            if desc and size:
                sizes[desc] = size
    return sizes


def _read_power() -> Optional[Dict[str, object]]:
    try:
        import ctypes
        from ctypes import wintypes

        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [("ACLineStatus", wintypes.BYTE), ("BatteryFlag", wintypes.BYTE),
                        ("BatteryLifePercent", wintypes.BYTE),
                        ("SystemStatusFlag", wintypes.BYTE),
                        ("BatteryLifeTime", wintypes.DWORD),
                        ("BatteryFullLifeTime", wintypes.DWORD)]

        status = SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return None
        return parse_power(status.ACLineStatus & 0xFF, status.BatteryFlag & 0xFF,
                           status.BatteryLifePercent & 0xFF)
    except (AttributeError, OSError, ValueError):
        return None


def probe(*, cim: Optional[Callable[[], Optional[dict]]] = None,
          gpu_memory: Optional[Callable[[], Dict[str, int]]] = None,
          power: Optional[Callable[[], Optional[dict]]] = None) -> DeviceSpec:
    """Read this machine's specification. Read-only; never raises.

    The three readers are parameters so the whole path is testable off Windows.
    """
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if cim is None and not IS_WINDOWS:
        return DeviceSpec(probed_at=now,
                          problems=[f"not Windows ({sys.platform}); nothing to probe"])
    reader = cim or _run_cim
    payload = reader()
    if payload is None:
        spec = DeviceSpec(problems=["the system information query (CIM) returned nothing"])
    else:
        spec = parse_cim(payload)
    spec.probed_at = now

    try:
        attach_gpu_memory(spec, (gpu_memory or _read_gpu_memory)())
    except Exception as exc:                     # a registry oddity must not stop detection
        spec.problems.append(f"GPU memory could not be read: {exc}")
    if spec.gpus and not any(g.memory_bytes for g in spec.gpus):
        spec.problems.append("GPU memory reservation could not be read")

    state = (power or _read_power)()
    if state is None:
        spec.problems.append("battery and power state could not be read")
    else:
        spec.power_source = str(state.get("power_source") or POWER_UNKNOWN)
        spec.has_battery = state.get("has_battery")      # type: ignore[assignment]
        spec.battery_percent = state.get("battery_percent")  # type: ignore[assignment]
    return spec


# --------------------------------------------------------------------------
# the device TravelReady acts for
# --------------------------------------------------------------------------

_CACHED: Optional[DeviceSpec] = None


def current_spec(*, refresh: bool = False) -> DeviceSpec:
    """This machine's specification, probed once per process."""
    global _CACHED
    if _CACHED is None or refresh:
        _CACHED = probe()
    return _CACHED


def resolve_device(*, spec: Optional[DeviceSpec] = None,
                   override: Optional[str] = None,
                   env: Optional[Dict[str, str]] = None) -> DeviceClassification:
    """The device class every decision uses, and where that answer came from.

    Order: ``TRAVELREADY_DEVICE``, the saved preference, detection, unknown. An
    override naming a class TravelReady does not know is ignored, with the reason
    reported, rather than trusted.
    """
    environ = os.environ if env is None else env
    forced = str(environ.get(ENV_OVERRIDE, "") or "").strip().lower()
    if forced:
        if forced in KNOWN_DEVICES or forced == DEVICE_UNKNOWN:
            return DeviceClassification(forced, f"Set by {ENV_OVERRIDE}.", "environment")
    if override is None:
        from .preferences import Preferences

        override = Preferences.load().device_override
    chosen = str(override or "").strip().lower()
    if chosen in KNOWN_DEVICES:
        return DeviceClassification(chosen, "Chosen in Settings.", "override")
    detected = classify(spec if spec is not None else current_spec())
    if chosen and chosen not in KNOWN_DEVICES:
        return DeviceClassification(
            detected.device_class,
            f"{detected.reason} (The saved choice '{chosen}' is not a device "
            f"TravelReady knows, so it was ignored.)", detected.origin)
    return detected


def current_device_class() -> str:
    """Shorthand for the device class decisions are made for."""
    return resolve_device().device_class


def describe(spec: DeviceSpec, classification: DeviceClassification) -> str:
    """A plain-text device report for the CLI and Diagnostics."""
    def line(label: str, value) -> str:
        return f"  {label:<20} {value if value not in (None, '') else 'could not be read'}"

    gpu = spec.gpu
    ram = (f"{spec.ram_installed_gb:g} GB installed" if spec.ram_installed_gb else "")
    if spec.ram_visible_gb:
        ram += (", " if ram else "") + f"{spec.ram_visible_gb:g} GB visible to Windows"
    battery = ""
    if spec.has_battery is False:
        battery = "no battery"
    elif spec.battery_percent is not None:
        battery = f"{spec.battery_percent}%"
    lines = [
        f"Device: {classification.name}",
        f"  {classification.reason}",
        "",
        line("Manufacturer", spec.manufacturer),
        line("Model", spec.model),
        line("Baseboard", spec.baseboard),
        line("SKU", spec.sku),
        line("BIOS", spec.bios),
        line("CPU", spec.cpu + (f" ({spec.cpu_cores} cores, {spec.cpu_threads} threads)"
                                if spec.cpu and spec.cpu_cores else "")),
        line("GPU", gpu.name),
        line("GPU driver", gpu.driver_version),
        line("GPU memory", f"{spec.gpu_memory_gb:g} GB" if spec.gpu_memory_gb else ""),
        line("Memory", ram),
        line("Display mode", gpu.display_mode),
        line("Power", spec.power_source if spec.power_source != POWER_UNKNOWN else ""),
        line("Battery", battery),
    ]
    if spec.problems:
        lines.append("")
        lines.append("Could not determine:")
        lines.extend(f"  - {p}" for p in spec.problems)
    return "\n".join(lines)
