"""Unit tests for G1 hardware context and processor-family detection.

All unit tests here use mocked :class:`HardwareProbeBackend` responses so they
run deterministically off or on any Windows machine without touching live
hardware. Live machine smoke tests are marked ``@pytest.mark.hardware``.
"""

from __future__ import annotations

import pytest

from travelready.optimiser.model import SAFE
from travelready.optimiser.safety import classify_device
from travelready.hardware import (
    PROCESSOR_FAMILIES,
    UNKNOWN,
    BatteryContext,
    DisplayContext,
    HardwareProbeBackend,
    build_gpu_adapter_info,
    classify_processor_family,
    detect_device_context,
)


def _mock_backend(**overrides) -> HardwareProbeBackend:
    defaults = dict(
        is_windows=True,
        read_bios_info=lambda: ("", ""),
        read_processor_name=lambda: "",
        read_memory_status=lambda: (None, None),
        read_gpu_adapters=lambda: [],
        read_display_mode=lambda: DisplayContext(),
        read_power_status=lambda: BatteryContext(),
        read_battery_wmi=lambda: {
            "design_capacity_mwh": None,
            "full_charged_capacity_mwh": None,
            "discharge_rate_mw": None,
        },
    )
    defaults.update(overrides)
    return HardwareProbeBackend(**defaults)


def test_z1e_devices_with_different_ram_battery_display_stay_distinct():
    """Same Z1E APU on OG Ally vs Ally X vs Legion Go must remain distinct DeviceContexts."""
    og_ally = detect_device_context(_mock_backend(
        read_bios_info=lambda: ("ASUSTeK COMPUTER INC.", "ROG Ally RC71L_RC71L"),
        read_processor_name=lambda: "AMD Ryzen Z1 Extreme",
        read_memory_status=lambda: (16384, 9200),
        read_gpu_adapters=lambda: [
            build_gpu_adapter_info("AMD Radeon Graphics", qw_memory_size=4 * 1024**3),
        ],
        read_display_mode=lambda: DisplayContext(width=1920, height=1080, refresh_hz=120),
        read_power_status=lambda: BatteryContext(present=True, power_source="battery", charge_percent=78),
        read_battery_wmi=lambda: {
            "design_capacity_mwh": 40000,
            "full_charged_capacity_mwh": 38500,
            "discharge_rate_mw": 18200,
        },
    ))

    ally_x = detect_device_context(_mock_backend(
        read_bios_info=lambda: ("ASUSTeK COMPUTER INC.", "ROG Ally X RC72LA"),
        read_processor_name=lambda: "AMD Ryzen Z1 Extreme",
        read_memory_status=lambda: (24576, 17400),
        read_gpu_adapters=lambda: [
            build_gpu_adapter_info("AMD Radeon Graphics", qw_memory_size=8 * 1024**3),
        ],
        read_display_mode=lambda: DisplayContext(width=1920, height=1080, refresh_hz=120),
        read_power_status=lambda: BatteryContext(present=True, power_source="ac", charge_percent=95),
        read_battery_wmi=lambda: {
            "design_capacity_mwh": 80000,
            "full_charged_capacity_mwh": 79200,
            "discharge_rate_mw": None,
        },
    ))

    legion_go = detect_device_context(_mock_backend(
        read_bios_info=lambda: ("LENOVO", "83E1 Legion Go"),
        read_processor_name=lambda: "AMD Ryzen Z1 Extreme",
        read_memory_status=lambda: (16384, 10100),
        read_gpu_adapters=lambda: [
            build_gpu_adapter_info("AMD Radeon Graphics", qw_memory_size=4 * 1024**3),
        ],
        read_display_mode=lambda: DisplayContext(width=2560, height=1600, refresh_hz=144),
        read_power_status=lambda: BatteryContext(present=True, power_source="battery", charge_percent=60),
    ))

    assert og_ally.processor_family.family_id == "amd_ryzen_z1_extreme"
    assert ally_x.processor_family.family_id == "amd_ryzen_z1_extreme"
    assert legion_go.processor_family.family_id == "amd_ryzen_z1_extreme"

    # Device-specific attributes remain distinct
    assert og_ally.device_id != ally_x.device_id != legion_go.device_id
    assert og_ally.memory.physical_ram_mb == 16384
    assert ally_x.memory.physical_ram_mb == 24576
    assert og_ally.battery.design_capacity_mwh == 40000
    assert ally_x.battery.design_capacity_mwh == 80000
    assert legion_go.display.width == 2560 and legion_go.display.refresh_hz == 144


