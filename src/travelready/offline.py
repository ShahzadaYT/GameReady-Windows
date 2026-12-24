"""offline.py — will this game start offline, and until when?

One rules table and one function, :func:`evaluate`, with no user interface.
Every screen reads the answer from here, so there is one expiry rule.

``Launched online`` means a game started while the internet was up. Only an
offline rehearsal makes it ``Proven offline``. A number of days appears only
where the store's own page publishes one.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from . import environment
from .preferences import Preferences

WONT_WORK = "Won't work offline"
NEEDS_YOU = "Needs you"
EXPIRES = "Expires before you're back"
LAUNCHED = "Launched online"
PROVEN = "Proven offline"
#: Worst first. A game has exactly one.
STATUSES = (WONT_WORK, NEEDS_YOU, EXPIRES, LAUNCHED, PROVEN)

_FAILED = {"FAIL", "TIMEOUT", "NOT_FOUND", "ACCESS_DENIED", "NEEDS_YOU"}

AIRPLANE_SETTINGS = "ms-settings:network-airplanemode"


@dataclass(frozen=True)
class Rule:
    """One store's published offline rule. ``days`` is None when none is published."""

    steps: str
    source_url: str
    days: Optional[int] = None
    owned_days: Optional[int] = None


# Each page was read on 2026-12-23. Never add a number a page does not state.
RULES = {
    "xbox": Rule(
        "Turn on Xbox app > Settings > App > Offline permissions enabled (one "
        "device at a time), then launch each game online once, after Windows "
        "updates, even if you launched it before. Game Pass licences last 30 "
        "days offline, owned games one year.",
        "https://support.xbox.com/en-US/help/games-apps/game-setup-and-play/"
        "play-games-offline-on-windows-10-using-offline-mode",
        days=30, owned_days=365),
    "ea": Rule(
        "Sign in to the EA app with Keep me signed in, and go online and log in "
        "at least once every 30 days.",
        "https://help.ea.com/en/articles/platforms/play-games-offline-ea-app/",
        days=30),
    "ubisoft": Rule(
        "Launch each game online once on the store you will use offline. Via "
        "Steam, Epic or Xbox, turn on that store's offline mode too. Not every "
        "game supports offline play.",
        "https://www.ubisoft.com/en-us/help/connectivity-and-performance/article/"
        "offline-experience-in-ubisoft-games-on-pc/000063188"),
    "steam": Rule(
        "Start Steam online with Remember me ticked, update the game, launch it "
        "once, then Steam > Go Offline.",
        "https://help.steampowered.com/en/faqs/view/0E18-319B-E34B-B2C8"),
    "epic": Rule(
        "Offline mode turns on by itself when there is no internet. Not all "
        "games support it.",
        "https://www.epicgames.com/help/technical-support-c-36624475/"
        "general-support-c-35761596/how-do-i-run-games-in-offline-mode-using-"
        "the-epic-games-launcher-a19005803"),
    "gog": Rule(
        "Single-player works offline, and GOG Galaxy is not needed for it.",
        "https://www.gog.com/forum/general/"
        "bgog_2022_update_2b_our_commitment_to_drmfree_gaming_8cb8b"),
    "battlenet": Rule(
        "Most games need the internet. For those with an offline mode: Battle.net "
        "login screen > Settings > Continue Without Logging In.",
        "https://us.support.blizzard.com/en/help/article/2862"),
}
_NO_RULE = Rule("No offline rule is known for this launcher.", "")


def rule_for(launcher: str) -> Rule:
    return RULES.get(str(launcher or "").strip().lower(), _NO_RULE)


def _when(stamp: str) -> Optional[datetime]:
    try:
        value = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


@dataclass(frozen=True)
class Trip:
    """What the engine needs to know besides the game."""

    today: date
    return_date: Optional[date] = None
    #: When the user turned Xbox "Offline permissions" on; "" if never said.
    xbox_offline_since: str = ""
    windows_build: str = ""

    @classmethod
    def load(cls) -> "Trip":
        prefs = Preferences.load()
        try:
            back = date.fromisoformat(prefs.return_date)
        except (TypeError, ValueError):
            back = None
        return cls(today=date.today(), return_date=back,
                   xbox_offline_since=str(prefs.xbox_offline_since or ""),
                   windows_build=environment.windows_build())


def set_trip(*, return_date: Optional[str] = None,
             xbox_offline_since: Optional[str] = None) -> None:
    """Save dates typed by the user (YYYY-MM-DD). ``None`` leaves one as it is,
    ``""`` clears it. Raises ``ValueError`` on anything else."""
    if return_date is None and xbox_offline_since is None:
        return                      # most commands: write nothing
    prefs = Preferences.load()
    if return_date is not None:
        text = return_date.strip()
        prefs.return_date = date.fromisoformat(text).isoformat() if text else ""
    if xbox_offline_since is not None:
        text = xbox_offline_since.strip()
        if text:
            day = date.fromisoformat(text)
            if day > date.today():
                raise ValueError("that date is in the future")
            # Today means now; an earlier day counts from its end, so a launch
            # that may have come first does not count.
            when = (datetime.now() if day == date.today()
                    else datetime.combine(day, time(23, 59, 59)))
            text = when.astimezone().isoformat(timespec="seconds")
        prefs.xbox_offline_since = text
    prefs.save()


