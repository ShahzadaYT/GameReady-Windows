"""The plain data the handheld screens show, and the calls they make.

The screens hold no engine logic: whatever implements :class:`Backend` decides
every status, value and sentence, and the screens only draw them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import IntEnum
from typing import Callable, List, Optional, Protocol, Sequence, Tuple

from ..checks import CHECK, MISSING, NO_SIGN_IN, SIGNED_IN, Checks
from ..textnorm import name_key, strip_noise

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
    appid: str = ""             # Steam's, for the cover picture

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
    minutes: Optional[int] = None       # for "prepare", from earlier runs
    checks: Optional[Checks] = None     # None: still being looked up


#: A game's status on a tile: the words (longest first), a mark, and a kind of colour.
def tile_status(game: Game) -> Tuple[Tuple[str, ...], str, str]:
    if game.auto:
        return ("To prepare",), "\u25cb", "plain"
    status = game.status
    if status is Status.PROVEN:
        return ("Works offline",), "\u2713", "good"
    if status is Status.LAUNCHED:
        return ("Launched online", "Online only"), "\u2713", "info"
    if status is Status.EXPIRES:
        return ("Expires too soon", "Expires"), "!", "attention"
    if status is Status.WONT_WORK:
        return ("Won't work offline", "Won't work"), "\u2715", "bad"
    return (game.badge, "Needs you"), "!", "attention"


def ready_count(games: Sequence[Game]) -> int:
    """Games that have been started online or proven offline, and have not run out."""
    return sum(g.status >= Status.LAUNCHED for g in games)


def trip_line(trip: Trip) -> str:
    """Every game that is not ready, each counted once, so ready plus these is the total."""
    games = trip.games
    new = sum(g.auto for g in games)
    time = f", about {trip.minutes} min" if trip.minutes else ""
    # What Get ready starts can include a game listed below, so then it is said apart.
    apart = trip.next_step == "prepare" and trip.count and trip.count != new
    parts = []
    if new:
        parts.append(f"{new} to prepare{'' if apart else time}")
    for status, one, many in (
        (Status.NEEDS_YOU, "needs you", "need you"),
        (Status.EXPIRES, "expires too soon", "expire too soon"),
        (Status.WONT_WORK, "won't work offline", "won't work offline"),
    ):
        count = sum(g.status is status and not g.auto for g in games)
        if count:
            parts.append(f"{count} {one if count == 1 else many}")
    untried = sum(g.status is Status.LAUNCHED for g in games)
    if untried:
        parts.append(f"{untried} of the ready games {'is' if untried == 1 else 'are'} "
                     "not tried offline yet")
    if apart:
        parts.append(f"Get ready starts {trip.count} game{'' if trip.count == 1 else 's'}{time}")
    return ". ".join(parts) + "." if parts else ""


@dataclass(frozen=True)
class Step:
    title: str
    state: str                  # "done" | "attention" | "todo" | "check"
    detail: str


def _count(count: int, word: str = "game") -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _signed_out(trip: Trip) -> int:
    return sum(g.status is Status.NEEDS_YOU and g.reason.startswith("sign in")
               for g in trip.games)


def _stores_step(trip: Trip) -> Step:
    title, asked = "Stores signed in", _signed_out(trip)
    stores = trip.checks.stores if trip.checks else ()
    missing = [s.name for s in stores if s.state == MISSING]
    if asked:
        return Step(title, "attention", f"{_count(asked)} asked to sign in")
    if missing:
        return Step(title, "attention", f"{missing[0]} is not installed" if len(missing) == 1
                    else f"{len(missing)} stores are not installed")
    open_these = [s.name for s in stores if s.state == CHECK]
    if stores and not open_these:
        done = any(s.state == SIGNED_IN for s in stores)
        return Step(title, "done", "Signed in" if done else "No sign-in needed")
    if len(open_these) == 1:
        return Step(title, "check", f"Open {open_these[0]} and check")
    return Step(title, "check", f"Check {len(open_these)} stores yourself" if open_these
                else "Check this yourself")


def _updates_step(trip: Trip) -> Step:
    title, checks = "Games updated", trip.checks
    waiting = len(checks.updates) + len(checks.incomplete) if checks else 0
    if waiting:
        return Step(title, "attention", f"{_count(waiting)} waiting for Steam")
    # Never "done": a manifest only says what Steam last heard, and other stores say nothing.
    if checks and checks.steam_read:
        return Step(title, "check", "Steam shows none waiting" if not checks.unread
                    else "Check games outside Steam")
    return Step(title, "check", "Check this yourself")


def steps(trip: Trip) -> Tuple[Step, ...]:
    """The four things to do before leaving. What cannot be checked is never "done"."""
    games, total = trip.games, len(trip.games)

    def counted(title: str, count: int, word: str, stuck: bool) -> Step:
        if not total:
            return Step(title, "todo", "No games yet")
        state = "done" if count == total else "attention" if stuck else "todo"
        return Step(title, state, f"{count} of {total} {word}")

    return (_stores_step(trip), _updates_step(trip),
            counted("Start each online", ready_count(games), "started",
                    any(g.status <= Status.EXPIRES and not g.auto for g in games)),
            counted("Try in airplane mode", sum(g.status is Status.PROVEN for g in games),
                    "proven", any(g.status is Status.WONT_WORK for g in games)))


@dataclass(frozen=True)
class StepDetail:
    title: str
    message: str                            # what to do next
    rows: Tuple[Tuple[str, str], ...] = ()  # (what, its state)
    action: str = ""                        # "prepare" | "rehearse" | "check"


def _rows(games: Sequence[Game]) -> Tuple[Tuple[str, str], ...]:
    return tuple((g.name, "To prepare" if g.auto else g.badge)
                 for g in sorted(games, key=lambda g: name_key(g.name)))


def step_detail(index: int, trip: Trip) -> StepDetail:
    """What a step card opens."""
    step = steps(trip)[index]
    checks = trip.checks
    if index == 0:
        rows = tuple((f"{s.name} ({_count(s.games)})", s.words)
                     for s in (checks.stores if checks else ()))
        asked = _signed_out(trip)
        message = ((f"{_count(asked)} asked to sign in during the last run. " if asked else "")
                   + "Open each store while online, sign in, and tick its remember-me box. "
                   "TravelReady does not read passwords or account details, so it can only "
                   "tell for Steam, while Steam is open.")
        return StepDetail(step.title, message, rows, "check")
    if index == 1:
        rows = tuple([(n, "Update waiting in Steam") for n in (checks.updates if checks else ())]
                     + [(n, "Not fully installed")
                        for n in (checks.incomplete if checks else ())])
        if rows:
            message = ("Open Steam, finish these downloads, then press Get ready. An update "
                       "can undo a game's preparation.")
        else:
            message = ("Open each store and let its updates finish before you prepare. ")
            message += ("Steam shows no update waiting; it only learns of one while it is "
                        "open. " if checks and checks.steam_read else "")
            message += "For other stores, check this yourself."
        return StepDetail(step.title, message, rows, "check")
    if index == 2:
        left = [g for g in trip.games if g.status < Status.LAUNCHED]
        rows = _rows(left)
        if not trip.games:
            return StepDetail(step.title, "Scan for games first.")
        if not left:
            return StepDetail(step.title, "Every game has been started while online.")
        ready = any(g.to_prepare for g in left)
        return StepDetail(step.title, "Get ready starts and closes the games that are to "
                          "prepare. Open a game marked Needs you to see what to do.",
                          rows, "prepare" if ready else "")
    left = [g for g in trip.games if g.status is not Status.PROVEN]
    rows = _rows(left)
    if not trip.games:
        return StepDetail(step.title, "Scan for games first.")
    if not left:
        return StepDetail(step.title, "Every game has started with the internet off.")
    ready = any(g.status is Status.LAUNCHED for g in left)
    return StepDetail(step.title, "Turn on airplane mode, then rehearse: only that proves a "
                      "game starts without the internet." if ready else
                      "Start the games online first, then try them in airplane mode.",
                      rows, "rehearse" if ready else "")


# -- finding games ------------------------------------------------------------

SORTS: Tuple[Tuple[str, str], ...] = (("name", "Name"), ("status", "Status"), ("store", "Store"))
#: The words a tile says, as the choices of the status filter.
STATUS_GROUPS = ("Needs you", "To prepare", "Expires too soon", "Won't work offline",
                 "Launched online", "Works offline")


def status_group(game: Game) -> str:
    words = tile_status(game)[0][0]
    return words if words in STATUS_GROUPS else "Needs you"


def _folded(name: str) -> str:
    return strip_noise(name).casefold()


def find_games(games: Sequence[Game], text: str = "", sort: str = "name", store: str = "",
               status: str = "") -> List[Game]:
    """The games that match, in the chosen order. ``""`` for a choice means any."""
    needle = _folded(text).strip()
    found = [g for g in games if (not needle or needle in _folded(g.name))
             and (not store or g.store == store)
             and (not status or status_group(g) == status)]
    order = {"status": lambda g: (STATUS_GROUPS.index(status_group(g)), name_key(g.name)),
             "store": lambda g: (g.store.casefold(), name_key(g.name))}
    return sorted(found, key=order.get(sort, lambda g: name_key(g.name)))


def _group(game: Game, sort: str) -> str:
    if sort == "status":
        return status_group(game)
    if sort == "store":
        return game.store
    first = next((c for c in _folded(game.name) if c.isalnum()), "#")
    return "#" if first.isdigit() else first


def jump(games: Sequence[Game], index: int, sort: str) -> int:
    """The first game of the next letter (or status, or store), round to the start."""
    if not games:
        return 0
    here = _group(games[index], sort)
    return next((i for i in range(index + 1, len(games)) if _group(games[i], sort) != here), 0)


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
    size: str = ""                      # "61 GB"; "" when not known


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
    def play(self, game_id: str) -> Optional[str]: ...   # never records or closes anything
    def steam_root(self) -> str: ...                     # "" when there is no Steam
    def opened(self, game_id: str) -> None: ...
    def view(self) -> Tuple[str, str, str]: ...       # sort, store, status
    def set_view(self, sort: str, store: str, status: str) -> None: ...
    def check_again(self) -> Optional[str]: ...       # stores and updates
    def problem_report(self) -> Optional[str]: ...
    #: Menu entries for "games", "tools" or (with an ID) "game".
    def actions(self, where: str, game_id: Optional[str] = None
                ) -> Sequence[Tuple[str, Callable[[], Optional[str]]]]: ...
