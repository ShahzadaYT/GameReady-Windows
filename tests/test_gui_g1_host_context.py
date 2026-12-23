"""tests/test_gui_g1_host_context.py — P1.3 Step 1: G1 Host Context GUI integration tests.

All tests in this file use mocked G1 DeviceContext / HardwareProbeBackend objects
(distinct from live desktop hardware smoke verification).
"""
from __future__ import annotations

import shutil
import time

import pytest

from conftest import FIXTURES
from travelready import hardware
from travelready.optimiser import model as opt_model
from travelready.vault_widgets import format_host_hardware_summary, host_matches_profile_device


def _desktop_ctx() -> hardware.DeviceContext:
    return hardware.DeviceContext(
        device_id="desktop_nvidia",
        device_label="Desktop PC (NVIDIA GeForce RTX 4080 SUPER)",
        manufacturer="ASUS",
        product_name="ROG STRIX X870E",
        form_factor="desktop",
        processor_name="AMD Ryzen 9 9900X 12-Core Processor",
        processor_family=hardware.PROCESSOR_FAMILIES["nvidia_dgpu"],
        memory=hardware.MemoryContext(
            physical_ram_mb=31928,
            available_ram_mb=20480,
            dedicated_vram_mb=16376,
            configured_uma_mb=None,
            shared_gpu_memory_mb=None,
        ),
        gpus=(
            hardware.GpuAdapterInfo(
                name="NVIDIA GeForce RTX 4080 SUPER",
                vendor="nvidia",
                adapter_type="discrete",
                dedicated_vram_mb=16376,
            ),
        ),
        display=hardware.DisplayContext(width=2560, height=1440, refresh_hz=165),
        battery=hardware.BatteryContext(present=False, power_source="ac"),
    )


def _ally_x_ctx() -> hardware.DeviceContext:
    return hardware.DeviceContext(
        device_id="asus_rog_ally_x",
        device_label="ASUS ROG Ally X (RC72LA)",
        manufacturer="ASUSTeK COMPUTER INC.",
        product_name="ROG Ally X RC72LA",
        form_factor="handheld",
        processor_name="AMD Ryzen Z1 Extreme",
        processor_family=hardware.PROCESSOR_FAMILIES["amd_ryzen_z1_extreme"],
        memory=hardware.MemoryContext(
            physical_ram_mb=24576,
            available_ram_mb=16000,
            configured_uma_mb=8192,
            shared_gpu_memory_mb=8192,
        ),
        gpus=(
            hardware.GpuAdapterInfo(
                name="AMD Radeon Graphics",
                vendor="amd",
                adapter_type="integrated",
                configured_uma_mb=8192,
                shared_gpu_memory_mb=8192,
            ),
        ),
        display=hardware.DisplayContext(width=1920, height=1080, refresh_hz=120),
        battery=hardware.BatteryContext(
            present=True,
            power_source="battery",
            charge_percent=78,
            full_charged_capacity_mwh=80000,
            discharge_rate_mw=18500,
        ),
    )


def _z2e_handheld_ctx() -> hardware.DeviceContext:
    return hardware.DeviceContext(
        device_id="asus_rog_ally_rc73",
        device_label="ASUS ROG Ally (RC73)",
        manufacturer="ASUSTeK COMPUTER INC.",
        product_name="RC73",
        form_factor="handheld",
        processor_name="AMD Ryzen Z2 Extreme",
        processor_family=hardware.PROCESSOR_FAMILIES["amd_ryzen_z2_extreme"],
        memory=hardware.MemoryContext(physical_ram_mb=32768, available_ram_mb=24000, configured_uma_mb=8192),
        gpus=(hardware.GpuAdapterInfo(name="AMD Radeon 890M", vendor="amd", adapter_type="integrated", configured_uma_mb=8192),),
        display=hardware.DisplayContext(width=1920, height=1080, refresh_hz=120),
        battery=hardware.BatteryContext(present=True, power_source="ac", charge_percent=100),
    )


