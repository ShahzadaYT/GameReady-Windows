"""validator.py — G5.4 Evidence Lifecycle and Validation.

Connects G5 benchmark observations (BenchmarkRun, BenchmarkAggregation,
BenchmarkEvidenceCandidate) to the G2 KnowledgeBase (EvidenceRecord) through
a controlled lifecycle:

    RAW_OBSERVATION -> CANDIDATE -> VALIDATED -> VERIFIED
                                 \\-> REJECTED

Automated validation can advance a candidate from CANDIDATE to VALIDATED (or
REJECTED), but promotion to VERIFIED is NEVER automatic: it requires explicit
approval via ``approve_and_promote_candidate(...)``.

Promoted EvidenceRecords are persisted to ``local_verified_kb_path()``
(``data_subdir("kb") / "local_verified.json"``) and never touch the bundled KB.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import tempfile
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..hardware import PROCESSOR_FAMILIES, UNKNOWN
from ..optimiser.kb import (
    EvidenceRecord,
    HardwareApplicability,
    KB_SCHEMA_VERSION,
    OPTIMISATION_MODES,
    OUTCOME_NEGATIVE,
    OUTCOME_POSITIVE,
    PROVENANCE_VERIFIED,
    SOURCE_FIRST_PARTY_TEST,
    bundled_kb_path,
    validate_kb_dict,
)
from ..optimiser.vocab import CANONICAL_GAME_SETTINGS
from .models import (
    BENCHMARK_SCHEMA_VERSION,
    BenchmarkDeviceSnapshot,
    BenchmarkEvidenceCandidate,
    BenchmarkMeasurement,
    BenchmarkRun,
    CANDIDATE_STATE_CANDIDATE,
    CANDIDATE_STATE_RAW,
    CANDIDATE_STATE_REJECTED,
    CANDIDATE_STATE_VALIDATED,
    CANDIDATE_STATE_VERIFIED,
    DEFAULT_MAX_REPEATABILITY_CV,
    DEFAULT_MIN_VALID_RUNS,
    MEASUREMENT_STATUS_ESTIMATED,
    MEASUREMENT_STATUS_MEASURED,
    MEASUREMENT_STATUS_UNAVAILABLE,
    PERFORMANCE_OUTCOME_NEGATIVE,
    PERFORMANCE_OUTCOME_POSITIVE,
    PERFORMANCE_OUTCOMES,
    RUN_STATUS_COMPLETED,
)
from .stats import (
    BenchmarkAggregation,
    ComparabilityReport,
    RepeatabilityAssessment,
    _summarize_values,
    aggregate_runs,
    assess_repeatability,
    check_run_comparability,
)
from .store import BenchmarkStore, BenchmarkStoreError, local_verified_kb_path


class BenchmarkLifecycleError(ValueError):
    """Raised when a lifecycle transition, validation, or promotion is invalid."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


_VALIDATION_HMAC_KEY: bytes = secrets.token_bytes(32)

_MANDATORY_VALIDATION_CHECKS = (
    "runs_present",
    "execution_status_completed",
    "min_valid_runs",
    "game_identity",
    "game_version",
    "optimisation_mode",
    "hardware_context",
    "device_identity",
    "canonical_settings",
    "config_hashes_consistent",
    "conditions_present",
    "comparability",
    "has_qualifying_metric",
    "aggregation_valid",
    "repeatability",
)


