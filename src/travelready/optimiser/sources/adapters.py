"""Independent source adapters for multi-source optimisation discovery.

Each adapter is read-only, bounded by a timeout, supports injectable HTTP
fetchers for offline testing, and fails gracefully so one unavailable source
never blocks discovery.
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ...preferences import rogallylife_sync_allowed, rogallylife_sync_hint
from ..kb import MODE_BALANCED, MODE_MAX_BATTERY, MODE_MAX_PERFORMANCE
from ..rogallylife import bridge as ral_bridge
from .identity_resolver import ResolvedGameIdentity, titles_match_strict
from .models import (
    HIERARCHY_COMMUNITY_HANDHELD,
    HIERARCHY_GAME_PC,
    HIERARCHY_VERIFIED_DEVICE,
    DiscoveredProfile,
    SourceCheckStatus,
)

JsonFetcher = Callable[[str, float], Any]

_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_KV_RE = re.compile(r"^\s*([A-Za-z0-9 /._\-()]{2,48}?)\s*[:=]\s*(.+?)\s*$")
_RES_RE = re.compile(r"\b(\d{3,4}\s*[x×]\s*\d{3,4})\b", re.IGNORECASE)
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


def default_json_fetcher(url: str, timeout: float = 6.0) -> Any:
    """Fetch JSON over HTTPS using stdlib urllib with a descriptive User-Agent."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "TravelReady/0.6 (Windows Handheld Optimiser)",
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


def _infer_mode_hint(tdp_watts: Optional[int], target_fps: Optional[int], label: str = "") -> str:
    low = label.lower()
    if "battery" in low or "power saver" in low:
        return MODE_MAX_BATTERY
    if "performance" in low or "turbo" in low:
        return MODE_MAX_PERFORMANCE
    if tdp_watts is not None:
        if tdp_watts <= 13:
            return MODE_MAX_BATTERY
        if tdp_watts >= 24:
            return MODE_MAX_PERFORMANCE
    if target_fps is not None:
        if target_fps <= 35:
            return MODE_MAX_BATTERY
        if target_fps >= 60:
            return MODE_MAX_PERFORMANCE
    return MODE_BALANCED


class SourceAdapter:
    """Base interface for all optimisation discovery adapters."""

    source_id: str = ""
    source_name: str = ""

    def __init__(self, fetcher: Optional[JsonFetcher] = None, timeout: float = 6.0) -> None:
        self.fetcher = fetcher or default_json_fetcher
        self.timeout = timeout

    def discover(
        self,
        identity: ResolvedGameIdentity,
        *,
        device_family: str = "",
        online: bool = True,
    ) -> Tuple[List[DiscoveredProfile], SourceCheckStatus]:
        raise NotImplementedError


