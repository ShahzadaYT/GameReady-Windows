"""preferences.py — choices the user makes that the window and the command line share.

For example ``device_override``: the device class the user says this is, when
detection is wrong or cannot decide. Empty means "use what was detected".

The file lives in TravelReady's own data directory and is written atomically.
Reading it never writes.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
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
    #: Unused since 0.6.1 (the ROG Ally Life sync is gone); kept so that saving
    #: does not drop what an older version wrote.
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
    #: How the Games screen is sorted and filtered; "" shows every store or status.
    games_sort: str = "name"
    games_store: str = ""
    games_status: str = ""

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Preferences":
        """The saved preferences, or the defaults when the file is damaged."""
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
        prefs.device_override = str(prefs.device_override or "").strip().lower()
        if not isinstance(prefs.game_presets, dict):
            prefs.game_presets = {}
        return prefs

    def save(self, path: Optional[Path] = None) -> None:
        target = Path(path) if path else _path()
        atomic_write(target, json.dumps(asdict(self), indent=2))


def set_device_override(device: str, path: Optional[Path] = None) -> Preferences:
    """Store the device class the user chose; ``""`` returns to detection."""
    prefs = Preferences.load(path)
    prefs.device_override = str(device or "").strip().lower()
    prefs.save(path)
    return prefs