def _candidate_fingerprint(candidate: BenchmarkEvidenceCandidate) -> str:
    """Compute a deterministic SHA-256 digest of a candidate's evidentiary fields."""
    payload = {
        "candidate_id": candidate.candidate_id,
        "aggregation_id": candidate.aggregation_id,
        "session_id": candidate.session_id,
        "source_run_ids": list(candidate.source_run_ids),
        "game_id": candidate.game_id,
        "game_version": candidate.game_version,
        "mode": candidate.mode,
        "performance_outcome": candidate.performance_outcome,
        "device_snapshot": asdict(candidate.device_snapshot),
        "applied_settings": dict(sorted(candidate.applied_settings.items())),
        "failure_or_negative_reason": candidate.failure_or_negative_reason,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _compute_validation_digest(
    *,
    candidate_id: str,
    candidate_fingerprint: str,
    checks: Dict[str, bool],
    qualifying_metrics: Sequence[str],
    source_run_ids: Sequence[str],
    aggregation_id: Optional[str],
    passed: bool,
) -> str:
    payload = {
        "candidate_id": candidate_id,
        "candidate_fingerprint": candidate_fingerprint,
        "checks": dict(sorted(checks.items())),
        "qualifying_metrics": list(qualifying_metrics),
        "source_run_ids": list(source_run_ids),
        "aggregation_id": aggregation_id,
        "passed": passed,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(_VALIDATION_HMAC_KEY, encoded, hashlib.sha256).hexdigest()


@dataclass
class LifecycleTransition:
    """Immutable audit entry for a candidate lifecycle state transition."""

    from_state: str
    to_state: str
    timestamp: str
    actor: str
    reason: str
    approval_source: str = ""
    validation_passed: Optional[bool] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LifecycleTransition":
        return cls(
            from_state=str(data["from_state"]),
            to_state=str(data["to_state"]),
            timestamp=str(data["timestamp"]),
            actor=str(data["actor"]),
            reason=str(data["reason"]),
            approval_source=str(data.get("approval_source") or ""),
            validation_passed=data.get("validation_passed"),
        )


@dataclass
class MetricValidationResult:
    """Validation outcome for a single benchmark metric across runs."""

    metric_name: str
    qualifying: bool
    measured_run_count: int
    estimated_run_count: int
    unavailable_run_count: int
    missing_run_count: int
    reasons: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ValidationResult:
    """Full validation report for a set of runs and optional aggregation."""

    passed: bool
    checks: Dict[str, bool]
    warnings: List[str] = field(default_factory=list)
    rejection_reasons: List[str] = field(default_factory=list)
    missing_information: List[str] = field(default_factory=list)
    qualifying_metrics: List[str] = field(default_factory=list)
    non_qualifying_metrics: List[str] = field(default_factory=list)
    metric_results: Dict[str, MetricValidationResult] = field(default_factory=dict)
    source_run_ids: List[str] = field(default_factory=list)
    aggregation_id: Optional[str] = None
    comparability: Optional[ComparabilityReport] = None
    repeatability: Optional[RepeatabilityAssessment] = None
    candidate_id: Optional[str] = None
    candidate_fingerprint: Optional[str] = None
    validation_digest: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "checks": dict(self.checks),
            "warnings": list(self.warnings),
            "rejection_reasons": list(self.rejection_reasons),
            "missing_information": list(self.missing_information),
            "qualifying_metrics": list(self.qualifying_metrics),
            "non_qualifying_metrics": list(self.non_qualifying_metrics),
            "metric_results": {k: v.to_dict() for k, v in self.metric_results.items()},
            "source_run_ids": list(self.source_run_ids),
            "aggregation_id": self.aggregation_id,
            "comparability": asdict(self.comparability) if self.comparability else None,
            "repeatability": asdict(self.repeatability) if self.repeatability else None,
        }


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _discover_metrics(runs: Sequence[BenchmarkRun]) -> List[str]:
    names: List[str] = []
    seen = set()
    for run in runs:
        for name in run.measurements:
            if name not in seen:
                seen.add(name)
                names.append(name)
    return names


def _validate_single_metric(
    metric_name: str,
    completed_runs: Sequence[BenchmarkRun],
    min_valid_runs: int,
) -> MetricValidationResult:
    measured_count = 0
    estimated_count = 0
    unavailable_count = 0
    missing_count = 0
    reasons: List[str] = []
    warnings: List[str] = []

    for run in completed_runs:
        meas: Optional[BenchmarkMeasurement] = run.measurements.get(metric_name)
        if meas is None:
            missing_count += 1
            continue
        if meas.status == MEASUREMENT_STATUS_MEASURED:
            if not _is_finite_number(meas.value):
                reasons.append(
                    f"Metric '{metric_name}' in run '{run.run_id}' has status 'measured' without a finite numeric value."
                )
            elif not str(meas.source or "").strip():
                reasons.append(
                    f"Metric '{metric_name}' in run '{run.run_id}' is missing provenance 'source'."
                )
            elif not str(meas.unit or "").strip():
                reasons.append(
                    f"Metric '{metric_name}' in run '{run.run_id}' is missing measurement 'unit'."
                )
            else:
                measured_count += 1
        elif meas.status == MEASUREMENT_STATUS_ESTIMATED:
            estimated_count += 1
            reasons.append(
                f"Metric '{metric_name}' in run '{run.run_id}' is 'estimated'; estimated values cannot qualify as measured evidence."
            )
        elif meas.status == MEASUREMENT_STATUS_UNAVAILABLE:
            unavailable_count += 1
            warnings.append(f"Metric '{metric_name}' in run '{run.run_id}' is unavailable.")
        else:
            reasons.append(
                f"Metric '{metric_name}' in run '{run.run_id}' has invalid status '{meas.status}'."
            )

    if estimated_count > 0:
        qualifying = False
    elif measured_count < min_valid_runs:
        qualifying = False
        reasons.append(
            f"Metric '{metric_name}' has {measured_count} measured run(s); at least {min_valid_runs} required."
        )
    elif reasons:
        qualifying = False
    else:
        qualifying = True

    return MetricValidationResult(
        metric_name=metric_name,
        qualifying=qualifying,
        measured_run_count=measured_count,
        estimated_run_count=estimated_count,
        unavailable_run_count=unavailable_count,
        missing_run_count=missing_count,
        reasons=reasons,
        warnings=warnings,
    )


def _select_repeatability_metric(
    qualifying_metrics: Sequence[str],
    aggregation: Optional[BenchmarkAggregation],
) -> Optional[str]:
    preferred = ("fps_avg", "frame_time_p95_ms", "frame_time_avg_ms", "battery_drain_mw", "power_total_w")
    for name in preferred:
        if name in qualifying_metrics:
            if aggregation is None or name in aggregation.metrics:
                return name
    for name in qualifying_metrics:
        if aggregation is None or name in aggregation.metrics:
            return name
    return qualifying_metrics[0] if qualifying_metrics else None


def validate_runs_and_aggregation(
    runs: Sequence[BenchmarkRun],
    aggregation: Optional[BenchmarkAggregation] = None,
    *,
    min_valid_runs: int = DEFAULT_MIN_VALID_RUNS,
    max_cv: float = DEFAULT_MAX_REPEATABILITY_CV,
    target_metrics: Optional[Sequence[str]] = None,
    require_config_hashes: bool = False,
) -> ValidationResult:
    """Validate benchmark runs and optional aggregation for G5.4 evidence eligibility.

    Execution failures (``failed``, ``aborted``, ``invalid``) are separated from
    negative performance outcomes and never qualify as valid observations.
    Metric validation is independent per metric: missing FPS does not invalidate
    valid battery measurements, and missing battery does not invalidate valid
    frame-time measurements.
    """
    checks: Dict[str, bool] = {}
    warnings: List[str] = []
    rejection_reasons: List[str] = []
    missing_information: List[str] = []
    source_run_ids = [r.run_id for r in runs]

    if not runs:
        checks["runs_present"] = False
        rejection_reasons.append("No benchmark runs provided.")
        return ValidationResult(
            passed=False,
            checks=checks,
            rejection_reasons=rejection_reasons,
            missing_information=["runs"],
            source_run_ids=[],
            aggregation_id=aggregation.aggregation_id if aggregation else None,
        )
    checks["runs_present"] = True

    # 1. Execution status check — separate execution failures from negative outcomes
    failed_runs = [r for r in runs if r.status != RUN_STATUS_COMPLETED]
    completed_runs = [r for r in runs if r.status == RUN_STATUS_COMPLETED]
    if failed_runs:
        checks["execution_status_completed"] = False
        for fr in failed_runs:
            detail = f": {fr.failure_reason}" if fr.failure_reason else ""
            rejection_reasons.append(
                f"Run '{fr.run_id}' has non-completed status '{fr.status}'{detail}."
            )
    else:
        checks["execution_status_completed"] = True

    if len(completed_runs) < min_valid_runs:
        checks["min_valid_runs"] = False
        rejection_reasons.append(
            f"Only {len(completed_runs)} completed run(s) provided; at least {min_valid_runs} required."
        )
    else:
        checks["min_valid_runs"] = True

    # 2. Game identity & version (from BenchmarkConditions)
    game_ids = {str(r.conditions.game_id or "").strip() for r in runs}
    game_versions = {str(r.conditions.game_version or "").strip() for r in runs}
    modes = {str(r.conditions.mode or "").strip() for r in runs}

    game_id_ok = len(game_ids) == 1 and "" not in game_ids
    game_ver_ok = (
        len(game_versions) == 1
        and "" not in game_versions
        and UNKNOWN not in game_versions
    )
    mode_ok = len(modes) == 1 and next(iter(modes)) in OPTIMISATION_MODES

    checks["game_identity"] = game_id_ok
    if not game_id_ok:
        rejection_reasons.append("Runs must share a single non-empty game_id.")
        if "" in game_ids:
            missing_information.append("game_id")

    checks["game_version"] = game_ver_ok
    if not game_ver_ok:
        rejection_reasons.append("Runs must share a single known, non-empty game_version.")
        if "" in game_versions or UNKNOWN in game_versions:
            missing_information.append("game_version")

    checks["optimisation_mode"] = mode_ok
    if not mode_ok:
        rejection_reasons.append(f"Runs must share a valid optimisation mode in {OPTIMISATION_MODES}.")

    # 3. Device identity & hardware context
    hw_ok = True
    dev_id_ok = True
    for r in runs:
        snap = r.device_snapshot
        proc = str(snap.processor_family_id or "").strip() if snap is not None else ""
        if snap is None or not proc or proc not in PROCESSOR_FAMILIES:
            hw_ok = False
            rejection_reasons.append(
                f"Run '{r.run_id}' is missing valid hardware context ('processor_family_id' in PROCESSOR_FAMILIES)."
            )
            missing_information.append("device_snapshot.processor_family_id")
            break
        if proc == UNKNOWN:
            warnings.append(f"Run '{r.run_id}' recorded processor_family_id='unknown'.")
    for r in runs:
        snap = r.device_snapshot
        dev_id = str(snap.device_id or "").strip() if snap is not None else ""
        if not dev_id or dev_id == UNKNOWN:
            dev_id_ok = False
            rejection_reasons.append(
                f"Run '{r.run_id}' is missing authoritative device_id (display labels cannot substitute)."
            )
            missing_information.append("device_snapshot.device_id")
            break
    checks["hardware_context"] = hw_ok
    checks["device_identity"] = dev_id_ok

    # 4. Applied settings & config hashes
    canonical_ok = True
    for r in runs:
        non_canonical = [k for k in (r.conditions.applied_settings or {}) if k not in CANONICAL_GAME_SETTINGS]
        if non_canonical:
            canonical_ok = False
            rejection_reasons.append(
                f"Run '{r.run_id}' contains non-canonical applied_settings keys: {', '.join(sorted(non_canonical))}."
            )
            break
    checks["canonical_settings"] = canonical_ok

    hashes_after = [dict(r.conditions.config_file_hashes or {}) for r in completed_runs]
    has_any_hashes = any(bool(h) for h in hashes_after)
    if has_any_hashes:
        first_hash = hashes_after[0]
        hashes_consistent = all(h == first_hash for h in hashes_after)
        checks["config_hashes_consistent"] = hashes_consistent
        if not hashes_consistent:
            rejection_reasons.append("config_file_hashes differ across completed runs.")
    else:
        missing_information.append("config_file_hashes")
        if require_config_hashes:
            checks["config_hashes_consistent"] = False
            rejection_reasons.append("config_file_hashes are required but missing.")
        else:
            checks["config_hashes_consistent"] = True
            warnings.append("config_file_hashes not recorded; hash consistency could not be verified.")

    # 5. Conditions presence
    cond_ok = all(
        r.conditions is not None and bool(str(r.conditions.power_source or "").strip())
        for r in runs
    )
    checks["conditions_present"] = cond_ok
    if not cond_ok:
        rejection_reasons.append("All runs must include BenchmarkConditions with a non-empty power_source.")
        missing_information.append("conditions.power_source")

    # 6. Comparability (G5.2)
    comparability: Optional[ComparabilityReport] = None
    if len(completed_runs) >= 1:
        comparability = check_run_comparability(completed_runs)
        checks["comparability"] = comparability.comparable
        if not comparability.comparable:
            rejection_reasons.extend(comparability.hard_incompatibilities)
        warnings.extend(comparability.contextual_warnings)
    else:
        checks["comparability"] = False

    # 7. Metric-specific validation (independent per metric)
    metrics_to_check = list(target_metrics) if target_metrics else _discover_metrics(completed_runs)
    metric_results: Dict[str, MetricValidationResult] = {}
    qualifying_metrics: List[str] = []
    non_qualifying_metrics: List[str] = []

    for metric_name in metrics_to_check:
        mres = _validate_single_metric(metric_name, completed_runs, min_valid_runs)
        metric_results[metric_name] = mres
        warnings.extend(mres.warnings)
        if mres.qualifying:
            qualifying_metrics.append(metric_name)
        else:
            non_qualifying_metrics.append(metric_name)

    has_qualifying = len(qualifying_metrics) >= 1
    checks["has_qualifying_metric"] = has_qualifying
    if not has_qualifying:
        rejection_reasons.append("No benchmark metric met measured-only & minimum-run qualification criteria.")
        for mname in non_qualifying_metrics:
            rejection_reasons.extend(metric_results[mname].reasons)

    # 8. Aggregation consistency (if provided)
    if aggregation is not None:
        agg_ok = True
        if aggregation.valid_run_count < min_valid_runs:
            agg_ok = False
            rejection_reasons.append(
                f"Aggregation '{aggregation.aggregation_id}' valid_run_count={aggregation.valid_run_count} < {min_valid_runs}."
            )
        if not set(aggregation.run_ids).issubset(set(source_run_ids)):
            agg_ok = False
            rejection_reasons.append(
                f"Aggregation '{aggregation.aggregation_id}' references unknown run_ids."
            )
        checks["aggregation_valid"] = agg_ok
    else:
        checks["aggregation_valid"] = True

    # 9. Repeatability & statistical quality
    repeatability: Optional[RepeatabilityAssessment] = None
    rep_metric = _select_repeatability_metric(qualifying_metrics, aggregation)
    if rep_metric is not None and len(completed_runs) >= min_valid_runs:
        summary = aggregation.metrics.get(rep_metric) if aggregation is not None else None
        if summary is None:
            values = [
                float(r.measurements[rep_metric].value)
                for r in completed_runs
                if rep_metric in r.measurements and r.measurements[rep_metric].status == MEASUREMENT_STATUS_MEASURED
            ]
            unit = next(
                (r.measurements[rep_metric].unit for r in completed_runs if rep_metric in r.measurements),
                "",
            )
            summary = _summarize_values(rep_metric, unit, values)
        repeatability = assess_repeatability(
            summary,
            valid_run_count=len(completed_runs),
            min_valid_runs=min_valid_runs,
            max_cv=max_cv,
            has_outliers=bool(aggregation.outlier_run_ids) if aggregation is not None else False,
            contextual_warnings=warnings,
        )
        checks["repeatability"] = repeatability.repeatable
        if not repeatability.repeatable:
            rejection_reasons.extend(repeatability.reasons)
    elif rep_metric is None:
        checks["repeatability"] = False
    else:
        checks["repeatability"] = False

    passed = all(checks.values())
    return ValidationResult(
        passed=passed,
        checks=checks,
        warnings=warnings,
        rejection_reasons=rejection_reasons,
        missing_information=sorted(set(missing_information)),
        qualifying_metrics=qualifying_metrics,
        non_qualifying_metrics=non_qualifying_metrics,
        metric_results=metric_results,
        source_run_ids=source_run_ids,
        aggregation_id=aggregation.aggregation_id if aggregation else None,
        comparability=comparability,
        repeatability=repeatability,
    )


def _with_appended_transition(
    extra_fields: Dict[str, Any],
    transition: LifecycleTransition,
    **updates: Any,
) -> Dict[str, Any]:
    new_extra = dict(extra_fields or {})
    history = list(new_extra.get("transition_history") or [])
    history.append(transition.to_dict())
    new_extra["transition_history"] = history
    for k, v in updates.items():
        new_extra[k] = v
    return new_extra


def get_transition_history(candidate: BenchmarkEvidenceCandidate) -> List[LifecycleTransition]:
    """Return the ordered transition history recorded on a candidate."""
    raw = candidate.extra_fields.get("transition_history") or []
    return [LifecycleTransition.from_dict(item) for item in raw]


def create_candidate_from_runs(
    runs: Sequence[BenchmarkRun],
    *,
    aggregation: Optional[BenchmarkAggregation] = None,
    performance_outcome: str,
    candidate_id: Optional[str] = None,
    session_id: Optional[str] = None,
    actor: str = "system",
    reason: str = "Created candidate from benchmark runs.",
    store: Optional[BenchmarkStore] = None,
) -> BenchmarkEvidenceCandidate:
    """Create a BenchmarkEvidenceCandidate in CANDIDATE state from raw runs (RAW_OBSERVATION -> CANDIDATE)."""
    if not runs:
        raise BenchmarkLifecycleError("Cannot create candidate without at least one BenchmarkRun.")
    if performance_outcome not in PERFORMANCE_OUTCOMES:
        raise BenchmarkLifecycleError(
            f"Invalid performance_outcome '{performance_outcome}'; expected one of {PERFORMANCE_OUTCOMES}."
        )

    first = runs[0]
    if aggregation is None:
        agg_id = f"agg_{uuid.uuid4().hex[:12]}"
        primary = next(iter(first.measurements.keys()), "avg_fps")
        aggregation = aggregate_runs(runs, aggregation_id=agg_id, primary_metric=primary)

    cid = candidate_id or f"cand_{uuid.uuid4().hex[:12]}"
    now = utc_now_iso()
    initial_transition = LifecycleTransition(
        from_state=CANDIDATE_STATE_RAW,
        to_state=CANDIDATE_STATE_CANDIDATE,
        timestamp=now,
        actor=actor,
        reason=reason,
    )
    candidate = BenchmarkEvidenceCandidate(
        candidate_id=cid,
        lifecycle_state=CANDIDATE_STATE_CANDIDATE,
        aggregation_id=aggregation.aggregation_id,
        session_id=session_id or first.session_id,
        source_run_ids=tuple(r.run_id for r in runs),
        game_id=first.conditions.game_id,
        game_version=first.conditions.game_version,
        mode=first.conditions.mode,
        performance_outcome=performance_outcome,
        device_snapshot=first.device_snapshot,
        applied_settings=dict(first.conditions.applied_settings),
        created_at=now,
        schema_version=BENCHMARK_SCHEMA_VERSION,
        validation_checks={},
        failure_or_negative_reason="",
        reviewer_note="",
        promoted_evidence_id=None,
        extra_fields={
            "transition_history": [initial_transition.to_dict()],
            "aggregation_summary": asdict(aggregation),
        },
    )
    if store is not None:
        store.save_candidate(candidate)
    return candidate


def validate_candidate(
    candidate: BenchmarkEvidenceCandidate,
    runs: Sequence[BenchmarkRun],
    aggregation: Optional[BenchmarkAggregation] = None,
    *,
    min_valid_runs: int = DEFAULT_MIN_VALID_RUNS,
    max_cv: float = DEFAULT_MAX_REPEATABILITY_CV,
    target_metrics: Optional[Sequence[str]] = None,
    require_config_hashes: bool = False,
    actor: str = "automated_validator",
    store: Optional[BenchmarkStore] = None,
) -> Tuple[BenchmarkEvidenceCandidate, ValidationResult]:
    """Validate a CANDIDATE and transition it to VALIDATED or REJECTED.

    Automated validation NEVER promotes a candidate to VERIFIED.
    """
    if candidate.lifecycle_state != CANDIDATE_STATE_CANDIDATE:
        raise BenchmarkLifecycleError(
            f"Candidate '{candidate.candidate_id}' is in state '{candidate.lifecycle_state}', "
            f"expected '{CANDIDATE_STATE_CANDIDATE}'."
        )

    result = validate_runs_and_aggregation(
        runs,
        aggregation,
        min_valid_runs=min_valid_runs,
        max_cv=max_cv,
        target_metrics=target_metrics,
        require_config_hashes=require_config_hashes,
    )

    now = utc_now_iso()
    if result.passed:
        fp = _candidate_fingerprint(candidate)
        digest = _compute_validation_digest(
            candidate_id=candidate.candidate_id,
            candidate_fingerprint=fp,
            checks=result.checks,
            qualifying_metrics=result.qualifying_metrics,
            source_run_ids=result.source_run_ids,
            aggregation_id=result.aggregation_id,
            passed=True,
        )
        result.candidate_id = candidate.candidate_id
        result.candidate_fingerprint = fp
        result.validation_digest = digest
        transition = LifecycleTransition(
            from_state=CANDIDATE_STATE_CANDIDATE,
            to_state=CANDIDATE_STATE_VALIDATED,
            timestamp=now,
            actor=actor,
            reason="Automated validation checks passed.",
            validation_passed=True,
        )
        updated = replace(
            candidate,
            lifecycle_state=CANDIDATE_STATE_VALIDATED,
            validation_checks=dict(result.checks),
            extra_fields=_with_appended_transition(
                candidate.extra_fields,
                transition,
                validation_result=result.to_dict(),
            ),
        )
    else:
        reason_text = "; ".join(result.rejection_reasons) or "Validation checks failed."
        transition = LifecycleTransition(
            from_state=CANDIDATE_STATE_CANDIDATE,
            to_state=CANDIDATE_STATE_REJECTED,
            timestamp=now,
            actor=actor,
            reason=reason_text,
            validation_passed=False,
        )
        updated = replace(
            candidate,
            lifecycle_state=CANDIDATE_STATE_REJECTED,
            validation_checks=dict(result.checks),
            failure_or_negative_reason=reason_text,
            extra_fields=_with_appended_transition(
                candidate.extra_fields,
                transition,
                validation_result=result.to_dict(),
            ),
        )

    if store is not None:
        store.save_candidate(updated)
    return updated, result


def reconsider_rejected_candidate(
    candidate: BenchmarkEvidenceCandidate,
    *,
    reason: str,
    actor: str = "reviewer",
    store: Optional[BenchmarkStore] = None,
) -> BenchmarkEvidenceCandidate:
    """Return a REJECTED candidate to CANDIDATE for re-evaluation without erasing history."""
    if candidate.lifecycle_state != CANDIDATE_STATE_REJECTED:
        raise BenchmarkLifecycleError(
            f"Only '{CANDIDATE_STATE_REJECTED}' candidates can be reconsidered; "
            f"'{candidate.candidate_id}' is '{candidate.lifecycle_state}'."
        )
    if not str(reason or "").strip():
        raise BenchmarkLifecycleError("Reconsideration requires a non-empty reason.")

    now = utc_now_iso()
    transition = LifecycleTransition(
        from_state=CANDIDATE_STATE_REJECTED,
        to_state=CANDIDATE_STATE_CANDIDATE,
        timestamp=now,
        actor=actor,
        reason=reason,
    )
    updated = replace(
        candidate,
        lifecycle_state=CANDIDATE_STATE_CANDIDATE,
        extra_fields=_with_appended_transition(candidate.extra_fields, transition),
    )
    if store is not None:
        store.save_candidate(updated)
    return updated


def _build_hardware_applicability(device_snapshot: BenchmarkDeviceSnapshot) -> HardwareApplicability:
    proc = str(device_snapshot.processor_family_id or UNKNOWN)
    if proc not in PROCESSOR_FAMILIES:
        proc = UNKNOWN
    ram_gb = (
        int(round(device_snapshot.physical_ram_mb / 1024))
        if device_snapshot.physical_ram_mb
        else None
    )
    disp_res = (
        f"{device_snapshot.display_width}x{device_snapshot.display_height}"
        if device_snapshot.display_width and device_snapshot.display_height
        else None
    )
    raw_device_id = str(device_snapshot.device_id or "").strip()
    canonical_device = raw_device_id if raw_device_id and raw_device_id != UNKNOWN else UNKNOWN
    return HardwareApplicability(
        processor_family_id=proc,
        device_model=canonical_device,
        ram_gb=ram_gb,
        configured_uma_mb=device_snapshot.configured_uma_mb,
        dedicated_vram_mb=device_snapshot.dedicated_vram_mb,
        display_resolution=disp_res,
    )


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2, sort_keys=False)
            handle.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _build_measured_results_payload(
    candidate: BenchmarkEvidenceCandidate,
    aggregation: Optional[BenchmarkAggregation],
) -> Dict[str, Any]:
    results: Dict[str, Any] = {}
    if aggregation is not None:
        for m_name, summary in aggregation.metrics.items():
            results[m_name] = {
                "mean": summary.mean,
                "median": summary.median,
                "p95": summary.p95,
                "min": summary.min_val,
                "max": summary.max_val,
                "cv": summary.repeatability_cv,
                "unit": summary.unit,
                "sample_run_count": summary.sample_run_count,
            }
    elif isinstance(candidate.extra_fields.get("aggregation_summary"), dict):
        agg_metrics = candidate.extra_fields["aggregation_summary"].get("metrics") or {}
        if isinstance(agg_metrics, dict) and agg_metrics:
            results = dict(agg_metrics)

    if not results:
        results = {
            "candidate_id": candidate.candidate_id,
            "source_run_ids": list(candidate.source_run_ids),
        }
    return results


