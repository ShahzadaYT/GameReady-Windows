"""models.py — Stage G5.1 benchmark data contracts and validation rules.

Defines versioned, stdlib-only dataclasses for:
  - Individual benchmark executions (``BenchmarkRun``)
  - Measurement validity (``measured`` | ``estimated`` | ``unavailable``)
  - Device snapshots (preserving distinct same-APU devices & UNKNOWN fields)
  - Statistical aggregations (derived, retaining original ``run_ids``)
  - Evidence lifecycle candidates (``BenchmarkEvidenceCandidate``)

Design invariants:
  - Failed/aborted/invalid executions are strictly separated from negative
    performance outcomes (only valid completed observations can produce
    negative performance evidence).
  - Frame-time percentiles and 1%/0.1% low FPS have explicit, unambiguous
    definitions based on frame-time distributions.
  - Unknown JSON fields are preserved in ``extra_fields`` for forward
    compatibility.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..hardware import UNKNOWN, DeviceContext
from ..optimiser.kb import DEFAULT_MODE, OPTIMISATION_MODES
from ..optimiser.vocab import CANONICAL_GAME_SETTINGS

BENCHMARK_SCHEMA_VERSION = "g5.benchmark.v1"

DEFAULT_MIN_VALID_RUNS = 3
DEFAULT_MAX_REPEATABILITY_CV = 0.10

# Measurement validity statuses
MEASUREMENT_STATUS_MEASURED = "measured"
MEASUREMENT_STATUS_ESTIMATED = "estimated"
MEASUREMENT_STATUS_UNAVAILABLE = "unavailable"
MEASUREMENT_STATUSES = (
    MEASUREMENT_STATUS_MEASURED,
    MEASUREMENT_STATUS_ESTIMATED,
    MEASUREMENT_STATUS_UNAVAILABLE,
)

# Execution lifecycle statuses (never equated with negative performance evidence)
RUN_STATUS_PREPARED = "prepared"
RUN_STATUS_WARMING_UP = "warming_up"
RUN_STATUS_MEASURING = "measuring"
RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_ABORTED = "aborted"
RUN_STATUS_INVALID = "invalid"
RUN_STATUSES = (
    RUN_STATUS_PREPARED,
    RUN_STATUS_WARMING_UP,
    RUN_STATUS_MEASURING,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_ABORTED,
    RUN_STATUS_INVALID,
)

# Performance outcome of valid completed observations
PERFORMANCE_OUTCOME_POSITIVE = "positive"
PERFORMANCE_OUTCOME_NEGATIVE = "negative"
PERFORMANCE_OUTCOME_NEUTRAL = "neutral"
PERFORMANCE_OUTCOME_UNESTABLISHED = "unestablished"
PERFORMANCE_OUTCOMES = (
    PERFORMANCE_OUTCOME_POSITIVE,
    PERFORMANCE_OUTCOME_NEGATIVE,
    PERFORMANCE_OUTCOME_NEUTRAL,
    PERFORMANCE_OUTCOME_UNESTABLISHED,
)

# Controlled evidence lifecycle states
CANDIDATE_STATE_RAW = "raw_observation"
CANDIDATE_STATE_CANDIDATE = "candidate"
CANDIDATE_STATE_VALIDATED = "validated"
CANDIDATE_STATE_VERIFIED = "verified"
CANDIDATE_STATE_REJECTED = "rejected"
CANDIDATE_STATES = (
    CANDIDATE_STATE_RAW,
    CANDIDATE_STATE_CANDIDATE,
    CANDIDATE_STATE_VALIDATED,
    CANDIDATE_STATE_VERIFIED,
    CANDIDATE_STATE_REJECTED,
)

# Explicit FPS and frame-time metric definitions
FRAME_METRIC_DEFINITIONS: Dict[str, Dict[str, Any]] = {
    "avg_fps": {
        "unit": "fps",
        "calculation": "1000.0 / mean(frame_times_ms) over valid measurement window",
        "min_samples": 1,
    },
    "median_frame_time_ms": {
        "unit": "ms",
        "calculation": "50th percentile (median) of frame_times_ms distribution",
        "min_samples": 1,
    },
    "frame_time_p95_ms": {
        "unit": "ms",
        "calculation": "95th percentile of frame_times_ms distribution (slowest 5% threshold)",
        "min_samples": 20,
    },
    "frame_time_p99_ms": {
        "unit": "ms",
        "calculation": "99th percentile of frame_times_ms distribution (slowest 1% threshold)",
        "min_samples": 100,
    },
    "frame_time_p99_9_ms": {
        "unit": "ms",
        "calculation": "99.9th percentile of frame_times_ms distribution (slowest 0.1% threshold)",
        "min_samples": 1000,
    },
    "fps_1_percent_low": {
        "unit": "fps",
        "calculation": "1000.0 / frame_time_p99_ms (derived from frame-time distribution, not FPS percentiles)",
        "min_samples": 100,
    },
    "fps_0_1_percent_low": {
        "unit": "fps",
        "calculation": "1000.0 / frame_time_p99_9_ms (requires >= 1000 frame-time samples)",
        "min_samples": 1000,
    },
}


class BenchmarkValidationError(ValueError):
    """Raised when benchmark data violates G5 schema or validity contracts."""


def _validate_schema_version(version: str) -> None:
    if version != BENCHMARK_SCHEMA_VERSION:
        raise BenchmarkValidationError(
            f"Unsupported benchmark schema_version '{version}'; expected '{BENCHMARK_SCHEMA_VERSION}'."
        )


def _split_known(data: Dict[str, Any], known_keys: Iterable[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    known_set = set(known_keys)
    known = {k: v for k, v in data.items() if k in known_set}
    extra = {k: v for k, v in data.items() if k not in known_set and k != "extra_fields"}
    if isinstance(data.get("extra_fields"), dict):
        for k, v in data["extra_fields"].items():
            if k not in known_set and k not in extra:
                extra[k] = v
    return known, extra


def _check_finite_number(val: Any, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise BenchmarkValidationError(f"'{field_name}' must be numeric, got {type(val).__name__}.")
    fval = float(val)
    if not math.isfinite(fval):
        raise BenchmarkValidationError(f"'{field_name}' must be finite.")
    return fval


@dataclass(frozen=True)
class BenchmarkDeviceSnapshot:
    """Point-in-time hardware snapshot preserving distinct devices and UNKNOWN fields."""

    snapshot_id: str
    captured_at: str
    device_id: str
    device_label: str
    form_factor: str
    processor_family_id: str
    processor_name: str
    os_version: str = UNKNOWN
    gpu_driver_version: str = UNKNOWN
    physical_ram_mb: Optional[int] = None
    available_ram_mb: Optional[int] = None
    configured_uma_mb: Optional[int] = None
    dedicated_vram_mb: Optional[int] = None
    shared_gpu_memory_mb: Optional[int] = None
    display_width: Optional[int] = None
    display_height: Optional[int] = None
    display_refresh_hz: Optional[int] = None
    power_source: str = UNKNOWN
    power_plan_name: str = UNKNOWN
    battery_charge_percent: Optional[int] = None
    unknown_factors: Tuple[str, ...] = ()
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.snapshot_id or not self.device_id:
            raise BenchmarkValidationError("BenchmarkDeviceSnapshot requires snapshot_id and device_id.")

    @classmethod
    def from_device_context(
        cls,
        ctx: DeviceContext,
        *,
        snapshot_id: str,
        captured_at: str,
        os_version: str = UNKNOWN,
        power_plan_name: str = UNKNOWN,
    ) -> "BenchmarkDeviceSnapshot":
        unknowns: List[str] = []
        if ctx.processor_family.family_id == UNKNOWN:
            unknowns.append("processor_family")
        if ctx.memory.physical_ram_mb is None:
            unknowns.append("physical_ram_mb")
        if ctx.memory.configured_uma_mb is None and ctx.memory.dedicated_vram_mb is None:
            unknowns.append("usable_vram_or_uma")
        if ctx.display.width is None or ctx.display.height is None:
            unknowns.append("display_resolution")
        if ctx.display.refresh_hz is None:
            unknowns.append("display_refresh_hz")
        if ctx.battery.power_source == UNKNOWN:
            unknowns.append("power_source")

        driver = ""
        for g in ctx.gpus:
            if g.driver_version:
                driver = g.driver_version
                break

        return cls(
            snapshot_id=snapshot_id,
            captured_at=captured_at,
            device_id=ctx.device_id,
            device_label=ctx.device_label,
            form_factor=ctx.form_factor,
            processor_family_id=ctx.processor_family.family_id,
            processor_name=ctx.processor_name,
            os_version=os_version,
            gpu_driver_version=driver or UNKNOWN,
            physical_ram_mb=ctx.memory.physical_ram_mb,
            available_ram_mb=ctx.memory.available_ram_mb,
            configured_uma_mb=ctx.memory.configured_uma_mb,
            dedicated_vram_mb=ctx.memory.dedicated_vram_mb,
            shared_gpu_memory_mb=ctx.memory.shared_gpu_memory_mb,
            display_width=ctx.display.width,
            display_height=ctx.display.height,
            display_refresh_hz=ctx.display.refresh_hz,
            power_source=ctx.battery.power_source,
            power_plan_name=power_plan_name,
            battery_charge_percent=ctx.battery.charge_percent,
            unknown_factors=tuple(unknowns),
        )

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["unknown_factors"] = list(self.unknown_factors)
        extra = d.pop("extra_fields", {})
        if extra:
            d["extra_fields"] = dict(extra)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BenchmarkDeviceSnapshot":
        if not isinstance(data, dict):
            raise BenchmarkValidationError("BenchmarkDeviceSnapshot must be a JSON object.")
        known, extra = _split_known(data, {
            "snapshot_id", "captured_at", "device_id", "device_label", "form_factor",
            "processor_family_id", "processor_name", "os_version", "gpu_driver_version",
            "physical_ram_mb", "available_ram_mb", "configured_uma_mb", "dedicated_vram_mb",
            "shared_gpu_memory_mb", "display_width", "display_height", "display_refresh_hz",
            "power_source", "power_plan_name", "battery_charge_percent", "unknown_factors",
        })
        if "unknown_factors" in known:
            known["unknown_factors"] = tuple(known["unknown_factors"])
        return cls(**known, extra_fields=extra)


@dataclass(frozen=True)
class BenchmarkConditions:
    """Explicit test conditions and applied configuration snapshot for a run."""

    game_id: str
    game_title: str
    game_version: str
    version_source: str = UNKNOWN
    mode: str = DEFAULT_MODE
    warmup_seconds: int = 30
    measurement_seconds: int = 60
    power_source: str = UNKNOWN
    applied_settings: Dict[str, str] = field(default_factory=dict)
    config_file_hashes: Dict[str, str] = field(default_factory=dict)
    resolution: Optional[str] = None
    power_mode_label: str = UNKNOWN
    background_process_count: Optional[int] = None
    notes: str = ""
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.game_id or not self.game_title:
            raise BenchmarkValidationError("BenchmarkConditions requires game_id and game_title.")
        if self.mode not in OPTIMISATION_MODES:
            raise BenchmarkValidationError(f"Invalid benchmark mode '{self.mode}'.")
        if self.warmup_seconds < 0 or self.measurement_seconds <= 0:
            raise BenchmarkValidationError("warmup_seconds must be >= 0 and measurement_seconds > 0.")
        for key in self.applied_settings:
            if key not in CANONICAL_GAME_SETTINGS:
                raise BenchmarkValidationError(
                    f"BenchmarkConditions applied_settings contains unknown canonical key '{key}'."
                )

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        extra = d.pop("extra_fields", {})
        if extra:
            d["extra_fields"] = dict(extra)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BenchmarkConditions":
        if not isinstance(data, dict):
            raise BenchmarkValidationError("BenchmarkConditions must be a JSON object.")
        known, extra = _split_known(data, {
            "game_id", "game_title", "game_version", "version_source", "mode",
            "warmup_seconds", "measurement_seconds", "power_source", "applied_settings",
            "config_file_hashes", "resolution", "power_mode_label",
            "background_process_count", "notes",
        })
        return cls(**known, extra_fields=extra)


@dataclass(frozen=True)
class BenchmarkMeasurement:
    """One metric reading with strict measured/estimated/unavailable separation."""

    metric_name: str
    status: str
    unit: str
    source: str
    value: Optional[float] = None
    samples: Tuple[float, ...] = ()
    sample_interval_ms: Optional[int] = None
    sample_count: Optional[int] = None
    calculation_method: str = ""
    provenance: str = ""
    reason_unavailable: str = ""
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in MEASUREMENT_STATUSES:
            raise BenchmarkValidationError(f"Invalid measurement status '{self.status}'.")
        if self.status == MEASUREMENT_STATUS_UNAVAILABLE:
            if self.value is not None or len(self.samples) > 0:
                raise BenchmarkValidationError(
                    f"Unavailable measurement '{self.metric_name}' must not carry numeric value or samples."
                )
        else:
            if self.value is None:
                raise BenchmarkValidationError(
                    f"{self.status} measurement '{self.metric_name}' requires a numeric value."
                )
            _check_finite_number(self.value, f"{self.metric_name}.value")
            for idx, s in enumerate(self.samples):
                _check_finite_number(s, f"{self.metric_name}.samples[{idx}]")

    def require_measured(self) -> float:
        """Return measured float value, or raise if estimated or unavailable."""
        if self.status != MEASUREMENT_STATUS_MEASURED or self.value is None:
            raise BenchmarkValidationError(
                f"Metric '{self.metric_name}' requires measured data, got status='{self.status}'."
            )
        return float(self.value)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["samples"] = list(self.samples)
        extra = d.pop("extra_fields", {})
        if extra:
            d["extra_fields"] = dict(extra)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BenchmarkMeasurement":
        if not isinstance(data, dict):
            raise BenchmarkValidationError("BenchmarkMeasurement must be a JSON object.")
        known, extra = _split_known(data, {
            "metric_name", "status", "unit", "source", "value", "samples",
            "sample_interval_ms", "sample_count", "calculation_method",
            "provenance", "reason_unavailable",
        })
        if "samples" in known:
            known["samples"] = tuple(known["samples"])
        return cls(**known, extra_fields=extra)


@dataclass(frozen=True)
class BenchmarkRun:
    """One individual benchmark execution, linked to a session_id for repeated runs."""

    run_id: str
    session_id: str
    status: str
    created_at: str
    device_snapshot: BenchmarkDeviceSnapshot
    conditions: BenchmarkConditions
    schema_version: str = BENCHMARK_SCHEMA_VERSION
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    measurements: Dict[str, BenchmarkMeasurement] = field(default_factory=dict)
    failure_reason: str = ""
    invalidity_reasons: Tuple[str, ...] = ()
    raw_artifact_path: Optional[str] = None
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.run_id or not self.session_id:
            raise BenchmarkValidationError("BenchmarkRun requires non-empty run_id and session_id.")
        if self.status not in RUN_STATUSES:
            raise BenchmarkValidationError(f"Invalid BenchmarkRun status '{self.status}'.")

    @property
    def is_valid_observation(self) -> bool:
        return self.status == RUN_STATUS_COMPLETED and len(self.invalidity_reasons) == 0

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "device_snapshot": self.device_snapshot.to_dict(),
            "conditions": self.conditions.to_dict(),
            "measurements": {k: v.to_dict() for k, v in self.measurements.items()},
            "failure_reason": self.failure_reason,
            "invalidity_reasons": list(self.invalidity_reasons),
            "raw_artifact_path": self.raw_artifact_path,
        }
        if self.extra_fields:
            d["extra_fields"] = dict(self.extra_fields)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BenchmarkRun":
        if not isinstance(data, dict):
            raise BenchmarkValidationError("BenchmarkRun must be a JSON object.")
        _validate_schema_version(str(data.get("schema_version", "")))
        known, extra = _split_known(data, {
            "schema_version", "run_id", "session_id", "status", "created_at",
            "started_at", "ended_at", "device_snapshot", "conditions",
            "measurements", "failure_reason", "invalidity_reasons", "raw_artifact_path",
        })
        known["device_snapshot"] = BenchmarkDeviceSnapshot.from_dict(known["device_snapshot"])
        known["conditions"] = BenchmarkConditions.from_dict(known["conditions"])
        raw_meas = known.get("measurements") or {}
        known["measurements"] = {
            k: BenchmarkMeasurement.from_dict(v) for k, v in raw_meas.items()
        }
        if "invalidity_reasons" in known:
            known["invalidity_reasons"] = tuple(known["invalidity_reasons"])
        return cls(**known, extra_fields=extra)


@dataclass(frozen=True)
class MetricSummary:
    """Aggregated statistics for one metric across multiple valid runs."""

    metric_name: str
    unit: str
    status: str
    sample_run_count: int
    mean: Optional[float] = None
    median: Optional[float] = None
    variance: Optional[float] = None
    stddev: Optional[float] = None
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    p95: Optional[float] = None
    p99: Optional[float] = None
    p99_9: Optional[float] = None
    repeatability_cv: Optional[float] = None
    calculation_method: str = ""


@dataclass(frozen=True)
class BenchmarkAggregation:
    """Derived multi-run statistics retaining explicit links to original run IDs."""

    aggregation_id: str
    session_id: str
    run_ids: Tuple[str, ...]
    valid_run_count: int
    total_run_count: int
    created_at: str
    schema_version: str = BENCHMARK_SCHEMA_VERSION
    min_valid_runs: int = DEFAULT_MIN_VALID_RUNS
    max_repeatability_cv: float = DEFAULT_MAX_REPEATABILITY_CV
    metrics: Dict[str, MetricSummary] = field(default_factory=dict)
    outlier_run_ids: Tuple[str, ...] = ()
    confidence: str = "low"
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.aggregation_id or not self.session_id:
            raise BenchmarkValidationError("BenchmarkAggregation requires aggregation_id and session_id.")
        if not self.run_ids:
            raise BenchmarkValidationError("BenchmarkAggregation must retain at least one original run_id.")
        if self.valid_run_count < 0 or self.total_run_count < self.valid_run_count:
            raise BenchmarkValidationError("Invalid valid_run_count / total_run_count.")

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "schema_version": self.schema_version,
            "aggregation_id": self.aggregation_id,
            "session_id": self.session_id,
            "run_ids": list(self.run_ids),
            "valid_run_count": self.valid_run_count,
            "total_run_count": self.total_run_count,
            "min_valid_runs": self.min_valid_runs,
            "max_repeatability_cv": self.max_repeatability_cv,
            "created_at": self.created_at,
            "metrics": {k: asdict(v) for k, v in self.metrics.items()},
            "outlier_run_ids": list(self.outlier_run_ids),
            "confidence": self.confidence,
        }
        if self.extra_fields:
            d["extra_fields"] = dict(self.extra_fields)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BenchmarkAggregation":
        if not isinstance(data, dict):
            raise BenchmarkValidationError("BenchmarkAggregation must be a JSON object.")
        _validate_schema_version(str(data.get("schema_version", "")))
        known, extra = _split_known(data, {
            "schema_version", "aggregation_id", "session_id", "run_ids",
            "valid_run_count", "total_run_count", "min_valid_runs",
            "max_repeatability_cv", "created_at", "metrics",
            "outlier_run_ids", "confidence",
        })
        known["run_ids"] = tuple(known["run_ids"])
        if "outlier_run_ids" in known:
            known["outlier_run_ids"] = tuple(known["outlier_run_ids"])
        raw_metrics = known.get("metrics") or {}
        known["metrics"] = {k: MetricSummary(**v) for k, v in raw_metrics.items()}
        return cls(**known, extra_fields=extra)


@dataclass(frozen=True)
class BenchmarkEvidenceCandidate:
    """Controlled lifecycle record bridging raw benchmark observations to G2 KB."""

    candidate_id: str
    lifecycle_state: str
    aggregation_id: str
    session_id: str
    source_run_ids: Tuple[str, ...]
    game_id: str
    game_version: str
    mode: str
    performance_outcome: str
    device_snapshot: BenchmarkDeviceSnapshot
    applied_settings: Dict[str, str]
    created_at: str
    schema_version: str = BENCHMARK_SCHEMA_VERSION
    validation_checks: Dict[str, bool] = field(default_factory=dict)
    failure_or_negative_reason: str = ""
    reviewer_note: str = ""
    promoted_evidence_id: Optional[str] = None
    extra_fields: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_schema_version(self.schema_version)
        if not self.candidate_id or not self.aggregation_id or not self.source_run_ids:
            raise BenchmarkValidationError(
                "BenchmarkEvidenceCandidate requires candidate_id, aggregation_id, and source_run_ids."
            )
        if self.lifecycle_state not in CANDIDATE_STATES:
            raise BenchmarkValidationError(f"Invalid lifecycle_state '{self.lifecycle_state}'.")
        if self.mode not in OPTIMISATION_MODES:
            raise BenchmarkValidationError(f"Invalid mode '{self.mode}'.")
        if self.performance_outcome not in PERFORMANCE_OUTCOMES:
            raise BenchmarkValidationError(f"Invalid performance_outcome '{self.performance_outcome}'.")
        for key in self.applied_settings:
            if key not in CANONICAL_GAME_SETTINGS:
                raise BenchmarkValidationError(
                    f"BenchmarkEvidenceCandidate applied_settings contains unknown canonical key '{key}'."
                )

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "schema_version": self.schema_version,
            "candidate_id": self.candidate_id,
            "lifecycle_state": self.lifecycle_state,
            "aggregation_id": self.aggregation_id,
            "session_id": self.session_id,
            "source_run_ids": list(self.source_run_ids),
            "game_id": self.game_id,
            "game_version": self.game_version,
            "mode": self.mode,
            "performance_outcome": self.performance_outcome,
            "device_snapshot": self.device_snapshot.to_dict(),
            "applied_settings": dict(self.applied_settings),
            "created_at": self.created_at,
            "validation_checks": dict(self.validation_checks),
            "failure_or_negative_reason": self.failure_or_negative_reason,
            "reviewer_note": self.reviewer_note,
            "promoted_evidence_id": self.promoted_evidence_id,
        }
        if self.extra_fields:
            d["extra_fields"] = dict(self.extra_fields)
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BenchmarkEvidenceCandidate":
        if not isinstance(data, dict):
            raise BenchmarkValidationError("BenchmarkEvidenceCandidate must be a JSON object.")
        _validate_schema_version(str(data.get("schema_version", "")))
        known, extra = _split_known(data, {
            "schema_version", "candidate_id", "lifecycle_state", "aggregation_id",
            "session_id", "source_run_ids", "game_id", "game_version", "mode",
            "performance_outcome", "device_snapshot", "applied_settings",
            "created_at", "validation_checks", "failure_or_negative_reason",
            "reviewer_note", "promoted_evidence_id",
        })
        known["source_run_ids"] = tuple(known["source_run_ids"])
        known["device_snapshot"] = BenchmarkDeviceSnapshot.from_dict(known["device_snapshot"])
        return cls(**known, extra_fields=extra)
