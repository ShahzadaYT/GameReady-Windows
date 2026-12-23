"""runner.py — Stage G5.3 controlled benchmark execution runner.

Lifecycle: ``PREPARE -> WARMUP -> MEASURE -> FINALISE``.

Safety invariants:
  - Strictly observational: NEVER writes config files, NEVER changes settings,
    NEVER calls ``transaction.apply_plan()``, NEVER modifies power limits or
    registry, and NEVER terminates any game or unrelated process.
  - Uses existing ``ProcessTable`` and ``launch_tester`` ownership detection;
    if ownership is uncertain, stops safely and marks the run failed/invalid.
  - Preserves interrupted, aborted, failed, and invalid runs without
    overwriting previous runs.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from ..hardware import UNKNOWN, DeviceContext, detect_device_context
from ..identity import GameIdentity
from ..launch_tester import _candidate_pids, _reference, build_detection_plan
from ..library import GameEntry
from ..optimiser.inspector import Inspection, inspect_catalog_game
from ..optimiser.kb import DEFAULT_MODE, GameCatalogEntry
from ..processes import ProcessTable, default_table
from ..textnorm import atomic_write, leaf
from .collectors import CollectorSuite
from .models import (
    BENCHMARK_SCHEMA_VERSION,
    DEFAULT_MIN_VALID_RUNS,
    RUN_STATUS_ABORTED,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_INVALID,
    RUN_STATUS_MEASURING,
    RUN_STATUS_PREPARED,
    RUN_STATUS_WARMING_UP,
    BenchmarkConditions,
    BenchmarkDeviceSnapshot,
    BenchmarkRun,
)
from .store import BenchmarkStore


class BenchmarkRunnerError(Exception):
    """Raised when a benchmark run cannot start safely (e.g. concurrent lock)."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash_files_read_only(inspection: Optional[Inspection]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return ``(config_file_hashes, observed_settings)`` without writing anything."""
    hashes: Dict[str, str] = {}
    observed: Dict[str, str] = {}
    if inspection is None:
        return hashes, observed
    for f in inspection.files:
        if not f.readable:
            continue
        try:
            h = hashlib.sha256()
            with open(f.path, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            hashes[f.path] = h.hexdigest()
        except OSError:
            pass
        for k, sv in f.values.items():
            if sv.present and sv.value is not None and k not in observed:
                observed[k] = str(sv.value)
    return hashes, observed


class _BenchmarkLock:
    """Exclusive single-runner lockfile preventing concurrent TravelReady runs."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._acquired = False

    def __enter__(self) -> "_BenchmarkLock":
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            finally:
                os.close(fd)
            self._acquired = True
        except FileExistsError as exc:
            raise BenchmarkRunnerError(
                f"Another benchmark runner instance is active ({self.lock_path})."
            ) from exc
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._acquired:
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._acquired = False


def recover_interrupted_runs(store: BenchmarkStore) -> Optional[BenchmarkRun]:
    """Convert any left-over ``active_run.json`` into an ``aborted`` run record."""
    active_path = store.root / "active_run.json"
    if not active_path.is_file():
        return None
    try:
        data = json.loads(active_path.read_text(encoding="utf-8"))
        data["status"] = RUN_STATUS_ABORTED
        data["ended_at"] = _utc_now()
        if not data.get("failure_reason"):
            data["failure_reason"] = "Benchmark interrupted before finalisation (recovered)."
        run = BenchmarkRun.from_dict(data)
        run_path = store.runs_dir / f"{run.run_id}.json"
        if not run_path.exists():
            store.save_run(run)
        active_path.unlink(missing_ok=True)
        return run
    except Exception:
        return None


class BenchmarkRunner:
    """Executes observational Windows benchmarks and persists ``BenchmarkRun``s."""

    def __init__(
        self,
        store: Optional[BenchmarkStore] = None,
        *,
        table: Optional[ProcessTable] = None,
        device_probe: Optional[Callable[[], DeviceContext]] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.store = store or BenchmarkStore()
        self.table = table or default_table()
        self._device_probe = device_probe or detect_device_context
        self._sleep = sleep_fn

    def _write_active_journal(self, run: BenchmarkRun) -> None:
        atomic_write(
            self.store.root / "active_run.json",
            json.dumps(run.to_dict(), indent=2, ensure_ascii=False) + "\n",
        )

    def _clear_active_journal(self) -> None:
        (self.store.root / "active_run.json").unlink(missing_ok=True)

    def _resolve_target_pid(
        self,
        entry: GameEntry,
        pre_existing: set,
        started_pid: Optional[int],
    ) -> Tuple[Optional[int], str]:
        """Identify uniquely owned game PID without guessing or broad matching."""
        if hasattr(self.table, "invalidate"):
            self.table.invalidate()
        plan = build_detection_plan(entry)
        pids, _signal = _candidate_pids(
            self.table, plan, pre_existing,
            _reference(self.table, started_pid, leaf(entry.exe_path)))
        if not pids:
            return None, ""
        unique_pids = list(dict.fromkeys(pids))
        if len(unique_pids) > 1:
            return None, (
                f"Process ownership uncertain: multiple candidate PIDs {unique_pids} "
                f"matched '{entry.name}'."
            )
        return unique_pids[0], ""

    def run_once(
        self,
        identity: GameIdentity,
        catalog_entry: Optional[GameCatalogEntry],
        suite: CollectorSuite,
        *,
        session_id: Optional[str] = None,
        run_id: Optional[str] = None,
        mode: str = DEFAULT_MODE,
        warmup_seconds: int = 30,
        measurement_seconds: int = 60,
        sample_interval_ms: int = 1000,
        launch_fn: Optional[Callable[[GameEntry], Optional[int]]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
        inspection: Optional[Inspection] = None,
    ) -> BenchmarkRun:
        """Execute ``PREPARE -> WARMUP -> MEASURE -> FINALISE`` for one run."""
        with _BenchmarkLock(self.store.root / "benchmark.lock"):
            recover_interrupted_runs(self.store)

            inst = identity.best_installation()
            if inst is None:
                raise BenchmarkRunnerError(
                    f"GameIdentity '{identity.canonical_title}' has no installation."
                )
            entry = inst.entry
            sid = session_id or f"sess-{uuid.uuid4().hex[:12]}"
            rid = run_id or f"run-{uuid.uuid4().hex[:12]}"
            created_at = _utc_now()

            # 1. PREPARE: hardware snapshot + read-only config inspection
            device_ctx = self._device_probe()
            snapshot = BenchmarkDeviceSnapshot.from_device_context(
                device_ctx,
                snapshot_id=f"snap-{rid}",
                captured_at=created_at,
            )
            insp = inspection if inspection is not None else inspect_catalog_game(entry, catalog_entry)
            cfg_hashes, observed_settings = _hash_files_read_only(insp)
            resolved_res = (
                observed_settings.get("resolution")
                or (
                    f"{snapshot.display_width}x{snapshot.display_height}"
                    if snapshot.display_width and snapshot.display_height else None
                )
            )
            if hasattr(self.table, "invalidate"):
                self.table.invalidate()
            pre_existing = {p.pid for p in self.table.snapshot()}
            conditions = BenchmarkConditions(
                game_id=catalog_entry.game_id if catalog_entry else identity.key,
                game_title=catalog_entry.title if catalog_entry else identity.canonical_title,
                game_version=inst.version or UNKNOWN,
                version_source=inst.version_source or UNKNOWN,
                mode=mode,
                warmup_seconds=warmup_seconds,
                measurement_seconds=measurement_seconds,
                power_source=snapshot.power_source,
                applied_settings=observed_settings,
                config_file_hashes=cfg_hashes,
                resolution=resolved_res,
                background_process_count=len(pre_existing),
            )

            run = BenchmarkRun(
                run_id=rid,
                session_id=sid,
                schema_version=BENCHMARK_SCHEMA_VERSION,
                status=RUN_STATUS_PREPARED,
                created_at=created_at,
                device_snapshot=snapshot,
                conditions=conditions,
            )
            self._write_active_journal(run)

            started_pid: Optional[int] = None
            target_pid: Optional[int] = None
            final_status = RUN_STATUS_COMPLETED
            failure_reason = ""
            invalidity_reasons: List[str] = []
            measurements = {}
            started_at = _utc_now()

            try:
                # Launch or attach safely
                if launch_fn is not None:
                    try:
                        started_pid = launch_fn(entry)
                    except Exception as exc:
                        final_status = RUN_STATUS_FAILED
                        failure_reason = f"Game launch failed: {exc}"
                        return self._finalise_run(
                            run, final_status, started_at, {}, failure_reason, invalidity_reasons,
                        )

                target_pid, ownership_err = self._resolve_target_pid(
                    entry, pre_existing, started_pid,
                )
                if ownership_err:
                    final_status = RUN_STATUS_INVALID
                    invalidity_reasons.append(ownership_err)
                    failure_reason = ownership_err
                    return self._finalise_run(
                        run, final_status, started_at, {}, failure_reason, invalidity_reasons,
                    )
                if target_pid is None and launch_fn is not None:
                    final_status = RUN_STATUS_FAILED
                    failure_reason = f"Target game process for '{entry.name}' did not appear."
                    return self._finalise_run(
                        run, final_status, started_at, {}, failure_reason, invalidity_reasons,
                    )

                # 2. WARMUP (samples excluded)
                run = BenchmarkRun.from_dict(
                    {**run.to_dict(), "status": RUN_STATUS_WARMING_UP, "started_at": started_at}
                )
                self._write_active_journal(run)
                if warmup_seconds > 0:
                    if is_cancelled and is_cancelled():
                        final_status = RUN_STATUS_ABORTED
                        failure_reason = "Benchmark cancelled by user during warm-up."
                        return self._finalise_run(
                            run, final_status, started_at, {}, failure_reason, invalidity_reasons,
                        )
                    self._sleep(float(warmup_seconds))

                # 3. MEASURE
                suite.start(pid=target_pid)
                run = BenchmarkRun.from_dict(
                    {**run.to_dict(), "status": RUN_STATUS_MEASURING, "started_at": started_at}
                )
                self._write_active_journal(run)

                step_s = max(0.05, sample_interval_ms / 1000.0)
                ticks = max(1, int(round(measurement_seconds / step_s)))
                for _ in range(ticks):
                    if is_cancelled and is_cancelled():
                        final_status = RUN_STATUS_ABORTED
                        failure_reason = "Benchmark cancelled by user during measurement."
                        break
                    if target_pid is not None:
                        if hasattr(self.table, "invalidate"):
                            self.table.invalidate()
                        if not any(p.pid == target_pid for p in self.table.snapshot()):
                            final_status = RUN_STATUS_FAILED
                            failure_reason = "Target game process exited during measurement."
                            break
                    suite.sample()
                    self._sleep(step_s)
            finally:
                # 4. FINALISE: always stop collectors cleanly (never kill the game)
                measurements = suite.stop()

            return self._finalise_run(
                run, final_status, started_at, measurements, failure_reason, invalidity_reasons,
            )

    def _finalise_run(
        self,
        base_run: BenchmarkRun,
        status: str,
        started_at: str,
        measurements: Dict,
        failure_reason: str,
        invalidity_reasons: Sequence[str],
    ) -> BenchmarkRun:
        final_run = BenchmarkRun(
            run_id=base_run.run_id,
            session_id=base_run.session_id,
            schema_version=base_run.schema_version,
            status=status,
            created_at=base_run.created_at,
            started_at=started_at,
            ended_at=_utc_now(),
            device_snapshot=base_run.device_snapshot,
            conditions=base_run.conditions,
            measurements=measurements,
            failure_reason=failure_reason,
            invalidity_reasons=tuple(invalidity_reasons),
        )
        self.store.save_run(final_run)
        self._clear_active_journal()
        return final_run

    def run_session(
        self,
        identity: GameIdentity,
        catalog_entry: Optional[GameCatalogEntry],
        suite_factory: Callable[[], CollectorSuite],
        *,
        repeat_count: int = DEFAULT_MIN_VALID_RUNS,
        session_id: Optional[str] = None,
        mode: str = DEFAULT_MODE,
        warmup_seconds: int = 30,
        measurement_seconds: int = 60,
        sample_interval_ms: int = 1000,
        launch_fn: Optional[Callable[[GameEntry], Optional[int]]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
        inspection: Optional[Inspection] = None,
    ) -> List[BenchmarkRun]:
        """Execute repeated individual runs sharing one ``session_id``."""
        sid = session_id or f"sess-{uuid.uuid4().hex[:12]}"
        runs: List[BenchmarkRun] = []
        for idx in range(max(1, repeat_count)):
            if is_cancelled and is_cancelled():
                break
            suite = suite_factory()
            run = self.run_once(
                identity,
                catalog_entry,
                suite,
                session_id=sid,
                run_id=f"{sid}-r{idx + 1}",
                mode=mode,
                warmup_seconds=warmup_seconds,
                measurement_seconds=measurement_seconds,
                sample_interval_ms=sample_interval_ms,
                launch_fn=launch_fn,
                is_cancelled=is_cancelled,
                inspection=inspection,
            )
            runs.append(run)
            if run.status == RUN_STATUS_ABORTED:
                break
        return runs
