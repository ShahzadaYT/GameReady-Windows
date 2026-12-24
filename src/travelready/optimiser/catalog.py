"""catalog.py — one JSON file per game, three presets, one choice of source.

This is the whole interface a screen needs::

    p = preview(entry, preset)    # current, proposed, where from, can it be applied, why not
    apply(entry, p)               # through transaction.apply_plan: backup, verify
    undo(entry)                   # back to the file as it was

A preset is a set of *game* settings only; nothing here touches power, fan or
VRAM. Recommendations are chosen first match wins: a bundled preset for the
chip, a Deck Verified report from the same or a weaker chip, then an estimate.
Only keys listed in the game's own file are ever written.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import time
import urllib.error
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

from .. import anticheat
from ..apppaths import data_file, resource_dir
from ..library import GameEntry
from ..textnorm import atomic_write, plain_error, squash
from . import transaction as tx
from .configio import ConfigError, load_document
from .deckverified import (
    _parse_int, _parse_kv_settings, _strip_html_lines, default_json_fetcher,
    lookup_steam_appid, source_cache_dir,
)
from .model import (
    DEVICE_LEGION_GO, DEVICE_ROG_ALLY, DEVICE_ROG_ALLY_X, DEVICE_ROG_ALLY_Z1,
    DEVICE_ROG_XBOX_ALLY, DEVICE_ROG_XBOX_ALLY_X, DEVICE_STEAM_DECK,
    KNOWN_GAME_SETTINGS, SAFE, ChangePlan, ProposedChange, SettingValue,
)
from .safety import ALLOWED_CONFIG_SUFFIXES, classify_path, classify_setting
GAMES_DIR = resource_dir() / "optimiser" / "data" / "games"

PRESETS = ("battery", "balanced", "performance")
DEFAULT_PRESET = "balanced"

#: Chip classes, weakest first.
CHIPS = ("low", "z1e", "z2e")
_DEVICE_CHIP = {
    DEVICE_ROG_ALLY: "z1e", DEVICE_ROG_ALLY_X: "z1e", DEVICE_LEGION_GO: "z1e",
    DEVICE_ROG_XBOX_ALLY_X: "z2e",
    DEVICE_ROG_ALLY_Z1: "low", DEVICE_ROG_XBOX_ALLY: "low", DEVICE_STEAM_DECK: "low",
}
#: For a handheld or mini PC whose model is not one of the above: the processor
#: name decides, never the graphics name. First match wins.
_CPU_CHIPS = (
    (r"\bZ2 EXTREME\b", "z2e"),
    # 780M processors: the same silicon as the Z1 Extreme.
    (r"\bZ1 EXTREME\b|\b780M\b|\b(7840|7940|8840|8845|8945)(U|HS|H)\b", "z1e"),
    (r"\bZ1\b|\bZ2 A\b", "low"),
)
#: A report's device name to its chip. Where one name was sold with two chips
#: (ROG Ally, Legion Go S) the stronger is assumed: only a weaker device's
#: settings are a safe floor.
_REPORT_CHIPS = (
    ("xbox ally x", "z2e"), ("xbox ally", "low"), ("ally", "z1e"),
    ("steam deck", "low"), ("legion go 2", "z2e"), ("legion go", "z1e"),
)
_XBOX_ALLY = (DEVICE_ROG_XBOX_ALLY, DEVICE_ROG_XBOX_ALLY_X)
#: Screens known to run at 40 fps evenly (120 Hz Ally panels, Deck's 40 Hz mode).
_SCREEN_40 = (DEVICE_ROG_ALLY, DEVICE_ROG_ALLY_X, DEVICE_ROG_ALLY_Z1,
              DEVICE_STEAM_DECK) + _XBOX_ALLY

FORMATS = ("ini", "json", "xml", "keyvalues")
#: Each root a game file may start with, and what it looks like on an ordinary account.
_PATH_ROOTS = {"%LOCALAPPDATA%": r"C:\Profile\AppData\Local",
               "%APPDATA%": r"C:\Profile\AppData\Roaming",
               "%USERPROFILE%": r"C:\Profile",
               "%DOCUMENTS%": r"C:\Profile\Documents"}

#: On/off settings, and our estimate for Battery and for the other two presets.
#: Only used for a game whose file lists the setting.
_SWITCHES = {"vsync": ("on", "on"), "motion_blur": ("off", "off"),
             "depth_of_field": ("off", "off"), "bloom": ("off", "on"),
             "screen_space_reflections": ("off", "on")}

FILE_CHANGED = ("The settings file changed after this list was made. Look at the new "
                "list, then apply again.")

ESTIMATE = "Estimate, not tested on this game"
_CACHE_DAYS = 7
#: Heavier is higher. Settings named here may not rise as the preset gets lighter.
_WEIGHT = {"off": 0, "very_low": 1, "low": 2, "medium": 3, "high": 4, "very_high": 5,
           "ultra": 6, "epic": 6, "max": 7}
#: For upscaling "off" means native resolution, the heaviest of all.
_UPSCALING_WEIGHT = {"ultra_performance": 1, "performance": 2, "balanced": 3, "quality": 4,
                     "ultra_quality": 5, "off": 6}
_UPSCALERS = ("upscaling_mode", "fsr_mode")
_STEAM_ID = re.compile(r"steam://(?:rungameid|run)/(\d+)|Steam AppID (\d+)", re.I)


@dataclass
class Report:
    """One Deck Verified report, reduced to the settings we understand."""

    chip: str
    device: str
    settings: Dict[str, str]
    target_fps: Optional[int]
    url: str


@dataclass
class Row:
    """One setting: what the file says now and what the preset proposes."""

    setting: str
    proposed: str
    current: Optional[str] = None
    applicable: bool = False       # False: change it in the game's own menu
    config_key: str = ""
    section: str = ""
    file_value: str = ""           # ``proposed`` as the file spells it
    raw: Optional[str] = None      # ``current`` as the file spells it

    @property
    def changed(self) -> bool:
        return self.applicable and (self.raw or "").lower() != self.file_value.lower()


@dataclass
class Preview:
    game: str
    preset: str
    device: str
    source: str
    source_url: str = ""
    can_apply: bool = False
    reason: str = ""               # why not, when can_apply is False
    file_path: str = ""
    file_hash: str = ""            # the file as it was read
    real_path: str = ""
    rows: List[Row] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


def chip_class(device: str, cpu: str = "") -> str:
    """``low``, ``z1e``, ``z2e``, or ``''`` when neither model nor processor says."""
    return _DEVICE_CHIP.get(device) or next(
        (chip for pattern, chip in _CPU_CHIPS if re.search(pattern, cpu.upper())), "")


def preset_for(entry: GameEntry, prefs) -> str:
    """The per-game override, else the library's preset."""
    for choice in (prefs.game_presets.get(entry.id), prefs.preset):
        if choice in PRESETS:
            return choice
    return DEFAULT_PRESET