def _evidence_record_to_kb_dict(record: EvidenceRecord) -> Dict[str, Any]:
    data = asdict(record)
    return data


def _persist_verified_evidence(
    record: EvidenceRecord,
    *,
    kb_path: Path,
    game_title: Optional[str] = None,
    bundled_path: Optional[Path] = None,
) -> None:
    bundled = bundled_path if bundled_path is not None else bundled_kb_path()
    try:
        if kb_path.resolve() == bundled.resolve():
            raise BenchmarkLifecycleError("Refusing to write local verified evidence to bundled KB path.")
    except OSError:
        if str(kb_path) == str(bundled):
            raise BenchmarkLifecycleError("Refusing to write local verified evidence to bundled KB path.")

    if bundled.is_file():
        bundled_data = json.loads(bundled.read_text(encoding="utf-8"))
        bundled_ids = {str(ev.get("evidence_id") or "") for ev in bundled_data.get("evidence") or []}
        if record.evidence_id in bundled_ids:
            raise BenchmarkLifecycleError(
                f"Duplicate evidence_id '{record.evidence_id}' already exists in bundled KB '{bundled}'."
            )

    if kb_path.exists():
        raw_text = kb_path.read_text(encoding="utf-8")
        kb_data = json.loads(raw_text)
    else:
        kb_data = {
            "schema_version": KB_SCHEMA_VERSION,
            "games": [],
            "evidence": [],
        }

    existing_ids = {str(ev.get("evidence_id") or "") for ev in kb_data.get("evidence") or []}
    if record.evidence_id in existing_ids:
        raise BenchmarkLifecycleError(
            f"Duplicate evidence_id '{record.evidence_id}' already exists in '{kb_path}'."
        )

    games_list = kb_data.setdefault("games", [])
    game_entry = next((g for g in games_list if g.get("game_id") == record.game_id), None)
    if game_entry is None:
        game_entry = {
            "game_id": record.game_id,
            "title": game_title or record.game_id,
            "supported_settings": sorted(record.settings.keys()),
            "mode_profiles": {
                record.mode: {
                    "evidence_ids": [record.evidence_id],
                    "settings": dict(record.settings),
                }
            },
        }
        games_list.append(game_entry)
    else:
        sup = set(game_entry.get("supported_settings") or [])
        unsup = set(game_entry.get("unsupported_settings") or [])
        for k in record.settings:
            if k not in unsup:
                sup.add(k)
        if sup:
            game_entry["supported_settings"] = sorted(sup)
        modes = game_entry.setdefault("mode_profiles", {})
        mp = modes.setdefault(record.mode, {"evidence_ids": [], "settings": {}})
        ev_ids = list(mp.get("evidence_ids") or [])
        if record.evidence_id not in ev_ids:
            ev_ids.append(record.evidence_id)
        mp["evidence_ids"] = ev_ids

    kb_data.setdefault("evidence", []).append(_evidence_record_to_kb_dict(record))

    errors = validate_kb_dict(kb_data)
    if errors:
        raise BenchmarkLifecycleError(
            f"Promoted EvidenceRecord failed G2 KB validation: {'; '.join(errors)}"
        )

    _atomic_write_json(kb_path, kb_data)


