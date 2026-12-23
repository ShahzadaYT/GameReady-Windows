"""schemas.py — versioned multi-engine configuration schemas, codecs, and safe locators.

Connects concrete game configuration files (INI, JSON, XML, Valve KeyValues)
to G2's canonical settings vocabulary (:data:`travelready.optimiser.vocab.CANONICAL_GAME_SETTINGS`)
and :class:`travelready.optimiser.kb.GameCatalogEntry`.

Key invariants:
- Every mapping's ``canonical_setting`` must exist in ``CANONICAL_GAME_SETTINGS``.
- A filename match alone never authorises editing: a game's
  ``GameCatalogEntry.supported_schemas`` must explicitly list ``schema_id``
  before edits are permitted.
- ``verified`` vs ``provisional`` mapping status and ``read_only`` vs
  ``read_write`` capability are declared explicitly per mapping.
- Unknown or questionable keys (e.g. ``setting.r_texturefilteringquality``)
  remain unmapped rather than guessed.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from ..library import GameEntry, as_path
from .kb import GameCatalogEntry
from .safety import classify_path
from .vocab import CANONICAL_GAME_SETTINGS

# --------------------------------------------------------------------------
# Value codecs
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class ValueCodec:
    """Bidirectional translation between canonical G2 values and file values."""

    to_file: Dict[str, str] = field(default_factory=dict)
    to_canonical: Dict[str, str] = field(default_factory=dict)
    kind: str = "enum"  # "enum" | "int" | "float" | "bool" | "resolution_pair"
    min_val: Optional[float] = None
    max_val: Optional[float] = None

    def encode(self, canonical_value: str) -> Optional[str]:
        raw = str(canonical_value).strip()
        if not raw:
            return None
        low = raw.lower()
        if self.to_file:
            return self.to_file.get(low)
        if self.kind == "int":
            try:
                num = int(float(raw))
            except ValueError:
                return None
            if self.min_val is not None and num < self.min_val:
                return None
            if self.max_val is not None and num > self.max_val:
                return None
            return str(num)
        if self.kind == "float":
            try:
                num_f = float(raw)
            except ValueError:
                return None
            if self.min_val is not None and num_f < self.min_val:
                return None
            if self.max_val is not None and num_f > self.max_val:
                return None
            return str(num_f)
        return raw

    def decode(self, file_value: str) -> str:
        raw = str(file_value).strip()
        if self.to_canonical:
            return self.to_canonical.get(raw.lower(), raw)
        return raw


_UNREAL_QUALITY_CODEC = ValueCodec(
    to_file={
        "low": "0", "medium": "1", "high": "2", "epic": "3", "ultra": "3",
        "0": "0", "1": "1", "2": "2", "3": "3",
    },
    to_canonical={"0": "low", "1": "medium", "2": "high", "3": "ultra"},
    kind="enum",
)

_BOOL_TRUE_FALSE_CODEC = ValueCodec(
    to_file={"on": "True", "off": "False", "true": "True", "false": "False"},
    to_canonical={"true": "on", "false": "off", "1": "on", "0": "off"},
    kind="bool",
)

_BOOL_01_CODEC = ValueCodec(
    to_file={"on": "1", "off": "0", "true": "1", "false": "0", "1": "1", "0": "0"},
    to_canonical={"1": "on", "0": "off", "true": "on", "false": "off"},
    kind="bool",
)

_RES_PAIR_RE = re.compile(r"^\s*(\d{3,5})\s*[x\u00d7]\s*(\d{3,5})\s*$", re.IGNORECASE)


def split_resolution_pair(value: str) -> Optional[Tuple[str, str]]:
    """Split ``'1920x1080'`` -> ``('1920', '1080')`` or ``None`` if invalid."""
    m = _RES_PAIR_RE.match(str(value or ""))
    return (m.group(1), m.group(2)) if m else None


# --------------------------------------------------------------------------
# Schema & mapping records
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SchemaMappingRecord:
    """One canonical G2 setting mapped to 1 (or 2 for resolution) concrete keys."""

    canonical_setting: str
    config_key: str
    section: str = ""
    underlying_keys: Tuple[str, ...] = ()  # e.g. ("ResolutionSizeX", "ResolutionSizeY")
    codec: ValueCodec = field(default_factory=ValueCodec)
    read_write: str = "read_write"         # "read_write" | "read_only"
    mapping_status: str = "provisional"    # "verified" | "provisional"
    source: str = ""

    def __post_init__(self) -> None:
        if self.canonical_setting not in CANONICAL_GAME_SETTINGS:
            raise ValueError(
                f"SchemaMappingRecord references unknown canonical setting '{self.canonical_setting}'."
            )
        if self.read_write not in ("read_write", "read_only"):
            raise ValueError(f"Invalid read_write '{self.read_write}'.")
        if self.mapping_status not in ("verified", "provisional"):
            raise ValueError(f"Invalid mapping_status '{self.mapping_status}'.")

    @property
    def is_composite(self) -> bool:
        return len(self.underlying_keys) > 1


@dataclass(frozen=True)
class ConfigSchema:
    """Versioned configuration schema for one engine/file format."""

    schema_id: str
    schema_version: str
    name: str
    format_type: str  # "ini" | "json" | "xml" | "keyvalues"
    filename_patterns: Tuple[str, ...]
    mappings: Tuple[SchemaMappingRecord, ...]
    applicable_games: Tuple[str, ...] = ()

    def mapping_for(self, canonical_setting: str) -> Optional[SchemaMappingRecord]:
        for m in self.mappings:
            if m.canonical_setting == canonical_setting:
                return m
        return None


@dataclass(frozen=True)
class ConfigLocator:
    """Explicit, justified config file location template for a schema."""

    locator_id: str
    schema_id: str
    scope: str  # "user_profile" | "install_dir" | "known_dir"
    path_templates: Tuple[str, ...]
    launcher_scope: str = "any"


# --------------------------------------------------------------------------
# Built-in versioned schemas (all 4 formats)
# --------------------------------------------------------------------------

UNREAL_GUS_V1 = ConfigSchema(
    schema_id="unreal_gus_v1",
    schema_version="1",
    name="Unreal Engine GameUserSettings",
    format_type="ini",
    filename_patterns=("GameUserSettings.ini",),
    applicable_games=("Unreal Engine 4/5 titles",),
    mappings=(
        SchemaMappingRecord(
            canonical_setting="resolution",
            config_key="ResolutionSizeX,ResolutionSizeY",
            section="/Script/Engine.GameUserSettings",
            underlying_keys=("ResolutionSizeX", "ResolutionSizeY"),
            codec=ValueCodec(kind="resolution_pair"),
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine GameUserSettings.ini documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="display_mode",
            config_key="FullscreenMode",
            section="/Script/Engine.GameUserSettings",
            codec=ValueCodec(
                to_file={"fullscreen": "0", "borderless": "1", "windowed fullscreen": "1", "windowed": "2"},
                to_canonical={"0": "fullscreen", "1": "borderless", "2": "windowed"},
                kind="enum",
            ),
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine GameUserSettings.ini documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="frame_rate_limit",
            config_key="FrameRateLimit",
            section="/Script/Engine.GameUserSettings",
            codec=ValueCodec(kind="float", min_val=0, max_val=1000),
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine GameUserSettings.ini documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="vsync",
            config_key="bUseVSync",
            section="/Script/Engine.GameUserSettings",
            codec=_BOOL_TRUE_FALSE_CODEC,
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine GameUserSettings.ini documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="texture_quality",
            config_key="sg.TextureQuality",
            section="ScalabilityGroups",
            codec=_UNREAL_QUALITY_CODEC,
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine ScalabilityGroups documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="shadow_quality",
            config_key="sg.ShadowQuality",
            section="ScalabilityGroups",
            codec=_UNREAL_QUALITY_CODEC,
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine ScalabilityGroups documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="effects_quality",
            config_key="sg.EffectsQuality",
            section="ScalabilityGroups",
            codec=_UNREAL_QUALITY_CODEC,
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine ScalabilityGroups documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="anti_aliasing",
            config_key="sg.AntiAliasingQuality",
            section="ScalabilityGroups",
            codec=_UNREAL_QUALITY_CODEC,
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine ScalabilityGroups documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="view_distance",
            config_key="sg.ViewDistanceQuality",
            section="ScalabilityGroups",
            codec=_UNREAL_QUALITY_CODEC,
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine ScalabilityGroups documentation & TravelReady test fixtures",
        ),
        SchemaMappingRecord(
            canonical_setting="post_processing",
            config_key="sg.PostProcessQuality",
            section="ScalabilityGroups",
            codec=_UNREAL_QUALITY_CODEC,
            read_write="read_write",
            mapping_status="verified",
            source="Unreal Engine ScalabilityGroups documentation & TravelReady test fixtures",
        ),
    ),
)

REDENGINE4_USERSETTINGS_JSON_V1 = ConfigSchema(
    schema_id="redengine4_usersettings_json_v1",
    schema_version="1",
    name="REDengine 4 UserSettings JSON",
    format_type="json",
    filename_patterns=("UserSettings.json",),
    applicable_games=("steam:1091500",),
    mappings=(
        SchemaMappingRecord(
            canonical_setting="vsync",
            config_key="video.vsync",
            codec=_BOOL_TRUE_FALSE_CODEC,
            read_write="read_only",
            mapping_status="provisional",
            source="REDengine 4 UserSettings.json community reference (pending live file verification)",
        ),
        SchemaMappingRecord(
            canonical_setting="frame_rate_limit",
            config_key="video.maximum_fps",
            codec=ValueCodec(kind="int", min_val=0, max_val=500),
            read_write="read_only",
            mapping_status="provisional",
            source="REDengine 4 UserSettings.json community reference (pending live file verification)",
        ),
        SchemaMappingRecord(
            canonical_setting="texture_quality",
            config_key="graphics.texture_quality",
            codec=ValueCodec(
                to_file={"low": "Low", "medium": "Medium", "high": "High"},
                to_canonical={"low": "low", "medium": "medium", "high": "high"},
                kind="enum",
            ),
            read_write="read_only",
            mapping_status="provisional",
            source="REDengine 4 UserSettings.json community reference (pending live file verification)",
        ),
    ),
)

SOURCE2_VIDEO_KV_V1 = ConfigSchema(
    schema_id="source2_video_kv_v1",
    schema_version="1",
    name="Valve Source / Source 2 Video KeyValues",
    format_type="keyvalues",
    filename_patterns=("cs2_video.txt", "video.txt"),
    applicable_games=("Counter-Strike 2 / Source 2 titles",),
    mappings=(
        SchemaMappingRecord(
            canonical_setting="resolution",
            config_key="setting.defaultres,setting.defaultresheight",
            section="video.cfg",
            underlying_keys=("setting.defaultres", "setting.defaultresheight"),
            codec=ValueCodec(kind="resolution_pair"),
            read_write="read_only",
            mapping_status="provisional",
            source="Valve Source/CS2 video.txt KeyValues structure",
        ),
        SchemaMappingRecord(
            canonical_setting="vsync",
            config_key="setting.mat_vsync",
            section="video.cfg",
            codec=_BOOL_01_CODEC,
            read_write="read_only",
            mapping_status="provisional",
            source="Valve Source/CS2 video.txt KeyValues structure",
        ),
        SchemaMappingRecord(
            canonical_setting="shadow_quality",
            config_key="setting.csm_quality_level",
            section="video.cfg",
            codec=ValueCodec(
                to_file={"low": "0", "medium": "1", "high": "2", "ultra": "3"},
                to_canonical={"0": "low", "1": "medium", "2": "high", "3": "ultra"},
                kind="enum",
            ),
            read_write="read_only",
            mapping_status="provisional",
            source="Valve CS2 KeyValues documentation (note: r_texturefilteringquality is intentionally unmapped)",
        ),
    ),
)

RAGE_SETTINGS_XML_V1 = ConfigSchema(
    schema_id="rage_settings_xml_v1",
    schema_version="1",
    name="RAGE Engine settings.xml",
    format_type="xml",
    filename_patterns=("settings.xml",),
    applicable_games=("Grand Theft Auto V / Red Dead Redemption 2",),
    mappings=(
        SchemaMappingRecord(
            canonical_setting="resolution",
            config_key="video/ScreenWidth/@value,video/ScreenHeight/@value",
            underlying_keys=("video/ScreenWidth/@value", "video/ScreenHeight/@value"),
            codec=ValueCodec(kind="resolution_pair"),
            read_write="read_only",
            mapping_status="provisional",
            source="RAGE settings.xml community reference (pending live file verification)",
        ),
        SchemaMappingRecord(
            canonical_setting="vsync",
            config_key="video/VSync/@value",
            codec=_BOOL_01_CODEC,
            read_write="read_only",
            mapping_status="provisional",
            source="RAGE settings.xml community reference (pending live file verification)",
        ),
        SchemaMappingRecord(
            canonical_setting="shadow_quality",
            config_key="video/ShadowQuality/@value",
            codec=ValueCodec(
                to_file={"low": "0", "medium": "1", "high": "2", "ultra": "3"},
                to_canonical={"0": "low", "1": "medium", "2": "high", "3": "ultra"},
                kind="enum",
            ),
            read_write="read_only",
            mapping_status="provisional",
            source="RAGE settings.xml community reference (pending live file verification)",
        ),
    ),
)

RE_ENGINE_CONFIG_INI_V1 = ConfigSchema(
    schema_id="re_engine_config_ini_v1",
    schema_version="1",
    name="RE Engine config.ini",
    format_type="ini",
    filename_patterns=("config.ini", "re_config.ini"),
    applicable_games=("Resident Evil / Monster Hunter / Dragon's Dogma 2",),
    mappings=(
        SchemaMappingRecord(
            canonical_setting="resolution",
            config_key="Resolution",
            section="Render",
            codec=ValueCodec(kind="passthrough"),
            read_write="read_only",
            mapping_status="provisional",
            source="RE Engine config.ini reference (provisional inspection)",
        ),
        SchemaMappingRecord(
            canonical_setting="vsync",
            config_key="VSync",
            section="Render",
            codec=_BOOL_01_CODEC,
            read_write="read_only",
            mapping_status="provisional",
            source="RE Engine config.ini reference (provisional inspection)",
        ),
        SchemaMappingRecord(
            canonical_setting="frame_rate_limit",
            config_key="FrameRate",
            section="Render",
            codec=ValueCodec(kind="passthrough"),
            read_write="read_only",
            mapping_status="provisional",
            source="RE Engine config.ini reference (provisional inspection)",
        ),
    ),
)

FROSTBITE_PROFSAVE_V1 = ConfigSchema(
    schema_id="frostbite_profsave_v1",
    schema_version="1",
    name="Frostbite PROFSAVE_profile",
    format_type="ini",
    filename_patterns=("PROFSAVE_profile", "PROFSAVE_profile_synced"),
    applicable_games=("Battlefield / EA Sports / Star Wars",),
    mappings=(
        SchemaMappingRecord(
            canonical_setting="resolution",
            config_key="GstRender.ResolutionWidth,GstRender.ResolutionHeight",
            underlying_keys=("GstRender.ResolutionWidth", "GstRender.ResolutionHeight"),
            codec=ValueCodec(kind="resolution_pair"),
            read_write="read_only",
            mapping_status="provisional",
            source="Frostbite PROFSAVE_profile reference (provisional inspection)",
        ),
        SchemaMappingRecord(
            canonical_setting="shadow_quality",
            config_key="GstRender.ShadowQuality",
            codec=ValueCodec(
                to_file={"low": "0", "medium": "1", "high": "2", "ultra": "3"},
                to_canonical={"0": "low", "1": "medium", "2": "high", "3": "ultra"},
                kind="enum",
            ),
            read_write="read_only",
            mapping_status="provisional",
            source="Frostbite PROFSAVE_profile reference (provisional inspection)",
        ),
        SchemaMappingRecord(
            canonical_setting="texture_quality",
            config_key="GstRender.TextureQuality",
            codec=ValueCodec(
                to_file={"low": "0", "medium": "1", "high": "2", "ultra": "3"},
                to_canonical={"0": "low", "1": "medium", "2": "high", "3": "ultra"},
                kind="enum",
            ),
            read_write="read_only",
            mapping_status="provisional",
            source="Frostbite PROFSAVE_profile reference (provisional inspection)",
        ),
    ),
)

SCHEMA_REGISTRY: Dict[str, ConfigSchema] = {
    s.schema_id: s
    for s in (
        UNREAL_GUS_V1,
        REDENGINE4_USERSETTINGS_JSON_V1,
        SOURCE2_VIDEO_KV_V1,
        RAGE_SETTINGS_XML_V1,
        RE_ENGINE_CONFIG_INI_V1,
        FROSTBITE_PROFSAVE_V1,
    )
}

LOCATOR_REGISTRY: Tuple[ConfigLocator, ...] = (
    ConfigLocator(
        locator_id="unreal_install_gus",
        schema_id="unreal_gus_v1",
        scope="install_dir",
        path_templates=(
            r"<install_dir>\Saved\Config\WindowsNoEditor\GameUserSettings.ini",
            r"<install_dir>\Saved\Config\Windows\GameUserSettings.ini",
            r"<install_dir>\Saved\Config\WinGDK\GameUserSettings.ini",
        ),
    ),
    ConfigLocator(
        locator_id="redengine4_cp2077_localappdata",
        schema_id="redengine4_usersettings_json_v1",
        scope="user_profile",
        path_templates=(
            r"%LOCALAPPDATA%\CD Projekt Red\Cyberpunk 2077\UserSettings.json",
        ),
    ),
)


# --------------------------------------------------------------------------
# Explicit schema authorisation & safe locator resolution
# --------------------------------------------------------------------------

def candidate_schemas_for_filename(path: str) -> List[ConfigSchema]:
    """Return schemas whose filename pattern matches ``path`` (inspection candidate only)."""
    leaf = os.path.basename(str(path).replace("\\", "/")).lower()
    return [s for s in SCHEMA_REGISTRY.values()
            if any(pat.lower() == leaf for pat in s.filename_patterns)]


def resolve_authoritative_schema(
    path: str,
    catalog_entry: Optional[GameCatalogEntry],
) -> Tuple[Optional[ConfigSchema], Optional[ConfigSchema]]:
    """Return ``(authoritative_schema, candidate_schema)`` for ``path``.

    A filename match alone NEVER authorises editing: ``authoritative_schema``
    is returned ONLY when ``catalog_entry`` explicitly lists the schema in
    ``catalog_entry.supported_schemas``. Otherwise ``authoritative_schema`` is
    ``None`` (fail closed) and ``candidate_schema`` may be shown read-only.
    """
    candidates = candidate_schemas_for_filename(path)
    if not candidates:
        return None, None
    if catalog_entry is None or not catalog_entry.supported_schemas:
        return None, candidates[0]
    for cand in candidates:
        if cand.schema_id in catalog_entry.supported_schemas:
            return cand, cand
    return None, candidates[0]


_ENV_VAR_RE = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")


def expand_locator_template(
    template: str,
    *,
    install_dir: str = "",
    env: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Expand an explicit locator template safely.

    Returns ``None`` if any required variable is missing, if ``..`` traversal
    is present, or if ``classify_path`` blocks the resolved target.
    """
    if not template or ".." in template.replace("\\", "/").split("/"):
        return None

    env_map = env if env is not None else os.environ
    resolved = template
    if "<install_dir>" in resolved:
        if not install_dir or not install_dir.strip():
            return None
        resolved = resolved.replace("<install_dir>", install_dir.rstrip("\\/"))

    missing = False

    def _sub(match: re.Match) -> str:
        nonlocal missing
        val = str(env_map.get(match.group(1)) or "").strip()
        if not val:
            missing = True
            return ""
        return val.rstrip("\\/")

    resolved = _ENV_VAR_RE.sub(_sub, resolved)
    if missing or not resolved:
        return None

    verdict = classify_path(resolved, must_exist=False)
    if verdict.blocked:
        return None
    return str(as_path(resolved))


def resolve_locators(
    entry: GameEntry,
    catalog_entry: Optional[GameCatalogEntry],
    *,
    env: Optional[Mapping[str, str]] = None,
) -> List[Tuple[ConfigSchema, str]]:
    """Resolve explicit config paths for ``catalog_entry.supported_schemas`` only."""
    if catalog_entry is None or not catalog_entry.supported_schemas:
        return []
    install_dir = entry.install_dir or entry.working_dir or ""
    out: List[Tuple[ConfigSchema, str]] = []
    seen = set()
    for loc in LOCATOR_REGISTRY:
        if loc.schema_id not in catalog_entry.supported_schemas:
            continue
        schema = SCHEMA_REGISTRY.get(loc.schema_id)
        if schema is None:
            continue
        for tmpl in loc.path_templates:
            expanded = expand_locator_template(tmpl, install_dir=install_dir, env=env)
            if expanded and expanded.lower() not in seen:
                seen.add(expanded.lower())
                out.append((schema, expanded))
    return out
