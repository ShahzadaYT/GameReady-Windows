"""Example data for the handheld screens: ``python -m travelready.ui.demo``.

Nothing here touches the PC. Part B replaces :class:`DemoBackend`.
"""
from __future__ import annotations

import sys
import tkinter as tk
from dataclasses import replace
from datetime import date

from ..checks import CHECK, NO_SIGN_IN, SIGNED_IN, Checks, StoreCheck
from .gamepad import GamepadPoller
from .handheld import HandheldApp
from .model import (AppSettings, Backup, Game, GamePage, GameSettings, Setting, Source, Status,
                    Trip)
from .theme import THEME
from .widgets import px

_SAMPLES = (
    ("Neon Harbour", "Steam", Status.WONT_WORK, "",
     "This game needs the internet every time it starts."),
    ("Dune Courier", "EA", Status.NEEDS_YOU, "sign in to EA",
     "EA showed its sign-in window, so the game was not started."),
    ("Lantern Deep", "Xbox", Status.EXPIRES, "",
     "Its offline licence ends on 9 Jan. Launch it online again closer to the trip."),
    ("Paper Kingdoms", "Ubisoft", Status.LAUNCHED, "",
     "It started while online. Rehearse offline to prove it works without internet."),
    ("Orbit Gardeners", "Epic", Status.PROVEN, "",
     "It started with no internet on 20 Dec."),
    ("Glass Summit", "GOG", Status.PROVEN, "", "It started with no internet on 20 Dec."),
    ("The Extraordinarily Long Voyage of the Brass Albatross: Definitive Edition",
     "Battle.net", Status.NEEDS_YOU, "not prepared yet", "It has not been started yet."),
    ("Signal Fox", "Steam", Status.NEEDS_YOU, "not prepared yet", "It has not been started yet."),
)


