"""bridge.py — ROG Ally Life data -> TravelReady's optimiser model.

The optimiser already knows how to compare a :class:`GameProfile` against a
game's current configuration, classify each change and apply the safe ones
transactionally. This module is the only place that converts the source's own
model into that one, so the settings engine stays independent of where a
recommendation came from.

Three things are enforced on the way across:

* **Attribution survives.** Source name, URL, retrieval time, the source's own
  last-updated date and the parser version all land on the ``GameProfile``, so
  the UI can always show where a number came from.
* **Capability gates category.** A setting TravelReady cannot write is handed
  over as a device or informational recommendation, so the existing safety
  engine will classify it MANUAL. A setting is never presented as applicable
  just because the source stated it.
* **Nothing is invented.** Only settings actually published for the selected
  profile cross over. An unrecognised setting crosses too, marked so it is
  shown and not applied — it is not silently dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, List, Optional, Sequence, Tuple

if TYPE_CHECKING:
    from ..profiles import ProfileStore

from ...library import GameEntry
from ..model import (
    CATEGORY_DEVICE, CATEGORY_GAME, GameProfile, Recommendation, device_name,
)
from .cache import ProfileCache
from .capability import SCOPE_DEVICE, SCOPE_GAME, SCOPE_INFO, capability_for
from .matcher import AUTO_THRESHOLD, MatchResult, match
from .model import (
    DEVICE_ROG_ALLY_FAMILY, FAMILY_MEMBERS, SourceGame, SourceProfile,
)
from .select import MODE_BALANCED, Selection, select_profile

#: The post family that is the nearest reference for each device class.
_FAMILY_FOR_DEVICE = {
    device: family
    for family, devices in FAMILY_MEMBERS.items()
    for device in devices
}


def family_for_device(device: str) -> str:
    """Which ROG Ally Life post family is written for ``device``'s product line.

    ``""`` for a device outside both lines. Being in the line makes a post a
    *reference* for the device; whether it is *evidence* for it is decided by
    :func:`travelready.optimiser.evidence.match_device`.
    """
    return _FAMILY_FOR_DEVICE.get(str(device or ""), "")


def reference_family_for(device: str) -> str:
    """The family to look in for ``device``: its own line, else the ROG Ally
    posts as reference only (an unrecognised device never matches them as
    tested hardware)."""
    return family_for_device(device) or DEVICE_ROG_ALLY_FAMILY


def _resolve_target(target_device: Optional[str]) -> str:
    """``None`` means the device GameReady is running on, never a fixed model."""
    if target_device:
        return str(target_device)
    from ...device import current_device_class

    return current_device_class()


#: "1600x900", "1920 x 1080" — a resolution stated as a pair.
_RESOLUTION_PAIR = re.compile(r"^\s*(\d{3,5})\s*[x\u00d7]\s*(\d{3,5})\s*$", re.IGNORECASE)


def _split_resolution(value: str) -> Optional[Tuple[str, str]]:
    """``"1600x900"`` -> ``("1600", "900")``, else ``None``.

    Engines store resolution as two keys (Unreal's ``ResolutionSizeX`` /
    ``ResolutionSizeY``), so a single "resolution" recommendation has no config
    key of its own and would be stuck at RESEARCH_REQUIRED. Splitting it makes
    the setting genuinely applicable instead of merely reported.
    """
    match = _RESOLUTION_PAIR.match(str(value or ""))
    return (match.group(1), match.group(2)) if match else None


def _recommendation_for(setting, profile: SourceProfile) -> Optional[Recommendation]:
    """Convert one source setting, or ``None`` when it carries no value."""
    value = str(setting.value or "").strip()
    if not value:
        return None

    capability = capability_for(setting.canonical) if setting.canonical else None
    if capability is None:
        # Unrecognised: shown with the source's own label so the user can act
        # on it manually. CATEGORY_DEVICE keeps it out of automatic application.
        return Recommendation(
            key=setting.canonical or "unknown_setting",
            value=value,
            category=CATEGORY_DEVICE,
            note=f"'{setting.label}' — TravelReady has no validated way to change "
                 f"this setting, so apply it in the game.",
            optional=True,
        )
    if capability.scope == SCOPE_INFO:
        return Recommendation(
            key=capability.key, value=value, category=CATEGORY_DEVICE,
            note=f"'{setting.label}' — the author's note, not a setting.",
            optional=True,
        )
    if capability.scope == SCOPE_DEVICE:
        return Recommendation(
            key=capability.key, value=value, category=CATEGORY_DEVICE,
            note=capability.note or f"'{setting.label}' is a device-level setting.",
            optional=True,
        )
    if not capability.automatable:
        return Recommendation(
            key=capability.key, value=value, category=CATEGORY_DEVICE,
            note=capability.note or f"'{setting.label}' cannot be applied automatically.",
            optional=True,
        )
    return Recommendation(key=capability.key, value=value, category=CATEGORY_GAME,
                          note=setting.label)


def to_game_profile(game: SourceGame, selection: Selection) -> Optional[GameProfile]:
    """Build the optimiser's :class:`GameProfile` from a selected source profile.

    The profile records the devices the *source* says it tested on, not the
    device GameReady happens to be running on. Stamping the running device
    here is what used to make every machine look like a tested Ally X; whether
    the evidence fits this device is decided later, by
    :func:`travelready.optimiser.evidence.match_device`.
    """
    if selection.profile is None:
        return None

    recommendations: List[Recommendation] = []
    seen: set = set()
    for setting in selection.profile.settings:
        recommendation = _recommendation_for(setting, selection.profile)
        if recommendation is None:
            continue

        # A resolution given as WxH becomes the two keys engines actually store.
        if recommendation.key == "resolution" and recommendation.category == CATEGORY_GAME:
            pair = _split_resolution(recommendation.value)
            if pair is not None:
                width, height = pair
                for key, value in (("resolution_width", width),
                                   ("resolution_height", height)):
                    marker = (key, CATEGORY_GAME)
                    if marker in seen:
                        continue
                    seen.add(marker)
                    recommendations.append(Recommendation(
                        key=key, value=value, category=CATEGORY_GAME,
                        note=f"{setting.label} ({recommendation.value})"))
                continue

        marker = (recommendation.key, recommendation.category)
        if marker in seen:
            continue
        seen.add(marker)
        recommendations.append(recommendation)

    # The profile's own headline numbers are recommendations in their own right,
    # and are device-scoped so they are reported but never applied. The power
    # target is the one wattage the selection chose from the profile's
    # published set: a "15/18W" profile chosen for battery means 15 W.
    if selection.watts is not None and "tdp_watts" not in {r.key for r in recommendations}:
        published = "/".join(str(w) for w in selection.profile.tdp_watts)
        recommendations.append(Recommendation(
            key="tdp_watts", value=str(selection.watts),
            category=CATEGORY_DEVICE, optional=True,
            note=(f"Set in Armoury Crate. The profile publishes {published}W; "
                  f"{selection.watts}W suits {selection.mode} mode. "
                  f"GameReady does not change TDP.")))
    if selection.profile.vram_gb and "vram_allocation_gb" not in {r.key for r in recommendations}:
        recommendations.append(Recommendation(
            key="vram_allocation_gb", value=str(selection.profile.vram_gb),
            category=CATEGORY_DEVICE, optional=True,
            note="Armoury Crate > Performance > GPU Settings > Memory Assigned to GPU."))

    if not recommendations:
        return None

    notes = [f"Profile: {selection.profile.label}", f"Selected because: {selection.reason}"]
    if selection.alternatives:
        notes.append(f"Other published profiles: {', '.join(selection.alternatives)}")
    if selection.profile.notes:
        notes.append(selection.profile.notes)
    if game.performance_summary:
        notes.append(game.performance_summary)

    evidenced = list(game.evidenced_on)
    tested = ", ".join(device_name(d) for d in evidenced) or "no stated device"
    return GameProfile(
        game_name=game.title,
        device=evidenced[0] if evidenced else "",
        evidenced_on=evidenced,
        source=game.source_name,
        source_url=game.source_url,
        recommendations=recommendations,
        source_date=game.last_updated or game.published_at,
        source_version=f"parser {game.parser_version}",
        profile_notes=" | ".join(n for n in notes if n),
        device_notes=(f"Published for {game.device_family.replace('_', ' ')}; the "
                      f"source says it tests on {tested}; retrieved {game.retrieved_at}."),
        hardware_assumptions=(f"Performance rating: {game.performance_rating} "
                              f"({game.rating_word})" if game.performance_rating else ""),
        config_hint="",
    )


@dataclass
class Resolution:
    """The full result of looking one library game up in the source."""

    entry_name: str
    source_game: Optional[SourceGame] = None
    match: Optional[MatchResult] = None
    selection: Optional[Selection] = None
    profile: Optional[GameProfile] = None
    status: str = "no_profile"      # matched | review | no_profile | no_profiles_published

    @property
    def matched(self) -> bool:
        return self.status == "matched"

    @property
    def needs_review(self) -> bool:
        return self.status == "review"

    def describe(self) -> str:
        if self.match is None:
            return f"{self.entry_name}\nNO PROFILE FOUND"
        lines = [self.match.describe()]
        if self.selection is not None:
            lines.append("")
            lines.append(self.selection.describe())
        return "\n".join(lines)


class SourceResolver:
    """Looks a library game up in the cached source data.

    Read-only: it reads the cache and returns data. It never fetches (that is
    :mod:`sync`) and never writes.
    """

    def __init__(self, cache: Optional[ProfileCache] = None,
                 *, target_device: Optional[str] = None,
                 mode: str = MODE_BALANCED,
                 max_watts: Optional[int] = None,
                 store: Optional[ProfileStore] = None) -> None:
        self.cache = cache if cache is not None else ProfileCache()
        #: The device recommendations are being looked up for. ``None`` means
        #: the device GameReady is running on (see :mod:`travelready.device`).
        self.target_device = _resolve_target(target_device)
        self.mode = mode
        self.max_watts = max_watts
        self.store = store
        self._games: Optional[List[SourceGame]] = None
        self._resolve_cache: Dict[Tuple, Resolution] = {}

    def clear_resolve_cache(self) -> None:
        """Clear cached resolution results."""
        self._resolve_cache.clear()

    @property
    def effective_store(self) -> Optional[ProfileStore]:
        """Return the assigned profile store, or load the default ProfileStore if none was provided."""
        if self.store is not None:
            return self.store
        try:
            from ..profiles import ProfileStore
            return ProfileStore.load()
        except Exception:
            return None

    @property
    def games(self) -> List[SourceGame]:
        if self._games is None:
            self._games = self.cache.all_games()
        return self._games

    def candidates(self) -> List[SourceGame]:
        """Cached posts from the family that is the nearest reference for the
        target device. Being a candidate says nothing about being tested on it."""
        family = reference_family_for(self.target_device)
        return [g for g in self.games if g.device_family == family]

    def resolve(self, entry: GameEntry, *, mode: Optional[str] = None,
                accept_review: bool = False) -> Resolution:
        """Find the source profile for ``entry``.

        Returns a :class:`Resolution` in every case — a miss is reported as
        ``no_profile``, never filled in from somewhere else.
        """
        cache_key = (entry.name, self.target_device, getattr(entry, "launcher", ""),
                     mode or self.mode, accept_review)
        if cache_key in self._resolve_cache:
            return self._resolve_cache[cache_key]

        # 1. Local/bundled ProfileStore match wins over web cache
        store = self.effective_store
        if store is not None:
            local_profile = store.find(entry.name, self.target_device, getattr(entry, "launcher", ""))
            if local_profile is not None:
                resolution = Resolution(
                    entry_name=entry.name,
                    profile=local_profile,
                    status="matched",
                    match=MatchResult(
                        query=entry.name,
                        matched_title=local_profile.game_name,
                        confidence=1.0,
                        reason=f"Profile store ({local_profile.source})",
                        source_url=local_profile.source_url,
                        device_family=local_profile.device,
                    ),
                )
                self._resolve_cache[cache_key] = resolution
                return resolution

        # 2. Check cached source posts
        resolution = Resolution(entry_name=entry.name)
        pool = self.candidates()
        if not pool:
            self._resolve_cache[cache_key] = resolution
            return resolution

        found = match(entry.name, pool,
                      prefer_family=reference_family_for(self.target_device))
        if found is None:
            self._resolve_cache[cache_key] = resolution
            return resolution
        resolution.match = found

        source_game = next(
            (g for g in pool
             if g.title == found.matched_title and g.source_url == found.source_url),
            None)
        if source_game is None:
            self._resolve_cache[cache_key] = resolution
            return resolution
        resolution.source_game = source_game

        if not found.automatic and not accept_review:
            resolution.status = "review" if found.needs_review else "no_profile"
            self._resolve_cache[cache_key] = resolution
            return resolution

        selection = select_profile(source_game, mode or self.mode,
                                   max_watts=self.max_watts)
        resolution.selection = selection
        if selection.profile is None:
            resolution.status = "no_profiles_published"
            self._resolve_cache[cache_key] = resolution
            return resolution

        resolution.profile = to_game_profile(source_game, selection)
        resolution.status = "matched" if resolution.profile else "no_profiles_published"
        self._resolve_cache[cache_key] = resolution
        return resolution

    def resolve_all(self, entries: Sequence[GameEntry],
                    **kwargs) -> List[Resolution]:
        return [self.resolve(e, **kwargs) for e in entries]

    def search(self, term: str, limit: int = 20) -> List[Tuple[float, SourceGame]]:
        """Cached games matching ``term``, best first — for a person to read.

        This is deliberately more generous than :func:`matcher.match`. That
        function decides whether a game *is* a given title, where a wrong
        answer silently applies the wrong settings, so it refuses partial
        matches: "Cyberpunk" is not "Cyberpunk 2077", because "Game" must
        never become "Game 2".

        Searching is the opposite situation. The person typed the term, reads
        the results and picks one, so a near miss costs them a glance while a
        missing row costs them the feature. Substring hits are therefore
        included, ranked below real matches and never used to associate a game
        automatically.
        """
        from .matcher import normalize_title, score

        needle = normalize_title(str(term or "").strip())
        rows: List[Tuple[float, SourceGame]] = []
        for game in self.games:
            confidence, _ = score(term, game.title)
            if confidence <= 0 and needle:
                haystack = normalize_title(game.title)
                if needle in haystack:
                    # Longer overlaps rank higher, but always below a real
                    # match, so an exact title is never pushed down the list.
                    confidence = 0.30 * (len(needle) / max(len(haystack), 1))
            if confidence > 0:
                rows.append((confidence, game))
        rows.sort(key=lambda r: (-r[0], r[1].title))
        return rows[:limit]
