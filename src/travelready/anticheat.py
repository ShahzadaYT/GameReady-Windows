"""anticheat.py — does this game use anti-cheat? Read-only.

A game is *protected* when the bundled AreWeAntiCheatYet snapshot lists it or
its folder holds an anti-cheat file, *clear* only after a completed scan finds
neither, and *unknown* otherwise. Unknown is treated as protected everywhere.
This lowers the risk; it cannot guarantee that a game has no anti-cheat.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .apppaths import resource_dir
from .library import GameEntry
from .optimiser.safety import ANTICHEAT_FILES, ANTICHEAT_SUBSTRINGS, ANTICHEAT_WORDS
from .processes import ANTICHEAT_PROCESSES
from .textnorm import squash

PROTECTED = "protected"
CLEAR = "clear"
UNKNOWN = "unknown"

DATA_FILE = resource_dir() / "data" / "anticheat" / "awacy.json"

#: Files and folders looked at before a scan gives up and answers "unknown".
SCAN_LIMIT = 200_000

#: Folder names that hold a game's programs rather than the game itself.
_PROGRAM_DIRS = frozenset({
    "bin", "bin32", "bin64", "binaries", "win32", "win64", "x64", "x86",
    "wingdk", "shipping", "retail",
})

#: Discovery sources whose install folder is only where the program sits.
_GUESSED_FOLDER_SOURCES = frozenset({"shortcut", "folder"})

#: In a game folder these count only as a whole word or the start of a name:
#: "InformationProtection" contains "nprotect", "replace-guard" "ace-guard".
#: "AdobeService" contains "beservice", "GlobeClient" contains "beclient".
_PREFIX_MARKERS = ("nprotect", "xtrap", "ace-guard", "ace-base", "ace-tray", "sguard",
                   "beclient", "beservice")

#: Folder-scan markers that are also ordinary words in game names. A running
#: program wrongly taken for anti-cheat would go unseen and the next game would
#: start on top of it; the real ones are exact names in ANTICHEAT_PROCESSES.
_GAME_WORDS = ("vanguard", "ricochet")

_YEAR_SUFFIX = re.compile(r"\s*\(\d{4}\)\s*$")

_STEAM_ID = re.compile(r"steam://(?:rungameid|run)/(\d+)|Steam AppID (\d+)", re.I)
_EPIC_NAMESPACE = re.compile(r"apps/([^%:/?]+)(?:%3A|:)|Epic namespace (\S+)", re.I)


@dataclass(frozen=True)
class Assessment:
    status: str
    reason: str

    @property
    def protected(self) -> bool:
        return self.status != CLEAR


@lru_cache(maxsize=1)
def _snapshot() -> dict:
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    ids, titles = {}, {}
    for game in data["games"]:
        stores = game.get("storeIds") or {}
        if stores.get("steam"):
            ids["steam", str(stores["steam"])] = game
        if (stores.get("epic") or {}).get("namespace"):
            ids["epic", stores["epic"]["namespace"].lower()] = game
        titles[squash(game["name"])] = game
    # "Modern Warfare III (2023)" is installed without the year. Every row is a
    # protected game, so a collision cannot make anything less safe.
    for game in data["games"]:
        titles.setdefault(squash(_YEAR_SUFFIX.sub("", game["name"])), game)
    titles.pop("", None)
    return {"meta": data["meta"], "ids": ids, "titles": titles}


def _listed(entry: GameEntry):
    """The snapshot row for ``entry``: by store ID, then exact title."""
    snapshot = _snapshot()
    text = f"{entry.launch_target} {entry.notes}"
    for store, pattern in (("steam", _STEAM_ID), ("epic", _EPIC_NAMESPACE)):
        for match in pattern.finditer(text):
            found = snapshot["ids"].get((store, next(filter(None, match.groups())).lower()))
            if found:
                return found
    return snapshot["titles"].get(squash(entry.name))


def is_anticheat_name(name: str, *, running: bool = False) -> bool:
    """Is this file, folder or (``running``) program name anti-cheat?

    The one definition used by the folder scan and by process protection.
    """
    low = name.lower()
    ignored = _GAME_WORDS if running else ()
    words = set(re.split(r"[^a-z0-9]+", low))
    return (low in ANTICHEAT_PROCESSES
            or low in ANTICHEAT_FILES
            or low.endswith("_be.exe")             # BattlEye's "<game>_BE.exe"
            or any(marker in low for marker in ANTICHEAT_SUBSTRINGS
                   if marker not in _PREFIX_MARKERS and marker not in ignored)
            or low.startswith(_PREFIX_MARKERS)
            or not words.isdisjoint(
                w for w in (*ANTICHEAT_WORDS, *_PREFIX_MARKERS) if w not in ignored))


def _game_root(folder: str) -> str:
    """``folder`` moved up out of program folders such as ``Binaries\\Win64``."""
    path = Path(folder)
    for parent in (path, *path.parents):
        if parent.parent.name.lower() == "xboxgames":
            return str(parent)
    binaries = False
    while path.name.lower() in _PROGRAM_DIRS:
        binaries = binaries or path.name.lower() == "binaries"
        path = path.parent
    # Unreal keeps them in <Game>\<Project>\Binaries: the game is one level up.
    return str(path.parent if binaries else path)


def scan_folder(folder: str, *, limit: int = SCAN_LIMIT) -> Assessment:
    """Look for anti-cheat files and folders. Lists names; opens nothing."""
    pending, seen = [folder], 0
    try:
        while pending:
            with os.scandir(pending.pop()) as items:
                for item in items:
                    seen += 1
                    if seen > limit:
                        return Assessment(UNKNOWN, f"The game folder has more than {limit} "
                                                   f"files, so the check did not finish.")
                    if is_anticheat_name(item.name):
                        return Assessment(PROTECTED, f"Anti-cheat found in the game folder: "
                                                     f"'{item.name}'.")
                    if item.is_dir(follow_symlinks=False):
                        pending.append(item.path)
                    elif item.is_symlink() and item.is_dir():
                        return Assessment(UNKNOWN, f"'{item.name}' is a link to another "
                                                   f"folder, so the check did not finish.")
    except OSError as exc:
        return Assessment(UNKNOWN, f"TravelReady could not read the game folder: {exc}.")
    if not seen:
        return Assessment(UNKNOWN, "The game folder is empty, so there was nothing to check.")
    return Assessment(CLEAR, "No anti-cheat is listed for this game or found in its folder.")


def assess(entry: GameEntry) -> Assessment:
    """Whether ``entry`` is protected, clear or unknown, and why."""
    try:
        game = _listed(entry)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return Assessment(UNKNOWN, f"The bundled anti-cheat list could not be read: {exc}.")
    if game:
        names = ", ".join(game.get("anticheats") or []) or "anti-cheat"
        return Assessment(PROTECTED, f"'{game['name']}' is listed as using {names}.")

    from .launch_tester import safe_install_dir

    folder = safe_install_dir(_game_root(entry.install_dir)) if entry.install_dir else ""
    if not folder:
        return Assessment(UNKNOWN, "TravelReady does not know which folder this game is "
                                   "installed in.")
    found = scan_folder(folder)
    if found.status == CLEAR and entry.launcher == "battlenet":
        return Assessment(UNKNOWN, "Battle.net games can use Blizzard's Warden, which "
                                   "leaves no file to find, so this game cannot be "
                                   "checked.")
    if found.status == CLEAR and entry.source in _GUESSED_FOLDER_SOURCES:
        return Assessment(UNKNOWN, "The install folder was guessed from where the program "
                                   "is, so anti-cheat could be elsewhere in the game.")
    return found