def test_apu_registry_memory_not_conflated_with_uma_or_dedicated_vram():
    """Registry qwMemorySize on an APU must NOT be treated as configured UMA or usable VRAM."""
    gpu = build_gpu_adapter_info(
        "AMD Radeon(TM) Graphics",
        qw_memory_size=512 * 1024 * 1024,
    )
    assert gpu.adapter_type == "integrated"
    assert gpu.reported_adapter_ram_mb == 512
    assert gpu.dedicated_vram_mb is None
    assert gpu.configured_uma_mb is None
    assert gpu.shared_gpu_memory_mb is None


def test_z2_extreme_z1_z2_and_other_amd_apu_classification():
    assert classify_processor_family("AMD Ryzen Z2 Extreme").family_id == "amd_ryzen_z2_extreme"
    assert classify_processor_family("AMD Ryzen Z1 Extreme").family_id == "amd_ryzen_z1_extreme"
    assert classify_processor_family("AMD Ryzen Z2").family_id == "amd_ryzen_z2"
    assert classify_processor_family("AMD Ryzen Z1").family_id == "amd_ryzen_z1"
    assert classify_processor_family(
        "AMD Ryzen 7 7840U w/ Radeon 780M Graphics",
        [build_gpu_adapter_info("AMD Radeon 780M Graphics")],
    ).family_id == "amd_ryzen_apu"


def test_desktop_nvidia_and_amd_dgpu_detection():
    nvidia_ctx = detect_device_context(_mock_backend(
        read_bios_info=lambda: ("ASUS", "System Product Name"),
        read_processor_name=lambda: "AMD Ryzen 9 9900X 12-Core Processor",
        read_memory_status=lambda: (32768, 24000),
        read_gpu_adapters=lambda: [
            build_gpu_adapter_info("NVIDIA GeForce RTX 4080 SUPER", qw_memory_size=16 * 1024**3),
        ],
        read_display_mode=lambda: DisplayContext(width=2560, height=1440, refresh_hz=165),
        read_power_status=lambda: BatteryContext(present=False, power_source="ac"),
    ))
    assert nvidia_ctx.form_factor == "desktop"
    assert nvidia_ctx.processor_family.family_id == "nvidia_dgpu"
    assert nvidia_ctx.memory.dedicated_vram_mb == 16384
    assert nvidia_ctx.memory.configured_uma_mb is None
    assert nvidia_ctx.battery.present is False
    assert nvidia_ctx.battery.design_capacity_mwh is None

    amd_ctx = detect_device_context(_mock_backend(
        read_processor_name=lambda: "AMD Ryzen 7 7800X3D",
        read_gpu_adapters=lambda: [
            build_gpu_adapter_info("AMD Radeon RX 7900 XT", qw_memory_size=20 * 1024**3),
        ],
        read_power_status=lambda: BatteryContext(present=False, power_source="ac"),
    ))
    assert amd_ctx.form_factor == "desktop"
    assert amd_ctx.processor_family.family_id == "amd_dgpu"
    assert amd_ctx.memory.dedicated_vram_mb == 20480


