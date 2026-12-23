"""kb.py — canonical game optimisation knowledge base, provenance, and validation.

Establishes the offline, hardware-aware, evidence-backed knowledge model:
- Game catalog entries (identity, launcher IDs, executables, versions, engine,
  demand tier, supported/unsupported settings, and 3-mode profiles).
- Evidence records with strict provenance tiers (VERIFIED, BENCHMARK_BACKED,
  COMMUNITY_RECOMMENDED, ESTIMATED) and separated test outcomes (untested,
  positive, negative).
- Hardware applicability referencing G1's ``PROCESSOR_FAMILIES`` separately
  from device-specific characteristics (with unknown fields preserved as None /
  "unknown").
- ROG Ally Life ``SourceGame`` -> ``EvidenceRecord`` conversion (defaulting to
  COMMUNITY_RECOMMENDED and outcome="untested").
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..apppaths import data_subdir, resource_dir
from ..hardware import PROCESSOR_FAMILIES, UNKNOWN
from ..library import GameEntry, identity_key
from .vocab import CANONICAL_GAME_SETTINGS

KB_SCHEMA_VERSION = "1"

# --------------------------------------------------------------------------
# Provenance & outcome vocabularies
# --------------------------------------------------------------------------

PROVENANCE_VERIFIED = "VERIFIED"
PROVENANCE_BENCHMARK_BACKED = "BENCHMARK_BACKED"
PROVENANCE_COMMUNITY_RECOMMENDED = "COMMUNITY_RECOMMENDED"
PROVENANCE_ESTIMATED = "ESTIMATED"

PROVENANCE_TIERS = (
    PROVENANCE_VERIFIED,
    PROVENANCE_BENCHMARK_BACKED,
    PROVENANCE_COMMUNITY_RECOMMENDED,
    PROVENANCE_ESTIMATED,
)

OUTCOME_UNTESTED = "untested"
OUTCOME_POSITIVE = "positive"
OUTCOME_NEGATIVE = "negative"
EVIDENCE_OUTCOMES = (OUTCOME_UNTESTED, OUTCOME_POSITIVE, OUTCOME_NEGATIVE)

SOURCE_FIRST_PARTY_TEST = "first_party_test"
SOURCE_THIRD_PARTY_BENCHMARK = "third_party_benchmark"
SOURCE_COMMUNITY_GUIDE = "community_guide"
SOURCE_ANALYTICAL_ESTIMATE = "analytical_estimate"
SOURCE_TYPES = (
    SOURCE_FIRST_PARTY_TEST,
    SOURCE_THIRD_PARTY_BENCHMARK,
    SOURCE_COMMUNITY_GUIDE,
    SOURCE_ANALYTICAL_ESTIMATE,
)

MODE_MAX_PERFORMANCE = "max_performance"
MODE_BALANCED = "balanced"
MODE_MAX_BATTERY = "max_battery"
OPTIMISATION_MODES = (MODE_MAX_PERFORMANCE, MODE_BALANCED, MODE_MAX_BATTERY)
DEFAULT_MODE = MODE_BALANCED

DEMAND_TIERS = (
    "light_indie",
    "esports_competitive",
    "aa_mid",
    "aaa_heavy",
    UNKNOWN,
)

_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)
_PLACEHOLDER_HOSTS = ("example.com", "example.org", "example.net", "localhost", "127.0.0.1", "todo", "tbd")


class KnowledgeBaseError(Exception):
    """Raised when a knowledge-base document fails schema or provenance validation."""


def bundled_kb_path() -> Path:
    """Path to the read-only bundled knowledge-base JSON (dev & PyInstaller)."""
    return resource_dir() / "optimiser" / "data" / "kb" / "game_kb.json"


def user_kb_dir() -> Path:
    """Writable per-user directory for additional KB documents."""
    return data_subdir("kb")


# --------------------------------------------------------------------------
# Data structures
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class HardwareApplicability:
    """Hardware context an evidence record applies to.

    Separates processor family (``processor_family_id`` from G1's
    ``PROCESSOR_FAMILIES``) from individual device characteristics. Unknown
    values remain ``None`` or ``"unknown"`` — never filled with assumed defaults.
    """

    processor_family_id: str = UNKNOWN
    device_model: str = UNKNOWN
    ram_gb: Optional[int] = None
    configured_uma_mb: Optional[int] = None
    dedicated_vram_mb: Optional[int] = None
    display_resolution: Optional[str] = None
    display_hz: Optional[int] = None
    battery_wh: Optional[int] = None
    cooling_notes: Optional[str] = None
    power_limit_notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EvidenceRecord:
    """One attributed piece of optimisation or benchmark evidence for a game."""

    evidence_id: str
    game_id: str
    provenance: str
    outcome: str
    source_type: str
    source: str
    source_url: str = ""
    recorded_at: str = ""
    game_version: str = ""
    mode: str = DEFAULT_MODE
    hardware: HardwareApplicability = field(default_factory=HardwareApplicability)
    settings: Dict[str, str] = field(default_factory=dict)
    test_conditions: Optional[Dict[str, Any]] = None
    measured_results: Optional[Dict[str, Any]] = None
    failure_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["hardware"] = self.hardware.to_dict()
        return d


@dataclass(frozen=True)
class ModeProfileSeed:
    """One mode's settings and supporting evidence IDs for a game."""

    mode: str
    evidence_ids: Tuple[str, ...] = ()
    settings: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class GameCatalogEntry:
    """Canonical game identity, technical metadata, and 3-mode profiles."""

    game_id: str
    title: str
    steam_appid: str = ""
    launcher_ids: Dict[str, str] = field(default_factory=dict)
    executables: Tuple[str, ...] = ()
    known_versions: Tuple[str, ...] = ()
    engine: str = UNKNOWN
    demand_tier: str = UNKNOWN
    supported_schemas: Tuple[str, ...] = ()
    supported_settings: Tuple[str, ...] = ()
    unsupported_settings: Tuple[str, ...] = ()
    mode_profiles: Dict[str, ModeProfileSeed] = field(default_factory=dict)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