class RogAllyLifeAdapter(SourceAdapter):
    """Reads local ROG Ally Life cache and optionally queries live WordPress API."""

    source_id = "rogallylife"
    source_name = "ROG Ally Life"

    def __init__(
        self,
        resolver: Optional[ral_bridge.SourceResolver] = None,
        fetcher: Optional[JsonFetcher] = None,
        timeout: float = 5.0,
    ) -> None:
        super().__init__(fetcher=fetcher, timeout=timeout)
        self._resolver = resolver

    def discover(
        self,
        identity: ResolvedGameIdentity,
        *,
        device_family: str = "",
        online: bool = True,
    ) -> Tuple[List[DiscoveredProfile], SourceCheckStatus]:
        t0 = time.monotonic()
        profiles: List[DiscoveredProfile] = []
        is_ally = "rog_ally" in (device_family or "").lower()
        tier = HIERARCHY_VERIFIED_DEVICE if is_ally else HIERARCHY_COMMUNITY_HANDHELD

        # 1. Local synced cache
        if self._resolver is not None:
            try:
                match = self._resolver.find(identity.canonical_title)
                if match is not None and match.game is not None:
                    game = match.game
                    for p in getattr(game, "profiles", ()) or ():
                        tdp = max(p.tdp_watts) if getattr(p, "tdp_watts", None) else None
                        hw: Dict[str, str] = {}
                        if tdp:
                            hw["tdp_watts"] = f"{tdp}W"
                        if getattr(p, "vram_gb", None):
                            hw["vram_gb"] = f"{p.vram_gb}GB"
                        in_game = {
                            s.key: str(s.value)
                            for s in (getattr(p, "settings", ()) or ())
                            if getattr(s, "key", "")
                        }
                        profiles.append(
                            DiscoveredProfile(
                                source_id=self.source_id,
                                source_name=self.source_name,
                                source_url=getattr(game, "url", "") or "https://rogallylife.com/",
                                hierarchy_tier=tier,
                                confidence="high" if is_ally else "medium",
                                matched_title=getattr(game, "title", identity.canonical_title),
                                device_label=getattr(game, "device", "ROG Ally / Ally X") or "ROG Ally",
                                profile_label=getattr(p, "label", "") or "Published Profile",
                                mode_hint=_infer_mode_hint(tdp, None, getattr(p, "label", "")),
                                tdp_watts=tdp,
                                resolution=getattr(p, "resolution", "") or "",
                                vram_gb=getattr(p, "vram_gb", None),
                                in_game_settings=in_game,
                                hardware_settings=hw,
                                last_verified=getattr(game, "last_updated", "") or "",
                            )
                        )
            except Exception:
                pass

        if profiles:
            ms = int((time.monotonic() - t0) * 1000)
            return profiles, SourceCheckStatus(
                self.source_id, self.source_name, "cached", len(profiles), ms,
                f"Matched {len(profiles)} profile(s) in local ROG Ally Life cache.",
            )

        if not online:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, ms,
                "Offline mode and no local ROG Ally Life cache match.",
            )

        # 2. Live WP search fallback (gracefully handles Cloudflare 403). A real
        # request is a download from the site, so it needs the recorded permission.
        if self.fetcher is default_json_fetcher and not rogallylife_sync_allowed():
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, ms,
                rogallylife_sync_hint(),
            )

        q = urllib.parse.quote_plus(identity.base_title or identity.canonical_title)
        url = f"https://rogallylife.com/wp-json/wp/v2/posts?search={q}&per_page=5"
        try:
            data = self.fetcher(url, self.timeout)
            if isinstance(data, list):
                for post in data:
                    title = html.unescape(str((post.get("title") or {}).get("rendered") or ""))
                    link = str(post.get("link") or "")
                    if not title or not titles_match_strict(identity.base_title, title.split("ROG Ally")[0]):
                        continue
                    lines = _strip_html_lines((post.get("content") or {}).get("rendered") or "")
                    in_game, res = _parse_kv_settings(lines)
                    profiles.append(
                        DiscoveredProfile(
                            source_id=self.source_id,
                            source_name=self.source_name,
                            source_url=link,
                            hierarchy_tier=tier,
                            confidence="medium",
                            matched_title=title,
                            device_label="ROG Ally / Ally X",
                            profile_label="ROG Ally Life Guide",
                            resolution=res,
                            in_game_settings=in_game,
                            last_verified=str(post.get("modified_gmt") or ""),
                        )
                    )
        except urllib.error.HTTPError as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "unavailable", 0, ms,
                f"HTTP {exc.code} from rogallylife.com (bot protection or unavailable).",
            )
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "unavailable", 0, ms,
                f"Could not reach rogallylife.com: {exc}",
            )

        ms = int((time.monotonic() - t0) * 1000)
        status = "found" if profiles else "no_match"
        msg = f"Found {len(profiles)} profile(s)." if profiles else "No matching ROG Ally Life profile found."
        return profiles, SourceCheckStatus(self.source_id, self.source_name, status, len(profiles), ms, msg)


