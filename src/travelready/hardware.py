"""hardware.py — hardware capability and device context detection.

Separates static processor-family specifications (:class:`ProcessorFamilySpec`)
from runtime device-specific characteristics (:class:`DeviceContext`): memory,
GPU adapters, display, power source, and battery telemetry where exposed by
Windows.

Design invariants:
- Unavailable values are represented honestly as ``None`` or ``"unknown"``,
  never guessed.
- GPU registry memory size (``HardwareInformation.qwMemorySize`` or
  ``AdapterRAM``) is recorded separately as ``reported_adapter_ram_mb`` and is
  NEVER treated as equivalent to configured UMA allocation or usable VRAM on an
  APU.
- No fixed TDP recommendations or speculative performance scaling factors are
  stored here.
- Zero external runtime dependencies: Python standard library only.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .device import DeviceSpec, classify

IS_WINDOWS = sys.platform.startswith("win")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_WINDOWS else 0

UNKNOWN = "unknown"

_DISPLAY_CLASS_GUID = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
_BIOS_KEY = r"HARDWARE\DESCRIPTION\System\BIOS"
_CPU0_KEY = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"


# --------------------------------------------------------------------------
# Processor-family catalog (static architectural facts only)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ProcessorFamilySpec:
    """Static architectural specification for a processor / GPU family.

    Intentionally excludes device-specific properties (RAM, battery, display),
    fixed TDP recommendations, and speculative performance scaling factors.
    """

    family_id: str
    vendor: str
    display_name: str
    cpu_arch: str = UNKNOWN
    gpu_arch: str = UNKNOWN
    is_apu: bool = False
    tier: str = UNKNOWN  # "primary" | "secondary" | "extensible" | "unknown"


PROCESSOR_FAMILIES: Dict[str, ProcessorFamilySpec] = {
    "amd_ryzen_z1_extreme": ProcessorFamilySpec(
        family_id="amd_ryzen_z1_extreme",
        vendor="amd",
        display_name="AMD Ryzen Z1 Extreme",
        cpu_arch="Zen 4",
        gpu_arch="RDNA 3 (Radeon 780M class)",
        is_apu=True,
        tier="primary",
    ),
    "amd_ryzen_z2_extreme": ProcessorFamilySpec(
        family_id="amd_ryzen_z2_extreme",
        vendor="amd",
        display_name="AMD Ryzen Z2 Extreme",
        cpu_arch="Zen 5",
        gpu_arch="RDNA 3.5 (Radeon 890M class)",
        is_apu=True,
        tier="primary",
    ),
    "amd_ryzen_z1": ProcessorFamilySpec(
        family_id="amd_ryzen_z1",
        vendor="amd",
        display_name="AMD Ryzen Z1",
        cpu_arch="Zen 4",
        gpu_arch="RDNA 3 (Radeon 740M class)",
        is_apu=True,
        tier="secondary",
    ),
    "amd_ryzen_z2": ProcessorFamilySpec(
        family_id="amd_ryzen_z2",
        vendor="amd",
        display_name="AMD Ryzen Z2",
        cpu_arch="Zen 4",
        gpu_arch="RDNA 3 (Radeon 780M class)",
        is_apu=True,
        tier="secondary",
    ),
    "amd_ryzen_apu": ProcessorFamilySpec(
        family_id="amd_ryzen_apu",
        vendor="amd",
        display_name="AMD Ryzen APU",
        cpu_arch="Zen",
        gpu_arch="Radeon Graphics",
        is_apu=True,
        tier="extensible",
    ),
    "intel_igpu": ProcessorFamilySpec(
        family_id="intel_igpu",
        vendor="intel",
        display_name="Intel Integrated Graphics",
        cpu_arch="Intel Core",
        gpu_arch="Intel Arc / Iris Xe / UHD",
        is_apu=True,
        tier="extensible",
    ),
    "intel_arc_dgpu": ProcessorFamilySpec(
        family_id="intel_arc_dgpu",
        vendor="intel",
        display_name="Intel Arc Discrete GPU",
        cpu_arch=UNKNOWN,
        gpu_arch="Intel Arc",
        is_apu=False,
        tier="extensible",
    ),
    "nvidia_dgpu": ProcessorFamilySpec(
        family_id="nvidia_dgpu",
        vendor="nvidia",
        display_name="NVIDIA Discrete GPU",
        cpu_arch=UNKNOWN,
        gpu_arch="NVIDIA GeForce / RTX",
        is_apu=False,
        tier="extensible",
    ),
    "amd_dgpu": ProcessorFamilySpec(
        family_id="amd_dgpu",
        vendor="amd",
        display_name="AMD Radeon Discrete GPU",
        cpu_arch=UNKNOWN,
        gpu_arch="AMD Radeon RX",
        is_apu=False,
        tier="extensible",
    ),
    UNKNOWN: ProcessorFamilySpec(
        family_id=UNKNOWN,
        vendor=UNKNOWN,
        display_name="Unknown Processor / GPU Family",
        cpu_arch=UNKNOWN,
        gpu_arch=UNKNOWN,
        is_apu=False,
        tier=UNKNOWN,
    ),
}


# --------------------------------------------------------------------------
# Device-specific runtime structures
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class GpuAdapterInfo:
    """One display/GPU adapter detected on the system."""

    name: str
    vendor: str = UNKNOWN
    adapter_type: str = UNKNOWN  # "integrated" | "discrete" | "unknown"
    driver_version: str = ""
    # Raw value reported by Windows registry (qwMemorySize / AdapterRAM).
    # On APUs this is NOT equivalent to configured UMA allocation or usable VRAM.
    reported_adapter_ram_mb: Optional[int] = None
    # Populated only for discrete GPUs with reliable 64-bit VRAM reporting.
    dedicated_vram_mb: Optional[int] = None
    # Populated only when configured UMA allocation is reliably detectable.
    configured_uma_mb: Optional[int] = None
    # Populated only when shared GPU memory is explicitly reported.
    shared_gpu_memory_mb: Optional[int] = None


@dataclass(frozen=True)
class MemoryContext:
    """Distinguished system and graphics memory fields."""

    physical_ram_mb: Optional[int] = None
    available_ram_mb: Optional[int] = None
    configured_uma_mb: Optional[int] = None
    dedicated_vram_mb: Optional[int] = None
    shared_gpu_memory_mb: Optional[int] = None


@dataclass(frozen=True)
class DisplayContext:
    """Primary display resolution and refresh rate."""

    width: Optional[int] = None
    height: Optional[int] = None
    refresh_hz: Optional[int] = None
    is_primary: bool = True


@dataclass(frozen=True)
class BatteryContext:
    """Power source and battery metrics where exposed by Windows."""

    present: Optional[bool] = None
    power_source: str = UNKNOWN  # "ac" | "battery" | "unknown"
    charge_percent: Optional[int] = None
    design_capacity_mwh: Optional[int] = None
    full_charged_capacity_mwh: Optional[int] = None
    discharge_rate_mw: Optional[int] = None


@dataclass(frozen=True)
class DeviceContext:
    """Complete hardware snapshot for the current machine."""

    device_id: str
    device_label: str
    manufacturer: str
    product_name: str
    form_factor: str  # "handheld" | "laptop" | "desktop" | "unknown"
    processor_name: str
    processor_family: ProcessorFamilySpec
    memory: MemoryContext
    gpus: Tuple[GpuAdapterInfo, ...] = ()
    display: DisplayContext = field(default_factory=DisplayContext)
    battery: BatteryContext = field(default_factory=BatteryContext)
    is_windows: bool = IS_WINDOWS
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------
# Injectable probe backend (enables pure mocked unit tests)
# --------------------------------------------------------------------------

@dataclass
class HardwareProbeBackend:
    """Injectable OS probes. Defaults use Windows stdlib APIs when on Windows."""

    is_windows: bool = IS_WINDOWS
    read_bios_info: Optional[Callable[[], Tuple[str, str]]] = None
    read_processor_name: Optional[Callable[[], str]] = None
    read_memory_status: Optional[Callable[[], Tuple[Optional[int], Optional[int]]]] = None
    read_gpu_adapters: Optional[Callable[[], List[GpuAdapterInfo]]] = None
    read_display_mode: Optional[Callable[[], DisplayContext]] = None
    read_power_status: Optional[Callable[[], BatteryContext]] = None
    read_battery_wmi: Optional[Callable[[], Dict[str, Optional[int]]]] = None


# --------------------------------------------------------------------------
# Low-level Windows stdlib probes
# --------------------------------------------------------------------------

def _read_hklm_str(subkey: str, value_name: str) -> str:
    if not IS_WINDOWS:
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return str(val).strip() if val is not None else ""
    except OSError:
        return ""


def _win_read_bios_info() -> Tuple[str, str]:
    manufacturer = _read_hklm_str(_BIOS_KEY, "SystemManufacturer")
    product = _read_hklm_str(_BIOS_KEY, "SystemProductName")
    return manufacturer, product


def _win_read_processor_name() -> str:
    name = _read_hklm_str(_CPU0_KEY, "ProcessorNameString")
    if name:
        return name
    return str(os.environ.get("PROCESSOR_IDENTIFIER") or "").strip()


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.wintypes.DWORD),
        ("dwMemoryLoad", ctypes.wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _win_read_memory_status() -> Tuple[Optional[int], Optional[int]]:
    if not IS_WINDOWS:
        return None, None
    try:
        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            total_mb = int(stat.ullTotalPhys // (1024 * 1024))
            avail_mb = int(stat.ullAvailPhys // (1024 * 1024))
            return total_mb, avail_mb
    except Exception:
        pass
    return None, None


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", ctypes.wintypes.DWORD),
        ("BatteryFullLifeTime", ctypes.wintypes.DWORD),
    ]


def _win_read_power_status() -> BatteryContext:
    if not IS_WINDOWS:
        return BatteryContext()
    try:
        status = _SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return BatteryContext()
        ac_raw = status.ACLineStatus & 0xFF
        flag_raw = status.BatteryFlag & 0xFF
        pct_raw = status.BatteryLifePercent & 0xFF

        if ac_raw == 1:
            power_source = "ac"
        elif ac_raw == 0:
            power_source = "battery"
        else:
            power_source = UNKNOWN

        if flag_raw == 255:
            present: Optional[bool] = None
        elif (flag_raw & 128) != 0:
            present = False
        else:
            present = True

        charge_percent = int(pct_raw) if 0 <= pct_raw <= 100 else None
        return BatteryContext(
            present=present,
            power_source=power_source,
            charge_percent=charge_percent,
        )
    except Exception:
        return BatteryContext()


def _win_read_battery_wmi() -> Dict[str, Optional[int]]:
    """Query battery design/full-charged capacity and discharge rate via CIM if exposed."""
    out: Dict[str, Optional[int]] = {
        "design_capacity_mwh": None,
        "full_charged_capacity_mwh": None,
        "discharge_rate_mw": None,
    }
    if not IS_WINDOWS:
        return out
    script = (
        "$res = @{}; "
        "try { $s = Get-CimInstance -Namespace root/wmi -ClassName BatteryStaticData -ErrorAction Stop | Select-Object -First 1; "
        "if ($s -and $s.DesignedCapacity -gt 0) { $res.design = [int]$s.DesignedCapacity } } catch {}; "
        "try { $f = Get-CimInstance -Namespace root/wmi -ClassName BatteryFullChargedCapacity -ErrorAction Stop | Select-Object -First 1; "
        "if ($f -and $f.FullChargedCapacity -gt 0) { $res.full = [int]$f.FullChargedCapacity } } catch {}; "
        "try { $b = Get-CimInstance -Namespace root/wmi -ClassName BatteryStatus -ErrorAction Stop | Select-Object -First 1; "
        "if ($b -and $b.DischargeRate -gt 0 -and $b.DischargeRate -lt 1000000) { $res.discharge = [int]$b.DischargeRate } } catch {}; "
        "$res | ConvertTo-Json -Compress"
    )
    try:
        exe = os.environ.get("TRAVELREADY_POWERSHELL") or "powershell"
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=8, creationflags=_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout.strip())
            if isinstance(data, dict):
                if isinstance(data.get("design"), int) and data["design"] > 0:
                    out["design_capacity_mwh"] = data["design"]
                if isinstance(data.get("full"), int) and data["full"] > 0:
                    out["full_charged_capacity_mwh"] = data["full"]
                if isinstance(data.get("discharge"), int) and data["discharge"] > 0:
                    out["discharge_rate_mw"] = data["discharge"]
    except Exception:
        pass
    return out


class _DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", ctypes.wintypes.WORD),
        ("dmDriverVersion", ctypes.wintypes.WORD),
        ("dmSize", ctypes.wintypes.WORD),
        ("dmDriverExtra", ctypes.wintypes.WORD),
        ("dmFields", ctypes.wintypes.DWORD),
        ("dmPositionX", ctypes.c_long),
        ("dmPositionY", ctypes.c_long),
        ("dmDisplayOrientation", ctypes.wintypes.DWORD),
        ("dmDisplayFixedOutput", ctypes.wintypes.DWORD),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", ctypes.wintypes.WORD),
        ("dmBitsPerPel", ctypes.wintypes.DWORD),
        ("dmPelsWidth", ctypes.wintypes.DWORD),
        ("dmPelsHeight", ctypes.wintypes.DWORD),
        ("dmDisplayFlags", ctypes.wintypes.DWORD),
        ("dmDisplayFrequency", ctypes.wintypes.DWORD),
    ]


def _win_read_display_mode() -> DisplayContext:
    if not IS_WINDOWS:
        return DisplayContext()
    try:
        devmode = _DEVMODEW()
        devmode.dmSize = ctypes.sizeof(_DEVMODEW)
        # ENUM_CURRENT_SETTINGS = -1 (0xFFFFFFFF)
        if ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(devmode)):
            w = int(devmode.dmPelsWidth) or None
            h = int(devmode.dmPelsHeight) or None
            hz = int(devmode.dmDisplayFrequency) or None
            return DisplayContext(width=w, height=h, refresh_hz=hz, is_primary=True)
    except Exception:
        pass
    return DisplayContext()


def _parse_registry_ram_mb(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, int):
        return int(raw // (1024 * 1024)) if raw > 0 else None
    if isinstance(raw, (bytes, bytearray)) and len(raw) >= 4:
        val = int.from_bytes(raw[:8] if len(raw) >= 8 else raw[:4], "little", signed=False)
        return int(val // (1024 * 1024)) if val > 0 else None
    return None


def classify_gpu_vendor_and_type(name: str) -> Tuple[str, str]:
    """Classify GPU vendor and whether it is integrated, discrete, or unknown."""
    low = (name or "").lower()
    if not low or any(tok in low for tok in ("microsoft basic display", "remote display", "parsec", "virtual")):
        return UNKNOWN, UNKNOWN

    if "nvidia" in low or "geforce" in low or "quadro" in low or re.search(r"\b(rtx|gtx)\b", low):
        return "nvidia", "discrete"

    if "intel" in low:
        if re.search(r"\barc\b.*\b(a\d{3}|b\d{3}|pro)\b", low):
            return "intel", "discrete"
        if any(tok in low for tok in ("arc(tm) graphics", "arc graphics", "iris", "uhd", "hd graphics")):
            return "intel", "integrated"
        return "intel", UNKNOWN

    if "amd" in low or "radeon" in low or "ati " in low:
        # Known discrete desktop/mobile Radeon RX / PRO families
        if re.search(r"\bradeon(\(tm\))?\s*(rx|pro|vega\s+56|vega\s+64|r9|r7)\b", low):
            return "amd", "discrete"
        # Known APU integrated graphics families
        # Three-digit "M" names from 600 up are the graphics inside the processor.
        if re.search(r"\b[6-9]\d0m\b", low) or any(
                tok in low for tok in ("radeon(tm) graphics", "radeon graphics")):
            return "amd", "integrated"
        return "amd", UNKNOWN

    return UNKNOWN, UNKNOWN


def build_gpu_adapter_info(
    name: str,
    driver_version: str = "",
    qw_memory_size: Any = None,
    adapter_ram: Any = None,
    *,
    configured_uma_mb: Optional[int] = None,
    shared_gpu_memory_mb: Optional[int] = None,
) -> GpuAdapterInfo:
    """Construct GpuAdapterInfo without conflating registry memory size with UMA/usable VRAM."""
    vendor, adapter_type = classify_gpu_vendor_and_type(name)
    qw_mb = _parse_registry_ram_mb(qw_memory_size)
    legacy_mb = _parse_registry_ram_mb(adapter_ram)
    reported_mb = qw_mb if qw_mb is not None else legacy_mb

    # Only treat 64-bit qwMemorySize as dedicated VRAM when the adapter is discrete.
    # On APUs, registry memory size is NOT equivalent to configured UMA or usable VRAM.
    dedicated_vram_mb: Optional[int] = None
    if adapter_type == "discrete" and qw_mb is not None:
        dedicated_vram_mb = qw_mb

    return GpuAdapterInfo(
        name=name.strip(),
        vendor=vendor,
        adapter_type=adapter_type,
        driver_version=driver_version.strip(),
        reported_adapter_ram_mb=reported_mb,
        dedicated_vram_mb=dedicated_vram_mb,
        configured_uma_mb=configured_uma_mb,
        shared_gpu_memory_mb=shared_gpu_memory_mb,
    )


def _win_read_gpu_adapters() -> List[GpuAdapterInfo]:
    if not IS_WINDOWS:
        return []
    adapters: List[GpuAdapterInfo] = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS_GUID, 0, winreg.KEY_READ) as base:
            idx = 0
            while True:
                try:
                    sub = winreg.EnumKey(base, idx)
                except OSError:
                    break
                idx += 1
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(base, sub, 0, winreg.KEY_READ) as key:
                        def _q(val_name: str) -> Any:
                            try:
                                v, _ = winreg.QueryValueEx(key, val_name)
                                return v
                            except OSError:
                                return None

                        desc = _q("DriverDesc") or _q("HardwareInformation.AdapterString")
                        if not desc or not str(desc).strip():
                            continue
                        drv = str(_q("DriverVersion") or "")
                        qw_mem = _q("HardwareInformation.qwMemorySize")
                        adap_mem = _q("HardwareInformation.MemorySize")
                        adapters.append(build_gpu_adapter_info(
                            name=str(desc),
                            driver_version=drv,
                            qw_memory_size=qw_mem,
                            adapter_ram=adap_mem,
                        ))
                except OSError:
                    continue
    except OSError:
        return []
    return adapters


# --------------------------------------------------------------------------
# Classification & context assembly
# --------------------------------------------------------------------------

def classify_processor_family(
    processor_name: str,
    gpus: Sequence[GpuAdapterInfo] = (),
) -> ProcessorFamilySpec:
    """Identify the processor/GPU family from CPU name and detected GPUs."""
    cpu = (processor_name or "").lower()

    # Exact handheld Z-series checks first (word boundaries prevent false hits)
    if re.search(r"\bz2\s*extreme\b", cpu) or re.search(r"\bz2e\b", cpu):
        return PROCESSOR_FAMILIES["amd_ryzen_z2_extreme"]
    if re.search(r"\bz1\s*extreme\b", cpu) or re.search(r"\bz1e\b", cpu):
        return PROCESSOR_FAMILIES["amd_ryzen_z1_extreme"]
    if re.search(r"\bryzen\s+z2\b", cpu):
        return PROCESSOR_FAMILIES["amd_ryzen_z2"]
    if re.search(r"\bryzen\s+z1\b", cpu):
        return PROCESSOR_FAMILIES["amd_ryzen_z1"]

    # Check for discrete GPUs first (desktop / gaming laptop)
    for gpu in gpus:
        if gpu.adapter_type == "discrete":
            if gpu.vendor == "nvidia":
                return PROCESSOR_FAMILIES["nvidia_dgpu"]
            if gpu.vendor == "amd":
                return PROCESSOR_FAMILIES["amd_dgpu"]
            if gpu.vendor == "intel":
                return PROCESSOR_FAMILIES["intel_arc_dgpu"]

    # Check integrated APUs/iGPUs
    if "amd" in cpu or "ryzen" in cpu:
        if any(gpu.vendor == "amd" and gpu.adapter_type == "integrated" for gpu in gpus):
            return PROCESSOR_FAMILIES["amd_ryzen_apu"]
        if re.search(r"\b(7840u|7840hs|8840u|8840hs|6800u|6800h|hx\s*370|ai\s*9)\b", cpu):
            return PROCESSOR_FAMILIES["amd_ryzen_apu"]

    if "intel" in cpu or any(gpu.vendor == "intel" and gpu.adapter_type == "integrated" for gpu in gpus):
        if any(gpu.vendor == "intel" and gpu.adapter_type == "integrated" for gpu in gpus) or "intel" in cpu:
            return PROCESSOR_FAMILIES["intel_igpu"]

    return PROCESSOR_FAMILIES[UNKNOWN]


def _classify_form_factor(
    manufacturer: str,
    product_name: str,
    family: ProcessorFamilySpec,
    battery: BatteryContext,
) -> str:
    combined = f"{manufacturer} {product_name}".lower()
    handheld_tokens = (
        "rc71l", "rc72la", "rc73", "rog ally", "legion go", "msi claw",
        "claw a1m", "claw 8", "steam deck", "ayaneo", "onexplayer", "gpd win",
    )
    if any(tok in combined for tok in handheld_tokens):
        return "handheld"
    if family.family_id in ("amd_ryzen_z1_extreme", "amd_ryzen_z2_extreme", "amd_ryzen_z1", "amd_ryzen_z2"):
        return "handheld"
    if battery.present is True:
        return "laptop"
    if battery.present is False:
        return "desktop"
    return UNKNOWN


def _identify_device_label(
    manufacturer: str,
    product_name: str,
    form_factor: str,
    family: ProcessorFamilySpec,
    gpus: Sequence[GpuAdapterInfo],
    processor_name: str = "",
) -> Tuple[str, str]:
    combined = f"{manufacturer} {product_name}".lower()
    # Which ASUS model this is, and its id, is travelready.device's call alone.
    found = classify(DeviceSpec(model=product_name, cpu=processor_name))
    if found.known:
        return found.device_class, f"ASUS {found.name} ({product_name})"
    if "rc7" in combined or "rog ally" in combined or "rog xbox ally" in combined:
        return UNKNOWN, f"ASUS ROG Ally, variant not identified ({product_name})"
    if "legion go" in combined:
        return UNKNOWN, f"Lenovo Legion Go ({family.display_name})"
    if "claw" in combined and ("msi" in combined or "micro-star" in combined):
        return "msi_claw", f"MSI Claw ({product_name})"

    if form_factor == "desktop":
        dgpu = next((g for g in gpus if g.adapter_type == "discrete"), None)
        if dgpu:
            return f"desktop_{dgpu.vendor}", f"Desktop PC ({dgpu.name})"
        return "desktop_pc", f"Desktop PC ({family.display_name})"
    if form_factor == "laptop":
        dgpu = next((g for g in gpus if g.adapter_type == "discrete"), None)
        if dgpu:
            return f"laptop_{dgpu.vendor}", f"Laptop ({dgpu.name})"
        return "laptop_pc", f"Laptop ({family.display_name})"
    if form_factor == "handheld":
        return f"handheld_{family.family_id}", f"Handheld ({family.display_name})"
    return UNKNOWN, f"Windows PC ({product_name or family.display_name})"


def detect_device_context(probe: Optional[HardwareProbeBackend] = None) -> DeviceContext:
    """Probe and assemble the complete DeviceContext for this machine."""
    backend = probe or HardwareProbeBackend()
    if not backend.is_windows:
        return DeviceContext(
            device_id=UNKNOWN,
            device_label="Non-Windows Host",
            manufacturer=UNKNOWN,
            product_name=UNKNOWN,
            form_factor=UNKNOWN,
            processor_name=UNKNOWN,
            processor_family=PROCESSOR_FAMILIES[UNKNOWN],
            memory=MemoryContext(),
            is_windows=False,
            notes=("Hardware probing is only available on Windows.",),
        )

    bios_fn = backend.read_bios_info or _win_read_bios_info
    cpu_fn = backend.read_processor_name or _win_read_processor_name
    mem_fn = backend.read_memory_status or _win_read_memory_status
    gpu_fn = backend.read_gpu_adapters or _win_read_gpu_adapters
    disp_fn = backend.read_display_mode or _win_read_display_mode
    pwr_fn = backend.read_power_status or _win_read_power_status
    bat_wmi_fn = backend.read_battery_wmi or _win_read_battery_wmi

    manufacturer, product_name = bios_fn()
    manufacturer = manufacturer.strip() or UNKNOWN
    product_name = product_name.strip() or UNKNOWN
    processor_name = cpu_fn().strip() or UNKNOWN
    phys_ram, avail_ram = mem_fn()
    gpus = tuple(gpu_fn())
    display = disp_fn()
    battery = pwr_fn()

    # Query detailed battery capacity/discharge only if a battery is present
    if battery.present is True:
        wmi_bat = bat_wmi_fn()
        battery = BatteryContext(
            present=battery.present,
            power_source=battery.power_source,
            charge_percent=battery.charge_percent,
            design_capacity_mwh=wmi_bat.get("design_capacity_mwh"),
            full_charged_capacity_mwh=wmi_bat.get("full_charged_capacity_mwh"),
            discharge_rate_mw=wmi_bat.get("discharge_rate_mw"),
        )

    # Aggregate memory context without conflating APU registry memory with UMA/VRAM
    dedicated_vram_mb: Optional[int] = None
    configured_uma_mb: Optional[int] = None
    shared_gpu_memory_mb: Optional[int] = None
    for gpu in gpus:
        if gpu.dedicated_vram_mb is not None and dedicated_vram_mb is None:
            dedicated_vram_mb = gpu.dedicated_vram_mb
        if gpu.configured_uma_mb is not None and configured_uma_mb is None:
            configured_uma_mb = gpu.configured_uma_mb
        if gpu.shared_gpu_memory_mb is not None and shared_gpu_memory_mb is None:
            shared_gpu_memory_mb = gpu.shared_gpu_memory_mb

    memory = MemoryContext(
        physical_ram_mb=phys_ram,
        available_ram_mb=avail_ram,
        configured_uma_mb=configured_uma_mb,
        dedicated_vram_mb=dedicated_vram_mb,
        shared_gpu_memory_mb=shared_gpu_memory_mb,
    )

    family = classify_processor_family(processor_name, gpus)
    form_factor = _classify_form_factor(manufacturer, product_name, family, battery)
    device_id, device_label = _identify_device_label(
        manufacturer, product_name, form_factor, family, gpus, processor_name)

    return DeviceContext(
        device_id=device_id,
        device_label=device_label,
        manufacturer=manufacturer,
        product_name=product_name,
        form_factor=form_factor,
        processor_name=processor_name,
        processor_family=family,
        memory=memory,
        gpus=gpus,
        display=display,
        battery=battery,
        is_windows=True,
    )