# --------------------------------------------------------------------------
# game files
# --------------------------------------------------------------------------

def find_game(entry: GameEntry, games_dir: Optional[Path] = None) -> Optional[dict]:
    """The game file for ``entry``: by Steam ID, else exact title. Invalid files are ignored."""
    appid = steam_appid(entry)
    by_title = None
    for path in sorted(Path(games_dir or GAMES_DIR).glob("*.json")):
        data, problems = _load(path)
        if problems:
            continue
        if appid and data["store_ids"].get("steam") == appid:
            return data
        if squash(data["title"]) == squash(entry.name):
            by_title = data
    return by_title


def steam_appid(entry: GameEntry) -> str:
    match = _STEAM_ID.search(f"{entry.launch_target} {entry.notes}")
    return next(filter(None, match.groups()), "") if match else ""


def documents_dir() -> str:
    """Where Windows says Documents is (it may be redirected, say to OneDrive), or ``''``."""
    try:
        folder = ctypes.create_string_buffer(
            uuid.UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7").bytes_le, 16)
        found = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(folder, 0, None, ctypes.byref(found)):
            return ""
        try:
            return found.value or ""
        finally:
            ctypes.windll.ole32.CoTaskMemFree(found)
    except (AttributeError, OSError):       # not Windows
        return ""


def expand_path(path: str) -> str:
    """``%DOCUMENTS%\\x`` made absolute, or ``''``.

    ``''`` when Windows does not say where that folder is, or when a link below
    it leads somewhere else.
    """
    for token in _PATH_ROOTS:
        if path.startswith(token + "\\"):
            base = (documents_dir() if token == "%DOCUMENTS%"
                    else os.environ.get(token.strip("%"), ""))
            if not base:
                return ""
            parts = path[len(token) + 1:].split("\\")
            full = os.path.join(base, *parts)
            direct = os.path.join(os.path.realpath(base), *parts)
            if os.path.normcase(os.path.realpath(full)) != os.path.normcase(direct):
                return ""
            return full
    return ""


def check(games_dir: Optional[Path] = None) -> List[str]:
    """Every problem in every game file; empty means all are usable."""
    directory = Path(games_dir or GAMES_DIR)
    files = sorted(directory.glob("*.json"))
    if not files:
        return [f"{directory}: no game files found."]
    return [f"{path.name}: {problem}" for path in files for problem in _load(path)[1]]


def can_write_any(games_dir: Optional[Path] = None) -> bool:
    """Whether any game file names a setting the app could write."""
    for path in Path(games_dir or GAMES_DIR).glob("*.json"):
        data, problems = _load(path)
        if not problems and (data.get("config") or {}).get("keys"):
            return True
    return False


def _load(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data, _problems(data, path.stem)
    except (OSError, ValueError) as exc:
        return None, [f"not readable JSON ({exc})"]
    except (AttributeError, KeyError, TypeError) as exc:
        return None, [f"wrong shape ({exc!r})"]


def _unknown(data: dict, allowed: str, where: str) -> List[str]:
    return [f"unknown field '{k}' in {where}" for k in data if k not in allowed.split()]


def _problems(data: dict, stem: str) -> List[str]:
    out = _unknown(data, "id title store_ids config presets", "the file")
    if data.get("id") != stem:
        out.append(f"id must equal the file name '{stem}'")
    if not isinstance(data.get("title"), str) or not data["title"].strip():
        out.append("title is missing")
    ids = data.get("store_ids")
    if not ids or not all(isinstance(v, str) and v for v in ids.values()):
        out.append("store_ids needs at least one store ID, as text")

    config = data.get("config")
    if config is not None:
        out += _unknown(config, "path format keys", "config")
        out += _path_problems(config.get("path", ""))
        if config.get("format") not in FORMATS:
            out.append(f"format must be one of {', '.join(FORMATS)}")
        for setting, spec in config.get("keys", {}).items():
            out += _unknown(spec, "key section values", f"keys.{setting}")
            if setting not in KNOWN_GAME_SETTINGS:
                out.append(f"'{setting}' is not a game setting TravelReady knows")
            values = spec.get("values")
            if not spec.get("key") or not values or not all(
                    isinstance(v, str) and classify_setting(setting, v).safety == SAFE
                    for v in values.values() if setting in KNOWN_GAME_SETTINGS):
                out.append(f"keys.{setting} needs a key and a table of text values")

    for chip, presets in data.get("presets", {}).items():
        if chip not in CHIPS:
            out.append(f"unknown chip class '{chip}'")
        for name, preset in presets.items():
            where = f"presets.{chip}.{name}"
            out += _unknown(preset, "settings target_fps tested_on source_url verified", where)
            if name not in PRESETS:
                out.append(f"unknown preset '{name}'")
            settings = preset.get("settings")
            if not settings or any(k not in KNOWN_GAME_SETTINGS for k in settings):
                out.append(f"{where}.settings is empty or names an unknown setting")
            if not isinstance(preset.get("target_fps"), int):
                out.append(f"{where}.target_fps must be a whole number")
            if not preset.get("tested_on"):
                out.append(f"{where}.tested_on is missing")
            if not str(preset.get("source_url", "")).startswith("https://"):
                out.append(f"{where}.source_url must be an https link")
            try:
                date.fromisoformat(preset.get("verified", ""))
            except (TypeError, ValueError):
                out.append(f"{where}.verified must be a date (YYYY-MM-DD)")
    return out


def _path_problems(path: str) -> List[str]:
    root = next((r for r in _PATH_ROOTS if path.startswith(r + "\\")), "")
    if not root:
        return [f"path must start with one of {', '.join(_PATH_ROOTS)}"]
    # Judge the path as it would be on an ordinary account.
    sample = _PATH_ROOTS[root] + path[len(root):]
    verdict = classify_path(sample)
    if verdict.safety != SAFE or Path(path).suffix.lower() not in ALLOWED_CONFIG_SUFFIXES:
        return [f"path is not an editable config file: {verdict.reason}"]
    return []


# --------------------------------------------------------------------------
# Deck Verified (fetched at run time and cached; none of it is shipped)
# --------------------------------------------------------------------------

def _stated_fps(data: dict) -> Optional[int]:
    """The lower of the cap and the rate reached; ``None`` when neither is stated."""
    target = str(data.get("target_framerate") or "").strip()
    reached = _parse_int(target)
    if reached and target.startswith("<"):
        reached -= 1
    stated = [n for n in (_parse_int(data.get("frame_limit")), reached) if n]
    return min(stated, default=None)


def parse_reports(payload) -> List[Report]:
    """Reports that name a recognised device and at least one known setting."""
    out: List[Report] = []
    for item in (payload or {}).get("reports") or []:
        data = item.get("data") or {}
        device = str(data.get("device") or "")
        chip = next((c for name, c in _REPORT_CHIPS if name in device.lower()), "")
        lines = [line for name in ("game_display_settings", "game_graphics_settings")
                 for line in _strip_html_lines(data.get(name) or "")]
        settings = {k: "_".join(v.lower().split())
                    for k, v in _parse_kv_settings(lines)[0].items()
                    if k in KNOWN_GAME_SETTINGS}
        if chip and settings:
            out.append(Report(chip, device, settings, _stated_fps(data),
                              str(item.get("html_url") or "")))
    return out


_network_down = False


def retry_network() -> None:
    """Try the services again. Call at the start of a new run over the library."""
    global _network_down
    _network_down = False


def network_failed() -> bool:
    """A request failed and nothing is asked until :func:`retry_network`."""
    return _network_down


def _get(fetcher, url: str, timeout: float = 6.0):
    """One request. "Not found" is an answer; any other failure ends requests for this run."""
    global _network_down
    if _network_down:
        raise OSError("not trying again in this run")
    try:
        return fetcher(url, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}
        _network_down = True
        raise
    except Exception:
        _network_down = True
        raise


def _cached(path: Path):
    """``(contents, fresh)``; ``(None, False)`` when there is no usable cache."""
    try:
        return (json.loads(path.read_text(encoding="utf-8")),
                time.time() - path.stat().st_mtime < _CACHE_DAYS * 86400)
    except (OSError, ValueError):
        return None, False


def _store(path: Path, contents) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(contents))
    except OSError:
        pass


def fetch_reports(appid: str, *, fetcher=default_json_fetcher,
                  cache_dir: Optional[Path] = None, online: bool = True) -> List[Report]:
    """Deck Verified reports for one Steam game. A failed request uses the cache."""
    if not appid.isdigit():
        return []
    cache = Path(cache_dir or source_cache_dir()) / f"deck-{appid}.json"
    payload, fresh = _cached(cache)
    if online and not fresh:
        url = f"https://deckverified.games/deck-verified/api/v1/game_details?appid={appid}"
        try:
            payload = _get(fetcher, url)
            _store(cache, payload)
        except Exception:      # any network or parse failure: keep what we had
            pass
    try:
        return parse_reports(payload)
    except (AttributeError, TypeError):
        return []


def lookup_appid(title: str, *, fetcher=default_json_fetcher,
                 cache_dir: Optional[Path] = None, online: bool = True) -> str:
    """The Steam ID of the game with exactly this title, or ``''``. Sends only the title."""
    key = squash(title)
    if not key:
        return ""
    cache = Path(cache_dir or source_cache_dir()) / "steam-ids.json"
    known, _ = _cached(cache)
    known = known if isinstance(known, dict) else {}
    appid, asked = known.get(key, ["", 0])
    if appid or time.time() - asked < _CACHE_DAYS * 86400 or not online or _network_down:
        return appid
    found = lookup_steam_appid(
        title.replace("\u2122", "").replace("\u00ae", ""),
        lambda url, timeout: _get(fetcher, url, timeout))
    if not _network_down:          # a failure is not "no such game"
        known[key] = [found, time.time()]
        _store(cache, known)
    return found


# --------------------------------------------------------------------------
# choosing
# --------------------------------------------------------------------------

def _frame_cap(preset: str, device: str, refresh_hz: Optional[int], offered) -> str:
    if preset != "balanced":
        return "30" if preset == "battery" else "60"
    screen_40 = device in _SCREEN_40 or bool(refresh_hz and refresh_hz % 40 == 0)
    return "40" if screen_40 and (not offered or "40" in offered) else "30"


def _estimate(preset: str, gpu_memory_gb: Optional[float]) -> Dict[str, str]:
    """Our starting point: best picture for the least GPU. Not measured."""
    heavy = "low" if preset == "battery" else "medium"
    small = gpu_memory_gb is not None and gpu_memory_gb < 6
    return {
        "texture_quality": "medium" if small else "high",
        "shadow_quality": heavy, "reflection_quality": heavy,
        "volumetric_effects": heavy, "ambient_occlusion": heavy,
        "upscaling_mode": "balanced" if preset == "battery" else "quality",
        "motion_blur": "off",
    }


def _best_report(reports: List[Report], chip: str, fps: int, preset: str) -> Optional[Report]:
    """The report from ``chip`` that reached ``fps``, nearest first.

    One that states no frame rate comes last and never serves Performance.
    """
    usable = [r for r in reports if r.chip == chip and (
        r.target_fps >= fps if r.target_fps else preset != "performance")]
    return min(usable, default=None,
               key=lambda r: (r.target_fps is None, abs((r.target_fps or 0) - fps)))


def _weight(setting: str, value: str) -> Optional[int]:
    return (_UPSCALING_WEIGHT if setting in _UPSCALERS else _WEIGHT).get(value)


def _choose(presets: dict, reports: List[Report], chip: str, preset: str, fps: str,
            gpu_memory_gb: Optional[float]):
    """``(settings, bundled preset, report, its chip)`` for one preset.

    This chip's own source first, then each weaker one: a slower chip's
    settings are a safe floor, a faster one's are not.
    """
    for source in CHIPS[:CHIPS.index(chip) + 1][::-1] if chip else ():
        bundled = presets.get(source, {}).get(preset)
        if bundled:
            # A borrowed preset's frame cap belongs to the other machine's screen.
            cap = fps if source != chip else str(min(bundled["target_fps"], int(fps)))
            return {**bundled["settings"], "frame_rate_limit": cap}, bundled, None, source
        report = _best_report(reports, source, int(fps), preset)
        if report:
            settings = dict(report.settings)
            settings.pop("resolution", None)
            return settings, None, report, source
    return _estimate(preset, gpu_memory_gb), None, None, chip


def preview(entry: GameEntry, preset: str, *, device: Optional[str] = None,
            reports: Optional[List[Report]] = None, games_dir: Optional[Path] = None,
            refresh_hz: Optional[int] = None, gpu_memory_gb: Optional[float] = None,
            cpu: str = "", online: bool = True, fetcher=default_json_fetcher) -> Preview:
    """What ``preset`` would do to ``entry``. Writes nothing to any game."""
    if preset not in PRESETS:
        raise ValueError(f"Unknown preset '{preset}'.")
    if device is None:
        from ..device import current_spec, resolve_device

        device = resolve_device().device_class
        spec = current_spec()
        refresh_hz, gpu_memory_gb = spec.gpu.refresh_hz, spec.gpu_memory_gb
        cpu = spec.cpu

    game = find_game(entry, games_dir)
    config = (game or {}).get("config") or {}
    # A file path belongs to one store's build of the game.
    keys = config.get("keys", {}) if entry.launcher in (game or {}).get("store_ids", {}) else {}
    chip = chip_class(device, cpu)
    offered = keys.get("frame_rate_limit", {}).get("values")
    fps = _frame_cap(preset, device, refresh_hz, offered)
    presets = (game or {}).get("presets", {})

    if chip and reports is None and not presets.get(chip, {}).get(preset):
        # Another store's copy has no Steam ID of its own.
        appid = (steam_appid(entry) or (game or {}).get("store_ids", {}).get("steam")
                 or lookup_appid(entry.name, fetcher=fetcher, online=online))
        reports = fetch_reports(appid, fetcher=fetcher, online=online)

    # Heaviest preset first, so that each lighter one can be held to it.
    ceiling: Dict[str, str] = {}
    for name in PRESETS[PRESETS.index(preset):][::-1]:
        cap = _frame_cap(name, device, refresh_hz, offered)
        settings, bundled, report, source_chip = _choose(
            presets, reports or [], chip, name, cap, gpu_memory_gb)
        held = []
        for setting, value in settings.items():
            limit = ceiling.get(setting)
            mine = _weight(setting, value)
            if not bundled and limit and mine is not None and mine > _weight(setting, limit):
                settings[setting] = limit
                held.append(setting)
        ceiling.update({k: v for k, v in settings.items() if _weight(k, v) is not None})

    result = Preview(entry.name, preset, device, ESTIMATE)
    if bundled:
        result.source = f"Tested on {bundled['tested_on']}, {bundled['verified']}"
        result.source_url = bundled["source_url"]
    elif report:
        stated = f"{report.target_fps} fps" if report.target_fps else "frame rate not stated"
        result.source = f"Deck Verified report ({report.device}, {stated}), deckverified.games"
        result.source_url = report.url
    else:
        result.notes.append("Also in the game's menu, if it has them: ray tracing, film grain "
                            "and chromatic aberration off.")
    if (bundled or report) and source_chip != chip:
        result.source += ". Tested on a slower chip"
    if held:
        result.notes.append(f"Held down so a lighter preset is never heavier than a faster one: "
                            f"{', '.join(held)}.")
    if not bundled:
        width, height = ("1280", "720") if chip == "low" else ("1920", "1080")
        if "resolution_width" in keys and "resolution_height" in keys:
            settings.update(resolution_width=width, resolution_height=height)
        else:
            settings["resolution"] = f"{width}x{height}"
        settings["frame_rate_limit"] = fps

    added = [s for s in keys if s in _SWITCHES and s not in settings]
    for setting in added:
        settings[setting] = _SWITCHES[setting][preset != "battery"]
    if added and (bundled or report):
        result.notes.append(f"TravelReady's own estimate: {', '.join(added)}.".replace("_", " "))

    path = expand_path(config.get("path", "")) if keys else ""
    document = None
    if path and os.path.isfile(path):
        try:
            result.file_hash = tx.file_hash(path)
            document = load_document(path, expected_format=config["format"])
        except (ConfigError, OSError, UnicodeError) as exc:
            result.reason = f"The settings file could not be read safely: {plain_error(exc)}"
    result.file_path = path
    result.real_path = os.path.realpath(path) if path else ""

    for setting, value in settings.items():
        row = Row(setting, value)
        spec = keys.get(setting)
        if spec and document is not None:
            row.config_key, row.section = spec["key"], spec.get("section", "")
            current = document.get(row.config_key, row.section or None)
            if current is not None:
                row.raw = str(current).lower() if isinstance(current, bool) else str(current)
                row.current = next((name for name, v in spec["values"].items()
                                    if v.lower() == row.raw.lower()), row.raw)
                row.file_value = spec["values"].get(value, "")
                # A switch holding anything but its two spellings is not understood.
                odd = set(spec["values"]) == {"on", "off"} and row.current not in spec["values"]
                row.applicable = bool(row.file_value) and not odd
        result.rows.append(row)

    if not any(r.setting == "frame_rate_limit" and r.applicable for r in result.rows):
        result.notes.append(f"No frame cap can be set here, so longer battery life is not "
                            f"promised. Cap it at {fps} fps in the game's menu if it has one.")

    result.reason = result.reason or _blocker(entry, result, game, keys)
    result.can_apply = not result.reason
    return result


def _blocker(entry, result: Preview, game, keys) -> str:
    """Why nothing may be written, or ``''``."""
    if entry.launcher == "xbox" and result.device in _XBOX_ALLY:
        return ("Left alone: Xbox may already manage this game with a Default Game Profile, "
                "and TravelReady cannot tell. Change settings in the game's menu.")
    if not game or not keys:
        return "No verified settings file for this game. Change these in the game's menu."
    if result.device not in _DEVICE_CHIP:
        return ("This device is not recognised, so nothing is applied. Choose your device in "
                "Settings, or change these in the game's menu.")
    verdict = anticheat.assess(entry)
    if verdict.protected:
        return f"{verdict.reason} Change these settings in the game's own menu."
    if not os.path.isfile(result.file_path):
        return "Settings file not found. Start the game once so it creates it."
    verdict = classify_path(result.file_path)
    if verdict.safety != SAFE:
        return f"{verdict.reason} Change these settings in the game's menu."
    if not os.access(result.file_path, os.W_OK):
        return "The settings file is read-only, so nothing is changed."
    if not any(r.applicable for r in result.rows):
        return "The file has none of these settings. Change them in the game's menu."
    if not any(r.changed for r in result.rows):
        return "Already set this way."
    return ""


# --------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------

def apply(entry: GameEntry, result: Preview, **transaction_options) -> tx.TransactionRecord:
    """Write the preview's changed rows through :func:`transaction.apply_plan`."""
    if not result.can_apply:
        raise tx.TransactionError(result.reason)
    path = result.file_path
    if (not os.path.isfile(path) or tx.file_hash(path) != result.file_hash
            or os.path.realpath(path) != result.real_path):
        raise tx.TransactionError(FILE_CHANGED)
    plan = _plan(entry, result)
    return tx.apply_plan(entry, plan, result.file_path, plan.changes,
                         target_device=result.device, **transaction_options)


def diff(entry: GameEntry, result: Preview) -> str:
    """The exact lines :func:`apply` would change; ``''`` when it would not."""
    if not result.can_apply:
        return ""
    run = tx.dry_run(_plan(entry, result), result.file_path)
    return run.diff if run.ok else "; ".join(run.errors)


def _plan(entry: GameEntry, result: Preview) -> ChangePlan:
    changes = [
        ProposedChange(
            key=r.setting, current=SettingValue(r.setting, r.raw), recommended=r.file_value,
            safety=SAFE, file_path=result.file_path, section=r.section,
            config_key=r.config_key, approved=True)
        for r in result.rows if r.changed
    ]
    return ChangePlan(entry.name, changes=changes, config_files=[result.file_path],
                      target_device=result.device)


@dataclass
class Written:
    """The last apply to a file, and what has happened to the file since."""

    at: str
    values: Dict[str, List[str]]   # setting: [key, section, before, after]
    rewritten: bool                # the file is no longer the one we left
    lost: List[str]                # settings that no longer hold what we wrote


def last_write(path: str, *, log_path: Optional[Path] = None) -> Optional[Written]:
    """What :func:`apply` last wrote to ``path``; ``None`` if nothing, or since undone."""
    if not path or not os.path.isfile(path):
        return None
    try:
        log = Path(log_path or data_file(tx.TRANSACTION_LOG))
        rows = json.loads(log.read_text(encoding="utf-8"))["transactions"]
        same = os.path.normcase(path)
        row = next((r for r in reversed(rows) if r.get("succeeded")
                    and os.path.normcase(r.get("file_path", "")) == same), None)
        if not row or not row.get("written"):
            return None
        result = Written(row["at"], row["written"], tx.file_hash(path) != row["after_sha256"], [])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if result.rewritten:
        try:
            document = load_document(path)
        except (ConfigError, OSError, UnicodeError):
            document = None
        result.lost = [
            setting for setting, (key, section, _before, after) in result.values.items()
            if document is None
            or str(document.get(key, section or None)).lower() != after.lower()]
    return result


def undo(entry: GameEntry, *, games_dir: Optional[Path] = None, table=None,
         backup_dir: Optional[Path] = None, log_path: Optional[Path] = None):
    """Go back one change. A used backup leaves the list, so undo never steps forward."""
    path = expand_path((find_game(entry, games_dir) or {}).get("config", {}).get("path", ""))
    same = os.path.normcase(path)
    current = tx.file_hash(path) if os.path.isfile(path) else ""
    ours = [b for b in tx.list_backups(backup_dir)
            if path and os.path.normcase(b.original_path) == same]
    # Newest first. Ones equal to the file (a write that was rolled back) change nothing.
    at = next((i for i, b in enumerate(ours) if b.sha256 != current), None)
    if at is None:
        raise tx.TransactionError(f"There is nothing to undo for '{entry.name}'.")
    problems = tx.check_preconditions(entry, table, path)
    if problems:
        raise tx.TransactionError(" ".join(problems))
    record = tx.restore_game_settings(ours[at], log_path)
    for used in ours[:at + 1]:
        saved = Path(used.backup_path).parent / "backup.json"
        saved.replace(saved.with_name("undone.json"))      # the copy itself is kept
    return record