_ALLOWED_TOP_LEVEL = {"schema_version", "games", "evidence"}
_ALLOWED_GAME_KEYS = {
    "game_id", "title", "steam_appid", "launcher_ids", "executables",
    "known_versions", "engine", "demand_tier", "supported_schemas",
    "supported_settings", "unsupported_settings", "mode_profiles",
}
_ALLOWED_MODE_PROFILE_KEYS = {"evidence_ids", "settings"}
_ALLOWED_EVIDENCE_KEYS = {
    "evidence_id", "game_id", "provenance", "outcome", "failure_reason",
    "source_type", "source", "source_url", "recorded_at", "game_version",
    "mode", "hardware", "settings", "test_conditions", "measured_results",
}
_ALLOWED_HARDWARE_KEYS = {
    "processor_family_id", "device_model", "ram_gb", "configured_uma_mb",
    "dedicated_vram_mb", "display_resolution", "display_hz", "battery_wh",
    "cooling_notes", "power_limit_notes",
}


def _is_valid_non_placeholder_url(url: str) -> bool:
    if not url or not _URL_RE.match(url):
        return False
    low = url.lower()
    if "..." in low:
        return False
    host = low.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
    return host not in _PLACEHOLDER_HOSTS and not any(host.endswith(f".{p}") for p in _PLACEHOLDER_HOSTS)