class DeckVerifiedAdapter(SourceAdapter):
    """Queries DeckSettings / Deck Verified Games public API by Steam AppID."""

    source_id = "deckverified"
    source_name = "Deck Verified / DeckSettings"

    def discover(
        self,
        identity: ResolvedGameIdentity,
        *,
        device_family: str = "",
        online: bool = True,
    ) -> Tuple[List[DiscoveredProfile], SourceCheckStatus]:
        t0 = time.monotonic()
        if not online:
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, 0, "Offline mode."
            )
        if not identity.steam_appid:
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, 0,
                "Requires Steam AppID for exact Deck Verified lookup.",
            )

        url = f"https://deckverified.games/deck-verified/api/v1/game_details?appid={identity.steam_appid}"
        try:
            payload = self.fetcher(url, self.timeout)
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "unavailable", 0, ms,
                f"Deck Verified API error: {exc}",
            )

        reports = payload.get("reports") if isinstance(payload, dict) else None
        if not isinstance(reports, list) or not reports:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "no_match", 0, ms,
                f"No Deck Verified community reports for AppID {identity.steam_appid}.",
            )

        profiles: List[DiscoveredProfile] = []
        for rep in reports[:6]:
            data = rep.get("data") or {}
            if not isinstance(data, dict):
                continue
            target_fps = _parse_int(data.get("target_framerate"))
            tdp = _parse_int(data.get("tdp_limit"))
            refresh = _parse_int(data.get("screen_refresh_rate"))
            res = str(data.get("display_resolution") or "").strip()
            device = str(data.get("device") or "Steam Deck").strip()
            hw: Dict[str, str] = {}
            if tdp:
                hw["tdp_watts"] = f"{tdp}W"
            if refresh:
                hw["refresh_hz"] = f"{refresh}Hz"
            if target_fps:
                hw["target_fps"] = f"{target_fps} FPS"

            in_game: Dict[str, str] = {}
            for field_name in ("game_display_settings", "game_graphics_settings", "graphics_settings"):
                raw_gfx = data.get(field_name)
                if isinstance(raw_gfx, dict):
                    for k, v in raw_gfx.items():
                        if v is not None and str(v).strip():
                            canon = _KEY_ALIASES.get(str(k).strip().lower(), str(k).strip())
                            in_game[canon] = str(v).strip()
                elif isinstance(raw_gfx, str) and raw_gfx.strip():
                    parsed_kv, parsed_res = _parse_kv_settings(_strip_html_lines(raw_gfx))
                    in_game.update(parsed_kv)
                    if not res:
                        res = parsed_res

            label = str(data.get("summary") or rep.get("title") or "Community Report")[:80]
            profiles.append(
                DiscoveredProfile(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    source_url=str(rep.get("html_url") or url),
                    hierarchy_tier=HIERARCHY_COMMUNITY_HANDHELD,
                    confidence="medium",
                    matched_title=identity.canonical_title,
                    matched_appid=identity.steam_appid,
                    device_label=device,
                    profile_label=label,
                    mode_hint=_infer_mode_hint(tdp, target_fps, label),
                    target_fps=target_fps,
                    tdp_watts=tdp,
                    resolution=res,
                    refresh_hz=refresh,
                    in_game_settings=in_game,
                    hardware_settings=hw,
                    notes=str(data.get("summary") or "")[:240],
                    last_verified=str(rep.get("updated_at") or rep.get("created_at") or ""),
                )
            )

        ms = int((time.monotonic() - t0) * 1000)
        status = "found" if profiles else "no_match"
        return profiles, SourceCheckStatus(
            self.source_id, self.source_name, status, len(profiles), ms,
            f"Found {len(profiles)} handheld report(s)." if profiles else "No usable reports.",
        )


