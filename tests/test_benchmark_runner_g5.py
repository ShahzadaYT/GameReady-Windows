"""Tests for Stage G5.3 — Collectors & Execution Runner (mocked Windows APIs & synthetic data only)."""

from __future__ import annotations

import json

import pytest

from travelready.benchmark import (
    MEASUREMENT_STATUS_MEASURED,
    MEASUREMENT_STATUS_UNAVAILABLE,
    RUN_STATUS_ABORTED,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_INVALID,
    BatteryCollector,
    BenchmarkRunner,
    BenchmarkRunnerError,
    BenchmarkStore,
    CollectorAvailability,
    CollectorSuite,
    CpuUtilisationCollector,
    FrameTimeCollector,
    GpuUtilisationCollector,
    MemoryCollector,
    MetricCollector,
    TemperaturePowerCollector,
    aggregate_runs,
    recover_interrupted_runs,
)
from travelready.hardware import (
    PROCESSOR_FAMILIES,
    BatteryContext,
    DeviceContext,
    DisplayContext,
    GpuAdapterInfo,
    MemoryContext,
)
from travelready.identity import GameIdentity, Installation
from travelready.library import GameEntry
from travelready.optimiser.inspector import inspect_catalog_game
from travelready.optimiser.kb import MODE_BALANCED, GameCatalogEntry
from travelready.processes import FakeProcessTable, ProcInfo


def _fake_device(*, power_source: str = "battery", discharge_mw: int | None = 15000) -> DeviceContext:
    return DeviceContext(
        device_id="rog_ally_x",
        device_label="ROG Ally X",
        manufacturer="ASUS",
        product_name="ROG Ally X",
        form_factor="handheld",
        processor_name="AMD Ryzen Z1 Extreme",
        processor_family=PROCESSOR_FAMILIES["amd_ryzen_z1_extreme"],
        memory=MemoryContext(
            physical_ram_mb=24576,
            available_ram_mb=16384,
            configured_uma_mb=8192,
        ),
        gpus=(GpuAdapterInfo(name="AMD Radeon Graphics", vendor="amd", adapter_type="integrated"),),
        display=DisplayContext(width=1920, height=1080, refresh_hz=120),
        battery=BatteryContext(
            present=True,
            power_source=power_source,
            charge_percent=80,
            discharge_rate_mw=discharge_mw,
        ),
    )


def _fake_identity(exe_name: str = "Game.exe") -> tuple[GameEntry, GameIdentity]:
    entry = GameEntry(
        name="TestGame",
        launcher="steam",
        exe_path=f"C:\\Games\\TestGame\\{exe_name}",
        expected_process=exe_name,
        game_version="1.2.3",
        version_source="steam_manifest",
    )
    ident = GameIdentity(
        key="testgame",
        canonical_title="TestGame",
        installations=[Installation(entry=entry)],
    )
    return entry, ident


class _ExplodingCollector(MetricCollector):
    collector_id = "exploding"
    metric_names = ("exploding_metric",)
    source_name = "broken_sensor"

    def is_available(self) -> CollectorAvailability:
        return CollectorAvailability(True)

    def start(self, pid=None) -> None:
        raise RuntimeError("sensor init boom")

    def sample(self):
        return {}

    def stop(self):
        return {}


def test_collectors_parsing_and_independent_failures():
    # CPU delta parsing: idle=50, total=200 => 75% utilisation
    times_seq = iter([(100, 100, 100), (150, 200, 200), (200, 300, 300)])
    cpu = CpuUtilisationCollector(times_reader=lambda: next(times_seq))

    gpu_vals = iter([62.0, 62.0, 64.0, 64.0])
    gpu = GpuUtilisationCollector(gpu_reader=lambda: next(gpu_vals))

    mem = MemoryCollector(
        memory_reader=lambda pid: {
            "system_physical_ram_mb": 24576.0,
            "system_available_ram_mb": 14000.0,
            "system_commit_mb": 12000.0,
            "process_working_set_mb": 4200.0 if pid else None,
            "process_commit_mb": 5100.0 if pid else None,
        }
    )
    bat_ac = BatteryCollector(device_reader=lambda: _fake_device(power_source="ac", discharge_mw=None))
    ft_unavail = FrameTimeCollector()
    temp_unavail = TemperaturePowerCollector()
    broken = _ExplodingCollector()

    suite = CollectorSuite([cpu, gpu, mem, bat_ac, ft_unavail, temp_unavail, broken])
    suite.start(pid=1234)
    suite.sample()
    suite.sample()
    res = suite.stop()

    # Working collectors succeeded independently of broken/unavailable ones
    assert res["cpu_utilisation_percent"].status == MEASUREMENT_STATUS_MEASURED
    assert res["cpu_utilisation_percent"].value == pytest.approx(75.0)
    assert res["gpu_utilisation_percent"].status == MEASUREMENT_STATUS_MEASURED
    assert res["gpu_utilisation_percent"].value == pytest.approx(64.0)
    assert res["process_working_set_mb"].value == pytest.approx(4200.0)
    assert res["system_physical_ram_mb"].value == pytest.approx(24576.0)

    # Unavailable collectors reported cleanly
    assert res["battery_discharge_mw"].status == MEASUREMENT_STATUS_UNAVAILABLE
    assert res["battery_discharge_mw"].unit == "mW"
    assert res["avg_fps"].status == MEASUREMENT_STATUS_UNAVAILABLE
    assert res["avg_fps"].unit == "fps"
    for ft_ms_metric in (
        "median_frame_time_ms",
        "frame_time_p95_ms",
        "frame_time_p99_ms",
        "frame_time_p99_9_ms",
    ):
        assert res[ft_ms_metric].status == MEASUREMENT_STATUS_UNAVAILABLE
        assert res[ft_ms_metric].unit == "ms"
    assert res["package_power_w"].status == MEASUREMENT_STATUS_UNAVAILABLE
    assert res["package_power_w"].unit == "W"
    assert res["apu_temperature_c"].status == MEASUREMENT_STATUS_UNAVAILABLE
    assert res["apu_temperature_c"].unit == "C"
    assert "exploding" in suite.errors


