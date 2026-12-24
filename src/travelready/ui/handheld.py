"""The three handheld screens (Trip, Games, Settings) and the game page.

Everything is reachable with D-pad, A and B: every control is a ``Button`` or a
``RowList``, and navigation moves between whatever is on screen. Data and
actions come from a :class:`~travelready.ui.model.Backend`.
"""
from __future__ import annotations

import ctypes
import tkinter as tk
import os
import re
import string
import traceback
from datetime import date, timedelta
from typing import Callable, List, Optional, Sequence, Tuple

from ..apppaths import data_file
from ..launch_tester import redact
from .gamepad import GamepadPoller
from .model import NOT_PREPARED, PRESETS, Backend, Game, Status
from .theme import THEME, make_card
from .widgets import BODY, BOLD, RING, TITLE, Button, RowList, label, px, wrapped

SECTIONS = (("trip", "Trip"), ("games", "Games"), ("settings", "Settings"))

_PILL = {
    Status.WONT_WORK: (THEME.danger, THEME.danger_bg),
    Status.NEEDS_YOU: (THEME.warning, THEME.warning_bg),
    Status.EXPIRES: (THEME.warning, THEME.warning_bg),
    Status.LAUNCHED: (THEME.accent, THEME.info_bg),
    Status.PROVEN: (THEME.success, THEME.success_bg),
}

def _keys(*pairs) -> str:
    return "      ".join(f"{key}  {what}" for key, what in pairs)


_HINTS = {
    "dialog": _keys(("D-pad", "Move"), ("A", "Select"), ("B", "Cancel")),
    "progress": _keys(("A", "Stop")),
}

_KEYS = {
    "Up": "DPAD_UP", "Down": "DPAD_DOWN", "Left": "DPAD_LEFT", "Right": "DPAD_RIGHT",
    "Return": "A", "KP_Enter": "A", "Escape": "B", "x": "X", "X": "X",
    "Prior": "LB", "Next": "RB",
}


def _drives() -> List[str]:
    """Every drive Windows lists. Asking a drive itself hangs when it is an offline share."""
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return [f"{d}:\\" for i, d in enumerate(string.ascii_uppercase) if mask >> i & 1]


def _day(value) -> str:
    return f"{value.day} {value:%b}"


def _pill(game: Game) -> Tuple[str, str]:
    return (THEME.text_primary, THEME.bg_hover) if game.auto else _PILL[game.status]


def summary(games: Sequence[Game]) -> str:
    """The library in one line, best news first."""
    counts = [
        (sum(g.status is Status.PROVEN for g in games), "proven", "proven"),
        (sum(g.status is Status.LAUNCHED for g in games), "launched online", "launched online"),
        (sum(g.status is Status.EXPIRES for g in games), "expires too soon", "expire too soon"),
        (sum(g.status is Status.NEEDS_YOU and not g.auto for g in games),
         "needs you", "need you"),
        (sum(g.status is Status.WONT_WORK for g in games), "won't work", "won't work"),
        (sum(g.auto and g.reason != NOT_PREPARED for g in games),
         "to launch again", "to launch again"),
        (sum(g.auto and g.reason == NOT_PREPARED for g in games),
         "not prepared yet", "not prepared yet"),
    ]
    return ", ".join(f"{n} {one if n == 1 else many}" for n, one, many in counts if n)


def game_rows(games: Sequence[Game]):
    return [
        ((g.name, THEME.text_primary, None), (g.store, THEME.text_secondary, None),
         (g.badge, *_pill(g)))
        for g in games
    ]


