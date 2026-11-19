"""Multi-source discovery aggregator, deduplication, caching, and ranking."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from ... import apppaths
from ..rogallylife import bridge as ral_bridge
from .adapters import (
    DeckVerifiedAdapter,
    GitHubCommunityAdapter,
    PCGamingWikiAdapter,
    RogAllyLifeAdapter,
    SourceAdapter,
    SteamCommunityAdapter,
    SteamDeckHQAdapter,
)
from .identity_resolver import ResolvedGameIdentity, resolve_game_identity
from .models import (
    CONFIDENCE_RANK,
    HIERARCHY_VERIFIED_DEVICE,
    DiscoveredProfile,
    DiscoveryReport,
    SourceCheckStatus,
)

DEFAULT_CACHE_TTL_SECONDS = 60 * 60 * 24  # 24 hours


def source_cache_dir() -> Path:
    d = apppaths.data_dir() / "source_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_file(cache_root: Path, key: str) -> Path:
    safe = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in key.lower())
    return cache_root / f"{safe[:80]}.json"


def _load_cached_report(
    cache_root: Path,
    key: str,
    ttl_seconds: int,
) -> Optional[DiscoveryReport]:
    path = _cache_file(cache_root, key)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        ts = float(raw.get("cached_at", 0))
        if ttl_seconds > 0 and (time.time() - ts) > ttl_seconds:
            return None
        profiles = [DiscoveredProfile(**p) for p in raw.get("profiles", [])]
        checks = [SourceCheckStatus(**c) for c in raw.get("sources_checked", [])]
        return DiscoveryReport(
            game_title=str(raw.get("game_title") or ""),
            steam_appid=str(raw.get("steam_appid") or ""),
            edition=str(raw.get("edition") or ""),
            profiles=profiles,
            sources_checked=checks,
            limitations=list(raw.get("limitations") or []),
        )
    except Exception:
        return None


def _save_cached_report(cache_root: Path, key: str, report: DiscoveryReport) -> None:
    path = _cache_file(cache_root, key)
    payload = {
        "cached_at": time.time(),
        "game_title": report.game_title,
        "steam_appid": report.steam_appid,
        "edition": report.edition,
        "profiles": [p.to_dict() for p in report.profiles],
        "sources_checked": [c.to_dict() for c in report.sources_checked],
        "limitations": list(report.limitations),
    }
    try:
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass


def build_default_adapters(
    *,
    ral_resolver: Optional[ral_bridge.SourceResolver] = None,
    enabled_sources: Optional[Sequence[str]] = None,
) -> List[SourceAdapter]:
    all_adapters: List[SourceAdapter] = [
        RogAllyLifeAdapter(resolver=ral_resolver),
        DeckVerifiedAdapter(),
        SteamDeckHQAdapter(),
        PCGamingWikiAdapter(),
        SteamCommunityAdapter(),
        GitHubCommunityAdapter(),
    ]
    if enabled_sources is None:
        return all_adapters
    allowed = {s.strip().lower() for s in enabled_sources}
    return [a for a in all_adapters if a.source_id in allowed]


def deduplicate_and_rank(profiles: Sequence[DiscoveredProfile]) -> List[DiscoveredProfile]:
    """Deduplicate by canonical key and sort by hierarchy -> confidence -> freshness."""
    seen: Dict[str, DiscoveredProfile] = {}
    for prof in profiles:
        key = prof.effective_dedup_key()
        existing = seen.get(key)
        if existing is None or len(prof.in_game_settings) > len(existing.in_game_settings):
            seen[key] = prof

    ranked = list(seen.values())
    ranked.sort(
        key=lambda p: (
            p.hierarchy_tier,
            -CONFIDENCE_RANK.get(p.confidence, 0),
            -len(p.in_game_settings),
            p.source_name,
        )
    )
    return ranked


def discover_optimisation_sources(
    game_obj,
    *,
    device_family: str = "",
    adapters: Optional[Sequence[SourceAdapter]] = None,
    ral_resolver: Optional[ral_bridge.SourceResolver] = None,
    enabled_sources: Optional[Sequence[str]] = None,
    online: bool = True,
    use_cache: bool = True,
    cache_dir: Optional[Path] = None,
    cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    budget_seconds: float = 10.0,
) -> DiscoveryReport:
    """Discover, deduplicate, and rank optimisation profiles across all sources."""
    resolved: ResolvedGameIdentity = (
        game_obj
        if isinstance(game_obj, ResolvedGameIdentity)
        else resolve_game_identity(game_obj, online_steam_lookup=online)
    )

    cache_root = cache_dir or source_cache_dir()
    cache_key = f"{resolved.steam_appid or resolved.base_title}_{device_family or 'any'}"
    if use_cache:
        cached = _load_cached_report(cache_root, cache_key, cache_ttl_seconds)
        if cached is not None:
            return cached

    active_adapters = (
        list(adapters)
        if adapters is not None
        else build_default_adapters(ral_resolver=ral_resolver, enabled_sources=enabled_sources)
    )

    all_profiles: List[DiscoveredProfile] = []
    checks: List[SourceCheckStatus] = []

    if active_adapters:
        with ThreadPoolExecutor(max_workers=min(6, len(active_adapters))) as pool:
            future_map = {
                pool.submit(
                    adapter.discover,
                    resolved,
                    device_family=device_family,
                    online=online,
                ): adapter
                for adapter in active_adapters
            }
            for fut in as_completed(future_map, timeout=max(1.0, budget_seconds)):
                adapter = future_map[fut]
                try:
                    profs, status = fut.result()
                    all_profiles.extend(profs)
                    checks.append(status)
                except Exception as exc:
                    checks.append(
                        SourceCheckStatus(
                            adapter.source_id,
                            adapter.source_name,
                            "unavailable",
                            0,
                            0,
                            f"Adapter failed: {exc}",
                        )
                    )

    ranked = deduplicate_and_rank(all_profiles)

    limitations: List[str] = []
    if not any(p.hierarchy_tier == HIERARCHY_VERIFIED_DEVICE for p in ranked):
        limitations.append(
            "No exact device-verified profile was found for this game; "
            "showing best available community handheld, PC, or analytical guidance."
        )
    unavailable = [c.source_name for c in checks if c.status == "unavailable"]
    if unavailable:
        limitations.append(
            f"Some sources could not be reached ({', '.join(unavailable)})."
        )
    if not online:
        limitations.append("Offline mode active: live community sources were not queried.")

    report = DiscoveryReport(
        game_title=resolved.canonical_title or resolved.raw_title,
        steam_appid=resolved.steam_appid,
        edition=resolved.edition,
        profiles=ranked,
        sources_checked=checks,
        limitations=limitations,
    )
    if use_cache and (ranked or online):
        _save_cached_report(cache_root, cache_key, report)
    return report


def batch_discover_sources(
    games: Sequence[Any],
    *,
    device_family: str = "",
    ral_resolver: Optional[ral_bridge.SourceResolver] = None,
    enabled_sources: Optional[Sequence[str]] = None,
    use_cache: bool = True,
    cache_dir: Optional[Path] = None,
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    stop_event: Optional[Any] = None,
) -> Dict[str, DiscoveryReport]:
    """Discover and cache optimisation sources for an entire game library."""
    results: Dict[str, DiscoveryReport] = {}
    items = list(games)
    total = len(items)
    for idx, game in enumerate(items, 1):
        if stop_event is not None and stop_event.is_set():
            break
        key = str(getattr(game, "key", "") or getattr(game, "canonical_title", "") or idx)
        title = str(getattr(game, "canonical_title", "") or getattr(game, "name", "") or key)
        if on_progress:
            on_progress(idx, total, title)
        rep = discover_optimisation_sources(
            game,
            device_family=device_family,
            ral_resolver=ral_resolver,
            enabled_sources=enabled_sources,
            online=True,
            use_cache=use_cache,
            cache_dir=cache_dir,
        )
        results[key] = rep
    return results