def validate_kb_dict(data: Any) -> List[str]:
    """Validate a knowledge-base dictionary; returns a list of errors (empty = valid)."""
    errors: List[str] = []
    if not isinstance(data, dict):
        return ["Knowledge base root must be a JSON object."]

    unknown_top = set(data) - _ALLOWED_TOP_LEVEL
    if unknown_top:
        errors.append(f"Unknown top-level fields: {', '.join(sorted(unknown_top))}.")

    if str(data.get("schema_version") or "") != KB_SCHEMA_VERSION:
        errors.append(f"Unsupported or missing schema_version (expected '{KB_SCHEMA_VERSION}').")

    games_raw = data.get("games")
    evidence_raw = data.get("evidence")
    if not isinstance(games_raw, list):
        errors.append("'games' must be a list.")
        return errors
    if not isinstance(evidence_raw, list):
        errors.append("'evidence' must be a list.")
        return errors

    # Pass 1: Index and validate evidence records
    evidence_by_id: Dict[str, dict] = {}
    for idx, ev in enumerate(evidence_raw):
        where = f"evidence[{idx}]"
        if not isinstance(ev, dict):
            errors.append(f"{where} must be an object.")
            continue
        unknown_ev = set(ev) - _ALLOWED_EVIDENCE_KEYS
        if unknown_ev:
            errors.append(f"{where} has unknown fields: {', '.join(sorted(unknown_ev))}.")

        ev_id = str(ev.get("evidence_id") or "").strip()
        if not ev_id:
            errors.append(f"{where} missing 'evidence_id'.")
        elif ev_id in evidence_by_id:
            errors.append(f"Duplicate evidence_id '{ev_id}'.")
        else:
            evidence_by_id[ev_id] = ev

        prov = ev.get("provenance")
        if prov not in PROVENANCE_TIERS:
            errors.append(f"{where} has invalid provenance '{prov}'.")

        outcome = ev.get("outcome")
        if outcome not in EVIDENCE_OUTCOMES:
            errors.append(f"{where} has invalid outcome '{outcome}'.")

        src_type = ev.get("source_type")
        if src_type not in SOURCE_TYPES:
            errors.append(f"{where} has invalid source_type '{src_type}'.")

        mode = ev.get("mode")
        if mode not in OPTIMISATION_MODES:
            errors.append(f"{where} has invalid mode '{mode}'.")

        source = str(ev.get("source") or "").strip()
        source_url = str(ev.get("source_url") or "").strip()
        if not source:
            errors.append(f"{where} missing 'source' attribution.")

        # Provenance & outcome strict rules
        test_cond = ev.get("test_conditions")
        measured = ev.get("measured_results")
        if prov == PROVENANCE_VERIFIED:
            if src_type != SOURCE_FIRST_PARTY_TEST:
                errors.append(f"{where}: VERIFIED requires source_type '{SOURCE_FIRST_PARTY_TEST}'.")
            if outcome not in (OUTCOME_POSITIVE, OUTCOME_NEGATIVE):
                errors.append(f"{where}: VERIFIED requires outcome 'positive' or 'negative', not '{outcome}'.")
            if not str(ev.get("game_version") or "").strip():
                errors.append(f"{where}: VERIFIED requires 'game_version'.")
            if not str(ev.get("recorded_at") or "").strip():
                errors.append(f"{where}: VERIFIED requires 'recorded_at'.")
            if not isinstance(test_cond, dict) or not test_cond:
                errors.append(f"{where}: VERIFIED requires non-empty 'test_conditions'.")
            if not isinstance(measured, dict) or not measured:
                errors.append(f"{where}: VERIFIED requires non-empty 'measured_results'.")
        elif prov == PROVENANCE_BENCHMARK_BACKED:
            if src_type != SOURCE_THIRD_PARTY_BENCHMARK:
                errors.append(f"{where}: BENCHMARK_BACKED requires source_type '{SOURCE_THIRD_PARTY_BENCHMARK}'.")
            if outcome not in (OUTCOME_POSITIVE, OUTCOME_NEGATIVE):
                errors.append(f"{where}: BENCHMARK_BACKED requires outcome 'positive' or 'negative', not '{outcome}'.")
            if not _is_valid_non_placeholder_url(source_url):
                errors.append(f"{where}: BENCHMARK_BACKED requires a valid non-placeholder 'source_url'.")
            if not isinstance(test_cond, dict) or not test_cond:
                errors.append(f"{where}: BENCHMARK_BACKED requires non-empty 'test_conditions'.")
            if not isinstance(measured, dict) or not measured:
                errors.append(f"{where}: BENCHMARK_BACKED requires non-empty 'measured_results'.")
        elif prov == PROVENANCE_COMMUNITY_RECOMMENDED:
            if src_type != SOURCE_COMMUNITY_GUIDE:
                errors.append(f"{where}: COMMUNITY_RECOMMENDED requires source_type '{SOURCE_COMMUNITY_GUIDE}'.")
            if outcome != OUTCOME_UNTESTED:
                errors.append(f"{where}: COMMUNITY_RECOMMENDED must have outcome '{OUTCOME_UNTESTED}', got '{outcome}'.")
            if not _is_valid_non_placeholder_url(source_url):
                errors.append(f"{where}: COMMUNITY_RECOMMENDED requires a valid non-placeholder 'source_url'.")
        elif prov == PROVENANCE_ESTIMATED:
            if src_type != SOURCE_ANALYTICAL_ESTIMATE:
                errors.append(f"{where}: ESTIMATED requires source_type '{SOURCE_ANALYTICAL_ESTIMATE}'.")
            if outcome != OUTCOME_UNTESTED:
                errors.append(f"{where}: ESTIMATED must have outcome '{OUTCOME_UNTESTED}', got '{outcome}'.")

        # Hardware applicability validation
        hw = ev.get("hardware")
        if not isinstance(hw, dict):
            errors.append(f"{where} missing 'hardware' object.")
        else:
            unknown_hw = set(hw) - _ALLOWED_HARDWARE_KEYS
            if unknown_hw:
                errors.append(f"{where}.hardware has unknown fields: {', '.join(sorted(unknown_hw))}.")
            fam = hw.get("processor_family_id", UNKNOWN)
            if fam not in PROCESSOR_FAMILIES:
                errors.append(f"{where}.hardware has unknown processor_family_id '{fam}'.")

        # Settings keys validation
        settings = ev.get("settings")
        if not isinstance(settings, dict):
            errors.append(f"{where}.settings must be an object.")
        else:
            for skey in settings:
                if skey not in CANONICAL_GAME_SETTINGS:
                    errors.append(f"{where}.settings contains non-canonical key '{skey}'.")

    # Pass 2: Validate games, mode consistency, and referential integrity
    games_by_id: Dict[str, dict] = {}
    for idx, g in enumerate(games_raw):
        where = f"games[{idx}]"
        if not isinstance(g, dict):
            errors.append(f"{where} must be an object.")
            continue
        unknown_g = set(g) - _ALLOWED_GAME_KEYS
        if unknown_g:
            errors.append(f"{where} has unknown fields: {', '.join(sorted(unknown_g))}.")

        gid = str(g.get("game_id") or "").strip()
        title = str(g.get("title") or "").strip()
        if not gid:
            errors.append(f"{where} missing 'game_id'.")
        elif gid in games_by_id:
            errors.append(f"Duplicate game_id '{gid}'.")
        else:
            games_by_id[gid] = g
        if not title:
            errors.append(f"{where} missing 'title'.")

        demand = g.get("demand_tier", UNKNOWN)
        if demand not in DEMAND_TIERS:
            errors.append(f"{where} has invalid demand_tier '{demand}'.")

        sup = g.get("supported_settings") or []
        unsup = g.get("unsupported_settings") or []
        for skey in sup:
            if skey not in CANONICAL_GAME_SETTINGS:
                errors.append(f"{where}.supported_settings contains non-canonical key '{skey}'.")
        for skey in unsup:
            if skey not in CANONICAL_GAME_SETTINGS:
                errors.append(f"{where}.unsupported_settings contains non-canonical key '{skey}'.")
        overlap = set(sup) & set(unsup)
        if overlap:
            errors.append(f"{where} has settings in both supported and unsupported: {', '.join(sorted(overlap))}.")

        sup_set = set(sup)
        unsup_set = set(unsup)

        modes = g.get("mode_profiles") or {}
        if not isinstance(modes, dict):
            errors.append(f"{where}.mode_profiles must be an object.")
            continue
        for m_name, mp in modes.items():
            if m_name not in OPTIMISATION_MODES:
                errors.append(f"{where}.mode_profiles has invalid mode '{m_name}'.")
                continue
            if not isinstance(mp, dict):
                errors.append(f"{where}.mode_profiles.{m_name} must be an object.")
                continue
            unknown_mp = set(mp) - _ALLOWED_MODE_PROFILE_KEYS
            if unknown_mp:
                errors.append(f"{where}.mode_profiles.{m_name} has unknown fields: {', '.join(sorted(unknown_mp))}.")

            # Referential integrity + mode consistency for evidence_ids
            for ev_id in mp.get("evidence_ids") or []:
                ev = evidence_by_id.get(ev_id)
                if ev is None:
                    errors.append(f"{where}.mode_profiles.{m_name} references missing evidence_id '{ev_id}'.")
                    continue
                if ev.get("game_id") != gid:
                    errors.append(
                        f"{where}.mode_profiles.{m_name} references '{ev_id}' belonging to game '{ev.get('game_id')}', not '{gid}'."
                    )
                if ev.get("mode") != m_name:
                    errors.append(
                        f"{where}.mode_profiles.{m_name} references '{ev_id}' with mode '{ev.get('mode')}', expected '{m_name}'."
                    )

            # Canonical & per-game supported setting key validation
            mp_settings = mp.get("settings") or {}
            if not isinstance(mp_settings, dict):
                errors.append(f"{where}.mode_profiles.{m_name}.settings must be an object.")
            else:
                for skey in mp_settings:
                    if skey not in CANONICAL_GAME_SETTINGS:
                        errors.append(f"{where}.mode_profiles.{m_name}.settings has non-canonical key '{skey}'.")
                    elif skey in unsup_set:
                        errors.append(f"{where}.mode_profiles.{m_name}.settings uses unsupported setting '{skey}'.")
                    elif sup_set and skey not in sup_set:
                        errors.append(
                            f"{where}.mode_profiles.{m_name}.settings uses '{skey}' not in game's supported_settings."
                        )

    # Pass 3: Verify every evidence record points to an existing game
    for idx, ev in enumerate(evidence_raw):
        if not isinstance(ev, dict):
            continue
        gid = str(ev.get("game_id") or "").strip()
        if gid not in games_by_id:
            errors.append(f"evidence[{idx}] ('{ev.get('evidence_id')}') references unknown game_id '{gid}'.")
            continue
        game_dict = games_by_id[gid]
        sup_set = set(game_dict.get("supported_settings") or [])
        unsup_set = set(game_dict.get("unsupported_settings") or [])
        for skey in (ev.get("settings") or {}):
            if skey in unsup_set:
                errors.append(f"evidence[{idx}] uses setting '{skey}' marked unsupported by '{gid}'.")
            elif sup_set and skey not in sup_set:
                errors.append(f"evidence[{idx}] uses setting '{skey}' not in '{gid}'.supported_settings.")

    return errors