@dataclass(frozen=True)
class GameStatus:
    status: str
    reason: str
    expires: Optional[date] = None
    #: Would another launch while online improve this?
    launch_again: bool = False
    #: A few words for a badge; ``reason`` is the full sentence.
    short: str = ""
    #: Something only the user can do, so another launch alone will not fix it.
    user: bool = False


def unsupported(entry) -> bool:
    return (str(getattr(entry, "verification", "")).lower() == "unsupported"
            or getattr(entry, "offline_support", "") == "unsupported"
            or getattr(entry, "offline_playable", True) is False)


def evaluate(entry, trip: Optional[Trip] = None) -> GameStatus:
    """The one status of one installed copy."""
    trip = trip or Trip.load()
    launcher = str(entry.launcher or "").lower()
    rule = rule_for(launcher)
    result = str(entry.last_result or "").strip().upper()
    online = _when(entry.online_launch_at)
    proven = _when(entry.offline_verified_at)

    def needs(short: str, reason: str, again: bool = True, user: bool = False) -> GameStatus:
        return GameStatus(NEEDS_YOU, reason, launch_again=again, short=short, user=user)

    if unsupported(entry):
        return GameStatus(WONT_WORK, "This game is marked as not playable offline.")
    failed = _when(entry.offline_failed_at)
    if failed:
        return GameStatus(WONT_WORK, "It did not start in the offline rehearsal on "
                          f"{failed.astimezone():%d %b}.", launch_again=True)
    if result in _FAILED:
        return needs("last start failed", "The last start took too long."
                     if result == "TIMEOUT" else "The last start did not work.", user=True)
    if launcher == "xbox":
        allowed = _when(trip.xbox_offline_since)
        if allowed is None:
            return needs("allow Xbox offline", "Turn on Xbox app > Settings > App > Offline permissions "
                         "enabled, then launch this game again.", user=True)
        if online is None or online < allowed:
            return needs("launch it again", "Not launched online since Offline permissions were turned "
                         "on; launches from before that do not count.")
        if trip.windows_build and entry.windows_build != trip.windows_build:
            return needs("Windows updated", "Windows was updated since the last launch. Launch it again.")
        # A rehearsal from before either change proves nothing now.
        if proven and (proven < allowed or (
                trip.windows_build
                and entry.offline_verified_build != trip.windows_build)):
            proven = None
    # A day's grace for time zones. Later than that, the PC's date has gone back.
    ahead = datetime.now(timezone.utc) + timedelta(days=1)
    if any(stamp and stamp > ahead for stamp in (online, proven)):
        return needs("check the date", "The last launch is dated after today. Check the date "
                     "on this PC, then launch it again.")
    if online is None and proven is None:
        if result == "PASS":
            return needs("launch it again", "Launched, not confirmed online. Launch it again.")
        if result:
            return needs("not checked yet", "Confirmed by you, not checked by TravelReady.")
        return needs("not prepared yet", "Not started yet. Prepare it while you are online.")
    if launcher == "battlenet" and proven is None:
        return needs("try it offline", "Needs internet. Only an offline rehearsal can show this game "
                     "works without it.", again=online is None, user=True)

    days = rule.owned_days if rule.owned_days and entry.ownership == "owned" else rule.days
    expires = None
    if days:
        if online is None:
            return needs("launch it online", f"Launch it online so the {days} days can be counted.")
        launched_on = online.astimezone().date()
        expires = launched_on + timedelta(days=days)
        # The last day does not count: the hours may already have run out.
        if expires <= max(trip.return_date or trip.today, trip.today):
            return GameStatus(EXPIRES, f"The {days}-day window ends {expires:%d %b %Y}.",
                              expires, launch_again=launched_on < trip.today)
    limit = (f"Good until {expires:%d %b %Y}." if expires
             else "This store has no published limit.")
    if proven:
        return GameStatus(PROVEN, f"Started with the internet off. {limit}", expires)
    return GameStatus(LAUNCHED, f"Started while online; not yet tried offline. {limit}",
                      expires)


def game_status(identity, trip: Optional[Trip] = None) -> GameStatus:
    """The one status of one game: that of the copy TravelReady prepares."""
    installation = identity.best_installation()
    if installation is None:
        return GameStatus(NEEDS_YOU, "Not installed.", short="not installed")
    return evaluate(installation.entry, trip)


def open_airplane_settings() -> None:
    """Show Windows' airplane mode page. TravelReady never changes the adapter."""
    if hasattr(os, "startfile"):
        os.startfile(AIRPLANE_SETTINGS)