class HandheldApp(tk.Frame):
    """The whole window. ``press`` takes the names ``GamepadPoller`` returns."""

    def __init__(self, parent: tk.Misc, backend: Backend, *,
                 gamepad: Optional[GamepadPoller] = None) -> None:
        super().__init__(parent, bg=THEME.bg_root)
        self.backend = backend
        self.screen = "trip"
        self.game_id: Optional[str] = None
        self._came_from = "trip"
        self._indexes: dict = {}      # list key -> selected row, kept across rebuilds
        self.focused = None           # the Button or RowList with the ring
        self._items: List = []
        self._overlay: Optional[tk.Frame] = None
        self._overlay_items: List = []
        self._overlay_kind = ""
        self._before_overlay: Optional[str] = None
        self._on_cancel: Optional[Callable[[], None]] = None
        self._next: Optional[Callable[[], None]] = None   # the Trip screen's main action
        self._next_text = ""
        self.on_close: Callable[[], None] = lambda: self.winfo_toplevel().destroy()

        self.top = tk.Frame(self, bg=THEME.bg_sidebar, padx=px(self, 12), pady=px(self, 6))
        self.top.pack(side="top", fill="x")
        self.hints = label(self, "", fg=THEME.text_secondary, bg=THEME.bg_sidebar,
                           padx=px(self, 16), pady=px(self, 4))
        self.hints.pack(side="bottom", fill="x")
        self.body = tk.Frame(self, bg=THEME.bg_root, padx=px(self, 16), pady=px(self, 10))
        self.body.pack(side="top", fill="both", expand=True)

        top = self.winfo_toplevel()
        for keysym, button in _KEYS.items():
            top.bind(f"<KeyPress-{keysym}>", lambda _e, b=button: self.press(b) or "break", add="+")
        top.bind("<FocusIn>", self._on_focus_in, add="+")

        self.gamepad = gamepad
        self.refresh()
        if gamepad is not None:
            self.after(80, self._poll)

    def _poll(self) -> None:
        try:
            pressed = self.gamepad.poll_pressed()
            # XInput is system-wide: a game being played or checked must not drive the app.
            if self.focus_displayof() is not None:
                for button in sorted(pressed):
                    self.press(button)
        except Exception as exc:
            self.failed(exc)
        finally:
            self.after(80, self._poll)

    def failed(self, exc: BaseException) -> None:
        """Something broke: keep a record for a report, say so in plain words."""
        try:
            with open(data_file("error.log"), "a", encoding="utf-8") as log:
                log.write(redact("".join(traceback.format_exception(exc))))
        except OSError:
            pass
        if self._overlay_kind != "progress":        # a run carries on behind its own screen
            self.dialog("Something went wrong",
                        "That did not work. The details are in error.log in the data folder.")

    # -- navigation ----------------------------------------------------------
    def press(self, button: str) -> None:
        if button == "A":
            if self.focused is not None:
                self.focused.activate()
        elif button.startswith("DPAD_"):
            self._move(button[5:].lower())
        elif button == "B":
            if self._overlay_kind == "dialog":
                self._close_overlay(self._on_cancel)
            elif self._overlay_kind == "progress" and self._asking:
                self._progress_buttons()
            elif self._overlay is None and self.screen == "game":
                self.show(self._came_from)
            elif self._overlay is None:
                self.dialog("Close TravelReady?", "Your list and results are saved.",
                            (("Keep open", None), ("Close", lambda: self.on_close())))
        elif self._overlay is None:
            if button == "X" and self.screen == "trip":
                if self._next is not None:
                    self._next()
            elif button in ("LB", "RB"):
                order = [key for key, _ in SECTIONS]
                here = self._came_from if self.screen == "game" else self.screen
                step = 1 if button == "RB" else -1
                self.show(order[(order.index(here) + step) % len(order)])

    def _scope(self) -> List:
        return self._overlay_items if self._overlay is not None else self._items

    def _move(self, direction: str) -> None:
        here = self.focused
        if here is None:
            return
        if direction in ("up", "down") and here.move(-1 if direction == "up" else 1):
            return
        self.update_idletasks()
        ax, ay, aw, ah = (here.winfo_rootx(), here.winfo_rooty(),
                          here.winfo_width(), here.winfo_height())
        best = None
        for item in self._scope():
            if item is here:
                continue
            bx, by, bw, bh = (item.winfo_rootx(), item.winfo_rooty(),
                              item.winfo_width(), item.winfo_height())
            gap = {"up": ay - (by + bh), "down": by - (ay + ah),
                   "left": ax - (bx + bw), "right": bx - (ax + aw)}[direction]
            if gap < -2 * RING:
                continue
            if direction in ("up", "down"):
                aside = max(0, bx - (ax + aw), ax - (bx + bw))
                centre = abs((bx + bw / 2) - (ax + aw / 2))
            else:
                aside = max(0, by - (ay + ah), ay - (by + bh))
                centre = abs((by + bh / 2) - (ay + ah / 2))
            score = (aside > 0, gap + 2 * aside, centre)
            if best is None or score < best[0]:
                best = (score, item)
        if best:
            self.set_focus(best[1])

    def set_focus(self, item) -> None:
        if self.focused is not None and self.focused.winfo_exists():
            self.focused.set_ring(False)
        self.focused = item
        if item is not None:
            item.set_ring(True)
            item.focus_target().focus_set()
            if self._overlay is None:
                self.hints.configure(text=self._hint())

    def _on_focus_in(self, event) -> None:
        """Keep the ring with Tk's focus, and keep both inside an open dialog."""
        for item in self._scope():
            if item.focus_target() is event.widget:
                if item is not self.focused:
                    self.set_focus(item)
                return
        if self._overlay is not None and any(i.focus_target() is event.widget for i in self._items):
            self.set_focus(self.focused)

    def show(self, screen: str, game_id: Optional[str] = None) -> None:
        if screen == "game":
            if self.screen != "game":
                self._came_from = self.screen
            self.game_id = game_id
            self.backend.opened(game_id)
        self.screen = screen
        self.focused = None
        self.refresh()

    def refresh(self) -> None:
        """Rebuild the current screen from the backend, keeping focus and selection."""
        focused = self.focused if self.focused is not None and self.focused.winfo_exists() else None
        # Under a dialog the ring stays in the dialog; remember the screen's own place.
        keep = self._before_overlay if self._overlay is not None else focused and focused.key
        for item in self._items:
            if isinstance(item, RowList) and item.winfo_exists():
                self._indexes[item.key] = item.index
        for frame in (self.top, self.body):
            for child in frame.winfo_children():
                child.destroy()
        self._items = []
        if self._overlay is None:
            self.focused = None
        self._build_top()
        default = getattr(self, f"_build_{self.screen}")()
        wanted = next((i for i in self._items if i.key == keep), default)
        if self._overlay is None:
            self.hints.configure(text=self._hint())
            self.set_focus(wanted)
        else:
            self._overlay.lift()
            self.hints.lift()
        self.update_idletasks()

    def _hint(self) -> str:
        """What the buttons do right now, for the control with the ring."""
        key = getattr(self.focused, "key", "")
        main = self.screen == "trip" and self._next is not None
        a = ("Open" if isinstance(self.focused, RowList) and self.focused.on_open else
             self._next_text if main and key == "main" else "Select")
        pairs = [("D-pad", "Move"), ("A", a)]
        if main and key != "main":
            pairs.append(("X", self._next_text))
        if self.screen == "game":
            pairs.append(("B", "Back"))
        else:
            pairs += [("B", "Close"), ("LB / RB", "Change screen")]
        return _keys(*pairs)

    def item(self, key: str):
        """The control with this key on the current screen or dialog."""
        return next(i for i in self._scope() if i.key == key)

    def _run(self, action: Callable[..., Optional[str]], *args) -> None:
        try:
            message = action(*args)
        except Exception as exc:        # a refusal or failure must reach the user, not the console
            message = f"That did not work: {exc}"
        self.refresh()
        if message:
            self.dialog("TravelReady", message)

    def _button(self, parent, text, command, key, **kw) -> Button:
        widget = Button(parent, text, command, key=key, **kw)
        self._items.append(widget)
        return widget

    def _list(self, parent, rows, key, **kw) -> RowList:
        widget = RowList(parent, rows, key=key, index=self._indexes.get(key, 0), **kw)
        self._items.append(widget)
        return widget

    # -- screens -------------------------------------------------------------
    def _build_top(self) -> None:
        here = self._came_from if self.screen == "game" else self.screen
        for key, text in SECTIONS:
            self._button(self.top, text, lambda k=key: self.show(k), f"tab:{key}",
                         selected=key == here).pack(side="left", padx=(0, px(self, 6)))
        back = self.backend.trip().return_date
        self._button(self.top, f"Back on {_day(back)}" if back else "Set return date",
                     self.pick_return_date, "date").pack(side="right")

    def _build_trip(self):
        trip = self.backend.trip()
        games = sorted(trip.games, key=lambda g: (g.status, g.name.casefold()))
        many = "" if trip.count == 1 else "s"
        hint = ""
        if trip.next_step == "scan":
            text, command = "Scan for games", lambda: self._run(self.backend.scan)
        elif trip.next_step == "blocked":
            text = f"{trip.count} game{many} need{'s' if trip.count == 1 else ''} you"
            hint, command = "Open the first", None
            first = next((g for g in games if g.status <= Status.EXPIRES and not g.auto), None)
            if first:
                command = lambda: self.show("game", first.id)
        elif trip.next_step == "prepare":
            text = f"Prepare {trip.count} game{many}"
            command = lambda: self._run(self.backend.prepare)
        elif trip.next_step == "rehearse":
            text, command = "Rehearse offline", lambda: self._run(self.backend.rehearse, None)
        else:
            text = f"Ready until {_day(trip.ready_until)}" if trip.ready_until else "Ready"
            command = None          # nothing to do, so nothing that looks like a button
        self._next, self._next_text = command, hint or text
        if command:
            main = self._button(self.body, text, command, "main", primary=True, height=64)
        else:
            main = label(self.body, text, font=TITLE, fg=THEME.success, anchor="center",
                         pady=px(self, 10))
        main.pack(fill="x")
        label(self.body, summary(games), fg=THEME.text_secondary).pack(
            fill="x", pady=px(self, 6))
        listed = self._game_list(games, "trip")
        return main if command else listed

    def menu(self, title: str, where: str, game_id: Optional[str] = None) -> None:
        actions = list(self.backend.actions(where, game_id))
        self.choose(title, [(text,) for text, _ in actions], columns=(0.0,),
                    on_pick=lambda i: actions[i][1](), buttons=(("Cancel", None),))

    def _build_games(self):
        games = sorted(self.backend.library(), key=lambda g: g.name.casefold())
        head = tk.Frame(self.body, bg=THEME.bg_root)
        head.pack(fill="x", pady=(0, px(self, 6)))
        label(head, f"{len(games)} games", fg=THEME.text_secondary).pack(side="left")
        self._button(head, "Add or manage", lambda: self.menu("Games", "games"),
                     "manage").pack(side="right")
        self._button(head, "Scan for games", lambda: self._run(self.backend.scan),
                     "scan").pack(side="right", padx=px(self, 6))
        return self._game_list(games, "games")

    def _game_list(self, games: Sequence[Game], key: str) -> RowList:
        widget = self._list(
            self.body, game_rows(games), key, columns=(0.0, 0.44, 0.58),
            on_open=lambda i: self.show("game", games[i].id),
            empty="No games yet. Press Scan for games.",
        )
        widget.pack(fill="both", expand=True)
        return widget

    def _card(self, parent, title: str) -> tk.Frame:
        card = make_card(parent, pad=px(self, 12))
        card.configure(highlightcolor=THEME.border)     # only controls show focus
        label(card, title, font=BOLD).pack(fill="x", pady=(0, px(self, 6)))
        return card

    def _presets(self, parent, selected: str, command: Callable[[str], None]) -> None:
        row = tk.Frame(parent, bg=parent.cget("bg"))
        row.pack(fill="x")
        for column, (key, text) in enumerate(PRESETS):
            # The tick keeps the choice visible without colour.
            self._button(row, f"✓ {text}" if key == selected else text,
                         lambda k=key: command(k), f"preset:{key}",
                         selected=key == selected).grid(row=0, column=column, sticky="ew",
                                                        padx=px(self, 2))
            row.columnconfigure(column, weight=1, uniform="preset")

    def _build_game(self):
        page = self.backend.game_page(self.game_id)
        if page is None:                # removed or hidden since it was opened
            self.screen = "games"
            return self._build_games()
        game, settings = page.game, page.settings
        head = tk.Frame(self.body, bg=THEME.bg_root)
        head.pack(fill="x", pady=(0, px(self, 8)))
        label(head, game.name, font=TITLE).pack(side="left")
        label(head, game.store, fg=THEME.text_secondary).pack(side="left", padx=px(self, 12))
        more = self._button(head, "More", lambda: self.menu(game.name, "game", game.id), "more")
        more.pack(side="right")

        cards = tk.Frame(self.body, bg=THEME.bg_root)
        cards.pack(fill="both", expand=True)
        cards.rowconfigure(0, weight=1)
        cards.columnconfigure(0, weight=2, uniform="card")
        cards.columnconfigure(1, weight=3, uniform="card")

        offline = self._card(cards, "Offline")
        offline.grid(row=0, column=0, sticky="nsew", padx=(0, px(self, 6)))
        fg, bg = _pill(game)
        wrapped(offline, game.badge, fg=fg, bg=bg, font=BOLD, padx=px(self, 8),
                pady=px(self, 4)).pack(fill="x")
        wrapped(offline, game.explanation or game.reason).pack(fill="x", pady=px(self, 10))
        if game.to_prepare:             # a rehearsal of it could only say nothing was done
            text, command = "Prepare this game", lambda: self._run(self.backend.prepare, game.id)
        else:
            text, command = "Rehearse offline", lambda: self._run(self.backend.rehearse, game.id)
        rehearse = self._button(offline, text, command, "rehearse")
        rehearse.pack(fill="x", side="bottom")

        card = self._card(cards, "Settings")
        card.grid(row=0, column=1, sticky="nsew", padx=(px(self, 6), 0))
        self._presets(card, settings.preset,
                      lambda k: self._run(self.backend.select_preset, game.id, k))
        actions = tk.Frame(card, bg=THEME.bg_surface)
        actions.pack(side="bottom", fill="x")
        blocked = bool(settings.blocked_reason)
        apply = settings.writes_something
        if apply:
            changes = sum(r.applicable and r.changed for r in settings.rows)
            self._button(actions, f"Apply {changes} change{'' if changes == 1 else 's'}",
                         lambda: self._run(self.backend.apply, game.id), "apply",
                         primary=True).pack(side="left", fill="x", expand=True)
        if settings.can_undo:
            def undo() -> None:
                self._run(self.backend.undo, game.id)

            ask = (lambda: self.dialog("Undo?", settings.undo_warning,
                                       (("Cancel", None), ("Undo", undo))))
            self._button(actions, "Undo", ask if settings.undo_warning else undo,
                         "undo").pack(side="left", fill="x", expand=not apply,
                                      padx=(px(self, 6), 0))
        if apply and settings.safety:
            wrapped(card, settings.safety, fg=THEME.text_secondary).pack(side="bottom", fill="x")
        notes = [text for text in (settings.advice, settings.source) if text]
        shown = [wrapped(card, text, fg=THEME.text_secondary) for text in notes]
        for note in shown:
            note.pack(side="bottom", fill="x", pady=px(self, 2))
        status = None
        if settings.status:
            status = wrapped(card, settings.status, font=BOLD)
            status.pack(fill="x", pady=(px(self, 8), 0))
        if blocked:
            wrapped(card, settings.blocked_reason, fg=THEME.warning, font=BOLD).pack(
                fill="x", pady=(px(self, 8), 0))
        table = self._settings_table(card, settings, blocked)
        if (notes or status) and table.winfo_height() < 3 * table.row_h:  # rows come first
            for note in shown:
                note.pack_forget()
            self.update_idletasks()
            if status and table.winfo_height() < 3 * table.row_h:
                status.pack_forget()
                notes.insert(0, settings.status)
            self._button(head, "Notes", lambda: self.dialog("Notes", "\n\n".join(notes)),
                         "notes").pack(side="right", padx=px(self, 6))
            self.update_idletasks()
            if table.overflows and table not in self._items:
                table.configure(takefocus=1)
                self._items.append(table)
        return rehearse

    def _settings_table(self, card, settings, blocked: bool) -> None:
        muted = THEME.text_secondary
        known = any(r.current is not None for r in settings.rows)
        # Nothing read from the game: no column of dashes, more room for the rest.
        keep = (0, 1, 2, 3) if known else (0, 2, 3)
        columns = (0.0, 0.34, 0.50, 0.66) if known else (0.0, 0.42, 0.66)
        titles = ("Setting", "Now", "New", "")
        header = RowList(card, [tuple((titles[i], muted, None) for i in keep)],
                         columns=columns, key="table-head", height=28)
        header.configure(takefocus=0, height=header.row_h + 2 * RING)
        header.pack(fill="x", pady=(px(self, 8), 0))
        rows = []
        for r in settings.rows:
            will = r.applicable and r.changed and not blocked
            text = THEME.text_primary if will else muted
            mark = (("Will change", THEME.accent, THEME.info_bg) if will else
                    ("No change", muted, None) if not r.changed else
                    ("Set in the game's menu", THEME.warning, None))
            cells = (
                (r.name, text, None),
                (r.current if r.current is not None else "\u2014", muted, None),
                (r.new, text, None),
                mark,
            )
            rows.append(tuple(cells[i] for i in keep))
        table = RowList(card, rows, columns=columns, key="table", height=28,
                        index=self._indexes.get("table", 0),
                        empty="Looking up settings\u2026" if settings.loading
                        else "No settings to change.")
        table.pack(fill="both", expand=True)
        self.update_idletasks()
        if table.overflows:
            self._items.append(table)     # reachable only when there is something to scroll
        else:
            table.configure(takefocus=0)
        return table

    def _build_settings(self):
        data = self.backend.app_settings()
        columns = tk.Frame(self.body, bg=THEME.bg_root)
        columns.pack(fill="both", expand=True)
        columns.rowconfigure(0, weight=1)
        columns.columnconfigure((0, 1), weight=1, uniform="half")
        left = tk.Frame(columns, bg=THEME.bg_root)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(self, 6)))
        right = tk.Frame(columns, bg=THEME.bg_root)
        right.grid(row=0, column=1, sticky="nsew", padx=(px(self, 6), 0))

        device = self._card(left, "Device")
        device.pack(fill="x", pady=(0, px(self, 8)))
        wrapped(device, data.device).pack(fill="x")

        launchers = self._card(left, "Launchers")
        launchers.pack(fill="x", pady=(0, px(self, 8)))
        grid = tk.Frame(launchers, bg=THEME.bg_surface)
        grid.pack(fill="x")
        grid.columnconfigure((0, 1), weight=1, uniform="store")
        for index, (name, state) in enumerate(data.launchers):
            label(grid, f"{name}: {state}").grid(row=index // 2, column=index % 2, sticky="w")

        sources = self._card(left, "Settings sources")
        sources.pack(fill="x")
        for source in data.sources:
            self._button(
                sources, f"{source.name}: {'On' if source.enabled else 'Off'}",
                lambda s=source: self._run(self.backend.set_source, s.id, not s.enabled),
                f"source:{source.id}",
            ).pack(fill="x", pady=1)
        self._button(left, "Trip tools and diagnostics",
                     lambda: self.menu("Trip tools", "tools"), "tools").pack(
            fill="x", pady=(px(self, 8), 0))

        preset = self._card(right, "Default preset for the whole library")
        preset.pack(fill="x", pady=(0, px(self, 8)))
        self._presets(preset, data.default_preset,
                      lambda k: self._run(self.backend.set_default_preset, k))
        if data.can_write:
            action, question = "Optimise", "Optimise every game?"
            text = ("The chosen preset is applied to every game that can be edited safely. "
                    "Each file is backed up first. The other games are listed with the reason.")
        else:
            action, question = "Check every game", "Check every game?"
            text = ("TravelReady cannot change any game's settings by itself yet. This lists "
                    "each game with the reason. Suggested settings are on each game's page, "
                    "to set in the game's own menu.")
        optimise = self._button(preset, action, lambda: self.dialog(
            question, text,
            (("Cancel", None), (action, lambda: self._run(self.backend.optimise))),
        ), "optimise", primary=True)
        optimise.pack(fill="x", pady=(px(self, 8), 0))

        backups = self._card(right, "Backups (select one to restore it)")
        backups.pack(fill="both", expand=True)

        def restore(index: int) -> None:
            item = data.backups[index]
            self.dialog(
                "Restore this backup?",
                f"{item.game}: the settings file goes back to how it was on {item.when}.",
                (("Cancel", None),
                 ("Restore", lambda: self._run(self.backend.restore_backup, item.id))),
            )

        self._list(
            backups,
            [((b.game, THEME.text_primary, None), (b.when, THEME.text_secondary, None))
             for b in data.backups],
            "backups", columns=(0.0, 0.62), height=46, on_open=restore, empty="No backups yet.",
        ).pack(fill="both", expand=True)
        return next(i for i in self._items if i.key == "preset:" + data.default_preset)

    # -- dialogs and progress ------------------------------------------------
    def _open_overlay(self, kind: str, title: str, height: float = 0) -> tk.Frame:
        if self._overlay is None:
            self._before_overlay = self.focused.key if self.focused is not None else None
            self.set_focus(None)
        else:
            self._overlay.destroy()
            self.focused = None
        self._overlay_kind, self._overlay_items = kind, []
        self._overlay = tk.Frame(self, bg=THEME.bg_root)
        self._overlay.place(x=0, y=0, relwidth=1, relheight=1)
        card = make_card(self._overlay, border=THEME.border_active, pad=px(self, 20))
        if height:          # leaves the hint bar in view
            card.place(relx=0.5, rely=0.0, anchor="n", relwidth=0.92, relheight=height)
        else:
            card.place(relx=0.5, rely=0.46, anchor="center", relwidth=0.66)
        wrapped(card, title, font=TITLE).pack(fill="x", pady=(0, px(self, 10)))
        self.hints.configure(text=_HINTS[kind])
        self.hints.lift()
        return card

    def _overlay_buttons(self, card: tk.Frame,
                         buttons: Sequence[Tuple[str, Callable[[], None]]],
                         side: str = "top") -> None:
        row = tk.Frame(card, bg=THEME.bg_surface)
        row.pack(side=side, fill="x", pady=(px(self, 14), 0))
        for column, (text, command) in enumerate(buttons):
            widget = Button(row, text, command, key=f"dialog:{text}")
            widget.grid(row=0, column=column, sticky="ew", padx=px(self, 3))
            row.columnconfigure(column, weight=1, uniform="choice")
            self._overlay_items.append(widget)
        self.update_idletasks()

    def _close_overlay(self, then: Optional[Callable[[], None]] = None) -> None:
        if self._overlay is None:
            return
        self._overlay.destroy()
        self._overlay, self._overlay_items, self._overlay_kind = None, [], ""
        self.focused = None
        self.hints.configure(text=self._hint())
        wanted = next((i for i in self._items if i.key == self._before_overlay), None)
        self.set_focus(wanted or (self._items[0] if self._items else None))
        if then:
            then()

    def _cancel_hint(self, first: str) -> None:
        """B takes the first button, so the hint says what that button says."""
        what = "Close" if first in ("OK", "Close") else first
        self.hints.configure(text=_keys(("D-pad", "Move"), ("A", "Select"), ("B", what)))

    def dialog(self, title: str, message: str,
               choices: Sequence[Tuple[str, Optional[Callable[[], None]]]] = (("OK", None),),
               ) -> None:
        """Ask or tell. The first choice is the safe one; B takes it."""
        card = self._open_overlay("dialog", title)
        wrapped(card, message).pack(fill="x")
        self._on_cancel = choices[0][1]
        self._cancel_hint(choices[0][0])
        self._overlay_buttons(card, [
            (text, lambda a=action: self._close_overlay(a)) for text, action in choices
        ])
        self.set_focus(self._overlay_items[0])

    def pick_return_date(self) -> None:
        current = self.backend.trip().return_date
        clear = ("No date", lambda: self._run(self.backend.set_return_date, None))
        self.pick_date("When are you back?", current,
                       lambda day: self._run(self.backend.set_return_date, day),
                       extra=clear if current else None)

    def pick_date(self, title: str, current: Optional[date], then: Callable[[date], None], *,
                  minimum: Optional[date] = date.min, maximum: Optional[date] = None,
                  extra: Optional[Tuple[str, Callable[[], None]]] = None) -> None:
        """Choose a day with the D-pad. ``minimum`` defaults to today; None: no limit."""
        today = date.today()
        low = today if minimum == date.min else minimum or date.min
        high = maximum or date.max
        card = self._open_overlay("dialog", title)
        shown = label(card, "", font=TITLE, anchor="center")
        shown.pack(fill="x")
        chosen = [min(max(current or today, low), high)]

        def shift(days: int) -> None:
            chosen[0] = min(max(low, chosen[0] + timedelta(days=days)), high)
            shown.configure(text=f"{chosen[0]:%A} {_day(chosen[0])} {chosen[0].year}")

        shift(0)
        self._on_cancel = None
        self._overlay_buttons(card, [(t, lambda n=n: shift(n)) for t, n in (
            ("\u2212 1 week", -7), ("\u2212 1 day", -1), ("+ 1 day", 1), ("+ 1 week", 7))])
        last = [("Cancel", self._close_overlay)]
        if extra:
            last.append((extra[0], lambda: self._close_overlay(extra[1])))
        last.append(("Save", lambda: self._close_overlay(lambda: then(chosen[0]))))
        self._overlay_buttons(card, last)
        self.set_focus(self._overlay_items[2])

    def choose(self, title: str, rows: Sequence[Sequence[str]], *, columns: Sequence[float],
               message: str = "", on_pick: Optional[Callable[[int], None]] = None,
               buttons: Sequence[Tuple[str, Optional[Callable[[], None]]]] = (("OK", None),),
               ) -> None:
        """A scrolling list over the screen: menus, plans, reports. B takes the first button."""
        card = self._open_overlay("dialog", title, height=0.94)
        if message:
            wrapped(card, message).pack(side="top", fill="x")
        self._on_cancel = buttons[0][1]
        self._cancel_hint(buttons[0][0])
        self._overlay_buttons(card, [
            (text, lambda a=action: self._close_overlay(a)) for text, action in buttons
        ], side="bottom")

        def pick(index: int) -> None:
            self._close_overlay(lambda: self._run(on_pick, index))

        table = RowList(
            card, [tuple((cell, THEME.text_primary if i == 0 else THEME.text_secondary, None)
                         for i, cell in enumerate(row)) for row in rows],
            columns=columns, key="dialog:list", height=46, on_open=pick if on_pick else None)
        table.pack(fill="both", expand=True, pady=(px(self, 8), 0))
        self._overlay_items.insert(0, table)
        self.update_idletasks()
        cut = any(table.cut_off(i) for i in range(len(table.rows)))
        if cut:
            full = wrapped(card, "", fg=THEME.text_secondary)
            full.pack(side="bottom", fill="x", before=table, pady=(px(self, 8), 0))

            def show_full() -> None:
                row = table.rows[table.index]
                full.configure(text="\n".join(cell[0] for cell in row)
                               if table.cut_off(table.index) else "")

            table.on_select = show_full
            show_full()
        self.set_focus(table if on_pick or cut or table.overflows else self._overlay_items[1])

    def browse(self, title: str, then: Callable[[str], None], *,
               suffixes: Sequence[str] = (), start: str = "") -> None:
        """Pick a folder, or with ``suffixes`` a file, without a mouse or keyboard."""
        folder = start
        if folder:
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
            except OSError:
                entries = []
            parent = os.path.dirname(folder)
            choices = [(".. up one level", "" if parent == folder else parent, True)]
            choices += [(e.name + os.sep, e.path, True) for e in entries if e.is_dir()]
            choices += [(e.name, e.path, False) for e in entries
                        if e.is_file() and e.name.lower().endswith(tuple(suffixes))
                        and suffixes]
        else:
            roots = [os.path.expanduser("~")] + (_drives() if os.name == "nt" else ["/"])
            choices = [(r, r, True) for r in roots]

        def pick(index: int) -> None:
            _name, path, is_folder = choices[index]
            if is_folder:
                self.browse(title, then, suffixes=suffixes, start=path)
            else:
                then(path)

        buttons = [("Cancel", None)]
        if folder and not suffixes:
            buttons.append(("Use this folder", lambda: then(folder)))
        self.choose(title, [(name,) for name, _path, _d in choices], columns=(0.0,),
                    message=folder, on_pick=pick, buttons=buttons)

    def show_progress(self, message: str, done: int, total: int) -> None:
        """Call again to update. The first call names the activity; B does not stop it.

        ``[3/9] Name`` is the game being worked on, ``About N min left.`` the time
        left; anything else is what is happening now.
        """
        if self._overlay_kind != "progress":
            card = self._open_overlay("progress", message)
            self._game, self._count = wrapped(card, "", font=TITLE), label(card, "")
            self._bar = tk.Canvas(card, height=px(self, 14), bg=THEME.bg_surface_alt,
                                  highlightthickness=0)
            self._left = label(card, "", fg=THEME.text_secondary)
            self._now = wrapped(card, "")
            for widget in (self._game, self._count, self._bar, self._left, self._now):
                widget.pack(fill="x", pady=px(self, 3))
            self._fraction = 0.0
            self._bar.bind("<Configure>", lambda _e: self._draw_bar())
            self._stopping = False
            self._progress_card, self._stop_row = card, None
            self._progress_buttons()
            self._count.configure(text=f"0 of {total}" if total else "")
            return
        game = re.match(r"\[(\d+)/(\d+)\] (.+)", message)
        if game:
            number, total = int(game[1]), int(game[2])
            self._game.configure(text=game[3])
            self._count.configure(text=f"{number} of {total}")
            self._fraction = (number - 1) / max(1, total)
            self._draw_bar()
            if not self._stopping:
                self._now.configure(text="Starting\u2026")
        elif re.match(r"About \d+ min left", message):
            self._left.configure(text=message)
        elif not self._stopping:
            self._now.configure(text=message)

    def _draw_bar(self) -> None:
        self._bar.delete("all")
        self._bar.create_rectangle(0, 0, int(self._bar.winfo_width() * self._fraction),
                                   int(self._bar.cget("height")), fill=THEME.accent, width=0)

    def _progress_buttons(self, asking: bool = False) -> None:
        if self._stop_row is not None:
            self._stop_row.destroy()
        self._overlay_items, self.focused, self._asking = [], None, asking
        choices = ([("Keep going", self._progress_buttons), ("Stop", self._stop_run)] if asking
                   else [("Stop", lambda: self._progress_buttons(True))])
        self._stop_row = tk.Frame(self._progress_card, bg=THEME.bg_surface)
        self._stop_row.pack(fill="x")
        if asking:
            wrapped(self._stop_row, "Stop the run? The games not started yet are left.",
                    font=BOLD).pack(fill="x", pady=(px(self, 10), 0))
        self._overlay_buttons(self._stop_row, choices)
        self.hints.configure(text="D-pad  Move      A  Select      B  Keep going" if asking
                             else _HINTS["progress"])
        self.set_focus(self._overlay_items[0])

    def _stop_run(self) -> None:
        self._stopping = True
        self._stop_row.destroy()
        self._overlay_items, self.focused, self._asking = [], None, False
        self._now.configure(text="Stopping after this game\u2026")
        self.hints.configure(text="")
        self._run(self.backend.stop)

    def hide_progress(self) -> None:
        if self._overlay_kind == "progress":
            self._close_overlay()
            self.refresh()