class SteamDeckHQAdapter(SourceAdapter):
    """Queries SteamDeckHQ WordPress REST API (`game-reviews` custom post type)."""

    source_id = "steamdeckhq"
    source_name = "Steam Deck HQ"

    def discover(
        self,
        identity: ResolvedGameIdentity,
        *,
        device_family: str = "",
        online: bool = True,
    ) -> Tuple[List[DiscoveredProfile], SourceCheckStatus]:
        t0 = time.monotonic()
        if not online:
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, 0, "Offline mode."
            )

        q = urllib.parse.quote_plus(identity.base_title or identity.canonical_title)
        url = f"https://steamdeckhq.com/wp-json/wp/v2/game-reviews?search={q}&per_page=5"
        try:
            posts = self.fetcher(url, self.timeout)
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "unavailable", 0, ms,
                f"Steam Deck HQ API error: {exc}",
            )

        if not isinstance(posts, list) or not posts:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "no_match", 0, ms,
                "No Steam Deck HQ review matched this title.",
            )

        profiles: List[DiscoveredProfile] = []
        for post in posts:
            title = html.unescape(str((post.get("title") or {}).get("rendered") or ""))
            acf = post.get("acf") or {}
            cand_appid = str(acf.get("steam_app_id") or "").strip()
            if not titles_match_strict(
                identity.base_title,
                title,
                query_appid=identity.steam_appid,
                candidate_appid=cand_appid,
            ):
                continue

            link = str(post.get("link") or url)
            last_rev = str(acf.get("last_revised_date") or post.get("modified_gmt") or "")
            for block in (acf.get("steamos_settings") or []):
                st = block.get("steamos_setting") if isinstance(block, dict) else None
                if not isinstance(st, dict):
                    continue
                device = str(st.get("device") or "Steam Deck").strip()
                tdp = _parse_int(st.get("tdp_limit"))
                refresh = _parse_int(st.get("fps_refresh_rate"))
                fps_cap = _parse_int(st.get("fps_cap"))
                lines = _strip_html_lines(st.get("game_settings") or "")
                in_game, res = _parse_kv_settings(lines)
                if not fps_cap and "frame_rate_limit" in in_game:
                    fps_cap = _parse_int(in_game["frame_rate_limit"])

                hw: Dict[str, str] = {}
                if tdp:
                    hw["tdp_watts"] = f"{tdp}W"
                if refresh:
                    hw["refresh_hz"] = f"{refresh}Hz"
                if fps_cap:
                    hw["target_fps"] = f"{fps_cap} FPS"

                label = str(st.get("title") or f"{device} Recommended").strip()
                profiles.append(
                    DiscoveredProfile(
                        source_id=self.source_id,
                        source_name=self.source_name,
                        source_url=link,
                        hierarchy_tier=HIERARCHY_COMMUNITY_HANDHELD,
                        confidence="high" if cand_appid and cand_appid == identity.steam_appid else "medium",
                        matched_title=title,
                        matched_appid=cand_appid,
                        device_label=device,
                        profile_label=label,
                        mode_hint=_infer_mode_hint(tdp, fps_cap, label),
                        target_fps=fps_cap,
                        tdp_watts=tdp,
                        resolution=res,
                        refresh_hz=refresh,
                        in_game_settings=in_game,
                        hardware_settings=hw,
                        last_verified=last_rev,
                    )
                )

        ms = int((time.monotonic() - t0) * 1000)
        status = "found" if profiles else "no_match"
        msg = f"Found {len(profiles)} Steam Deck HQ profile(s)." if profiles else "No exact title/AppID match on Steam Deck HQ."
        return profiles, SourceCheckStatus(self.source_id, self.source_name, status, len(profiles), ms, msg)


