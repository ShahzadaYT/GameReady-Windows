"""Multi-source game optimisation discovery engine for TravelReady."""

from .aggregator import batch_discover_sources, discover_optimisation_sources
from .identity_resolver import (
    ResolvedGameIdentity,
    extract_sequel_tokens,
    normalize_game_title,
    resolve_game_identity,
    titles_match_strict,
)
from .models import (
    HIERARCHY_COMMUNITY_HANDHELD,
    HIERARCHY_GAME_PC,
    HIERARCHY_GENERAL_HARDWARE,
    HIERARCHY_VERIFIED_DEVICE,
    DiscoveredProfile,
    DiscoveryReport,
    SourceCheckStatus,
)

__all__ = [
    "DiscoveredProfile",
    "DiscoveryReport",
    "HIERARCHY_COMMUNITY_HANDHELD",
    "HIERARCHY_GAME_PC",
    "HIERARCHY_GENERAL_HARDWARE",
    "HIERARCHY_VERIFIED_DEVICE",
    "ResolvedGameIdentity",
    "SourceCheckStatus",
    "batch_discover_sources",
    "discover_optimisation_sources",
    "extract_sequel_tokens",
    "normalize_game_title",
    "resolve_game_identity",
    "titles_match_strict",
]
