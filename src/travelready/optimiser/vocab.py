"""vocab.py — single source of truth for TravelReady's canonical game settings vocabulary.

Every game-level setting recognised by TravelReady is defined here once with
its stable identifier, value type, optional unit, allowed values (where
enumerated), and description.

``travelready.optimiser.model.KNOWN_GAME_SETTINGS`` is derived directly from
:data:`CANONICAL_GAME_SETTINGS` so there are never two competing definitions of
the same setting. Hardware/device-level settings remain separate in
``model.KNOWN_DEVICE_SETTINGS``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple


@dataclass(frozen=True)
class CanonicalSettingSpec:
    """Definition of one canonical in-game graphics or display setting."""

    key: str
    label: str
    value_type: str  # "enum" | "integer" | "float" | "boolean" | "resolution_pair" | "string"
    description: str
    unit: Optional[str] = None
    allowed_values: Tuple[str, ...] = ()
    category: str = "game"


_SPECS: Tuple[CanonicalSettingSpec, ...] = (
    # --- Original 19 KNOWN_GAME_SETTINGS (preserved in exact order) ---------
    CanonicalSettingSpec(
        key="resolution",
        label="Resolution",
        value_type="resolution_pair",
        unit="px",
        description="Output or render display resolution expressed as WIDTHxHEIGHT.",
    ),
    CanonicalSettingSpec(
        key="resolution_width",
        label="Resolution Width",
        value_type="integer",
        unit="px",
        description="Horizontal pixel count of the game's display resolution.",
    ),
    CanonicalSettingSpec(
        key="resolution_height",
        label="Resolution Height",
        value_type="integer",
        unit="px",
        description="Vertical pixel count of the game's display resolution.",
    ),
    CanonicalSettingSpec(
        key="display_mode",
        label="Display Mode",
        value_type="enum",
        allowed_values=("fullscreen", "borderless", "windowed"),
        unit=None,
        description="Window presentation mode (exclusive fullscreen, borderless window, or windowed).",
    ),
    CanonicalSettingSpec(
        key="graphics_quality",
        label="Graphics Preset",
        value_type="enum",
        allowed_values=("low", "medium", "high", "ultra", "custom", "steam_deck"),
        unit=None,
        description="Overall in-game graphics quality preset.",
    ),
    CanonicalSettingSpec(
        key="texture_quality",
        label="Texture Quality",
        value_type="enum",
        allowed_values=("low", "medium", "high", "ultra"),
        unit=None,
        description="Resolution and filtering detail of surface textures (primarily VRAM/memory bound).",
    ),
    CanonicalSettingSpec(
        key="shadow_quality",
        label="Shadow Quality",
        value_type="enum",
        allowed_values=("off", "low", "medium", "high", "ultra"),
        unit=None,
        description="Shadow map resolution, cascade count, and filtering quality.",
    ),
    CanonicalSettingSpec(
        key="effects_quality",
        label="Effects Quality",
        value_type="enum",
        allowed_values=("low", "medium", "high", "ultra"),
        unit=None,
        description="Particle, explosion, and shader effect complexity.",
    ),
    CanonicalSettingSpec(
        key="anti_aliasing",
        label="Anti-Aliasing",
        value_type="enum",
        allowed_values=("off", "fxaa", "smaa", "taa", "tsr", "msaa_2x", "msaa_4x", "low", "medium", "high"),
        unit=None,
        description="Edge-smoothing technique used to reduce aliasing and shimmer.",
    ),
    CanonicalSettingSpec(
        key="upscaling_mode",
        label="Upscaling Mode",
        value_type="enum",
        allowed_values=("off", "fsr", "xess", "dlss", "tsr", "quality", "balanced", "performance", "ultra_performance"),
        unit=None,
        description="Spatial or temporal upscaling method and/or quality tier.",
    ),
    CanonicalSettingSpec(
        key="fsr_mode",
        label="AMD FSR Mode",
        value_type="enum",
        allowed_values=("off", "ultra_quality", "quality", "balanced", "performance", "ultra_performance"),
        unit=None,
        description="AMD FidelityFX Super Resolution quality preset.",
    ),
    CanonicalSettingSpec(
        key="fsr_sharpness",
        label="FSR Sharpness",
        value_type="float",
        unit="%",
        description="Sharpening intensity applied alongside AMD FSR upscaling.",
    ),
    CanonicalSettingSpec(
        key="frame_rate_limit",
        label="FPS Cap",
        value_type="integer",
        unit="fps",
        description="Maximum frame rate target enforced by the game's built-in limiter (0 or uncapped when disabled).",
    ),
    CanonicalSettingSpec(
        key="vsync",
        label="V-Sync",
        value_type="boolean",
        allowed_values=("on", "off", "true", "false"),
        unit=None,
        description="Synchronizes frame presentation with display refresh intervals.",
    ),
    CanonicalSettingSpec(
        key="view_distance",
        label="View Distance",
        value_type="enum",
        allowed_values=("low", "medium", "high", "ultra"),
        unit=None,
        description="Draw distance and level-of-detail (LOD) culling range.",
    ),
    CanonicalSettingSpec(
        key="post_processing",
        label="Post Processing",
        value_type="enum",
        allowed_values=("off", "low", "medium", "high", "ultra"),
        unit=None,
        description="Post-frame shader passes such as bloom, depth of field, and color grading.",
    ),
    CanonicalSettingSpec(
        key="motion_blur",
        label="Motion Blur",
        value_type="boolean",
        allowed_values=("on", "off", "low", "medium", "high", "true", "false"),
        unit=None,
        description="Camera or per-object motion blur effect.",
    ),
    CanonicalSettingSpec(
        key="ambient_occlusion",
        label="Ambient Occlusion",
        value_type="enum",
        allowed_values=("off", "ssao", "hbao", "rtao", "low", "medium", "high"),
        unit=None,
        description="Contact and crevice shading approximation (e.g. SSAO, HBAO).",
    ),
    CanonicalSettingSpec(
        key="reflection_quality",
        label="Reflection Quality",
        value_type="enum",
        allowed_values=("off", "low", "medium", "high", "ultra"),
        unit=None,
        description="Screen-space or planar reflection resolution and sampling quality.",
    ),
    # --- G2 canonical additions --------------------------------------------
    CanonicalSettingSpec(
        key="render_scale",
        label="Render Scale",
        value_type="integer",
        unit="%",
        description="Internal rendering resolution percentage relative to output resolution.",
    ),
    CanonicalSettingSpec(
        key="frame_generation",
        label="Frame Generation",
        value_type="enum",
        allowed_values=("off", "on", "fsr3", "dlss", "xess"),
        unit=None,
        description="In-game frame interpolation / frame generation toggle or backend.",
    ),
    CanonicalSettingSpec(
        key="volumetric_effects",
        label="Volumetric Effects",
        value_type="enum",
        allowed_values=("off", "low", "medium", "high", "ultra"),
        unit=None,
        description="Volumetric fog, clouds, and lighting quality.",
    ),
    CanonicalSettingSpec(
        key="bloom",
        label="Bloom",
        value_type="boolean",
        allowed_values=("on", "off"),
        description="Glow around bright light.",
    ),
    CanonicalSettingSpec(
        key="depth_of_field",
        label="Depth of Field",
        value_type="boolean",
        allowed_values=("on", "off"),
        description="Blur of what the camera is not focused on.",
    ),
    CanonicalSettingSpec(
        key="screen_space_reflections",
        label="Screen Space Reflections",
        value_type="boolean",
        allowed_values=("on", "off"),
        description="Reflections of what is on screen.",
    ),
)

CANONICAL_GAME_SETTINGS: Dict[str, CanonicalSettingSpec] = {
    spec.key: spec for spec in _SPECS
}