class PCGamingWikiAdapter(SourceAdapter):
    """Queries PCGamingWiki MediaWiki OpenSearch + Parse API for PC settings & engine."""

    source_id = "pcgamingwiki"
    source_name = "PCGamingWiki"

    _ENGINE_RE = re.compile(r"\{\{Infobox game/row/engine\|([^|}\n]+)", re.IGNORECASE)
    _APPID_RE = re.compile(r"\|\s*steam appid\s*=\s*(\d+)", re.IGNORECASE)
    _UPSCALING_RE = re.compile(r"\|\s*upscaling\s*=\s*([^\n|]+)", re.IGNORECASE)
    _FPS60_RE = re.compile(r"\|\s*60\s*fps\s*=\s*([^\n|]+)", re.IGNORECASE)
    _CFG_WIN_RE = re.compile(r"\{\{Game data/config\|Windows\|([^}\n]+)\}\}", re.IGNORECASE)

    def discover(
        self,
        identity: ResolvedGameIdentity,
        *,
        device_family: str = "",
        online: bool = True,
    ) -> Tuple[List[DiscoveredProfile], SourceCheckStatus]:
        t0 = time.monotonic()
        if not online:
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, 0, "Offline mode."
            )

        query_title = identity.base_title or identity.canonical_title
        search_url = "https://www.pcgamingwiki.com/w/api.php?" + urllib.parse.urlencode(
            {
                "action": "opensearch",
                "format": "json",
                "search": query_title,
                "limit": "5",
            }
        )
        try:
            search_res = self.fetcher(search_url, self.timeout)
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "unavailable", 0, ms,
                f"PCGamingWiki API error: {exc}",
            )

        # Support opensearch list [query, titles, descs, urls]
        matched_page = ""
        matched_url = ""
        if isinstance(search_res, list) and len(search_res) >= 4:
            titles = search_res[1] or []
            urls = search_res[3] or []
            for idx, page_title in enumerate(titles):
                if titles_match_strict(identity.base_title, str(page_title)):
                    matched_page = str(page_title)
                    matched_url = str(urls[idx]) if idx < len(urls) else ""
                    break

        if not matched_page:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "no_match", 0, ms,
                "No PCGamingWiki page matched this game.",
            )

        parse_url = "https://www.pcgamingwiki.com/w/api.php?" + urllib.parse.urlencode(
            {
                "action": "parse",
                "format": "json",
                "page": matched_page,
                "prop": "wikitext",
            }
        )
        wikitext = ""
        try:
            parsed = self.fetcher(parse_url, self.timeout)
            wikitext = str((((parsed or {}).get("parse") or {}).get("wikitext") or {}).get("*") or "")
        except Exception:
            wikitext = ""

        in_game: Dict[str, str] = {}
        notes_parts: List[str] = []
        appid_m = self._APPID_RE.search(wikitext)
        found_appid = appid_m.group(1) if appid_m else ""
        if identity.steam_appid and found_appid and found_appid != identity.steam_appid:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "no_match", 0, ms,
                "PCGamingWiki page Steam AppID did not match.",
            )

        eng_m = self._ENGINE_RE.search(wikitext)
        if eng_m:
            notes_parts.append(f"Engine: {eng_m.group(1).strip()}")
        up_m = self._UPSCALING_RE.search(wikitext)
        if up_m:
            up_val = up_m.group(1).strip()
            notes_parts.append(f"Upscaling: {up_val}")
        cfg_m = self._CFG_WIN_RE.search(wikitext)
        if cfg_m:
            notes_parts.append(f"Config: {cfg_m.group(1).strip()}")
        fps_m = self._FPS60_RE.search(wikitext)
        target_fps = 60 if (fps_m and "true" in fps_m.group(1).lower()) else None

        if not matched_url:
            matched_url = f"https://www.pcgamingwiki.com/wiki/{urllib.parse.quote(matched_page.replace(' ', '_'))}"

        profile = DiscoveredProfile(
            source_id=self.source_id,
            source_name=self.source_name,
            source_url=matched_url,
            hierarchy_tier=HIERARCHY_GAME_PC,
            confidence="medium",
            matched_title=matched_page,
            matched_appid=found_appid or identity.steam_appid,
            device_label="Windows PC",
            profile_label="PCGamingWiki Technical Reference",
            mode_hint=MODE_BALANCED,
            target_fps=target_fps,
            in_game_settings=in_game,
            notes=" · ".join(notes_parts),
        )
        ms = int((time.monotonic() - t0) * 1000)
        return [profile], SourceCheckStatus(
            self.source_id, self.source_name, "found", 1, ms,
            f"Matched PCGamingWiki '{matched_page}'.",
        )