def test_intel_igpu_and_arc_dgpu_detection():
    claw = detect_device_context(_mock_backend(
        read_bios_info=lambda: ("Micro-Star International Co., Ltd.", "Claw A1M"),
        read_processor_name=lambda: "Intel(R) Core(TM) Ultra 7 155H",
        read_gpu_adapters=lambda: [
            build_gpu_adapter_info("Intel(R) Arc(TM) Graphics", qw_memory_size=128 * 1024**2),
        ],
        read_power_status=lambda: BatteryContext(present=True, power_source="battery", charge_percent=50),
    ))
    assert claw.form_factor == "handheld"
    assert claw.device_id == "msi_claw"
    assert claw.processor_family.family_id == "intel_igpu"
    assert claw.gpus[0].dedicated_vram_mb is None

    arc_desktop = detect_device_context(_mock_backend(
        read_processor_name=lambda: "Intel(R) Core(TM) i5-13600K",
        read_gpu_adapters=lambda: [
            build_gpu_adapter_info("Intel(R) Arc(TM) A770 Graphics", qw_memory_size=16 * 1024**3),
        ],
        read_power_status=lambda: BatteryContext(present=False, power_source="ac"),
    ))
    assert arc_desktop.processor_family.family_id == "intel_arc_dgpu"
    assert arc_desktop.memory.dedicated_vram_mb == 16384


def test_unavailable_hardware_fields_remain_unknown_and_no_wmi_battery_on_desktop():
    wmi_called = False

    def _fail_if_called():
        nonlocal wmi_called
        wmi_called = True
        return {}

    ctx = detect_device_context(_mock_backend(
        read_power_status=lambda: BatteryContext(present=False, power_source="ac"),
        read_battery_wmi=_fail_if_called,
    ))
    assert not wmi_called
    assert ctx.processor_name == UNKNOWN
    assert ctx.processor_family.family_id == UNKNOWN
    assert ctx.memory.physical_ram_mb is None
    assert ctx.memory.available_ram_mb is None
    assert ctx.display.width is None
    assert ctx.battery.discharge_rate_mw is None


def test_non_windows_host_returns_honest_unknown():
    ctx = detect_device_context(_mock_backend(is_windows=False))
    assert ctx.is_windows is False
    assert ctx.device_id == UNKNOWN
    assert ctx.form_factor == UNKNOWN
    assert ctx.processor_family.family_id == UNKNOWN


def test_processor_family_catalog_has_no_fixed_tdp_or_scaling_factors():
    for spec in PROCESSOR_FAMILIES.values():
        assert not hasattr(spec, "tdp")
        assert not hasattr(spec, "tdp_watts")
        assert not hasattr(spec, "scaling_factor")


@pytest.mark.hardware
def test_live_windows_hardware_probe_smoke():
    ctx = detect_device_context()
    assert ctx.is_windows is True
    assert ctx.memory.physical_ram_mb is None or ctx.memory.physical_ram_mb > 0


# -- one detector: what hardware detection reports, the safety gate accepts --

def _context(manufacturer, product, cpu):
    return detect_device_context(_mock_backend(
        read_bios_info=lambda: (manufacturer, product),
        read_processor_name=lambda: cpu,
    ))


@pytest.mark.parametrize("product,cpu,expected", [
    ("ROG Ally X RC72LA_RC72LA", "AMD Ryzen Z1 Extreme", "rog_ally_x"),
    ("ROG Ally RC71L_RC71L", "AMD Ryzen Z1 Extreme", "rog_ally"),
    ("ROG Ally RC71L_RC71L", "AMD Ryzen Z1", "rog_ally_z1"),
    ("ROG Xbox Ally X RC73XA_RC73XA", "AMD Ryzen AI Z2 Extreme", "rog_xbox_ally_x"),
    ("ROG Xbox Ally RC73YA_RC73YA", "AMD Ryzen Z2 A", "rog_xbox_ally"),
])
def test_a_detected_ally_is_accepted_by_the_safety_gate(product, cpu, expected):
    found = _context("ASUSTeK COMPUTER INC.", product, cpu)
    assert found.device_id == expected
    assert classify_device(expected, found.device_id).safety == SAFE


@pytest.mark.parametrize("manufacturer,product", [
    ("LENOVO", "83E1 Legion Go"),       # same Z1 Extreme, not an Ally
    ("ASUSTeK COMPUTER INC.", "ROG Ally RC99ZZ"),
    ("Gigabyte", "X670 AORUS"),
])
def test_an_unrecognised_device_is_still_refused(manufacturer, product):
    found = _context(manufacturer, product, "AMD Ryzen 9 9900X")
    for evidence in ("rog_ally", "rog_ally_x"):
        assert classify_device(evidence, found.device_id).safety != SAFE