# --------------------------------------------------------------------------
# Loader & query API
# --------------------------------------------------------------------------

def _build_kb_from_dict(data: dict) -> Tuple[List[GameCatalogEntry], List[EvidenceRecord]]:
    games: List[GameCatalogEntry] = []
    for g in data["games"]:
        modes: Dict[str, ModeProfileSeed] = {}
        for m_name, mp in (g.get("mode_profiles") or {}).items():
            modes[m_name] = ModeProfileSeed(
                mode=m_name,
                evidence_ids=tuple(mp.get("evidence_ids") or ()),
                settings={str(k): str(v) for k, v in (mp.get("settings") or {}).items()},
            )
        games.append(GameCatalogEntry(
            game_id=g["game_id"],
            title=g["title"],
            steam_appid=str(g.get("steam_appid") or ""),
            launcher_ids={str(k): str(v) for k, v in (g.get("launcher_ids") or {}).items()},
            executables=tuple(g.get("executables") or ()),
            known_versions=tuple(g.get("known_versions") or ()),
            engine=str(g.get("engine") or UNKNOWN),
            demand_tier=str(g.get("demand_tier") or UNKNOWN),
            supported_schemas=tuple(g.get("supported_schemas") or ()),
            supported_settings=tuple(g.get("supported_settings") or ()),
            unsupported_settings=tuple(g.get("unsupported_settings") or ()),
            mode_profiles=modes,
        ))

    evidence: List[EvidenceRecord] = []
    for ev in data["evidence"]:
        hw_raw = ev["hardware"]
        hw = HardwareApplicability(
            processor_family_id=str(hw_raw.get("processor_family_id") or UNKNOWN),
            device_model=str(hw_raw.get("device_model") or UNKNOWN),
            ram_gb=hw_raw.get("ram_gb"),
            configured_uma_mb=hw_raw.get("configured_uma_mb"),
            dedicated_vram_mb=hw_raw.get("dedicated_vram_mb"),
            display_resolution=hw_raw.get("display_resolution"),
            display_hz=hw_raw.get("display_hz"),
            battery_wh=hw_raw.get("battery_wh"),
            cooling_notes=hw_raw.get("cooling_notes"),
            power_limit_notes=hw_raw.get("power_limit_notes"),
        )
        evidence.append(EvidenceRecord(
            evidence_id=ev["evidence_id"],
            game_id=ev["game_id"],
            provenance=ev["provenance"],
            outcome=ev["outcome"],
            source_type=ev["source_type"],
            source=ev["source"],
            source_url=str(ev.get("source_url") or ""),
            recorded_at=str(ev.get("recorded_at") or ""),
            game_version=str(ev.get("game_version") or ""),
            mode=ev["mode"],
            hardware=hw,
            settings={str(k): str(v) for k, v in (ev.get("settings") or {}).items()},
            test_conditions=ev.get("test_conditions"),
            measured_results=ev.get("measured_results"),
            failure_reason=str(ev.get("failure_reason") or ""),
        ))
    return games, evidence


