"""stats.py — Stage G5.2 deterministic stdlib-only benchmark statistical engine.

Provides two strictly separated statistical levels:
  1. Within-run analysis: computes frame-time distribution metrics
     (avg FPS, median frame time, p95/p99/p99.9 frame times, 1% low FPS,
     0.1% low FPS) strictly from measured frame-time samples.
  2. Across-run analysis: validates comparability, detects outliers without
     silently discarding runs, computes summary statistics, assesses
     repeatability, and builds G5.1 ``BenchmarkAggregation`` records.

Uses Python standard library only (``statistics``, ``math``). Never executes
benchmarks, collects telemetry, modifies configs, or promotes evidence.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .models import (
    BENCHMARK_SCHEMA_VERSION,
    DEFAULT_MAX_REPEATABILITY_CV,
    DEFAULT_MIN_VALID_RUNS,
    FRAME_METRIC_DEFINITIONS,
    MEASUREMENT_STATUS_MEASURED,
    MEASUREMENT_STATUS_UNAVAILABLE,
    BenchmarkAggregation,
    BenchmarkMeasurement,
    BenchmarkRun,
    MetricSummary,
)


class BenchmarkStatsError(ValueError):
    """Raised when statistical preconditions, comparability, or inputs fail."""


@dataclass(frozen=True)
class WithinRunFrameStats:
    """Measured frame-time distribution metrics for one benchmark run."""

    sample_count: int
    measurements: Dict[str, BenchmarkMeasurement]


@dataclass(frozen=True)
class ComparabilityReport:
    """Result of checking whether repeated runs can be aggregated/compared."""

    comparable: bool
    hard_incompatibilities: Tuple[str, ...] = ()
    contextual_warnings: Tuple[str, ...] = ()


@dataclass(frozen=True)
class RepeatabilityAssessment:
    """Explicit repeatability and confidence decision for a primary metric."""

    metric_name: str
    repeatable: bool
    valid_run_count: int
    min_valid_runs: int
    actual_cv: Optional[float]
    max_cv: float
    confidence: str  # "high" | "medium" | "low"
    reasons: Tuple[str, ...] = ()


@dataclass(frozen=True)
class OutlierReport:
    """Outlier detection result preserving all original run IDs."""

    metric_name: str
    method: str
    outlier_run_ids: Tuple[str, ...]
    inlier_run_ids: Tuple[str, ...]
    all_runs_summary: MetricSummary
    filtered_summary: Optional[MetricSummary] = None


# --------------------------------------------------------------------------
# Core deterministic primitives
# --------------------------------------------------------------------------

def _validate_samples(
    samples: Sequence[float],
    *,
    require_positive: bool = False,
    allow_negative: bool = False,
    label: str = "samples",
) -> List[float]:
    if not samples:
        raise BenchmarkStatsError(f"'{label}' must not be empty.")
    cleaned: List[float] = []
    for idx, raw in enumerate(samples):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise BenchmarkStatsError(
                f"'{label}[{idx}]' must be numeric, got {type(raw).__name__}."
            )
        val = float(raw)
        if not math.isfinite(val):
            raise BenchmarkStatsError(f"'{label}[{idx}]' is not finite ({raw!r}).")
        if require_positive and val <= 0.0:
            raise BenchmarkStatsError(f"'{label}[{idx}]' must be > 0, got {val}.")
        if not allow_negative and val < 0.0:
            raise BenchmarkStatsError(f"'{label}[{idx}]' must be >= 0, got {val}.")
        cleaned.append(val)
    return cleaned


def percentile(
    samples: Sequence[float],
    pct: float,
    *,
    require_positive: bool = False,
    allow_negative: bool = False,
) -> float:
    """Compute linear-interpolated percentile ``pct`` in [0, 100] deterministically."""
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not math.isfinite(float(pct)):
        raise BenchmarkStatsError(f"Percentile must be a finite number, got {pct!r}.")
    p = float(pct)
    if p < 0.0 or p > 100.0:
        raise BenchmarkStatsError(f"Percentile must be in [0, 100], got {p}.")

    ordered = sorted(
        _validate_samples(
            samples,
            require_positive=require_positive,
            allow_negative=allow_negative,
            label="percentile_samples",
        )
    )
    if len(ordered) == 1:
        return ordered[0]
    rank = (p / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def coefficient_of_variation(samples: Sequence[float]) -> Optional[float]:
    """Return sample stddev / mean, or None when < 2 samples or mean == 0."""
    vals = _validate_samples(samples, allow_negative=True, label="cv_samples")
    if len(vals) < 2:
        return None
    mean = statistics.fmean(vals)
    if mean == 0.0:
        return None
    stddev = statistics.stdev(vals)
    return stddev / abs(mean)


# --------------------------------------------------------------------------
# Level A: Within-run frame-time distribution analysis
# --------------------------------------------------------------------------

def analyze_within_run_frame_times(
    frame_times_ms: Sequence[float],
    *,
    source: str = "frame_time_trace",
    sample_interval_ms: Optional[int] = None,
    status: str = MEASUREMENT_STATUS_MEASURED,
) -> WithinRunFrameStats:
    """Calculate FPS & frame-time metrics strictly from measured frame times.

    Rejects non-measured input status, empty samples, NaN/inf, and <= 0 ms.
    Enforces ``FRAME_METRIC_DEFINITIONS`` minimum sample counts for p95, p99 /
    1% low FPS, and p99.9 / 0.1% low FPS.
    """
    if status != MEASUREMENT_STATUS_MEASURED:
        raise BenchmarkStatsError(
            f"Within-run frame analysis requires status='{MEASUREMENT_STATUS_MEASURED}', got '{status}'."
        )
    vals = _validate_samples(frame_times_ms, require_positive=True, label="frame_times_ms")
    n = len(vals)
    mean_ft = statistics.fmean(vals)
    med_ft = statistics.median(vals)
    avg_fps = 1000.0 / mean_ft

    measurements: Dict[str, BenchmarkMeasurement] = {
        "avg_fps": BenchmarkMeasurement(
            metric_name="avg_fps",
            status=MEASUREMENT_STATUS_MEASURED,
            unit=FRAME_METRIC_DEFINITIONS["avg_fps"]["unit"],
            source=source,
            value=avg_fps,
            sample_count=n,
            sample_interval_ms=sample_interval_ms,
            calculation_method=FRAME_METRIC_DEFINITIONS["avg_fps"]["calculation"],
        ),
        "median_frame_time_ms": BenchmarkMeasurement(
            metric_name="median_frame_time_ms",
            status=MEASUREMENT_STATUS_MEASURED,
            unit=FRAME_METRIC_DEFINITIONS["median_frame_time_ms"]["unit"],
            source=source,
            value=med_ft,
            sample_count=n,
            sample_interval_ms=sample_interval_ms,
            calculation_method=FRAME_METRIC_DEFINITIONS["median_frame_time_ms"]["calculation"],
        ),
    }

    # p95
    min_p95 = FRAME_METRIC_DEFINITIONS["frame_time_p95_ms"]["min_samples"]
    if n >= min_p95:
        p95 = percentile(vals, 95.0, require_positive=True)
        measurements["frame_time_p95_ms"] = BenchmarkMeasurement(
            metric_name="frame_time_p95_ms",
            status=MEASUREMENT_STATUS_MEASURED,
            unit="ms",
            source=source,
            value=p95,
            sample_count=n,
            sample_interval_ms=sample_interval_ms,
            calculation_method=FRAME_METRIC_DEFINITIONS["frame_time_p95_ms"]["calculation"],
        )
    else:
        measurements["frame_time_p95_ms"] = BenchmarkMeasurement(
            metric_name="frame_time_p95_ms",
            status=MEASUREMENT_STATUS_UNAVAILABLE,
            unit="ms",
            source=source,
            sample_count=n,
            reason_unavailable=f"Requires >= {min_p95} samples, got {n}.",
        )

    # p99 & 1% low FPS (derived from 99th percentile of frame times)
    min_p99 = FRAME_METRIC_DEFINITIONS["frame_time_p99_ms"]["min_samples"]
    if n >= min_p99:
        p99 = percentile(vals, 99.0, require_positive=True)
        measurements["frame_time_p99_ms"] = BenchmarkMeasurement(
            metric_name="frame_time_p99_ms",
            status=MEASUREMENT_STATUS_MEASURED,
            unit="ms",
            source=source,
            value=p99,
            sample_count=n,
            sample_interval_ms=sample_interval_ms,
            calculation_method=FRAME_METRIC_DEFINITIONS["frame_time_p99_ms"]["calculation"],
        )
        measurements["fps_1_percent_low"] = BenchmarkMeasurement(
            metric_name="fps_1_percent_low",
            status=MEASUREMENT_STATUS_MEASURED,
            unit="fps",
            source=source,
            value=1000.0 / p99,
            sample_count=n,
            sample_interval_ms=sample_interval_ms,
            calculation_method=FRAME_METRIC_DEFINITIONS["fps_1_percent_low"]["calculation"],
        )
    else:
        reason_99 = f"Requires >= {min_p99} samples, got {n}."
        measurements["frame_time_p99_ms"] = BenchmarkMeasurement(
            metric_name="frame_time_p99_ms",
            status=MEASUREMENT_STATUS_UNAVAILABLE,
            unit="ms",
            source=source,
            sample_count=n,
            reason_unavailable=reason_99,
        )
        measurements["fps_1_percent_low"] = BenchmarkMeasurement(
            metric_name="fps_1_percent_low",
            status=MEASUREMENT_STATUS_UNAVAILABLE,
            unit="fps",
            source=source,
            sample_count=n,
            reason_unavailable=reason_99,
        )

    # p99.9 & 0.1% low FPS (requires >= 1000 samples)
    min_p999 = FRAME_METRIC_DEFINITIONS["frame_time_p99_9_ms"]["min_samples"]
    if n >= min_p999:
        p999 = percentile(vals, 99.9, require_positive=True)
        measurements["frame_time_p99_9_ms"] = BenchmarkMeasurement(
            metric_name="frame_time_p99_9_ms",
            status=MEASUREMENT_STATUS_MEASURED,
            unit="ms",
            source=source,
            value=p999,
            sample_count=n,
            sample_interval_ms=sample_interval_ms,
            calculation_method=FRAME_METRIC_DEFINITIONS["frame_time_p99_9_ms"]["calculation"],
        )
        measurements["fps_0_1_percent_low"] = BenchmarkMeasurement(
            metric_name="fps_0_1_percent_low",
            status=MEASUREMENT_STATUS_MEASURED,
            unit="fps",
            source=source,
            value=1000.0 / p999,
            sample_count=n,
            sample_interval_ms=sample_interval_ms,
            calculation_method=FRAME_METRIC_DEFINITIONS["fps_0_1_percent_low"]["calculation"],
        )
    else:
        reason_999 = f"Requires >= {min_p999} samples, got {n}."
        measurements["frame_time_p99_9_ms"] = BenchmarkMeasurement(
            metric_name="frame_time_p99_9_ms",
            status=MEASUREMENT_STATUS_UNAVAILABLE,
            unit="ms",
            source=source,
            sample_count=n,
            reason_unavailable=reason_999,
        )
        measurements["fps_0_1_percent_low"] = BenchmarkMeasurement(
            metric_name="fps_0_1_percent_low",
            status=MEASUREMENT_STATUS_UNAVAILABLE,
            unit="fps",
            source=source,
            sample_count=n,
            reason_unavailable=reason_999,
        )

    return WithinRunFrameStats(sample_count=n, measurements=measurements)


# --------------------------------------------------------------------------
# Comparability safeguards
# --------------------------------------------------------------------------

def check_run_comparability(runs: Sequence[BenchmarkRun]) -> ComparabilityReport:
    """Verify whether ``runs`` share comparable hardware, game, and test conditions."""
    if not runs:
        raise BenchmarkStatsError("Cannot check comparability of an empty run sequence.")

    ref = runs[0]
    hard: List[str] = []
    warn: List[str] = []

    for r in runs[1:]:
        if r.conditions.game_id != ref.conditions.game_id:
            hard.append(f"game_id mismatch: {ref.conditions.game_id} vs {r.conditions.game_id}")
        if r.conditions.game_version != ref.conditions.game_version:
            hard.append(
                f"game_version mismatch: {ref.conditions.game_version} vs {r.conditions.game_version}"
            )
        elif r.conditions.version_source != ref.conditions.version_source:
            warn.append(
                f"version_source differs ({ref.conditions.version_source} vs {r.conditions.version_source})"
            )

        if r.device_snapshot.device_id != ref.device_snapshot.device_id:
            hard.append(
                f"device_id mismatch: {ref.device_snapshot.device_id} vs {r.device_snapshot.device_id}"
            )
        if r.device_snapshot.processor_family_id != ref.device_snapshot.processor_family_id:
            hard.append(
                "processor_family_id mismatch: "
                f"{ref.device_snapshot.processor_family_id} vs {r.device_snapshot.processor_family_id}"
            )
        if r.conditions.mode != ref.conditions.mode:
            hard.append(f"mode mismatch: {ref.conditions.mode} vs {r.conditions.mode}")
        if r.conditions.resolution != ref.conditions.resolution:
            hard.append(f"resolution mismatch: {ref.conditions.resolution} vs {r.conditions.resolution}")
        if r.conditions.applied_settings != ref.conditions.applied_settings:
            hard.append("applied_settings differ between runs")
        if r.conditions.power_source != ref.conditions.power_source:
            hard.append(
                f"power_source mismatch: {ref.conditions.power_source} vs {r.conditions.power_source}"
            )
        if r.conditions.measurement_seconds != ref.conditions.measurement_seconds:
            hard.append(
                f"measurement_seconds mismatch: {ref.conditions.measurement_seconds} vs {r.conditions.measurement_seconds}"
            )

        # Contextual warnings (non-critical)
        if r.conditions.warmup_seconds != ref.conditions.warmup_seconds:
            warn.append(
                f"warmup_seconds differs ({ref.conditions.warmup_seconds} vs {r.conditions.warmup_seconds})"
            )
        if r.conditions.power_mode_label != ref.conditions.power_mode_label:
            warn.append(
                f"power_mode_label differs ({ref.conditions.power_mode_label} vs {r.conditions.power_mode_label})"
            )
        if r.device_snapshot.gpu_driver_version != ref.device_snapshot.gpu_driver_version:
            warn.append(
                "gpu_driver_version differs "
                f"({ref.device_snapshot.gpu_driver_version} vs {r.device_snapshot.gpu_driver_version})"
            )
        if (
            r.conditions.background_process_count is not None
            and ref.conditions.background_process_count is not None
            and abs(r.conditions.background_process_count - ref.conditions.background_process_count) >= 10
        ):
            warn.append(
                "background_process_count differs significantly "
                f"({ref.conditions.background_process_count} vs {r.conditions.background_process_count})"
            )

    dedup_hard = tuple(dict.fromkeys(hard))
    dedup_warn = tuple(dict.fromkeys(warn))
    return ComparabilityReport(
        comparable=len(dedup_hard) == 0,
        hard_incompatibilities=dedup_hard,
        contextual_warnings=dedup_warn,
    )


# --------------------------------------------------------------------------
# Outlier detection & summary computation (Level B: Across-run)
# --------------------------------------------------------------------------

def _summarize_values(
    metric_name: str,
    unit: str,
    values: Sequence[float],
    *,
    calculation_method: str = "",
) -> MetricSummary:
    vals = _validate_samples(values, allow_negative=True, label=metric_name)
    n = len(vals)
    mean_v = statistics.fmean(vals)
    med_v = statistics.median(vals)
    var_v = statistics.variance(vals) if n >= 2 else 0.0
    std_v = math.sqrt(var_v)
    cv = (std_v / abs(mean_v)) if (n >= 2 and mean_v != 0.0) else None
    return MetricSummary(
        metric_name=metric_name,
        unit=unit,
        status=MEASUREMENT_STATUS_MEASURED,
        sample_run_count=n,
        mean=mean_v,
        median=med_v,
        variance=var_v,
        stddev=std_v,
        min_val=min(vals),
        max_val=max(vals),
        repeatability_cv=cv,
        calculation_method=calculation_method,
    )


def detect_outliers_tukey(
    run_values: Sequence[Tuple[str, float]],
    *,
    metric_name: str,
    unit: str,
) -> OutlierReport:
    """Identify outliers via Tukey IQR (1.5 * IQR) without removing any runs."""
    if not run_values:
        raise BenchmarkStatsError("detect_outliers_tukey requires at least one run value.")

    vals = [float(v) for _, v in run_values]
    all_summary = _summarize_values(metric_name, unit, vals)

    if len(run_values) < 4:
        return OutlierReport(
            metric_name=metric_name,
            method="tukey_iqr",
            outlier_run_ids=(),
            inlier_run_ids=tuple(rid for rid, _ in run_values),
            all_runs_summary=all_summary,
            filtered_summary=None,
        )

    q1 = percentile(vals, 25.0, allow_negative=True)
    q3 = percentile(vals, 75.0, allow_negative=True)
    iqr = q3 - q1
    lo = q1 - 1.5 * iqr
    hi = q3 + 1.5 * iqr

    outliers: List[str] = []
    inliers: List[str] = []
    inlier_vals: List[float] = []
    for rid, v in run_values:
        if v < lo or v > hi:
            outliers.append(rid)
        else:
            inliers.append(rid)
            inlier_vals.append(v)

    filtered = (
        _summarize_values(metric_name, unit, inlier_vals, calculation_method="tukey_iqr_filtered")
        if outliers and inlier_vals else None
    )
    return OutlierReport(
        metric_name=metric_name,
        method="tukey_iqr",
        outlier_run_ids=tuple(outliers),
        inlier_run_ids=tuple(inliers),
        all_runs_summary=all_summary,
        filtered_summary=filtered,
    )


def assess_repeatability(
    summary: Optional[MetricSummary],
    *,
    valid_run_count: int,
    min_valid_runs: int = DEFAULT_MIN_VALID_RUNS,
    max_cv: float = DEFAULT_MAX_REPEATABILITY_CV,
    has_outliers: bool = False,
    contextual_warnings: Sequence[str] = (),
) -> RepeatabilityAssessment:
    """Determine repeatability and confidence for an aggregated metric."""
    reasons: List[str] = []
    metric_name = summary.metric_name if summary is not None else "unknown"
    actual_cv = summary.repeatability_cv if summary is not None else None

    if valid_run_count < min_valid_runs:
        reasons.append(
            f"Insufficient valid runs ({valid_run_count} < minimum {min_valid_runs})."
        )
    if summary is None:
        reasons.append("No measured values available for primary metric.")
    elif actual_cv is None:
        reasons.append("Coefficient of variation unavailable (fewer than 2 runs or zero mean).")
    elif actual_cv > max_cv:
        reasons.append(f"Repeatability CV {actual_cv:.4f} exceeds threshold {max_cv:.4f}.")
    if has_outliers:
        reasons.append("Outlier run(s) detected in distribution.")
    if contextual_warnings:
        reasons.append("Contextual differences present across runs.")

    repeatable = (
        valid_run_count >= min_valid_runs
        and actual_cv is not None
        and actual_cv <= max_cv
    )
    if not repeatable:
        confidence = "low"
    elif has_outliers or contextual_warnings or actual_cv > (max_cv * 0.5):
        confidence = "medium"
    else:
        confidence = "high"

    return RepeatabilityAssessment(
        metric_name=metric_name,
        repeatable=repeatable,
        valid_run_count=valid_run_count,
        min_valid_runs=min_valid_runs,
        actual_cv=actual_cv,
        max_cv=max_cv,
        confidence=confidence,
        reasons=tuple(reasons),
    )


def aggregate_runs(
    runs: Sequence[BenchmarkRun],
    *,
    aggregation_id: str,
    primary_metric: str = "avg_fps",
    min_valid_runs: int = DEFAULT_MIN_VALID_RUNS,
    max_repeatability_cv: float = DEFAULT_MAX_REPEATABILITY_CV,
    created_at: Optional[str] = None,
) -> BenchmarkAggregation:
    """Aggregate repeated ``BenchmarkRun`` records into a G5.1 ``BenchmarkAggregation``.

    - Preserves ALL original ``run_ids`` (including failed/aborted/invalid).
    - Computes statistics ONLY from valid completed runs with ``measured`` data.
    - Rejects aggregation if valid runs fail comparability checks.
    - Never silently removes outliers.
    """
    if not runs:
        raise BenchmarkStatsError("aggregate_runs requires at least one BenchmarkRun.")
    if min_valid_runs < 1:
        raise BenchmarkStatsError("min_valid_runs must be >= 1.")
    if max_repeatability_cv < 0.0:
        raise BenchmarkStatsError("max_repeatability_cv must be >= 0.")

    session_ids = {r.session_id for r in runs}
    if len(session_ids) > 1:
        raise BenchmarkStatsError(
            f"Runs belong to multiple sessions ({sorted(session_ids)}); cannot aggregate."
        )
    session_id = runs[0].session_id
    all_run_ids = tuple(r.run_id for r in runs)
    valid_runs = [r for r in runs if r.is_valid_observation]

    if valid_runs:
        comp = check_run_comparability(valid_runs)
        if not comp.comparable:
            raise BenchmarkStatsError(
                "Runs are not comparable: " + "; ".join(comp.hard_incompatibilities)
            )
        contextual_warnings = comp.contextual_warnings
    else:
        contextual_warnings = ()

    # Collect measured values per metric across valid runs
    metric_names: List[str] = []
    for r in valid_runs:
        for mname in r.measurements:
            if mname not in metric_names:
                metric_names.append(mname)

    summaries: Dict[str, MetricSummary] = {}
    outlier_reports: Dict[str, OutlierReport] = {}
    all_outliers: List[str] = []

    for mname in metric_names:
        run_vals: List[Tuple[str, float]] = []
        unit = ""
        for r in valid_runs:
            meas = r.measurements.get(mname)
            if meas is None:
                continue
            if meas.status == MEASUREMENT_STATUS_MEASURED:
                run_vals.append((r.run_id, meas.require_measured()))
                unit = meas.unit
        if not run_vals:
            continue
        report = detect_outliers_tukey(run_vals, metric_name=mname, unit=unit)
        summaries[mname] = report.all_runs_summary
        outlier_reports[mname] = report
        for oid in report.outlier_run_ids:
            if oid not in all_outliers:
                all_outliers.append(oid)

    primary_summary = summaries.get(primary_metric)
    primary_outliers = (
        outlier_reports[primary_metric].outlier_run_ids
        if primary_metric in outlier_reports else ()
    )
    repeatability = assess_repeatability(
        primary_summary,
        valid_run_count=len(valid_runs),
        min_valid_runs=min_valid_runs,
        max_cv=max_repeatability_cv,
        has_outliers=bool(primary_outliers),
        contextual_warnings=contextual_warnings,
    )

    ts = created_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    extra: Dict[str, object] = {
        "repeatability": {
            "metric_name": repeatability.metric_name,
            "repeatable": repeatability.repeatable,
            "actual_cv": repeatability.actual_cv,
            "max_cv": repeatability.max_cv,
            "reasons": list(repeatability.reasons),
        },
        "contextual_warnings": list(contextual_warnings),
    }

    return BenchmarkAggregation(
        aggregation_id=aggregation_id,
        session_id=session_id,
        schema_version=BENCHMARK_SCHEMA_VERSION,
        run_ids=all_run_ids,
        valid_run_count=len(valid_runs),
        total_run_count=len(runs),
        min_valid_runs=min_valid_runs,
        max_repeatability_cv=max_repeatability_cv,
        created_at=ts,
        metrics=summaries,
        outlier_run_ids=tuple(all_outliers),
        confidence=repeatability.confidence,
        extra_fields=extra,
    )