def _legion_go_z1e_ctx() -> hardware.DeviceContext:
    return hardware.DeviceContext(
        device_id="lenovo_legion_go",
        device_label="Lenovo Legion Go (AMD Ryzen Z1 Extreme)",
        manufacturer="LENOVO",
        product_name="83E1 Legion Go",
        form_factor="handheld",
        processor_name="AMD Ryzen Z1 Extreme",
        processor_family=hardware.PROCESSOR_FAMILIES["amd_ryzen_z1_extreme"],
        memory=hardware.MemoryContext(physical_ram_mb=16384, available_ram_mb=10000),
        gpus=(hardware.GpuAdapterInfo(name="AMD Radeon Graphics", vendor="amd", adapter_type="integrated"),),
        display=hardware.DisplayContext(width=2560, height=1600, refresh_hz=144),
        battery=hardware.BatteryContext(present=True, power_source="battery", charge_percent=64, full_charged_capacity_mwh=49200),
    )


def test_desktop_hardware_presentation():
    summary = format_host_hardware_summary(_desktop_ctx())
    assert "Desktop PC (NVIDIA GeForce RTX 4080 SUPER)" in summary["device"]
    assert "desktop_nvidia" in summary["device"]
    assert "AMD Ryzen 9 9900X" in summary["cpu"]
    assert "RTX 4080 SUPER" in summary["gpu"]
    assert "16376 MB VRAM" in summary["gpu"]
    assert "31928 MB" in summary["memory"]
    assert "20480 MB avail" in summary["memory"]
    assert "2560x1440 @ 165 Hz" in summary["display"]
    assert "No battery (AC)" in summary["battery"]


def test_z1_extreme_and_z2_extreme_recognition():
    z1e = format_host_hardware_summary(_ally_x_ctx())
    z2e = format_host_hardware_summary(_z2e_handheld_ctx())
    assert "ASUS ROG Ally X (RC72LA)" in z1e["device"]
    assert "AMD Ryzen Z1 Extreme" in z1e["cpu"]
    assert "8192 MB UMA" in z1e["gpu"]
    assert "80000 mWh" in z1e["battery"]

    assert "ASUS ROG Ally (RC73)" in z2e["device"]
    assert "AMD Ryzen Z2 Extreme" in z2e["cpu"]
    assert "AMD Radeon 890M" in z2e["gpu"]


def test_two_devices_sharing_apu_stay_distinct():
    ally = format_host_hardware_summary(_ally_x_ctx())
    legion = format_host_hardware_summary(_legion_go_z1e_ctx())
    assert ally["device"] != legion["device"]
    assert "asus_rog_ally_x" in ally["device"]
    assert "lenovo_legion_go" in legion["device"]
    assert ally["display"] != legion["display"]
    assert ally["battery"] != legion["battery"]
    assert host_matches_profile_device(_ally_x_ctx(), "rog_ally_x") is True
    assert host_matches_profile_device(_legion_go_z1e_ctx(), "rog_ally_x") is False


def test_missing_gpu_display_battery_and_unknown_device_remain_explicit():
    sparse = hardware.DeviceContext(
        device_id=hardware.UNKNOWN,
        device_label="Unknown",
        manufacturer=hardware.UNKNOWN,
        product_name=hardware.UNKNOWN,
        form_factor=hardware.UNKNOWN,
        processor_name=hardware.UNKNOWN,
        processor_family=hardware.PROCESSOR_FAMILIES[hardware.UNKNOWN],
        memory=hardware.MemoryContext(),
        gpus=(),
        display=hardware.DisplayContext(),
        battery=hardware.BatteryContext(present=None, power_source=hardware.UNKNOWN),
    )
    summary = format_host_hardware_summary(sparse)
    assert summary["badge"] == "Host: Unknown"
    assert "Unknown" in summary["device"]
    assert "Unavailable / Unknown" in summary["gpu"]
    assert "Unavailable / Unknown" in summary["display"]
    assert "Unknown / Unavailable" in summary["battery"]
    assert summary["memory"] == "Unknown"


