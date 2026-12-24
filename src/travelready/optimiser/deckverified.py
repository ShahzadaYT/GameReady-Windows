"""Deck Verified helpers: fetching, reading a report's text, and the Steam ID lookup.

Used by :mod:`.catalog`. Everything fetched is cached under ``source_cache``.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import __version__, apppaths


_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)


_TAG_RE = re.compile(r"<[^>]+>")


_RES_RE = re.compile(r"\b(\d{3,4}\s*[x×]\s*\d{3,4})\b", re.IGNORECASE)


_KV_RE = re.compile(r"^\s*([A-Za-z0-9 /._\-()]{2,48}?)\s*[:=]\s*(.+?)\s*$")


_INT_RE = re.compile(r"(\d+)")


# Map common free-text setting keys to TravelReady canonical keys where exact
_KEY_ALIASES: Dict[str, str] = {
    "resolution": "resolution",
    "display resolution": "resolution",
    "window mode": "display_mode",
    "display mode": "display_mode",
    "fullscreen": "display_mode",
    "vsync": "vsync",
    "v-sync": "vsync",
    "fps limit": "frame_rate_limit",
    "max fps": "frame_rate_limit",
    "maximum fps": "frame_rate_limit",
    "frame rate limit": "frame_rate_limit",
    "texture quality": "texture_quality",
    "textures": "texture_quality",
    "shadow quality": "shadow_quality",
    "shadows": "shadow_quality",
    "reflection quality": "reflection_quality",
    "reflections": "reflection_quality",
    "ambient occlusion": "ambient_occlusion",
    "anti-aliasing": "anti_aliasing",
    "antialiasing": "anti_aliasing",
    "volumetric fog": "volumetric_effects",
    "volumetric clouds": "volumetric_effects",
    "volumetrics": "volumetric_effects",
    "motion blur": "motion_blur",
    "frame generation": "frame_generation",
    "fsr": "fsr_mode",
    "amd fsr": "fsr_mode",
    "upscaling": "upscaling_mode",
    "maximum frame rate": "frame_rate_limit",
    "screen space reflections quality": "reflection_quality",
    "volumetric fog resolution": "volumetric_effects",
    "volumetric cloud quality": "volumetric_effects",
}


_TRADEMARK_RE = re.compile(r"[™®©]")


def source_cache_dir() -> Path:
    d = apppaths.data_dir() / "source_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_json_fetcher(url: str, timeout: float = 6.0) -> Any:
    """Fetch JSON over HTTPS using stdlib urllib with a descriptive User-Agent."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"TravelReady/{__version__} (Windows Handheld Optimiser)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def _strip_html_lines(fragment: str) -> List[str]:
    text = _BR_RE.sub("\n", str(fragment or ""))
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    return [line.strip() for line in text.splitlines() if line.strip()]


def _parse_kv_settings(lines: List[str]) -> Tuple[Dict[str, str], str]:
    """Extract canonical/named settings and optional resolution from text lines."""
    settings: Dict[str, str] = {}
    resolution = ""
    for line in lines:
        # Deck Verified writes markdown: "- **VSYNC:** Off".
        line = re.sub(r"^\s*[-*]\s+", "", line).replace("**", "")
        res_m = _RES_RE.search(line)
        if res_m and not resolution:
            resolution = res_m.group(1).lower().replace("×", "x").replace(" ", "")
        m = _KV_RE.match(line)
        if not m:
            continue
        raw_k, raw_v = m.group(1).strip(), m.group(2).strip()
        canon = _KEY_ALIASES.get(raw_k.lower(), raw_k)
        if raw_v:
            settings[canon] = raw_v
    return settings, resolution


def _parse_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    m = _INT_RE.search(str(value))
    return int(m.group(1)) if m else None


def normalize_game_title(title: str) -> str:
    """Lowercase, strip trademarks and punctuation, collapse whitespace."""
    cleaned = _TRADEMARK_RE.sub("", str(title or ""))
    cleaned = re.sub(r"['’`]", "", cleaned)
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def lookup_steam_appid(title: str, fetcher: Callable[[str, float], Optional[dict]]) -> str:
    """The Steam Store's ID for the game with exactly this title, or ``''``.

    Case, punctuation and trademark signs are ignored; a sequel or an edition
    with a different name is a different game.
    """
    if not title:
        return ""
    encoded = urllib.parse.quote_plus(title)
    url = f"https://store.steampowered.com/api/storesearch/?term={encoded}&l=english&cc=US"
    try:
        data = fetcher(url, 4.0)
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    wanted = normalize_game_title(title).replace(" ", "")
    for item in data.get("items") or []:
        found = str(item.get("id") or "")
        if found.isdigit() and normalize_game_title(str(item.get("name") or "")).replace(" ", "") == wanted:
            return found
    return ""