class DemoBackend:
    """Remembers what was asked in ``calls``, so tests and screenshots can use it."""

    def __init__(self, count: int = len(_SAMPLES)) -> None:
        self.games = []
        for i in range(count):
            name, store, status, reason, explanation = _SAMPLES[i % len(_SAMPLES)]
            round_no = i // len(_SAMPLES)
            fresh = reason == "not prepared yet"
            self.games.append(Game(f"g{i}", f"{name} {round_no + 1}" if round_no else name,
                                   store, status, reason, explanation, auto=fresh,
                                   to_prepare=fresh, appid=str(i + 1) if store == "Steam" else ""))
        self.calls = []
        self.steam = ""             # a folder laid out like Steam's picture cache
        self.minutes = None
        self.return_date = date(2027, 1, 14)
        self.presets = {}
        self.default_preset = "balanced"
        self.applied = set()
        self.sources = {"deckverified": True}
        self.shown = ("name", "", "")
        self.checks = Checks(
            (StoreCheck("Steam", 3, SIGNED_IN, "Installed, signed in"),
             StoreCheck("Epic", 1, CHECK, "Installed. Open Epic and check"),
             StoreCheck("Xbox", 1, CHECK, "Installed. Open Xbox and check"),
             StoreCheck("GOG", 1, NO_SIGN_IN, "Its games play without the GOG app")),
            ("Signal Fox",), (), 3, 5)

    def trip(self) -> Trip:
        waiting = sum(1 for g in self.games if g.auto)
        if waiting:
            step = "prepare"
        elif any(g.status is Status.LAUNCHED for g in self.games):
            step = "rehearse"
        else:
            waiting = sum(1 for g in self.games if g.status <= Status.EXPIRES)
            step = "blocked" if waiting else "ready"
        if not self.games:
            step = "scan"
        return Trip(self.return_date, tuple(self.games), step, waiting, date(2027, 1, 19),
                    self.minutes, self.checks if self.games else None)

    def view(self):
        return self.shown

    def set_view(self, sort, store, status):
        self.shown = (sort, store, status)

    def check_again(self):
        self._record("check_again")

    def problem_report(self):
        self._record("problem_report")

    def play(self, game_id):
        self._record("play", game_id)
        return "Example data: no game was started."

    def steam_root(self):
        return self.steam

    def library(self):
        return tuple(self.games)

    def game_page(self, game_id: str) -> GamePage:
        game = next(g for g in self.games if g.id == game_id)
        preset = self.presets.get(game_id, self.default_preset)
        cap = {"battery": "30", "balanced": "40", "performance": "60"}[preset]
        applied = game_id in self.applied
        rows = tuple(
            Setting(name, new if applied and writable else current, new, writable,
                    current != new and not (applied and writable))
            for name, current, new, writable in (
                ("Frame rate limit", "Off", cap, True), ("Upscaling", "Native", "Quality", True),
                ("Shadows", "Ultra", "Medium", True), ("Volumetric fog", "High", "Low", True),
                ("Textures", "High", "High", True), ("Motion blur", "On", "Off", True),
                ("Ray tracing", None, "Off", False)))
        if game.store == "EA":
            settings = GameSettings(
                preset, rows, "Estimate, not tested on this game",
                blocked_reason="This game uses anti-cheat, so the app never edits its files.",
                can_apply=False)
        else:
            settings = GameSettings(preset, rows, "Estimate, not tested on this game",
                                    can_apply=not applied, can_undo=applied,
                                    safety="No anti-cheat found. The file is backed up first.")
        return GamePage(game, settings, "61 GB" if game.store == "Steam" else "")

    def app_settings(self) -> AppSettings:
        return AppSettings(
            "ROG Xbox Ally X",
            (("Steam", "Found"), ("Epic", "Found"), ("Xbox", "Found"), ("EA", "Sign-in needed"),
             ("Ubisoft", "Found"), ("Battle.net", "Found"), ("GOG", "Not needed to play")),
            tuple(Source(k, "Deck Verified", v) for k, v in self.sources.items()),
            tuple(Backup(f"b{i}", g.name, f"{22 - i} Dec, 21:0{i}")
                  for i, g in enumerate(self.games[:6])),
            self.default_preset)

    def _record(self, *call) -> None:
        self.calls.append(call)

    def prepare(self, game_id=None):
        self._record("prepare")
        self.games = [replace(g, status=Status.LAUNCHED, reason="", auto=False, to_prepare=False)
                      if g.reason == "not prepared yet" or g.status is Status.EXPIRES else g
                      for g in self.games]

    def rehearse(self, game_id):
        self._record("rehearse", game_id)
        return "Turn on airplane mode, then run the rehearsal again."

    def scan(self):
        self._record("scan")

    def opened(self, game_id):
        pass

    def actions(self, where, game_id=None):
        return ((f"Example action ({where})", lambda: self._record("action", where, game_id)),)

    def stop(self):
        self._record("stop")

    def set_return_date(self, day):
        self._record("set_return_date", day)
        self.return_date = day

    def select_preset(self, game_id, preset):
        self._record("select_preset", game_id, preset)
        self.presets[game_id] = preset

    def apply(self, game_id):
        self._record("apply", game_id)
        self.applied.add(game_id)

    def undo(self, game_id):
        self._record("undo", game_id)
        self.applied.discard(game_id)

    def set_source(self, source_id, enabled):
        self._record("set_source", source_id, enabled)
        self.sources[source_id] = enabled

    def restore_backup(self, backup_id):
        self._record("restore_backup", backup_id)

    def set_default_preset(self, preset):
        self._record("set_default_preset", preset)
        self.default_preset = preset

    def optimise(self):
        self._record("optimise")
        return "Example data: nothing was changed."


def open_window(root: tk.Tk, backend, *, gamepad=None, size=(1280, 720)) -> HandheldApp:
    """``size`` is in pixels at 100% scaling."""
    root.title("TravelReady")
    root.configure(bg=THEME.bg_root)
    root.geometry(f"{px(root, size[0])}x{px(root, size[1])}+0+0")
    app = HandheldApp(root, backend, gamepad=gamepad)
    app.pack(fill="both", expand=True)
    return app


def main() -> int:
    from ..gui_app import enable_dpi_awareness

    enable_dpi_awareness()
    root = tk.Tk()
    games = int(sys.argv[1]) if len(sys.argv) > 1 else len(_SAMPLES)
    open_window(root, DemoBackend(games), gamepad=GamepadPoller())
    root.state("zoomed")        # the handheld's screen is exactly 1280x720 at 100%
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
