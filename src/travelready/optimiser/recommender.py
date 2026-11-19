"""recommender.py — Stage G4 three-mode recommendation engine.

Synthesises deterministic, hardware-aware, evidence-backed recommendations for
TravelReady's three G2 optimisation modes:
  - ``max_performance`` (Maximum Performance)
  - ``balanced`` (Balanced, default)
  - ``max_battery`` (Maximum Battery)

Design invariants:
  - Pure synthesis: NEVER writes config files, launches games, or modifies
    system settings. All writes go through ``transaction.apply_plan()`` after
    explicit per-change user approval.
  - Mode-specific evidence isolation: evidence from one mode is never
    automatically reused for another mode.
  - Separate assessments for setting applicability vs benchmark/performance
    transferability: measured results from another device are never presented
    as target-device measurements.
  - Unknown hardware values remain ``UNKNOWN`` / ``None`` and lower confidence
    rather than being guessed.
  - Only authoritative G3 schemas with ``verified`` + ``read_write`` mappings
    can become ``editable`` / ``SAFE`` in a ``ChangePlan``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..hardware import UNKNOWN, DeviceContext
from ..identity import GameIdentity
from ..library import GameEntry
from .inspector import InspectedFile, Inspection, inspect_catalog_game
from .kb import (
    DEFAULT_MODE,
    MODE_BALANCED,
    MODE_MAX_BATTERY,
    MODE_MAX_PERFORMANCE,
    OPTIMISATION_MODES,
    OUTCOME_NEGATIVE,
    OUTCOME_POSITIVE,
    PROVENANCE_BENCHMARK_BACKED,
    PROVENANCE_COMMUNITY_RECOMMENDED,
    PROVENANCE_ESTIMATED,
    PROVENANCE_VERIFIED,
    EvidenceRecord,
    GameCatalogEntry,
    HardwareApplicability,
    KnowledgeBase,
)
from .model import (
    CATEGORY_GAME,
    MANUAL,
    RESEARCH_REQUIRED,
    TARGET_DEVICE,
    ChangePlan,
    ProposedChange,
    SettingValue,
)
from .safety import classify_target
from .schemas import SCHEMA_REGISTRY, ConfigSchema, SchemaMappingRecord
from .vocab import CANONICAL_GAME_SETTINGS

# Applicability classifications assigned by G4 before safety.classify_target()
APPLICABILITY_EDITABLE = "editable"
APPLICABILITY_READ_ONLY = "read_only"
APPLICABILITY_MANUAL = "manual"
APPLICABILITY_UNSUPPORTED = "unsupported"

CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"

_PROVENANCE_RANK: Dict[str, int] = {
    PROVENANCE_VERIFIED: 400,
    PROVENANCE_BENCHMARK_BACKED: 300,
    PROVENANCE_COMMUNITY_RECOMMENDED: 200,
    PROVENANCE_ESTIMATED: 100,
}

# Ordered quality tiers for deterministic mode-bias tie-breaking (low -> high cost).
_QUALITY_ORDER: Dict[str, int] = {
    "off": 0,
    "false": 0,
    "ultra_performance": 1,
    "performance": 2,
    "low": 3,
    "balanced": 4,
    "medium": 5,
    "quality": 6,
    "ultra_quality": 7,
    "high": 8,
    "ultra": 9,
    "on": 5,
    "true": 5,
}


@dataclass(frozen=True)
class ModePolicy:
    """Explicit objective and analytical policy for one G2 optimisation mode."""

    mode: str
    label: str
    objective: str
    # Analytical fallback defaults keyed strictly by CANONICAL_GAME_SETTINGS.
    analytical_defaults: Dict[str, str] = field(default_factory=dict)
    # 1 = prefer lower GPU/power cost on ties, 0 = neutral, -1 = prefer higher visual/FPS tier
    cost_bias: int = 0

    def __post_init__(self) -> None:
        if self.mode not in OPTIMISATION_MODES:
            raise ValueError(f"Unknown G2 optimisation mode '{self.mode}'.")
        for key in self.analytical_defaults:
            if key not in CANONICAL_GAME_SETTINGS:
                raise ValueError(
                    f"ModePolicy '{self.mode}' references unknown canonical setting '{key}'."
                )


MODE_POLICIES: Dict[str, ModePolicy] = {
    MODE_MAX_PERFORMANCE: ModePolicy(
        mode=MODE_MAX_PERFORMANCE,
        label="Maximum Performance",
        objective=(
            "Maximise frame rate and frame-time headroom on the target hardware; "
            "does not target battery runtime savings."
        ),
        analytical_defaults={
            "upscaling_mode": "performance",
            "fsr_mode": "performance",
            "shadow_quality": "low",
            "volumetric_effects": "low",
            "effects_quality": "low",
            "ambient_occlusion": "off",
            "reflection_quality": "low",
            "motion_blur": "off",
            "vsync": "off",
        },
        cost_bias=1,
    ),
    MODE_BALANCED: ModePolicy(
        mode=MODE_BALANCED,
        label="Balanced",
        objective=(
            "Balance visual clarity, frame-time stability, and thermal/power "
            "headroom for general play."
        ),
        analytical_defaults={
            "upscaling_mode": "quality",
            "fsr_mode": "quality",
            "shadow_quality": "medium",
            "volumetric_effects": "medium",
            "effects_quality": "medium",
            "ambient_occlusion": "medium",
            "reflection_quality": "medium",
            "motion_blur": "off",
        },
        cost_bias=0,
    ),
    MODE_MAX_BATTERY: ModePolicy(
        mode=MODE_MAX_BATTERY,
        label="Maximum Battery",
        objective=(
            "Minimise system power draw and extend battery runtime on portable "
            "or battery-powered devices."
        ),
        analytical_defaults={
            "upscaling_mode": "balanced",
            "fsr_mode": "balanced",
            "shadow_quality": "low",
            "volumetric_effects": "low",
            "effects_quality": "low",
            "ambient_occlusion": "off",
            "reflection_quality": "low",
            "post_processing": "low",
            "motion_blur": "off",
            "frame_rate_limit": "40",
        },
        cost_bias=1,
    ),
}


@dataclass(frozen=True)
class SettingApplicabilityAssessment:
    """Whether a setting recommendation is relevant to the target game & hardware."""

    applicable: bool
    reason: str
    hardware_notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class PerformanceTransferabilityAssessment:
    """Whether measured FPS/frame-time/power/battery results transfer to target hardware."""

    transferable: bool
    source_hardware: HardwareApplicability
    target_device_id: str
    target_processor_family_id: str
    differences: Tuple[str, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class HardwareEvaluation:
    """Target hardware snapshot with explicit UNKNOWN tracking and no guessing."""

    device_id: str
    device_label: str
    processor_family_id: str
    form_factor: str
    physical_ram_mb: Optional[int]
    available_ram_mb: Optional[int]
    configured_uma_mb: Optional[int]
    dedicated_vram_mb: Optional[int]
    shared_gpu_memory_mb: Optional[int]
    display_width: Optional[int]
    display_height: Optional[int]
    display_refresh_hz: Optional[int]
    power_source: str
    unknown_factors: Tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceDecision:
    """Audit trail entry explaining why an EvidenceRecord was accepted or rejected."""

    evidence_id: str
    provenance: str
    outcome: str
    accepted: bool
    gate: str
    reason: str
    score: int = 0


@dataclass(frozen=True)
class SettingRecommendation:
    """One canonical setting recommendation with provenance, applicability, and safety."""

    canonical_setting: str
    recommended_value: str
    current_value: Optional[str]
    mode: str
    provenance: str
    confidence: str
    applicability: str  # editable | read_only | manual | unsupported
    source_attribution: str
    evidence_id: str
    setting_applicability: SettingApplicabilityAssessment
    performance_transferability: Optional[PerformanceTransferabilityAssessment]
    rationale: str
    rejected_alternatives: Tuple[EvidenceDecision, ...] = ()
    unknown_factors: Tuple[str, ...] = ()
    file_path: str = ""
    section: str = ""
    config_key: str = ""
    schema_id: str = ""
    mapping_status: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RecommendationSet:
    """Complete set of setting recommendations for one game and one mode."""

    game_id: str
    game_title: str
    game_version: str
    mode: str
    mode_objective: str
    hardware: HardwareEvaluation
    recommendations: Tuple[SettingRecommendation, ...] = ()
    warnings: Tuple[str, ...] = ()
    unknown_factors: Tuple[str, ...] = ()
    unsupported_settings: Tuple[str, ...] = ()
    evidence_decisions: Tuple[EvidenceDecision, ...] = ()

    def for_setting(self, canonical_setting: str) -> Optional[SettingRecommendation]:
        for rec in self.recommendations:
            if rec.canonical_setting == canonical_setting:
                return rec
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "game_id": self.game_id,
            "game_title": self.game_title,
            "game_version": self.game_version,
            "mode": self.mode,
            "mode_objective": self.mode_objective,
            "hardware": {
                **asdict(self.hardware),
                "unknown_factors": list(self.hardware.unknown_factors),
            },
            "recommendations": [r.to_dict() for r in self.recommendations],
            "warnings": list(self.warnings),
            "unknown_factors": list(self.unknown_factors),
            "unsupported_settings": list(self.unsupported_settings),
            "evidence_decisions": [asdict(d) for d in self.evidence_decisions],
        }


@dataclass(frozen=True)
class ThreeModeRecommendations:
    """All three G2 mode RecommendationSets for one game."""

    game_id: str
    game_title: str
    max_performance: RecommendationSet
    balanced: RecommendationSet
    max_battery: RecommendationSet

    def by_mode(self, mode: str) -> RecommendationSet:
        if mode == MODE_MAX_PERFORMANCE:
            return self.max_performance
        if mode == MODE_BALANCED:
            return self.balanced
        if mode == MODE_MAX_BATTERY:
            return self.max_battery
        raise ValueError(f"Unknown mode '{mode}'.")


# --------------------------------------------------------------------------
# Hardware evaluation (G1 -> G4, preserving UNKNOWN)
# --------------------------------------------------------------------------

def evaluate_target_hardware(device_ctx: DeviceContext) -> HardwareEvaluation:
    """Extract target hardware capabilities from G1 DeviceContext without guessing."""
    unknowns: List[str] = []
    mem = device_ctx.memory
    disp = device_ctx.display
    bat = device_ctx.battery

    if device_ctx.processor_family.family_id == UNKNOWN:
        unknowns.append("processor_family")
    if mem.physical_ram_mb is None:
        unknowns.append("physical_ram_mb")
    if mem.configured_uma_mb is None and mem.dedicated_vram_mb is None:
        unknowns.append("usable_vram_or_uma")
    if disp.width is None or disp.height is None:
        unknowns.append("display_resolution")
    if disp.refresh_hz is None:
        unknowns.append("display_refresh_hz")
    if bat.power_source == UNKNOWN:
        unknowns.append("power_source")

    return HardwareEvaluation(
        device_id=device_ctx.device_id,
        device_label=device_ctx.device_label,
        processor_family_id=device_ctx.processor_family.family_id,
        form_factor=device_ctx.form_factor,
        physical_ram_mb=mem.physical_ram_mb,
        available_ram_mb=mem.available_ram_mb,
        configured_uma_mb=mem.configured_uma_mb,
        dedicated_vram_mb=mem.dedicated_vram_mb,
        shared_gpu_memory_mb=mem.shared_gpu_memory_mb,
        display_width=disp.width,
        display_height=disp.height,
        display_refresh_hz=disp.refresh_hz,
        power_source=bat.power_source,
        unknown_factors=tuple(unknowns),
    )


def _target_ram_gb(hw: HardwareEvaluation) -> Optional[float]:
    if hw.physical_ram_mb is None:
        return None
    return hw.physical_ram_mb / 1024.0


def _effective_video_memory_mb(hw: HardwareEvaluation) -> Optional[int]:
    """Return dedicated VRAM or configured UMA if reliably known, else None."""
    if hw.dedicated_vram_mb is not None:
        return hw.dedicated_vram_mb
    if hw.configured_uma_mb is not None:
        return hw.configured_uma_mb
    return None


# --------------------------------------------------------------------------
# Separate applicability & transferability assessments
# --------------------------------------------------------------------------

def assess_performance_transferability(
    source_hw: HardwareApplicability,
    target_hw: HardwareEvaluation,
) -> PerformanceTransferabilityAssessment:
    """Determine whether measured performance figures can transfer to target hardware."""
    diffs: List[str] = []

    if source_hw.processor_family_id == UNKNOWN or target_hw.processor_family_id == UNKNOWN:
        diffs.append("processor_family_unknown")
    elif source_hw.processor_family_id != target_hw.processor_family_id:
        diffs.append(
            f"processor_family:{source_hw.processor_family_id}->{target_hw.processor_family_id}"
        )

    if source_hw.device_model == UNKNOWN or target_hw.device_id == UNKNOWN:
        diffs.append("device_model_unknown")
    elif source_hw.device_model.lower() != target_hw.device_id.lower():
        diffs.append(f"device_model:{source_hw.device_model}->{target_hw.device_id}")

    t_ram_gb = _target_ram_gb(target_hw)
    if source_hw.ram_gb is not None and t_ram_gb is not None:
        if abs(source_hw.ram_gb - t_ram_gb) >= 2.0:
            diffs.append(f"ram_gb:{source_hw.ram_gb}->{t_ram_gb:.1f}")
    elif source_hw.ram_gb is not None or t_ram_gb is not None:
        diffs.append("ram_gb_partial_unknown")

    if source_hw.configured_uma_mb is not None and target_hw.configured_uma_mb is not None:
        if source_hw.configured_uma_mb != target_hw.configured_uma_mb:
            diffs.append(
                f"configured_uma_mb:{source_hw.configured_uma_mb}->{target_hw.configured_uma_mb}"
            )
    if source_hw.dedicated_vram_mb is not None and target_hw.dedicated_vram_mb is not None:
        if source_hw.dedicated_vram_mb != target_hw.dedicated_vram_mb:
            diffs.append(
                f"dedicated_vram_mb:{source_hw.dedicated_vram_mb}->{target_hw.dedicated_vram_mb}"
            )
    if source_hw.display_hz is not None and target_hw.display_refresh_hz is not None:
        if source_hw.display_hz != target_hw.display_refresh_hz:
            diffs.append(f"display_hz:{source_hw.display_hz}->{target_hw.display_refresh_hz}")
    if source_hw.cooling_notes:
        diffs.append("source_cooling_conditions_specified")
    if source_hw.power_limit_notes:
        diffs.append("source_power_limits_specified")

    transferable = len(diffs) == 0
    if transferable:
        reason = (
            f"Source hardware ({source_hw.device_model} / {source_hw.processor_family_id}) "
            "matches target hardware profile."
        )
    else:
        reason = (
            "Measured performance results cannot be treated as target-device measurements "
            f"due to hardware differences/unknowns: {', '.join(diffs)}."
        )
    return PerformanceTransferabilityAssessment(
        transferable=transferable,
        source_hardware=source_hw,
        target_device_id=target_hw.device_id,
        target_processor_family_id=target_hw.processor_family_id,
        differences=tuple(diffs),
        reason=reason,
    )


def assess_setting_applicability(
    canonical_setting: str,
    recommended_value: str,
    target_hw: HardwareEvaluation,
    source_hw: Optional[HardwareApplicability] = None,
) -> SettingApplicabilityAssessment:
    """Assess whether the setting relationship applies to target hardware."""
    notes: List[str] = []
    vmem = _effective_video_memory_mb(target_hw)

    if canonical_setting == "texture_quality":
        if vmem is None:
            notes.append("Usable VRAM/UMA is unknown; cannot verify high texture budget.")
            if recommended_value in ("high", "ultra"):
                return SettingApplicabilityAssessment(
                    applicable=True,
                    reason=(
                        "Setting relationship applies, but high/ultra texture quality "
                        "cannot be confirmed because usable VRAM/UMA is unknown."
                    ),
                    hardware_notes=tuple(notes),
                )
        elif vmem <= 4096 and recommended_value in ("high", "ultra"):
            notes.append(f"Target video memory ({vmem} MB) is tight for {recommended_value} textures.")

    if canonical_setting == "frame_rate_limit" and target_hw.display_refresh_hz is not None:
        try:
            fps = int(str(recommended_value))
            if fps > target_hw.display_refresh_hz:
                notes.append(
                    f"Recommended FPS cap ({fps}) exceeds target display refresh "
                    f"({target_hw.display_refresh_hz} Hz)."
                )
        except ValueError:
            pass

    if source_hw is not None and source_hw.processor_family_id != UNKNOWN:
        if source_hw.processor_family_id != target_hw.processor_family_id:
            notes.append(
                f"Setting derived from {source_hw.processor_family_id} evidence; "
                "setting relationship may still apply across hardware."
            )

    return SettingApplicabilityAssessment(
        applicable=True,
        reason="Setting applies to target game and hardware context.",
        hardware_notes=tuple(notes),
    )


# --------------------------------------------------------------------------
# 6-stage evidence compatibility gate & deterministic scoring
# --------------------------------------------------------------------------

def _is_mode_neutral(record: EvidenceRecord) -> bool:
    cond = record.test_conditions or {}
    return bool(cond.get("mode_neutral") is True)


def _minimum_requirements_met(
    record: EvidenceRecord,
    target_hw: HardwareEvaluation,
) -> Tuple[bool, str]:
    """Check ONLY explicitly documented minimum requirements (never test hardware RAM)."""
    cond = record.test_conditions or {}
    min_req = cond.get("minimum_requirements")
    if not isinstance(min_req, dict):
        return True, ""

    min_ram_gb = min_req.get("ram_gb")
    t_ram_gb = _target_ram_gb(target_hw)
    if min_ram_gb is not None and t_ram_gb is not None and t_ram_gb < float(min_ram_gb):
        return False, f"Target RAM ({t_ram_gb:.1f} GB) below explicit minimum ({min_ram_gb} GB)."

    min_vram_mb = min_req.get("vram_mb")
    vmem = _effective_video_memory_mb(target_hw)
    if min_vram_mb is not None and vmem is not None and vmem < int(min_vram_mb):
        return False, f"Target VRAM/UMA ({vmem} MB) below explicit minimum ({min_vram_mb} MB)."

    return True, ""


def _negative_scope_matches(
    record: EvidenceRecord,
    target_hw: HardwareEvaluation,
    game_version: str,
) -> bool:
    """Scope negative evidence to the hardware/version where it was observed."""
    hw = record.hardware
    if hw.processor_family_id != UNKNOWN and target_hw.processor_family_id != UNKNOWN:
        if hw.processor_family_id != target_hw.processor_family_id:
            return False
    if hw.device_model != UNKNOWN and target_hw.device_id != UNKNOWN:
        if hw.device_model.lower() != target_hw.device_id.lower():
            return False
    if record.game_version and game_version and record.game_version != game_version:
        return False
    return True


def _score_evidence(
    record: EvidenceRecord,
    target_hw: HardwareEvaluation,
    game_version: str,
) -> int:
    score = _PROVENANCE_RANK.get(record.provenance, 0)
    if record.outcome == OUTCOME_POSITIVE:
        score += 40
    if record.hardware.device_model != UNKNOWN and target_hw.device_id != UNKNOWN:
        if record.hardware.device_model.lower() == target_hw.device_id.lower():
            score += 30
    if record.hardware.processor_family_id != UNKNOWN and target_hw.processor_family_id != UNKNOWN:
        if record.hardware.processor_family_id == target_hw.processor_family_id:
            score += 20
    if record.game_version and game_version and record.game_version == game_version:
        score += 10
    return score


def _evaluate_evidence_for_mode(
    records: Sequence[EvidenceRecord],
    catalog_entry: GameCatalogEntry,
    target_hw: HardwareEvaluation,
    game_version: str,
    mode: str,
) -> Tuple[List[Tuple[EvidenceRecord, int]], List[EvidenceDecision], List[str]]:
    """Run the 6-stage compatibility gate on KB records for one mode."""
    accepted: List[Tuple[EvidenceRecord, int]] = []
    decisions: List[EvidenceDecision] = []
    warnings: List[str] = []

    seed = catalog_entry.mode_profiles.get(mode)
    explicit_seed_ids = set(seed.evidence_ids) if seed is not None else set()

    for rec in records:
        # Gate 1: Game identity & mode isolation
        if rec.game_id != catalog_entry.game_id:
            decisions.append(EvidenceDecision(
                rec.evidence_id, rec.provenance, rec.outcome, False,
                "game_identity", f"Record belongs to '{rec.game_id}', not '{catalog_entry.game_id}'.",
            ))
            continue

        if rec.mode != mode and not _is_mode_neutral(rec) and rec.evidence_id not in explicit_seed_ids:
            decisions.append(EvidenceDecision(
                rec.evidence_id, rec.provenance, rec.outcome, False,
                "mode_isolation",
                f"Evidence mode '{rec.mode}' is isolated from requested mode '{mode}'.",
            ))
            continue

        # Gate 2: Game version check (warn on mismatch, do not silently hide)
        version_note = ""
        if rec.game_version and game_version and rec.game_version != game_version:
            version_note = f" (version mismatch: evidence {rec.game_version} vs installed {game_version})"

        # Gate 3: Explicit minimum hardware requirements
        min_ok, min_reason = _minimum_requirements_met(rec, target_hw)
        if not min_ok:
            decisions.append(EvidenceDecision(
                rec.evidence_id, rec.provenance, rec.outcome, False,
                "minimum_requirements", min_reason,
            ))
            continue

        # Gate 4: Scoped negative evidence
        if rec.outcome == OUTCOME_NEGATIVE:
            scoped = _negative_scope_matches(rec, target_hw, game_version)
            reason = rec.failure_reason or "Negative outcome recorded."
            if scoped:
                warnings.append(
                    f"Negative evidence ({rec.evidence_id}) applies to this hardware/version: {reason}"
                )
            decisions.append(EvidenceDecision(
                rec.evidence_id, rec.provenance, rec.outcome, False,
                "negative_evidence", f"Excluded negative evidence: {reason}",
            ))
            continue

        # Gate 5 & 6: Provenance + deterministic score
        score = _score_evidence(rec, target_hw, game_version)
        decisions.append(EvidenceDecision(
            rec.evidence_id, rec.provenance, rec.outcome, True,
            "accepted", f"Passed compatibility gates{version_note}.", score=score,
        ))
        accepted.append((rec, score))

    return accepted, decisions, warnings


# --------------------------------------------------------------------------
# Schema & applicability resolution (G3 -> G4)
# --------------------------------------------------------------------------

def _resolve_mapping_for_setting(
    canonical_setting: str,
    catalog_entry: GameCatalogEntry,
    inspection: Optional[Inspection],
) -> Tuple[str, str, str, str, str, str]:
    """Return ``(applicability, file_path, section, config_key, schema_id, mapping_status)``."""
    if canonical_setting not in CANONICAL_GAME_SETTINGS:
        return APPLICABILITY_UNSUPPORTED, "", "", "", "", ""
    if canonical_setting in catalog_entry.unsupported_settings:
        return APPLICABILITY_UNSUPPORTED, "", "", "", "", ""

    if inspection is None:
        return APPLICABILITY_MANUAL, "", "", "", "", ""

    # Look for an inspected file whose schema maps this setting.
    for f in inspection.files:
        schema_id = f.authoritative_schema_id or f.candidate_schema_id
        schema_obj: Optional[ConfigSchema] = SCHEMA_REGISTRY.get(schema_id) if schema_id else None
        if schema_obj is None:
            continue
        mapping: Optional[SchemaMappingRecord] = schema_obj.mapping_for(canonical_setting)
        if mapping is None:
            continue

        is_authoritative = bool(f.authoritative_schema_id)
        is_verified_rw = (
            mapping.read_write == "read_write"
            and mapping.mapping_status == "verified"
        )
        if is_authoritative and f.editable and f.readable and is_verified_rw:
            return (
                APPLICABILITY_EDITABLE,
                f.path,
                mapping.section,
                mapping.config_key,
                schema_obj.schema_id,
                mapping.mapping_status,
            )
        return (
            APPLICABILITY_READ_ONLY,
            f.path,
            mapping.section,
            mapping.config_key,
            schema_obj.schema_id,
            mapping.mapping_status,
        )

    return APPLICABILITY_MANUAL, "", "", "", "", ""


def _analytical_estimate_for_setting(
    canonical_setting: str,
    mode: str,
    target_hw: HardwareEvaluation,
) -> Optional[str]:
    """Produce a conservative ESTIMATED value without inventing FPS/battery/TDP."""
    policy = MODE_POLICIES[mode]
    val = policy.analytical_defaults.get(canonical_setting)

    if canonical_setting == "texture_quality":
        vmem = _effective_video_memory_mb(target_hw)
        if vmem is None:
            return "medium"
        if vmem >= 8192 and mode != MODE_MAX_BATTERY:
            return "high"
        if vmem <= 4096:
            return "low" if mode == MODE_MAX_PERFORMANCE else "medium"
        return "medium"

    if canonical_setting == "frame_rate_limit" and val is not None:
        if target_hw.display_refresh_hz is not None:
            try:
                if int(val) > target_hw.display_refresh_hz:
                    return str(target_hw.display_refresh_hz)
            except ValueError:
                pass
    return val


def _compute_confidence(
    provenance: str,
    transferable: Optional[PerformanceTransferabilityAssessment],
    unknown_factors: Sequence[str],
    mapping_status: str,
) -> str:
    if provenance == PROVENANCE_ESTIMATED:
        return CONFIDENCE_LOW
    if provenance in (PROVENANCE_VERIFIED, PROVENANCE_BENCHMARK_BACKED):
        if transferable is not None and transferable.transferable and not unknown_factors:
            if mapping_status in ("", "verified"):
                return CONFIDENCE_HIGH
        return CONFIDENCE_MEDIUM
    if provenance == PROVENANCE_COMMUNITY_RECOMMENDED:
        return CONFIDENCE_MEDIUM if not unknown_factors else CONFIDENCE_LOW
    return CONFIDENCE_LOW


def _conflict_tie_break_key(
    item: Tuple[EvidenceRecord, int, str],
    cost_bias: int,
) -> Tuple[int, str, int]:
    rec, score, value = item
    cost = _QUALITY_ORDER.get(str(value).strip().lower(), 5)
    # For cost_bias == 1 (max_performance / max_battery), lower cost wins.
    bias_score = -cost * cost_bias
    return (score, rec.recorded_at or "", bias_score)


# --------------------------------------------------------------------------
# Public G4 recommendation entry points
# --------------------------------------------------------------------------

def recommend_for_mode(
    identity: GameIdentity,
    catalog_entry: GameCatalogEntry,
    device_ctx: DeviceContext,
    kb: KnowledgeBase,
    *,
    mode: str = DEFAULT_MODE,
    inspection: Optional[Inspection] = None,
) -> RecommendationSet:
    """Synthesise a complete RecommendationSet for one game and one G2 mode."""
    if mode not in OPTIMISATION_MODES:
        raise ValueError(f"Invalid mode '{mode}'. Expected one of {OPTIMISATION_MODES}.")

    policy = MODE_POLICIES[mode]
    target_hw = evaluate_target_hardware(device_ctx)
    best_inst = identity.best_installation()
    game_version = best_inst.version if best_inst is not None else ""

    all_records = kb.evidence_for_game(catalog_entry.game_id)
    accepted_records, decisions, gate_warnings = _evaluate_evidence_for_mode(
        all_records, catalog_entry, target_hw, game_version, mode,
    )

    warnings: List[str] = list(gate_warnings)
    if target_hw.unknown_factors:
        warnings.append(
            "Target hardware has unknown fields ("
            + ", ".join(target_hw.unknown_factors)
            + "); values are kept unknown and confidence is adjusted accordingly."
        )

    # Candidate canonical settings = supported_settings (validated against G2 vocab)
    candidate_keys: List[str] = []
    for k in catalog_entry.supported_settings:
        if k in CANONICAL_GAME_SETTINGS and k not in candidate_keys:
            candidate_keys.append(k)
    for k in catalog_entry.unsupported_settings:
        if k in CANONICAL_GAME_SETTINGS and k not in candidate_keys:
            candidate_keys.append(k)

    recommendations: List[SettingRecommendation] = []
    for key in candidate_keys:
        current_sv = inspection.current(key) if inspection is not None else SettingValue(key, None, False)
        current_val = current_sv.value if current_sv.present else None

        applicability, file_path, section, config_key, schema_id, mapping_status = (
            _resolve_mapping_for_setting(key, catalog_entry, inspection)
        )

        if applicability == APPLICABILITY_UNSUPPORTED:
            recommendations.append(SettingRecommendation(
                canonical_setting=key,
                recommended_value="",
                current_value=current_val,
                mode=mode,
                provenance=PROVENANCE_ESTIMATED,
                confidence=CONFIDENCE_LOW,
                applicability=APPLICABILITY_UNSUPPORTED,
                source_attribution="GameCatalogEntry.unsupported_settings",
                evidence_id="",
                setting_applicability=SettingApplicabilityAssessment(
                    applicable=False,
                    reason=f"Setting '{key}' is listed as unsupported for {catalog_entry.title}.",
                ),
                performance_transferability=None,
                rationale=f"Omitted from edits because '{key}' is unsupported for this game.",
                unknown_factors=target_hw.unknown_factors,
            ))
            continue

        # Gather mode-specific evidence proposals for this setting
        proposals: List[Tuple[EvidenceRecord, int, str]] = []
        for rec, score in accepted_records:
            if key in rec.settings:
                proposals.append((rec, score, str(rec.settings[key])))

        if proposals:
            proposals.sort(
                key=lambda item: _conflict_tie_break_key(item, policy.cost_bias),
                reverse=True,
            )
            winner_rec, winner_score, winner_val = proposals[0]
            rejected = tuple(
                EvidenceDecision(
                    r.evidence_id, r.provenance, r.outcome, False,
                    "conflict_resolution",
                    f"Outscored by '{winner_rec.evidence_id}' (proposed '{val}' vs '{winner_val}').",
                    score=s,
                )
                for r, s, val in proposals[1:]
            )
            set_app = assess_setting_applicability(
                key, winner_val, target_hw, winner_rec.hardware,
            )
            perf_trans = assess_performance_transferability(winner_rec.hardware, target_hw)
            conf = _compute_confidence(
                winner_rec.provenance, perf_trans, target_hw.unknown_factors, mapping_status,
            )
            src_attr = (
                f"{winner_rec.source} ({winner_rec.source_url})"
                if winner_rec.source_url else winner_rec.source
            )
            rationale = (
                f"Selected '{winner_val}' from {winner_rec.provenance} evidence "
                f"'{winner_rec.evidence_id}' for mode '{mode}'. {perf_trans.reason}"
            )
            recommendations.append(SettingRecommendation(
                canonical_setting=key,
                recommended_value=winner_val,
                current_value=current_val,
                mode=mode,
                provenance=winner_rec.provenance,
                confidence=conf,
                applicability=applicability,
                source_attribution=src_attr,
                evidence_id=winner_rec.evidence_id,
                setting_applicability=set_app,
                performance_transferability=perf_trans,
                rationale=rationale,
                rejected_alternatives=rejected,
                unknown_factors=target_hw.unknown_factors,
                file_path=file_path,
                section=section,
                config_key=config_key,
                schema_id=schema_id,
                mapping_status=mapping_status,
            ))
            continue

        # No mode-specific KB evidence: analytical ESTIMATED fallback only if justified
        est_val = _analytical_estimate_for_setting(key, mode, target_hw)
        if est_val is None:
            continue

        set_app = assess_setting_applicability(key, est_val, target_hw, None)
        recommendations.append(SettingRecommendation(
            canonical_setting=key,
            recommended_value=est_val,
            current_value=current_val,
            mode=mode,
            provenance=PROVENANCE_ESTIMATED,
            confidence=CONFIDENCE_LOW,
            applicability=applicability,
            source_attribution="TravelReady analytical G4 mode policy (ESTIMATED)",
            evidence_id="",
            setting_applicability=set_app,
            performance_transferability=None,
            rationale=(
                f"No mode-specific KB evidence for '{key}' in '{mode}'; "
                f"analytical {PROVENANCE_ESTIMATED} recommendation from '{policy.label}' policy."
            ),
            unknown_factors=target_hw.unknown_factors,
            file_path=file_path,
            section=section,
            config_key=config_key,
            schema_id=schema_id,
            mapping_status=mapping_status,
        ))

    return RecommendationSet(
        game_id=catalog_entry.game_id,
        game_title=catalog_entry.title,
        game_version=game_version,
        mode=mode,
        mode_objective=policy.objective,
        hardware=target_hw,
        recommendations=tuple(recommendations),
        warnings=tuple(warnings),
        unknown_factors=target_hw.unknown_factors,
        unsupported_settings=catalog_entry.unsupported_settings,
        evidence_decisions=tuple(decisions),
    )


def recommend_all_modes(
    identity: GameIdentity,
    catalog_entry: GameCatalogEntry,
    device_ctx: DeviceContext,
    kb: KnowledgeBase,
    *,
    inspection: Optional[Inspection] = None,
) -> ThreeModeRecommendations:
    """Synthesise all three G2 modes independently (no cross-mode leakage)."""
    return ThreeModeRecommendations(
        game_id=catalog_entry.game_id,
        game_title=catalog_entry.title,
        max_performance=recommend_for_mode(
            identity, catalog_entry, device_ctx, kb,
            mode=MODE_MAX_PERFORMANCE, inspection=inspection,
        ),
        balanced=recommend_for_mode(
            identity, catalog_entry, device_ctx, kb,
            mode=MODE_BALANCED, inspection=inspection,
        ),
        max_battery=recommend_for_mode(
            identity, catalog_entry, device_ctx, kb,
            mode=MODE_MAX_BATTERY, inspection=inspection,
        ),
    )


def recommendation_set_to_change_plan(
    rec_set: RecommendationSet,
    entry: GameEntry,
    inspection: Optional[Inspection] = None,
    *,
    target_device: str = TARGET_DEVICE,
) -> ChangePlan:
    """Convert a G4 RecommendationSet into a ChangePlan for explicit user approval.

    Safety guarantees:
      - Only ``APPLICABILITY_EDITABLE`` recommendations are passed to
        ``safety.classify_target()`` (which remains the sole authority for SAFE).
      - ``read_only``, ``manual``, and ``unsupported`` recommendations NEVER
        become SAFE.
      - Every ``ProposedChange`` starts with ``approved=False``.
    """
    plan = ChangePlan(
        game_name=entry.name,
        profile=None,
        config_files=(
            [
                f.path for f in inspection.files
                if f.readable and (f.recognised or f.authoritative_schema_id or f.candidate_schema_id)
            ]
            if inspection is not None else []
        ),
        warnings=list(rec_set.warnings),
        recommendation_set=rec_set,
    )

    for rec in rec_set.recommendations:
        current = SettingValue(
            key=rec.canonical_setting,
            value=rec.current_value,
            present=rec.current_value is not None,
        )
        if rec.applicability == APPLICABILITY_UNSUPPORTED:
            plan.changes.append(ProposedChange(
                key=rec.canonical_setting,
                current=current,
                recommended="",
                safety=RESEARCH_REQUIRED,
                reason=rec.rationale,
                category=CATEGORY_GAME,
                file_path="",
                section="",
                config_key="",
                approved=False,
                note=rec.source_attribution,
            ))
            continue

        if rec.applicability == APPLICABILITY_READ_ONLY:
            plan.changes.append(ProposedChange(
                key=rec.canonical_setting,
                current=current,
                recommended=rec.recommended_value,
                safety=MANUAL,
                reason=(
                    f"Read-only or provisional schema mapping ('{rec.schema_id}', "
                    f"status='{rec.mapping_status}'); automatic editing blocked."
                ),
                category=CATEGORY_GAME,
                file_path=rec.file_path,
                section=rec.section,
                config_key=rec.config_key,
                approved=False,
                note=rec.rationale,
            ))
            continue

        if rec.applicability == APPLICABILITY_MANUAL or not rec.file_path or not rec.config_key:
            plan.changes.append(ProposedChange(
                key=rec.canonical_setting,
                current=current,
                recommended=rec.recommended_value,
                safety=MANUAL,
                reason="No authoritative writable schema mapping found; apply in-game.",
                category=CATEGORY_GAME,
                file_path=rec.file_path,
                section=rec.section,
                config_key=rec.config_key,
                approved=False,
                note=rec.rationale,
            ))
            continue

        verdict = classify_target(
            rec.canonical_setting,
            rec.recommended_value,
            rec.file_path,
            rec_set.hardware.device_id,
            target_device,
            must_exist=True,
            check_content=True,
        )
        plan.changes.append(ProposedChange(
            key=rec.canonical_setting,
            current=current,
            recommended=rec.recommended_value,
            safety=verdict.safety,
            reason=verdict.reason,
            category=CATEGORY_GAME,
            file_path=rec.file_path,
            section=rec.section,
            config_key=rec.config_key,
            approved=False,
            note=rec.rationale,
        ))

    return plan