def _verify_trusted_validation(
    candidate: BenchmarkEvidenceCandidate,
    validation_result: ValidationResult,
) -> None:
    if not isinstance(validation_result, ValidationResult):
        raise BenchmarkLifecycleError("Invalid validation_result type.")
    if validation_result.passed is not True:
        raise BenchmarkLifecycleError("Cannot promote candidate: validation_result.passed is not True.")
    if validation_result.candidate_id != candidate.candidate_id:
        raise BenchmarkLifecycleError(
            f"ValidationResult belongs to candidate '{validation_result.candidate_id}', "
            f"not '{candidate.candidate_id}'."
        )
    actual_fp = _candidate_fingerprint(candidate)
    if validation_result.candidate_fingerprint != actual_fp:
        raise BenchmarkLifecycleError(
            f"Candidate '{candidate.candidate_id}' was modified after validation (stale validation result)."
        )
    if not validation_result.validation_digest:
        raise BenchmarkLifecycleError("ValidationResult is missing trusted validation_digest.")
    expected_digest = _compute_validation_digest(
        candidate_id=validation_result.candidate_id,
        candidate_fingerprint=validation_result.candidate_fingerprint,
        checks=validation_result.checks,
        qualifying_metrics=validation_result.qualifying_metrics,
        source_run_ids=validation_result.source_run_ids,
        aggregation_id=validation_result.aggregation_id,
        passed=validation_result.passed,
    )
    if not hmac.compare_digest(validation_result.validation_digest, expected_digest):
        raise BenchmarkLifecycleError("ValidationResult digest verification failed (untrusted or forged).")
    missing_or_failed = [k for k in _MANDATORY_VALIDATION_CHECKS if validation_result.checks.get(k) is not True]
    if missing_or_failed:
        raise BenchmarkLifecycleError(
            f"ValidationResult did not pass mandatory checks: {', '.join(missing_or_failed)}."
        )
    if not validation_result.qualifying_metrics:
        raise BenchmarkLifecycleError("ValidationResult has no qualifying measured metrics.")


