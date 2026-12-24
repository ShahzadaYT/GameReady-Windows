"""Checks before a run: stores, and Steam games waiting for an update.

Read-only. Nothing is started, and no password, token, cookie or credential
store is read. It reads files and the registry, so call it off the window's
thread.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence, Tuple

from . import discovery, launchers
from .library import GameEntry
from .optimiser import catalog
from .processes import default_table
from .textnorm import name_key

STORES = {"steam": "Steam", "epic": "Epic", "xbox": "Xbox", "ea": "EA", "ubisoft": "Ubisoft",
          "battlenet": "Battle.net", "gog": "GOG"}

# Steam's StateFlags in appmanifest_<id>.acf.
_UPDATE_REQUIRED, _FULLY_INSTALLED = 2, 4
_FILES_MISSING, _FILES_CORRUPT = 32, 128
#: Update running, paused or started, and the download and install stages.
_UPDATING = (256 | 512 | 1024 | 65536 | 131072 | 262144 | 524288 | 1048576 | 2097152
             | 4194304 | 8388608)

# Store states
SIGNED_IN, NO_SIGN_IN, CHECK, MISSING = "signed in", "no sign-in", "check", "missing"


@dataclass(frozen=True)
class StoreCheck:
    name: str
    games: int
    state: str
    words: str


@dataclass(frozen=True)
class Checks:
    stores: Tuple[StoreCheck, ...] = ()
    updates: Tuple[str, ...] = ()       # Steam games with an update waiting
    incomplete: Tuple[str, ...] = ()    # Steam games not fully installed
    steam_read: int = 0                 # Steam games whose manifest could be read
    unread: int = 0                     # games whose update state cannot be read


def manifest_path(entry: GameEntry) -> Optional[Path]:
    appid = catalog.steam_appid(entry)
    if entry.launcher != "steam" or not appid or not entry.install_dir:
        return None
    return Path(entry.install_dir).parent.parent / f"appmanifest_{appid}.acf"


def manifest(entry: GameEntry) -> str:
    """The text of the game's Steam manifest, or ``''``."""
    path = manifest_path(entry)
    if path is None:
        return ""
    try:
        with open(path, encoding="utf-8", errors="ignore") as handle:
            return handle.read(200_000)
    except OSError:
        return ""


def _field(text: str, name: str) -> str:
    found = re.search(rf'"{name}"\s+"(\d{{1,20}})"', text, re.IGNORECASE)
    return found[1] if found else ""


def steam_state(entry: GameEntry) -> str:
    """``"update"``, ``"incomplete"``, ``"ok"`` or ``""`` when it cannot be told.

    "ok" is only what Steam last wrote down: it learns of an update while open.
    """
    text = manifest(entry)
    flags = _field(text, "StateFlags")
    if not flags:
        return ""
    value = int(flags)
    target = _field(text, "TargetBuildID")
    if value & (_FILES_MISSING | _FILES_CORRUPT) or not value & _FULLY_INSTALLED:
        return "incomplete"
    if value & (_UPDATE_REQUIRED | _UPDATING) or target not in ("", "0", _field(text, "buildid")):
        return "update"
    return "ok"


def _steam_signed_in() -> bool:
    """Whether the open Steam says someone is signed in. The account is not kept."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Valve\Steam\ActiveProcess") as key:
            anyone = bool(winreg.QueryValueEx(key, "ActiveUser")[0])
            pid = int(winreg.QueryValueEx(key, "pid")[0])
    except (ImportError, OSError, ValueError, TypeError):
        return False
    if not anyone or not pid:
        return False
    found = default_table().info(pid)       # a crashed Steam leaves the value behind
    return found is not None and found.name.lower() == "steam.exe"


def _installed(key: str) -> Optional[bool]:
    if key == "steam":
        root = discovery._steam_install_path()
        # The registry entry outlives a half-removed Steam.
        return bool(root) and Path(root, "steam.exe").is_file()
    return launchers.ADAPTERS[key].launcher_installed()


def _store(key: str, games: int) -> StoreCheck:
    name = STORES[key]
    try:
        installed = _installed(key)
        signed_in = key == "steam" and installed and _steam_signed_in()
    except Exception:                   # one store must not hide the others
        installed, signed_in = None, False
    if key == "gog":                    # its games start by themselves
        state, words = NO_SIGN_IN, ("No sign-in needed to play" if installed else
                                    "Its games play without the GOG app")
    elif installed is False:
        state, words = MISSING, "Not installed"
    elif signed_in:
        state, words = SIGNED_IN, "Installed, signed in"
    elif installed:
        state, words = CHECK, f"Installed. Open {name} and check"
    else:
        state, words = CHECK, f"Could not check. Open {name} and check"
    return StoreCheck(name, games, state, words)


def check(entries: Sequence[GameEntry]) -> Checks:
    """Everything about these games that can be told without starting anything."""
    counts: dict = {}
    updates, incomplete, read, unread = [], [], 0, 0
    for entry in entries:
        if entry.launcher in STORES:
            counts[entry.launcher] = counts.get(entry.launcher, 0) + 1
        state = steam_state(entry)
        if not state:
            unread += 1
            continue
        read += 1
        if state == "update":
            updates.append(entry.name)
        elif state == "incomplete":
            incomplete.append(entry.name)
    return Checks(tuple(_store(key, counts[key]) for key in STORES if key in counts),
                  tuple(sorted(updates, key=name_key)),
                  tuple(sorted(incomplete, key=name_key)), read, unread)


def update_warning(entries: Sequence[GameEntry]) -> str:
    """What to say before a run about the games in it that Steam has to update."""
    names = [e.name for e in entries if steam_state(e) in ("update", "incomplete")]
    if not names:
        return ""
    shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
    return (f"Steam has an update or download waiting for: {shown}. Update in Steam first; "
            "an update can undo a game's preparation.")