class SteamCommunityAdapter(SourceAdapter):
    """Queries Steam Store AppDetails + exposes Steam Community Guides link."""

    source_id = "steam_community"
    source_name = "Steam Community & Store"

    def discover(
        self,
        identity: ResolvedGameIdentity,
        *,
        device_family: str = "",
        online: bool = True,
    ) -> Tuple[List[DiscoveredProfile], SourceCheckStatus]:
        t0 = time.monotonic()
        if not online:
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, 0, "Offline mode."
            )
        if not identity.steam_appid:
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, 0,
                "No Steam AppID available for Steam Community lookup.",
            )

        url = f"https://store.steampowered.com/api/appdetails?appids={identity.steam_appid}&l=english"
        try:
            payload = self.fetcher(url, self.timeout)
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "unavailable", 0, ms,
                f"Steam Store API error: {exc}",
            )

        entry = (payload or {}).get(str(identity.steam_appid), {})
        if not entry.get("success") or not isinstance(entry.get("data"), dict):
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "no_match", 0, ms,
                f"No Steam Store metadata for AppID {identity.steam_appid}.",
            )

        data = entry["data"]
        name = str(data.get("name") or identity.canonical_title)
        ctrl = str(data.get("controller_support") or "")
        release = str((data.get("release_date") or {}).get("date") or "")
        guides_url = (
            f"https://steamcommunity.com/app/{identity.steam_appid}/guides/"
            "?searchText=settings+OR+fps+OR+optimization"
        )
        notes = f"Controller support: {ctrl or 'unspecified'}"
        if release:
            notes += f" · Release: {release}"

        profile = DiscoveredProfile(
            source_id=self.source_id,
            source_name=self.source_name,
            source_url=guides_url,
            hierarchy_tier=HIERARCHY_GAME_PC,
            confidence="medium",
            matched_title=name,
            matched_appid=identity.steam_appid,
            device_label="Steam / PC",
            profile_label="Steam Community Optimisation Guides",
            mode_hint=MODE_BALANCED,
            notes=notes,
        )
        ms = int((time.monotonic() - t0) * 1000)
        return [profile], SourceCheckStatus(
            self.source_id, self.source_name, "found", 1, ms,
            f"Verified Steam AppID {identity.steam_appid} ({name}).",
        )


class GitHubCommunityAdapter(SourceAdapter):
    """Queries GitHub open-source DeckSettings issues / community config repos."""

    source_id = "github_community"
    source_name = "GitHub Community Repos"

    def discover(
        self,
        identity: ResolvedGameIdentity,
        *,
        device_family: str = "",
        online: bool = True,
    ) -> Tuple[List[DiscoveredProfile], SourceCheckStatus]:
        t0 = time.monotonic()
        if not online:
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "skipped", 0, 0, "Offline mode."
            )

        q_term = identity.steam_appid or identity.base_title or identity.canonical_title
        q = urllib.parse.quote_plus(f"{q_term} repo:DeckSettings/game-reports-steamos")
        url = f"https://api.github.com/search/issues?q={q}&per_page=3"
        try:
            payload = self.fetcher(url, self.timeout)
        except urllib.error.HTTPError as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "unavailable", 0, ms,
                f"GitHub API HTTP {exc.code} (rate-limited or unavailable).",
            )
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "unavailable", 0, ms,
                f"GitHub API error: {exc}",
            )

        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list) or not items:
            ms = int((time.monotonic() - t0) * 1000)
            return [], SourceCheckStatus(
                self.source_id, self.source_name, "no_match", 0, ms,
                "No matching GitHub community report.",
            )

        profiles: List[DiscoveredProfile] = []
        for item in items:
            title = str(item.get("title") or "")
            if identity.steam_appid and identity.steam_appid not in title:
                # Fall back to strict title check if AppID wasn't in issue title
                if not titles_match_strict(identity.base_title, title):
                    continue
            profiles.append(
                DiscoveredProfile(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    source_url=str(item.get("html_url") or ""),
                    hierarchy_tier=HIERARCHY_COMMUNITY_HANDHELD,
                    confidence="medium",
                    matched_title=identity.canonical_title,
                    matched_appid=identity.steam_appid,
                    device_label="Handheld Community (GitHub)",
                    profile_label=title[:72],
                    last_verified=str(item.get("updated_at") or ""),
                )
            )

        ms = int((time.monotonic() - t0) * 1000)
        status = "found" if profiles else "no_match"
        return profiles, SourceCheckStatus(
            self.source_id, self.source_name, status, len(profiles), ms,
            f"Found {len(profiles)} GitHub report(s)." if profiles else "No exact GitHub match.",
        )
