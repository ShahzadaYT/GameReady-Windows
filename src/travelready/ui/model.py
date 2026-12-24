"""The plain data the handheld screens show, and the calls they make.

The screens hold no engine logic: whatever implements :class:`Backend` decides
every status, value and sentence, and the screens only draw them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import IntEnum
from typing import Callable, Optional, Protocol, Sequence, Tuple

PRESETS: Tuple[Tuple[str, str], ...] = (
    ("battery", "Battery"), ("balanced", "Balanced"), ("performance", "Performance"),
)


class Status(IntEnum):
    """One per game, worst first."""

    WONT_WORK = 0
    NEEDS_YOU = 1
    EXPIRES = 2
    LAUNCHED = 3
    PROVEN = 4


STATUS_TEXT = {
    Status.WONT_WORK: "Won't work offline",
    Status.NEEDS_YOU: "Needs you",
    Status.EXPIRES: "Expires before you're back",
    Status.LAUNCHED: "Launched online",
    Status.PROVEN: "Proven offline",
}


BADGE_REASON = 28
#: The reason of a game that was never launched.
NOT_PREPARED = "not prepared yet"


@dataclass(frozen=True)
class Game:
    id: str
    name: str
    store: str
    status: Status
    reason: str = ""        # a few words, shown after "Needs you: "
    explanation: str = ""   # the full sentence, for the game page
    auto: bool = False      # Prepare sorts it out by itself: not a warning
    to_prepare: bool = False    # still has to be launched online

    @property
    def badge(self) -> str:
        if self.auto:
            return "Not prepared yet" if self.reason == NOT_PREPARED else "Launch again"
        text = STATUS_TEXT[self.status]
        # A sentence does not fit a badge; the game page shows it instead.
        if self.status is Status.NEEDS_YOU and 0 < len(self.reason) <= BADGE_REASON:
            return f"{text}: {self.reason}"
        return text


@dataclass(frozen=True)
class Trip:
    return_date: Optional[date]         # None: not set yet
    games: Tuple[Game, ...]
    next_step: str                      # "scan" | "prepare" | "rehearse" | "ready" | "blocked"
    count: int = 0                      # games to launch, or that need the user
    ready_until: Optional[date] = None  # for "ready"


@dataclass(frozen=True)
class Setting:
    name: str
    current: Optional[str]              # None: not known
    new: str
    applicable: bool = True             # False: only the game's menu can change it
    changed: bool = True                # False: it already is the new value


@dataclass(frozen=True)
class GameSettings:
    preset: str                         # a key of PRESETS
    rows: Tuple[Setting, ...] = ()
    source: str = ""                    # "Estimate, not tested on this game"
    blocked_reason: str = ""            # non-empty: the app may not edit this game
    advice: str = ""                    # anything else to change in the game's menu
    can_apply: bool = True
    can_undo: bool = False
    loading: bool = False               # still being looked up; refresh() when it arrives
    status: str = ""                    # what was written, or why there is nothing to do
    safety: str = ""                    # shown beside Apply: anti-cheat and backup
    undo_warning: str = ""              # non-empty: ask before Undo

    @property
    def writes_something(self) -> bool:
        return (self.can_apply and not self.blocked_reason and not self.loading
                and any(r.applicable and r.changed for r in self.rows))


@dataclass(frozen=True)
class GamePage:
    game: Game
    settings: GameSettings


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    enabled: bool


@dataclass(frozen=True)
class Backup:
    id: str
    game: str
    when: str


@dataclass(frozen=True)
class AppSettings:
    device: str
    launchers: Tuple[Tuple[str, str], ...]   # (name, state)
    sources: Tuple[Source, ...]
    backups: Tuple[Backup, ...]
    default_preset: str
    can_write: bool = True           # False: no game file can be written yet


class Backend(Protocol):
    """What part B implements. Called on the Tk thread only.

    Long work must go to a thread and report back with ``after``, using
    ``show_progress`` / ``hide_progress`` / ``refresh`` on the app. An action
    may return a sentence, which is shown to the user in a dialog.
    """

    def trip(self) -> Trip: ...
    def library(self) -> Tuple[Game, ...]: ...
    def game_page(self, game_id: str) -> GamePage: ...
    def app_settings(self) -> AppSettings: ...

    def prepare(self, game_id: Optional[str] = None) -> Optional[str]: ...
    def rehearse(self, game_id: Optional[str]) -> Optional[str]: ...   # None: all
    def stop(self) -> Optional[str]: ...
    def set_return_date(self, day: date) -> Optional[str]: ...
    def select_preset(self, game_id: str, preset: str) -> Optional[str]: ...
    def apply(self, game_id: str) -> Optional[str]: ...
    def undo(self, game_id: str) -> Optional[str]: ...
    def set_source(self, source_id: str, enabled: bool) -> Optional[str]: ...
    def restore_backup(self, backup_id: str) -> Optional[str]: ...
    def set_default_preset(self, preset: str) -> Optional[str]: ...
    def optimise(self) -> Optional[str]: ...
    def scan(self) -> Optional[str]: ...
    def opened(self, game_id: str) -> None: ...
    #: Menu entries for "games", "tools" or (with an ID) "game".
    def actions(self, where: str, game_id: Optional[str] = None
                ) -> Sequence[Tuple[str, Callable[[], Optional[str]]]]: ...