_FLOAT_STAT_FIELDS = (
    "mean",
    "median",
    "variance",
    "stddev",
    "min_val",
    "max_val",
    "p95",
    "p99",
    "p99_9",
    "repeatability_cv",
)


def _float_close(a: Optional[float], b: Optional[float]) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)


def _verify_aggregation_matches_recomputed(
    persisted_runs: Sequence[BenchmarkRun],
    persisted_agg: BenchmarkAggregation,
) -> None:
    primary_metric = next(iter(persisted_agg.metrics.keys()), "avg_fps")
    recomputed = aggregate_runs(
        persisted_runs,
        aggregation_id=persisted_agg.aggregation_id,
        primary_metric=primary_metric,
        min_valid_runs=persisted_agg.min_valid_runs,
        max_repeatability_cv=persisted_agg.max_repeatability_cv,
    )
    if persisted_agg.valid_run_count != recomputed.valid_run_count:
        raise BenchmarkLifecycleError(
            f"Persisted aggregation valid_run_count ({persisted_agg.valid_run_count}) "
            f"does not match recomputed ({recomputed.valid_run_count})."
        )
    if persisted_agg.total_run_count != recomputed.total_run_count:
        raise BenchmarkLifecycleError(
            f"Persisted aggregation total_run_count ({persisted_agg.total_run_count}) "
            f"does not match recomputed ({recomputed.total_run_count})."
        )
    if set(persisted_agg.outlier_run_ids) != set(recomputed.outlier_run_ids):
        raise BenchmarkLifecycleError("Persisted aggregation outlier_run_ids do not match recomputed results.")
    if set(persisted_agg.metrics.keys()) != set(recomputed.metrics.keys()):
        raise BenchmarkLifecycleError("Persisted aggregation metric keys do not match recomputed results.")
    for m_name, r_sum in recomputed.metrics.items():
        p_sum = persisted_agg.metrics[m_name]
        if (
            p_sum.status != r_sum.status
            or p_sum.unit != r_sum.unit
            or p_sum.sample_run_count != r_sum.sample_run_count
        ):
            raise BenchmarkLifecycleError(
                f"Persisted aggregation metric '{m_name}' status/unit/count disagrees with recomputed results."
            )
        for attr in _FLOAT_STAT_FIELDS:
            if not _float_close(getattr(p_sum, attr), getattr(r_sum, attr)):
                raise BenchmarkLifecycleError(
                    f"Persisted aggregation metric '{m_name}.{attr}' disagrees with recomputed value."
                )