def load_kb_file(path: Path) -> Tuple[List[GameCatalogEntry], List[EvidenceRecord]]:
    """Load and strictly validate a single KB JSON file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KnowledgeBaseError(f"{Path(path).name}: {exc}") from exc
    errors = validate_kb_dict(data)
    if errors:
        raise KnowledgeBaseError("; ".join(errors))
    return _build_kb_from_dict(data)


def _merge_tuple(a: Tuple[str, ...], b: Tuple[str, ...]) -> Tuple[str, ...]:
    seen = set(a)
    out = list(a)
    for item in b:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _merge_catalog_entries(base: GameCatalogEntry, overlay: GameCatalogEntry) -> GameCatalogEntry:
    merged_modes: Dict[str, ModeProfileSeed] = dict(base.mode_profiles)
    for m_name, mp in overlay.mode_profiles.items():
        if m_name not in merged_modes:
            merged_modes[m_name] = mp
        else:
            prev = merged_modes[m_name]
            merged_settings = dict(prev.settings)
            merged_settings.update(mp.settings)
            merged_modes[m_name] = ModeProfileSeed(
                mode=m_name,
                evidence_ids=_merge_tuple(prev.evidence_ids, mp.evidence_ids),
                settings=merged_settings,
            )
    merged_unsup = _merge_tuple(base.unsupported_settings, overlay.unsupported_settings)
    unsup_set = set(merged_unsup)
    merged_sup = tuple(
        s for s in _merge_tuple(base.supported_settings, overlay.supported_settings) if s not in unsup_set
    )
    merged_launchers = dict(base.launcher_ids)
    merged_launchers.update(overlay.launcher_ids)
    return GameCatalogEntry(
        game_id=base.game_id,
        title=base.title if base.title and base.title != base.game_id else (overlay.title or base.title),
        steam_appid=base.steam_appid or overlay.steam_appid,
        launcher_ids=merged_launchers,
        executables=_merge_tuple(base.executables, overlay.executables),
        known_versions=_merge_tuple(base.known_versions, overlay.known_versions),
        engine=base.engine if base.engine != UNKNOWN else overlay.engine,
        demand_tier=base.demand_tier if base.demand_tier != UNKNOWN else overlay.demand_tier,
        supported_schemas=_merge_tuple(base.supported_schemas, overlay.supported_schemas),
        supported_settings=merged_sup,
        unsupported_settings=merged_unsup,
        mode_profiles=merged_modes,
    )


class KnowledgeBase:
    """In-memory index of validated offline game catalog & evidence records."""

    def __init__(
        self,
        games: Sequence[GameCatalogEntry] = (),
        evidence: Sequence[EvidenceRecord] = (),
    ) -> None:
        self.games: Dict[str, GameCatalogEntry] = {}
        for g in games:
            if g.game_id in self.games:
                self.games[g.game_id] = _merge_catalog_entries(self.games[g.game_id], g)
            else:
                self.games[g.game_id] = g
        self.evidence: Dict[str, EvidenceRecord] = {e.evidence_id: e for e in evidence}
        self._by_steam_appid: Dict[str, str] = {}
        self._by_title_key: Dict[str, str] = {}
        self._by_exe: Dict[str, str] = {}
        for g in self.games.values():
            if g.steam_appid:
                self._by_steam_appid[g.steam_appid] = g.game_id
            self._by_title_key[identity_key(g.title)] = g.game_id
            for exe in g.executables:
                leaf = exe.replace("\\", "/").rsplit("/", 1)[-1].lower()
                if leaf:
                    self._by_exe[leaf] = g.game_id

    @classmethod
    def load(
        cls,
        paths: Optional[Sequence[Path]] = None,
        *,
        include_local_verified: bool = False,
    ) -> "KnowledgeBase":
        """Load bundled KB (and optional user KB files) offline."""
        target_paths = list(paths) if paths is not None else [bundled_kb_path()]
        if include_local_verified:
            local_kb = data_subdir("kb") / "local_verified.json"
            if local_kb not in target_paths:
                target_paths.append(local_kb)
        all_games: List[GameCatalogEntry] = []
        all_evidence: List[EvidenceRecord] = []
        for p in target_paths:
            if Path(p).is_file():
                g, e = load_kb_file(Path(p))
                all_games.extend(g)
                all_evidence.extend(e)
        return cls(all_games, all_evidence)

    def find_for_entry(self, entry: GameEntry) -> Optional[GameCatalogEntry]:
        """Look up a catalog entry by Steam AppID, executable, or title."""
        if entry.launcher == "steam" and entry.launch_target:
            m = re.search(r"rungameid/(\d+)", entry.launch_target)
            if m and m.group(1) in self._by_steam_appid:
                return self.games[self._by_steam_appid[m.group(1)]]
        for proc in entry.process_names():
            gid = self._by_exe.get(proc.lower())
            if gid:
                return self.games[gid]
        tkey = identity_key(entry.name)
        if tkey in self._by_title_key:
            return self.games[self._by_title_key[tkey]]
        return None

    def evidence_for_game(self, game_id: str, *, mode: Optional[str] = None) -> List[EvidenceRecord]:
        out = [e for e in self.evidence.values() if e.game_id == game_id]
        if mode is not None:
            out = [e for e in out if e.mode == mode]
        return out


# --------------------------------------------------------------------------
# ROG Ally Life SourceGame -> EvidenceRecord bridge
# --------------------------------------------------------------------------

_ROG_MODE_MAP = {
    "battery": MODE_MAX_BATTERY,
    "balanced": MODE_BALANCED,
    "performance": MODE_MAX_PERFORMANCE,
}


def evidence_records_from_source_game(
    source_game,
    *,
    game_id: str = "",
) -> List[EvidenceRecord]:
    """Convert a ROG Ally Life ``SourceGame`` into G2 ``EvidenceRecord`` entries.

    Enforces G2 provenance rules:
    - Always classified as ``COMMUNITY_RECOMMENDED`` with ``outcome = "untested"``
      (never auto-promoted to BENCHMARK_BACKED or VERIFIED).
    - Preserves unknown device characteristics (RAM, UMA, battery, cooling,
      power limits) as ``None`` rather than assuming defaults.
    """
    resolved_game_id = game_id or f"slug:{identity_key(source_game.title)}"
    if source_game.device_family == "rog_ally_family":
        hw = HardwareApplicability(
            processor_family_id="amd_ryzen_z1_extreme",
            device_model="ROG Ally / ROG Ally X",
        )
    elif source_game.device_family == "rog_xbox_ally_family":
        hw = HardwareApplicability(
            processor_family_id=UNKNOWN,
            device_model="ROG Xbox Ally Family",
        )
    else:
        hw = HardwareApplicability()

    records: List[EvidenceRecord] = []
    for idx, profile in enumerate(source_game.profiles):
        max_tdp = getattr(profile, "max_tdp", None)
        if isinstance(max_tdp, int) and max_tdp > 0:
            if max_tdp <= 15:
                mode = MODE_MAX_BATTERY
            elif max_tdp >= 25:
                mode = MODE_MAX_PERFORMANCE
            else:
                mode = MODE_BALANCED
        else:
            low_name = str(getattr(profile, "name", "") or "").lower()
            if "battery" in low_name or "quiet" in low_name:
                mode = MODE_MAX_BATTERY
            elif "performance" in low_name or "turbo" in low_name:
                mode = MODE_MAX_PERFORMANCE
            else:
                mode = MODE_BALANCED
        settings: Dict[str, str] = {}
        for s in profile.settings:
            val = str(s.value or "").strip()
            if not val:
                continue
            key = str(s.canonical or "").strip().lower()
            if key in CANONICAL_GAME_SETTINGS:
                settings[key] = val

        ev_id = f"ral_{identity_key(source_game.title)}_{mode}_{idx}"
        records.append(EvidenceRecord(
            evidence_id=ev_id,
            game_id=resolved_game_id,
            provenance=PROVENANCE_COMMUNITY_RECOMMENDED,
            outcome=OUTCOME_UNTESTED,
            source_type=SOURCE_COMMUNITY_GUIDE,
            source="ROG Ally Life",
            source_url=source_game.source_url,
            recorded_at=(
                getattr(source_game, "last_updated", "")
                or getattr(source_game, "published_at", "")
                or ""
            ),
            game_version="",
            mode=mode,
            hardware=hw,
            settings=settings,
            test_conditions=None,
            measured_results=None,
        ))
    return records
