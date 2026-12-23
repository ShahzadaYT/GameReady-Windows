"""preferences.py — choices the user makes that the window and the command line share.

Two choices live here because both front ends must honour them identically:

``device_override``
    The device class the user says this is, when detection is wrong or cannot
    decide. Empty means "use what was detected".

``rogallylife_sync_allowed``
    Whether GameReady may download from ROG Ally Life at all. **Off by
    default.** The site's robots.txt asks AI agents to stay away and says its
    business depends on direct visits, and it offers no API or licence, so
    bulk syncing waits until the user has recorded a decision (ideally after
    the site has given permission). Opening a game's page in the browser is a
    visit, not a sync, and is always available.

The file lives in GameReady's own data directory and is written atomically.
Reading it never writes.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

from .apppaths import data_dir
from .textnorm import atomic_write

PREFERENCES_FILE = "preferences.json"


def _path() -> Path:
    return data_dir() / PREFERENCES_FILE


@dataclass
class Preferences:
    device_override: str = ""
    rogallylife_sync_allowed: bool = False
    rogallylife_decided_at: str = ""
    rogallylife_note: str = ""
    #: The trip, for offline.py: YYYY-MM-DD and an ISO time. Empty = not said.
    return_date: str = ""
    xbox_offline_since: str = ""
    #: Battery, Balanced or Performance for the library, and per game ID.
    preset: str = "balanced"
    #: Whether Deck Verified reports are used when choosing settings.
    deck_verified: bool = True
    game_presets: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Preferences":
        """The saved preferences, or the defaults. A damaged file means defaults:
        in particular, it can never turn sync on."""
        target = Path(path) if path else _path()
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        prefs = cls(**values)
        # Only a real boolean true enables sync; "yes", 1 or a typo do not.
        prefs.rogallylife_sync_allowed = prefs.rogallylife_sync_allowed is True
        prefs.device_override = str(prefs.device_override or "").strip().lower()
        if not isinstance(prefs.game_presets, dict):
            prefs.game_presets = {}
        return prefs

    def save(self, path: Optional[Path] = None) -> None:
        target = Path(path) if path else _path()
        atomic_write(target, json.dumps(asdict(self), indent=2))


def rogallylife_sync_allowed(path: Optional[Path] = None) -> bool:
    """Has the user allowed GameReady to download from ROG Ally Life?"""
    return Preferences.load(path).rogallylife_sync_allowed


def rogallylife_sync_hint(path: Optional[Path] = None) -> str:
    """What to tell a user who has no cached recommendations."""
    if rogallylife_sync_allowed(path):
        return "Run 'travelready settings update' while you are online."
    return ("ROG Ally Life sync is off until you record permission "
            "('travelready settings permission'); you can open the game's page instead.")


def set_rogallylife_sync(allowed: bool, note: str = "",
                         path: Optional[Path] = None) -> Preferences:
    """Record the user's decision, with when it was made and why."""
    prefs = Preferences.load(path)
    prefs.rogallylife_sync_allowed = bool(allowed)
    prefs.rogallylife_decided_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    prefs.rogallylife_note = str(note or "").strip()
    prefs.save(path)
    return prefs


def set_device_override(device: str, path: Optional[Path] = None) -> Preferences:
    """Store the device class the user chose; ``""`` returns to detection."""
    prefs = Preferences.load(path)
    prefs.device_override = str(device or "").strip().lower()
    prefs.save(path)
    return prefs