def _revalidate_from_store(
    candidate: BenchmarkEvidenceCandidate,
    store: BenchmarkStore,
) -> Tuple[List[BenchmarkRun], BenchmarkAggregation, ValidationResult]:
    """Load and verify authoritative candidate, runs, and aggregation from BenchmarkStore."""
    if not candidate.source_run_ids:
        raise BenchmarkLifecycleError("Candidate has no source_run_ids.")
    if len(set(candidate.source_run_ids)) != len(candidate.source_run_ids):
        raise BenchmarkLifecycleError("Candidate contains duplicate source_run_ids.")

    try:
        persisted_cand = store.load_candidate(candidate.candidate_id)
    except BenchmarkStoreError as exc:
        raise BenchmarkLifecycleError(f"Authoritative candidate missing or unreadable: {exc}") from exc

    if persisted_cand.lifecycle_state != CANDIDATE_STATE_VALIDATED:
        raise BenchmarkLifecycleError(
            f"Persisted candidate '{candidate.candidate_id}' is in state '{persisted_cand.lifecycle_state}', "
            f"expected '{CANDIDATE_STATE_VALIDATED}'."
        )
    if persisted_cand.promoted_evidence_id is not None:
        raise BenchmarkLifecycleError(
            f"Persisted candidate '{candidate.candidate_id}' is already promoted."
        )
    if _candidate_fingerprint(persisted_cand) != _candidate_fingerprint(candidate):
        raise BenchmarkLifecycleError(
            f"Candidate '{candidate.candidate_id}' does not match persisted authoritative candidate."
        )

    persisted_runs: List[BenchmarkRun] = []
    for run_id in candidate.source_run_ids:
        try:
            run = store.load_run(run_id)
        except BenchmarkStoreError as exc:
            raise BenchmarkLifecycleError(f"Authoritative source run '{run_id}' missing or unreadable: {exc}") from exc
        persisted_runs.append(run)

    if tuple(r.run_id for r in persisted_runs) != tuple(candidate.source_run_ids):
        raise BenchmarkLifecycleError("Persisted runs do not match candidate.source_run_ids order.")

    for run in persisted_runs:
        if run.session_id != candidate.session_id:
            raise BenchmarkLifecycleError(
                f"Run '{run.run_id}' belongs to session '{run.session_id}', expected '{candidate.session_id}'."
            )
        if (
            run.conditions.game_id != candidate.game_id
            or run.conditions.game_version != candidate.game_version
            or run.conditions.mode != candidate.mode
            or dict(run.conditions.applied_settings) != dict(candidate.applied_settings)
            or run.device_snapshot != candidate.device_snapshot
        ):
            raise BenchmarkLifecycleError(
                f"Persisted run '{run.run_id}' disagrees with candidate identity, settings, or hardware snapshot."
            )

    try:
        persisted_agg = store.load_aggregation(candidate.aggregation_id)
    except BenchmarkStoreError as exc:
        raise BenchmarkLifecycleError(
            f"Authoritative aggregation '{candidate.aggregation_id}' missing or unreadable: {exc}"
        ) from exc

    if persisted_agg.aggregation_id != candidate.aggregation_id:
        raise BenchmarkLifecycleError("Persisted aggregation_id mismatch.")
    if persisted_agg.session_id != candidate.session_id:
        raise BenchmarkLifecycleError(
            f"Persisted aggregation session '{persisted_agg.session_id}' does not match '{candidate.session_id}'."
        )
    if tuple(persisted_agg.run_ids) != tuple(candidate.source_run_ids):
        raise BenchmarkLifecycleError("Persisted aggregation run_ids do not match candidate.source_run_ids.")

    _verify_aggregation_matches_recomputed(persisted_runs, persisted_agg)

    res = validate_runs_and_aggregation(persisted_runs, persisted_agg)
    if not res.passed:
        raise BenchmarkLifecycleError(
            f"Candidate '{candidate.candidate_id}' failed authoritative re-validation: {'; '.join(res.rejection_reasons)}"
        )

    if candidate.performance_outcome == PERFORMANCE_OUTCOME_POSITIVE:
        for fps_key in ("fps_avg", "avg_fps", "fps_1pct_low"):
            if fps_key in persisted_agg.metrics:
                fps_mean = persisted_agg.metrics[fps_key].mean
                if fps_mean is None or fps_mean <= 0:
                    raise BenchmarkLifecycleError(
                        f"Candidate performance_outcome='positive' is inconsistent with {fps_key} mean={fps_mean}."
                    )

    return persisted_runs, persisted_agg, res


