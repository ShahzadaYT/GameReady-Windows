"""refinement.py — G5.5 Closed-Loop Recommendation Refinement.

Compares baseline G4 recommendations against recommendations informed by
validated/verified local benchmark evidence, producing an explicit change
history without ever automatically applying configuration changes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..hardware import DeviceContext
from ..identity import GameIdentity
from ..optimiser.inspector import Inspection
from ..optimiser.kb import GameCatalogEntry, KnowledgeBase, bundled_kb_path
from ..optimiser.recommender import (
    DEFAULT_MODE,
    RecommendationSet,
    SettingRecommendation,
    recommend_for_mode,
)
from .store import local_verified_kb_path


@dataclass(frozen=True)
class RefinementDelta:
    """One setting-level difference between baseline and refined recommendations."""

    canonical_setting: str
    change_type: str  # "added" | "updated" | "provenance_upgraded" | "removed"
    previous_value: Optional[str]
    new_value: Optional[str]
    previous_provenance: str
    new_provenance: str
    previous_confidence: str
    new_confidence: str
    evidence_id: str
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RecommendationRefinementReport:
    """Before/after G4 recommendation comparison with retained change history."""

    game_id: str
    mode: str
    before: RecommendationSet
    after: RecommendationSet
    changes: Tuple[RefinementDelta, ...]
    unchanged_count: int
    auto_applied: bool = False
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "game_id": self.game_id,
            "mode": self.mode,
            "changes": [c.to_dict() for c in self.changes],
            "unchanged_count": self.unchanged_count,
            "auto_applied": self.auto_applied,
            "summary": self.summary,
        }


def diff_recommendation_sets(
    before: RecommendationSet,
    after: RecommendationSet,
) -> RecommendationRefinementReport:
    """Compare two RecommendationSets for the same game and mode and explain changes."""
    if before.game_id != after.game_id:
        raise ValueError(
            f"Cannot compare RecommendationSets for different games: '{before.game_id}' vs '{after.game_id}'."
        )
    if before.mode != after.mode:
        raise ValueError(
            f"Cannot compare RecommendationSets across modes: '{before.mode}' vs '{after.mode}'."
        )

    before_map: Dict[str, SettingRecommendation] = {
        r.canonical_setting: r for r in before.recommendations
    }
    after_map: Dict[str, SettingRecommendation] = {
        r.canonical_setting: r for r in after.recommendations
    }

    all_keys = sorted(set(before_map) | set(after_map))
    changes: List[RefinementDelta] = []
    unchanged = 0

    for key in all_keys:
        prev = before_map.get(key)
        curr = after_map.get(key)
        if prev is None and curr is not None:
            changes.append(
                RefinementDelta(
                    canonical_setting=key,
                    change_type="added",
                    previous_value=None,
                    new_value=curr.recommended_value,
                    previous_provenance="",
                    new_provenance=curr.provenance,
                    previous_confidence="",
                    new_confidence=curr.confidence,
                    evidence_id=curr.evidence_id,
                    reason=curr.rationale,
                )
            )
        elif prev is not None and curr is None:
            changes.append(
                RefinementDelta(
                    canonical_setting=key,
                    change_type="removed",
                    previous_value=prev.recommended_value,
                    new_value=None,
                    previous_provenance=prev.provenance,
                    new_provenance="",
                    previous_confidence=prev.confidence,
                    new_confidence="",
                    evidence_id=prev.evidence_id,
                    reason="Setting no longer recommended after evidence refinement.",
                )
            )
        elif prev is not None and curr is not None:
            if (
                prev.recommended_value == curr.recommended_value
                and prev.provenance == curr.provenance
                and prev.confidence == curr.confidence
                and prev.evidence_id == curr.evidence_id
            ):
                unchanged += 1
                continue
            ctype = "updated" if prev.recommended_value != curr.recommended_value else "provenance_upgraded"
            changes.append(
                RefinementDelta(
                    canonical_setting=key,
                    change_type=ctype,
                    previous_value=prev.recommended_value,
                    new_value=curr.recommended_value,
                    previous_provenance=prev.provenance,
                    new_provenance=curr.provenance,
                    previous_confidence=prev.confidence,
                    new_confidence=curr.confidence,
                    evidence_id=curr.evidence_id,
                    reason=curr.rationale,
                )
            )

    summary = (
        f"Refinement for {after.game_id} ({after.mode}): "
        f"{len(changes)} change(s), {unchanged} unchanged. No configuration changes applied."
    )
    return RecommendationRefinementReport(
        game_id=after.game_id,
        mode=after.mode,
        before=before,
        after=after,
        changes=tuple(changes),
        unchanged_count=unchanged,
        auto_applied=False,
        summary=summary,
    )


def refine_recommendations_with_local_kb(
    identity: GameIdentity,
    device_ctx: DeviceContext,
    *,
    mode: str = DEFAULT_MODE,
    baseline_paths: Optional[Sequence[Path]] = None,
    local_kb_path: Optional[Path] = None,
    catalog_entry: Optional[GameCatalogEntry] = None,
    inspection: Optional[Inspection] = None,
) -> RecommendationRefinementReport:
    """Compute baseline vs. locally-verified G4 recommendations without applying changes."""
    base_paths = list(baseline_paths) if baseline_paths is not None else [bundled_kb_path()]
    local_path = local_kb_path if local_kb_path is not None else local_verified_kb_path()

    baseline_kb = KnowledgeBase.load(base_paths)
    refined_kb = KnowledgeBase.load(base_paths + ([local_path] if local_path not in base_paths else []))

    best_inst = identity.best_installation()
    base_entry = catalog_entry
    if base_entry is None and best_inst is not None:
        base_entry = baseline_kb.find_for_entry(best_inst.entry)
    refined_entry = catalog_entry
    if refined_entry is None and best_inst is not None:
        refined_entry = refined_kb.find_for_entry(best_inst.entry)

    if base_entry is None and refined_entry is not None:
        base_entry = refined_entry
    if refined_entry is None and base_entry is not None:
        refined_entry = base_entry
    if base_entry is None or refined_entry is None:
        raise ValueError(f"Game '{identity.canonical_title}' not found in baseline or local KB.")

    before = recommend_for_mode(
        identity,
        base_entry,
        device_ctx,
        baseline_kb,
        mode=mode,
        inspection=inspection,
    )
    after = recommend_for_mode(
        identity,
        refined_entry,
        device_ctx,
        refined_kb,
        mode=mode,
        inspection=inspection,
    )
    return diff_recommendation_sets(before, after)