def test_frame_time_collector_delegates_to_g5_2_percentiles():
    ft_batches = iter([[16.0] * 100, [16.0] * 19 + [32.0]])
    ft = FrameTimeCollector(frame_time_provider=lambda pid: next(ft_batches, []))
    ft.start(pid=1)
    ft.sample()
    ft.sample()
    res = ft.stop()
    assert res["avg_fps"].status == MEASUREMENT_STATUS_MEASURED
    assert res["fps_1_percent_low"].status == MEASUREMENT_STATUS_MEASURED
    assert res["fps_0_1_percent_low"].status == MEASUREMENT_STATUS_UNAVAILABLE


def test_runner_lifecycle_warmup_exclusion_no_config_writes_and_g5_2_compat(tmp_path, monkeypatch):
    # Ensure transaction.apply_plan is NEVER called
    import travelready.optimiser.transaction as tx_mod

    def _forbid_apply(*args, **kwargs):
        raise AssertionError("transaction.apply_plan must NEVER be called by BenchmarkRunner")

    monkeypatch.setattr(tx_mod, "apply_plan", _forbid_apply)

    cfg_dir = tmp_path / "AppData" / "Local" / "TestGame"
    cfg_dir.mkdir(parents=True)
    gus = cfg_dir / "GameUserSettings.ini"
    initial_bytes = b"[ScalabilityGroups]\r\nsg.ShadowQuality=2\r\n"
    gus.write_bytes(initial_bytes)

    entry, ident = _fake_identity()
    catalog = GameCatalogEntry(
        game_id="steam:900",
        title="TestGame",
        supported_schemas=("unreal_gus_v1",),
        supported_settings=("shadow_quality",),
    )
    inspection = inspect_catalog_game(entry, catalog, paths=[str(gus)])

    table = FakeProcessTable([])
    sleep_calls = []

    def _launch(_entry):
        table._rows[555] = ProcInfo(pid=555, name="Game.exe", exe_path=_entry.exe_path)
        return 555

    def _suite_factory():
        cpu_ticks = iter([(0, 0, 0), (100, 200, 200), (200, 400, 400)])
        ft_ticks = iter([[16.0] * 60, [16.0] * 60])
        return CollectorSuite([
            CpuUtilisationCollector(times_reader=lambda: next(cpu_ticks)),
            FrameTimeCollector(frame_time_provider=lambda pid: next(ft_ticks, [])),
        ])

    store = BenchmarkStore(root=tmp_path / "benchmarks")
    runner = BenchmarkRunner(
        store=store,
        table=table,
        device_probe=lambda: _fake_device(),
        sleep_fn=lambda s: sleep_calls.append(s),
    )
    runs = runner.run_session(
        ident,
        catalog,
        _suite_factory,
        repeat_count=3,
        session_id="sess-g53",
        warmup_seconds=5,
        measurement_seconds=2,
        sample_interval_ms=1000,
        launch_fn=_launch,
        inspection=inspection,
    )

    assert len(runs) == 3
    assert all(r.status == RUN_STATUS_COMPLETED for r in runs)
    assert len({r.run_id for r in runs}) == 3
    assert all(r.session_id == "sess-g53" for r in runs)
    # Warm-up sleep happened before sampling in each run
    assert sleep_calls.count(5.0) == 3
    # Config file byte-identical (zero writes)
    assert gus.read_bytes() == initial_bytes
    assert gus in [type(gus)(p) for p in runs[0].conditions.config_file_hashes]

    # Compatible with G5.2 aggregation
    agg = aggregate_runs(runs, aggregation_id="agg-g53")
    assert agg.valid_run_count == 3
    assert agg.metrics["avg_fps"].mean == pytest.approx(62.5)