def test_detection_failure_summary_has_no_ally_fallback():
    err = format_host_hardware_summary(None, error="WMI probe timeout")
    assert err["badge"] == "Hardware: Unavailable"
    assert "Unavailable" in err["device"]
    assert "rog_ally_x" not in err["device"].lower()
    assert "Generic PC" not in err["device"]


def _make_gui(tmp_path, monkeypatch, **gui_kwargs):
    tk = pytest.importorskip("tkinter")
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path))
    shutil.copy(FIXTURES / "games_2026-09-26.json", tmp_path / "games.json")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    from travelready.gui_app import TravelReadyGUI

    gui = TravelReadyGUI(root, **gui_kwargs)
    root.geometry("1440x820+20+20")
    root.update()
    return root, gui


def test_gui_host_context_desktop_and_no_generic_pc_or_rog_ally_x(tmp_path, monkeypatch):
    monkeypatch.delenv("TRAVELREADY_DEVICE")     # this test is about detection
    root, gui = _make_gui(tmp_path, monkeypatch, device_ctx=_desktop_ctx())
    try:
        assert gui.detected_device_id == "desktop_nvidia"
        assert "Desktop PC" in gui.device_badge_label.cget("text")
        assert gui.resolver.target_device != opt_model.DEVICE_ROG_ALLY_X
        assert "Generic PC" not in gui.desktop_opt_view._host_values["device"].cget("text")
        assert "RTX 4080 SUPER" in gui.desktop_opt_view._host_values["gpu"].cget("text")
        assert "No battery (AC)" in gui.desktop_opt_view._host_values["battery"].cget("text")

        # Verify plan rendering shows cross-device advisory rather than Target: rog_ally_x
        fake_prof = opt_model.GameProfile(
            game_name="Cyberpunk 2077",
            device="rog_ally_x",
            source="ROG Ally Life",
            source_url="https://rogallylife.com/cyberpunk-2077/",
            recommendations=[opt_model.Recommendation("fps_target", "60", "performance")],
        )
        from travelready.optimiser.diff import ChangePlan

        plan = ChangePlan(game_name="Cyberpunk 2077", profile=fake_prof, changes=[])
        gui.desktop_opt_view.render_plan(plan, "Cyberpunk 2077", device_ctx=gui.device_ctx)
        hw_note = gui.desktop_opt_view._perf_values["hw"].cget("text")
        assert "Cross-device advisory" in hw_note
        assert not hw_note.startswith("Target: rog_ally_x")
    finally:
        root.destroy()


def test_gui_async_detection_failure_never_falls_back_to_rog_ally_x(tmp_path, monkeypatch):
    monkeypatch.delenv("TRAVELREADY_DEVICE")     # this test is about detection
    def _boom():
        raise RuntimeError("Simulated probe failure")

    failing_probe = hardware.HardwareProbeBackend(is_windows=True, read_bios_info=_boom)
    root, gui = _make_gui(tmp_path, monkeypatch, hardware_probe=failing_probe)
    try:
        deadline = time.monotonic() + 3.0
        while gui._hardware_detecting and time.monotonic() < deadline:
            root.update()
            time.sleep(0.05)
        assert gui._hardware_detecting is False
        assert gui.device_ctx is None
        assert gui._hardware_error is not None
        assert gui.detected_device_id == hardware.UNKNOWN
        assert gui.resolver.target_device != opt_model.DEVICE_ROG_ALLY_X
        assert "Unavailable" in gui.device_badge_label.cget("text")
        assert "Unavailable" in gui.desktop_opt_view._host_values["device"].cget("text")
    finally:
        root.destroy()


def test_gui_ally_x_compatibility_matches_rog_ally_x(tmp_path, monkeypatch):
    root, gui = _make_gui(tmp_path, monkeypatch, device_ctx=_ally_x_ctx())
    try:
        assert gui.detected_device_id == "asus_rog_ally_x"
        assert gui.resolver.target_device == opt_model.DEVICE_ROG_ALLY_X
        assert "ASUS ROG Ally X (RC72LA)" in gui.device_badge_label.cget("text")
    finally:
        root.destroy()
