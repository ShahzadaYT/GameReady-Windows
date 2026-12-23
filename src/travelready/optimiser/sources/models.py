"""Common internal data model for multi-source optimisation discovery."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from ..kb import (
    HardwareApplicability,
    MODE_BALANCED,
    OUTCOME_UNTESTED,
    PROVENANCE_COMMUNITY_RECOMMENDED,
    PROVENANCE_ESTIMATED,
    PROVENANCE_VERIFIED,
    SOURCE_ANALYTICAL_ESTIMATE,
    SOURCE_COMMUNITY_GUIDE,
    SOURCE_FIRST_PARTY_TEST,
    EvidenceRecord,
)

# Recommendation hierarchy tiers (1 = highest trust, 4 = general fallback)
HIERARCHY_VERIFIED_DEVICE = 1
HIERARCHY_COMMUNITY_HANDHELD = 2
HIERARCHY_GAME_PC = 3
HIERARCHY_GENERAL_HARDWARE = 4

HIERARCHY_LABELS: Dict[int, str] = {
    HIERARCHY_VERIFIED_DEVICE: "Verified (Exact Game & Device)",
    HIERARCHY_COMMUNITY_HANDHELD: "Community Handheld-Tested",
    HIERARCHY_GAME_PC: "Game-Specific PC Guidance",
    HIERARCHY_GENERAL_HARDWARE: "General Hardware Guidance",
}

CONFIDENCE_RANK: Dict[str, int] = {
    "high": 3,
    "medium": 2,
    "low": 1,
}


@dataclass(frozen=True)
class DiscoveredProfile:
    """Normalised optimisation recommendation from any discovery source."""

    source_id: str
    source_name: str
    source_url: str
    hierarchy_tier: int
    confidence: str  # "high" | "medium" | "low"
    matched_title: str
    matched_appid: str = ""
    device_label: str = "Unknown Device"
    profile_label: str = ""
    mode_hint: str = MODE_BALANCED
    target_fps: Optional[int] = None
    tdp_watts: Optional[int] = None
    resolution: str = ""
    refresh_hz: Optional[int] = None
    vram_gb: Optional[int] = None
    in_game_settings: Dict[str, str] = field(default_factory=dict)
    hardware_settings: Dict[str, str] = field(default_factory=dict)
    notes: str = ""
    last_verified: str = ""
    retrieved_at: str = ""
    dedup_key: str = ""

    @property
    def hierarchy_label(self) -> str:
        return HIERARCHY_LABELS.get(self.hierarchy_tier, "Community Guidance")

    def effective_dedup_key(self) -> str:
        if self.dedup_key:
            return self.dedup_key
        url = (self.source_url or "").strip().lower().rstrip("/")
        return f"{self.source_id}|{url}|{self.profile_label.lower()}|{self.device_label.lower()}"

    def to_evidence_record(self, game_id: str, index: int = 0) -> EvidenceRecord:
        """Convert into a G2 EvidenceRecord without ever inflating provenance."""
        if self.hierarchy_tier == HIERARCHY_VERIFIED_DEVICE:
            provenance = PROVENANCE_VERIFIED
            source_type = SOURCE_FIRST_PARTY_TEST
        elif self.hierarchy_tier in (HIERARCHY_COMMUNITY_HANDHELD, HIERARCHY_GAME_PC):
            provenance = PROVENANCE_COMMUNITY_RECOMMENDED
            source_type = SOURCE_COMMUNITY_GUIDE
        else:
            provenance = PROVENANCE_ESTIMATED
            source_type = SOURCE_ANALYTICAL_ESTIMATE

        merged_settings: Dict[str, str] = {}
        for k, v in self.in_game_settings.items():
            if v:
                merged_settings[k] = str(v)
        if self.resolution and "resolution" not in merged_settings:
            merged_settings["resolution"] = self.resolution

        return EvidenceRecord(
            evidence_id=f"disc_{self.source_id}_{index}_{abs(hash(self.effective_dedup_key())) % 100000}",
            game_id=game_id,
            provenance=provenance,
            outcome=OUTCOME_UNTESTED,
            source_type=source_type,
            source=f"{self.source_name} ({self.device_label})",
            source_url=self.source_url,
            recorded_at=self.last_verified or self.retrieved_at,
            mode=self.mode_hint or MODE_BALANCED,
            hardware=HardwareApplicability(device_model=self.device_label),
            settings=merged_settings,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourceCheckStatus:
    """Outcome of querying one discovery source for a specific game."""

    source_id: str
    source_name: str
    status: str  # "found" | "no_match" | "unavailable" | "skipped" | "cached"
    profiles_found: int = 0
    elapsed_ms: int = 0
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DiscoveryReport:
    """Aggregated multi-source discovery result for one game."""

    game_title: str
    steam_appid: str = ""
    edition: str = ""
    profiles: List[DiscoveredProfile] = field(default_factory=list)
    sources_checked: List[SourceCheckStatus] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)

    @property
    def has_exact_device_profile(self) -> bool:
        return any(p.hierarchy_tier == HIERARCHY_VERIFIED_DEVICE for p in self.profiles)

    @property
    def has_game_specific_profile(self) -> bool:
        return any(
            p.hierarchy_tier in (
                HIERARCHY_VERIFIED_DEVICE,
                HIERARCHY_COMMUNITY_HANDHELD,
                HIERARCHY_GAME_PC,
            )
            for p in self.profiles
        )

    @property
    def best_hierarchy_tier(self) -> int:
        if not self.profiles:
            return HIERARCHY_GENERAL_HARDWARE
        return min(p.hierarchy_tier for p in self.profiles)

    def to_evidence_records(self, game_id: str) -> List[EvidenceRecord]:
        return [p.to_evidence_record(game_id, idx) for idx, p in enumerate(self.profiles)]