def test_process_ownership_uncertainty_and_cancellation_and_cleanup(tmp_path):
    entry, ident = _fake_identity()
    table = FakeProcessTable([])

    def _ambiguous_launch(_entry):
        table._rows[101] = ProcInfo(pid=101, name="Game.exe", exe_path=_entry.exe_path)
        table._rows[102] = ProcInfo(pid=102, name="Game.exe", exe_path=_entry.exe_path)
        return 999

    store = BenchmarkStore(root=tmp_path / "benchmarks")
    runner = BenchmarkRunner(
        store=store,
        table=table,
        device_probe=lambda: _fake_device(),
        sleep_fn=lambda s: None,
    )
    suite_amb = CollectorSuite([CpuUtilisationCollector(times_reader=lambda: (0, 0, 0))])
    run_amb = runner.run_once(
        ident, None, suite_amb,
        warmup_seconds=0, measurement_seconds=1,
        launch_fn=_ambiguous_launch,
    )
    assert run_amb.status == RUN_STATUS_INVALID
    assert "ownership uncertain" in run_amb.failure_reason.lower()
    assert table.killed == []  # Never kills unrelated/ambiguous processes

    # Cancellation during measurement stops collectors cleanly and never kills game
    table2 = FakeProcessTable([])
    ticks = 0

    def _cancel_after_one():
        return ticks >= 1

    def _count_sleep(_s):
        nonlocal ticks
        ticks += 1

    cpu = CpuUtilisationCollector(times_reader=lambda: (ticks * 10, ticks * 20, ticks * 20))
    suite_c = CollectorSuite([cpu])
    runner2 = BenchmarkRunner(
        store=store,
        table=table2,
        device_probe=lambda: _fake_device(),
        sleep_fn=_count_sleep,
    )
    def _launch2(e):
        table2._rows[777] = ProcInfo(pid=777, name="Game.exe", exe_path=e.exe_path)
        return 777

    run_cancel = runner2.run_once(
        ident, None, suite_c,
        warmup_seconds=0, measurement_seconds=5, sample_interval_ms=1000,
        launch_fn=_launch2,
        is_cancelled=_cancel_after_one,
    )
    assert run_cancel.status == RUN_STATUS_ABORTED
    assert suite_c.active_collectors == []
    assert cpu._running is False
    assert 777 in table2._rows and table2.killed == []  # Game NOT killed on cancel


def test_early_process_exit_and_interrupted_run_recovery(tmp_path):
    entry, ident = _fake_identity()
    table = FakeProcessTable([])
    store = BenchmarkStore(root=tmp_path / "benchmarks")

    def _sleep_and_exit(_s):
        table._rows.pop(888, None)

    runner = BenchmarkRunner(
        store=store,
        table=table,
        device_probe=lambda: _fake_device(),
        sleep_fn=_sleep_and_exit,
    )
    def _launch_exit(e):
        table._rows[888] = ProcInfo(pid=888, name="Game.exe", exe_path=e.exe_path)
        return 888

    run_exit = runner.run_once(
        ident, None,
        CollectorSuite([CpuUtilisationCollector(times_reader=lambda: (0, 10, 10))]),
        warmup_seconds=0, measurement_seconds=3, sample_interval_ms=1000,
        launch_fn=_launch_exit,
    )
    assert run_exit.status == RUN_STATUS_FAILED
    assert "exited" in run_exit.failure_reason.lower()

    # Interrupted run recovery
    active_file = store.root / "active_run.json"
    interrupted = run_exit.to_dict()
    interrupted["run_id"] = "run-interrupted"
    interrupted["status"] = "measuring"
    interrupted["failure_reason"] = ""
    active_file.write_text(json.dumps(interrupted), encoding="utf-8")

    recovered = recover_interrupted_runs(store)
    assert recovered is not None
    assert recovered.status == RUN_STATUS_ABORTED
    assert not active_file.exists()
    assert store.load_run("run-interrupted").status == RUN_STATUS_ABORTED

    # Active lock prevents concurrent TravelReady runner
    lock_file = store.root / "benchmark.lock"
    lock_file.write_text("99999\n", encoding="ascii")
    with pytest.raises(BenchmarkRunnerError, match="active"):
        runner.run_once(ident, None, CollectorSuite([]), warmup_seconds=0, measurement_seconds=1)
    lock_file.unlink()