def approve_and_promote_candidate(
    candidate: BenchmarkEvidenceCandidate,
    *,
    approved: bool,
    reviewer: str,
    approval_source: str,
    validation_result: Optional[ValidationResult] = None,
    runs: Optional[Sequence[BenchmarkRun]] = None,
    reviewer_note: str = "",
    evidence_id: Optional[str] = None,
    game_title: Optional[str] = None,
    aggregation: Optional[BenchmarkAggregation] = None,
    kb_path: Optional[Path] = None,
    bundled_path: Optional[Path] = None,
    store: Optional[BenchmarkStore] = None,
) -> Tuple[BenchmarkEvidenceCandidate, EvidenceRecord]:
    """Explicitly approve a VALIDATED candidate and promote it to a G2 VERIFIED EvidenceRecord.

    Fails closed unless EITHER:
    - a trusted, non-stale ``validation_result`` from ``validate_candidate()`` is supplied (in-process), OR
    - an authoritative ``store`` (``BenchmarkStore``) is supplied so persisted candidate, runs, and
      aggregation are loaded, verified, and recomputed (cross-process).
    """
    if candidate.lifecycle_state != CANDIDATE_STATE_VALIDATED:
        raise BenchmarkLifecycleError(
            f"Cannot promote candidate '{candidate.candidate_id}' from state '{candidate.lifecycle_state}'; "
            f"must be '{CANDIDATE_STATE_VALIDATED}'."
        )
    if approved is not True:
        raise BenchmarkLifecycleError("Promotion to VERIFIED requires explicit approved=True.")
    if not str(reviewer or "").strip():
        raise BenchmarkLifecycleError("Promotion requires a non-empty reviewer.")
    if not str(approval_source or "").strip():
        raise BenchmarkLifecycleError("Promotion requires a non-empty approval_source.")
    if candidate.performance_outcome not in (PERFORMANCE_OUTCOME_POSITIVE, PERFORMANCE_OUTCOME_NEGATIVE):
        raise BenchmarkLifecycleError(
            f"Cannot promote outcome '{candidate.performance_outcome}' to G2 PROVENANCE_VERIFIED; "
            f"must be '{OUTCOME_POSITIVE}' or '{OUTCOME_NEGATIVE}'."
        )
    dev_id = str(candidate.device_snapshot.device_id or "").strip()
    if not dev_id or dev_id == UNKNOWN:
        raise BenchmarkLifecycleError(
            "Cannot promote candidate without authoritative device_snapshot.device_id."
        )

    authoritative_agg = aggregation
    used_store_revalidation = False
    if validation_result is not None:
        _verify_trusted_validation(candidate, validation_result)
    elif isinstance(store, BenchmarkStore):
        _, authoritative_agg, _ = _revalidate_from_store(candidate, store)
        used_store_revalidation = True
    else:
        raise BenchmarkLifecycleError(
            "Cross-process promotion requires an authoritative BenchmarkStore (or an in-process trusted validation_result)."
        )

    now = utc_now_iso()
    ev_id = evidence_id or f"ev_{candidate.game_id}_{candidate.mode}_{uuid.uuid4().hex[:8]}"
    hardware = _build_hardware_applicability(candidate.device_snapshot)
    settings = {str(k): str(v) for k, v in candidate.applied_settings.items()}
    test_conditions: Dict[str, Any] = {
        "candidate_id": candidate.candidate_id,
        "aggregation_id": candidate.aggregation_id,
        "session_id": candidate.session_id,
        "source_run_ids": list(candidate.source_run_ids),
        "approval_source": approval_source,
        "reviewer": reviewer,
    }
    measured_results = _build_measured_results_payload(candidate, authoritative_agg)

    record = EvidenceRecord(
        evidence_id=ev_id,
        game_id=candidate.game_id,
        provenance=PROVENANCE_VERIFIED,
        outcome=candidate.performance_outcome,
        source_type=SOURCE_FIRST_PARTY_TEST,
        source=f"{approval_source}:{reviewer}",
        source_url="",
        recorded_at=now,
        game_version=candidate.game_version,
        mode=candidate.mode,
        hardware=hardware,
        settings=settings,
        test_conditions=test_conditions,
        measured_results=measured_results,
        failure_reason=candidate.failure_or_negative_reason if candidate.performance_outcome == OUTCOME_NEGATIVE else "",
    )

    if used_store_revalidation and store is not None:
        rechecked = store.load_candidate(candidate.candidate_id)
        if (
            rechecked.lifecycle_state != CANDIDATE_STATE_VALIDATED
            or _candidate_fingerprint(rechecked) != _candidate_fingerprint(candidate)
        ):
            raise BenchmarkLifecycleError(
                f"Candidate '{candidate.candidate_id}' changed prior to KB persistence."
            )

    target_kb_path = kb_path or local_verified_kb_path()
    _persist_verified_evidence(
        record,
        kb_path=target_kb_path,
        game_title=game_title,
        bundled_path=bundled_path,
    )

    note = reviewer_note or f"Approved by {reviewer} ({approval_source})."
    transition = LifecycleTransition(
        from_state=CANDIDATE_STATE_VALIDATED,
        to_state=CANDIDATE_STATE_VERIFIED,
        timestamp=now,
        actor=reviewer,
        reason=note,
        approval_source=approval_source,
        validation_passed=True,
    )
    updated = replace(
        candidate,
        lifecycle_state=CANDIDATE_STATE_VERIFIED,
        promoted_evidence_id=ev_id,
        reviewer_note=note,
        extra_fields=_with_appended_transition(candidate.extra_fields, transition),
    )
    if store is not None:
        store.save_candidate(updated)

    return updated, record
