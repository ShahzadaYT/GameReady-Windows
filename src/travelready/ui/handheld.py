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
import threading
import traceback
from datetime import date, timedelta
from typing import Callable, List, Optional, Sequence, Tuple

from ..apppaths import data_file
from ..launch_tester import redact
from ..textnorm import name_key, plain_error
from .art import ArtCache
from .gamepad import GamepadPoller
from .model import (PRESETS, SORTS, STATUS_GROUPS, Backend, Game, Status, find_games, jump,
                    ready_count, step_detail, steps, tile_status, trip_line)
from .theme import THEME, make_card
from .tiles import Banner, Tile, TileGrid
from .widgets import BODY, BOLD, RING, TITLE, Button, Card, RowList, label, px, wrapped

SECTIONS = (("trip", "Trip"), ("games", "Games"), ("settings", "Settings"))

_TINT = {"good": THEME.success, "info": THEME.accent, "attention": THEME.warning,
         "bad": THEME.danger, "plain": THEME.text_primary}
_STEP = {"done": ("\u2713", THEME.success), "attention": ("!", THEME.warning),
         "todo": ("\u25cb", THEME.text_secondary), "check": ("?", THEME.accent)}

def _keys(*pairs) -> str:
    return "      ".join(f"{key}  {what}" for key, what in pairs)


_HINTS = {
    "search": _keys(("D-pad", "Move"), ("A", "Type"), ("X", "Delete"), ("Y", "Space"),
                    ("B", "Show results")),
    "dialog": _keys(("D-pad", "Move"), ("A", "Select"), ("B", "Cancel")),
    "progress": _keys(("A", "Stop")),
}

_KEYS = {
    "Up": "DPAD_UP", "Down": "DPAD_DOWN", "Left": "DPAD_LEFT", "Right": "DPAD_RIGHT",
    "Return": "A", "KP_Enter": "A", "Escape": "B", "x": "X", "X": "X", "y": "Y", "Y": "Y",
    "Prior": "LB", "Next": "RB",
}


def _drives() -> List[str]:
    """Every drive Windows lists. Asking a drive itself hangs when it is an offline share."""
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return [f"{d}:\\" for i, d in enumerate(string.ascii_uppercase) if mask >> i & 1]


def _listing(folder: str, seconds: float = 0.4) -> Optional[list]:
    """``(name, path, is a folder)``, or ``None`` when the drive does not answer in time."""
    found: list = []

    def work() -> None:
        try:
            with os.scandir(folder) as entries:
                found.append(sorted(((e.name, e.path, e.is_dir()) for e in entries),
                                    key=lambda e: name_key(e[0])))
        except OSError:
            found.append([])

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(seconds)
    return found[0] if found else None


def _day(value) -> str:
    return f"{value.day} {value:%b}"


def game_tile(game: Game) -> Tile:
    words, icon, tint = tile_status(game)
    return Tile(game.name, game.store, game.appid, words, icon, _TINT[tint])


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
        self._links: dict = {}        # (key, direction) -> key, where geometry would guess wrong
        self.search = ""              # not kept over a restart: games would seem missing
        self._search_show: Optional[Callable[[str], None]] = None
        self._compact = False
        self.art = ArtCache(self, backend.steam_root)

        self.top = tk.Frame(self, bg=THEME.bg_sidebar, padx=px(self, 12), pady=px(self, 6))
        self.top.pack(side="top", fill="x")
        self.hints = label(self, "", fg=THEME.text_secondary, bg=THEME.bg_sidebar,
                           padx=px(self, 16), pady=px(self, 4))
        self.hints.pack(side="bottom", fill="x")
        self.body = tk.Frame(self, bg=THEME.bg_root, padx=px(self, 16), pady=px(self, 10))
        self.body.pack(side="top", fill="both", expand=True)

        top = self.winfo_toplevel()
        for keysym, button in _KEYS.items():
            top.bind(f"<KeyPress-{keysym}>",
                     lambda e, b=button: self._key(b, e.char) or "break", add="+")
        top.bind("<KeyPress>", self._typed, add="+")
        top.bind("<KeyPress-BackSpace>", lambda _e: self.press("X") if self._searching() else None,
                 add="+")
        top.bind("<FocusIn>", self._on_focus_in, add="+")
        self.bind("<Configure>", self._on_resize)

        self.gamepad = gamepad
        self.refresh()
        if gamepad is not None:
            self.after(80, self._poll)

    def _short(self) -> bool:
        """Too little height for the banner and the roomy summary."""
        return 1 < self.winfo_height() < px(self, 560)

    def _on_resize(self, _event) -> None:
        # On a timer: rebuilding from inside a layout pass would destroy what is being built.
        self.after(30, self._resized)

    def _resized(self) -> None:
        if self._short() != self._compact:
            self.refresh()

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
                        plain_error(exc) if isinstance(exc, OSError) else
                        "That did not work. The details are in error.log in the data folder.")

    # -- the keyboard ----------------------------------------------------------
    def _searching(self) -> bool:
        return self._overlay_kind == "search"

    def _key(self, button: str, char: str) -> None:
        if self._searching() and button in ("X", "Y"):     # a letter being typed
            self._search_show(self.search + char.lower())
        else:
            self.press(button)

    def _typed(self, event):
        """Typing into the search, from a keyboard or Windows' touch keyboard."""
        if not (self._searching() and event.char and event.char.isprintable()):
            return None
        self._search_show(self.search + event.char)
        return "break"

    # -- navigation ----------------------------------------------------------
    def press(self, button: str) -> None:
        if self._searching() and button in ("X", "Y", "B"):
            if button == "B":
                self._close_search()
            else:
                self._search_show(self.search[:-1] if button == "X" else self.search + " ")
            return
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
            if button == "Y" and self.screen == "games":
                self._jump()
            elif button == "X" and self.screen == "trip":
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
        if here.step(direction):
            return
        link = self._links.get((here.key, direction)) if self._overlay is None else None
        linked = next((i for i in self._items if i.key == link), None)
        if linked is not None:
            self.set_focus(linked)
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
            if isinstance(item, (RowList, TileGrid)) and item.winfo_exists():
                self._indexes[item.key] = item.index
        for frame in (self.top, self.body):
            for child in frame.winfo_children():
                child.destroy()
        self._items, self._links, self._compact = [], {}, self._short()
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
        opens = isinstance(self.focused, Card) or (
            getattr(self.focused, "on_open", None) and getattr(self.focused, "tiles", True))
        a = ("Open" if opens else
             self._next_text if main and key == "main" else "Select")
        pairs = [("D-pad", "Move"), ("A", a)]
        if main and key != "main":
            pairs.append(("X", self._next_text))
        if self.screen == "games":
            pairs.append(("Y", {"status": "Next status", "store": "Next store"}.get(
                self.backend.view()[0], "Next letter")))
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
            message = f"That did not work: {plain_error(exc)}"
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
        text = "Set return date"
        if back:
            days = (back - date.today()).days
            left = "today" if days == 0 else f"{days} day{'' if days == 1 else 's'}"
            text = f"Back {_day(back)}, {left}" if days >= 0 else f"Back {_day(back)}"
        self._button(self.top, text, self.pick_return_date, "date").pack(side="right")

    def _build_trip(self):
        trip = self.backend.trip()
        games = sorted(trip.games, key=lambda g: (g.status, name_key(g.name)))
        compact = self._compact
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
            text = "Get ready"
            command = lambda: self._run(self.backend.prepare)
        elif trip.next_step == "rehearse":
            text, command = "Rehearse offline", lambda: self._run(self.backend.rehearse, None)
        else:
            text = f"Ready until {_day(trip.ready_until)}" if trip.ready_until else "Ready"
            command = None          # nothing to do, so nothing that looks like a button
        self._next, self._next_text = command, hint or text

        card = make_card(self.body, pad=px(self, 8 if compact else 14))
        card.configure(highlightcolor=THEME.border)
        card.pack(fill="x")
        card.columnconfigure(0, weight=1)
        many_all = "" if len(games) == 1 else "s"
        headline = f"{ready_count(games)} of {len(games)} game{many_all} ready"
        head = tk.Frame(card, bg=THEME.bg_surface)
        head.grid(row=0, column=0, sticky="ew")
        label(head, headline if games else "No games yet", font=TITLE).pack(side="left")
        self._ready_bar(card, ready_count(games) / max(1, len(games))).grid(
            row=1, column=0, sticky="ew", pady=px(self, 2 if compact else 6))
        wrapped(card, trip_line(trip), fg=THEME.text_secondary).grid(row=2, column=0, sticky="ew")
        if command:
            main = self._button(card, text, command, "main", primary=True,
                                height=46 if compact else 64)
            main.configure(width=max(main.winfo_reqwidth(), px(self, 220)))
        else:           # nothing to do, so nothing that looks like a button
            main = label(card, text, font=TITLE, fg=THEME.success)
        main.grid(row=0, column=1, rowspan=3, padx=(px(self, 16), 0))

        row = tk.Frame(self.body, bg=THEME.bg_root)
        row.pack(fill="x", pady=(px(self, 6 if compact else 10), px(self, 2)))
        for column, step in enumerate(steps(trip)):
            mark, colour = _STEP[step.state]
            box = Card(row, f"{mark}  {step.title}", step.detail, colour,
                       lambda n=column: self.open_step(n), key=f"step:{column}",
                       pad=px(self, 2 if compact else 6))
            self._items.append(box)
            box.grid(row=0, column=column, sticky="nsew", padx=(px(self, 4) if column else 0, 0))
            row.columnconfigure(column, weight=1, uniform="step")

        # A short window has no line to spare: the name goes beside the headline.
        focused = wrapped(head if compact else self.body, "", fg=THEME.text_secondary)
        if games and compact:
            focused.pack(side="left", fill="x", expand=True, padx=(px(self, 16), 0))
        elif games:
            focused.pack(fill="x")
        grid = self._game_grid(games, "trip")
        if games:                       # a tile cuts a long name; here it is whole
            grid.on_select = lambda: focused.configure(text=games[grid.index].name)
            grid.on_select()
        if command:
            for above in ("tab:trip", "tab:games", "tab:settings", "date"):
                self._links[above, "down"] = "main"
            self._links.update({("main", "down"): "step:3", ("step:3", "up"): "main"})
        return main if command else grid

    def open_step(self, index: int) -> None:
        self.set_focus(self.item(f"step:{index}"))      # a tap does not move the ring
        detail = step_detail(index, self.backend.trip())
        buttons = [("Close", None)]
        if detail.action == "check":
            buttons.append(("Check again", lambda: self._run(self.backend.check_again)))
        elif detail.action == "prepare":
            buttons.append(("Get ready", lambda: self._run(self.backend.prepare)))
        elif detail.action == "rehearse":
            buttons.append(("Rehearse offline", lambda: self._run(self.backend.rehearse, None)))
        if detail.rows:
            self.choose(detail.title, detail.rows, columns=(0.0, 0.58), message=detail.message,
                        buttons=buttons)
        else:
            self.dialog(detail.title, detail.message, buttons)

    def _ready_bar(self, parent: tk.Misc, fraction: float) -> tk.Canvas:
        bar = tk.Canvas(parent, height=px(self, 8), width=1, bg=THEME.bg_surface_alt,
                        highlightthickness=0, takefocus=0)

        def draw(event) -> None:
            bar.delete("all")
            bar.create_rectangle(0, 0, round(event.width * fraction), event.height,
                                 fill=THEME.success, width=0)

        bar.bind("<Configure>", draw)
        return bar

    def menu(self, title: str, where: str, game_id: Optional[str] = None) -> None:
        actions = list(self.backend.actions(where, game_id))
        self.choose(title, [(text,) for text, _ in actions], columns=(0.0,),
                    on_pick=lambda i: actions[i][1](), buttons=(("Cancel", None),))

    def _games(self) -> List[Game]:
        sort, store, status = self.backend.view()
        return find_games(self.backend.library(), self.search, sort, store, status)

    def _build_games(self):
        sort, store, status = self.backend.view()
        total = len(self.backend.library())
        games = self._games()
        head = tk.Frame(self.body, bg=THEME.bg_root)
        head.pack(fill="x", pady=(0, px(self, 6)))
        right: list = []
        chosen = [c for c in (store, status) if c]
        text = self.search if len(self.search) <= 10 else self.search[:9] + "\u2026"
        for words, command, key in (
            ("Add or manage", lambda: self.menu("Games", "games"), "manage"),
            ("Scan", lambda: self._run(self.backend.scan), "scan"),
            (f"Show: {' + '.join(chosen) or 'All'}", self.pick_filter, "filter"),
            (f"Sort: {dict(SORTS).get(sort, 'Name')}", self.pick_sort, "sort"),
            (f"Search: {text}" if self.search else "Search", self.search_games, "search"),
        ):
            button = self._button(head, words, command, key, selected=bool(
                (key == "filter" and chosen) or (key == "search" and self.search)))
            button.pack(side="right", padx=(px(self, 6), 0))
            right.append(button)
        count = f"{len(games)} game{'' if len(games) == 1 else 's'}"
        if len(games) != total:
            count = f"{len(games)} of {total}"
        shown = wrapped(head, count, fg=THEME.text_secondary)
        shown.pack(side="left", fill="x", expand=True)
        grid = self._game_grid(games, "games", dense=True,
                               empty="No games match. Change Search or Show." if total
                               else "No games yet. Press Scan.")

        def name() -> None:             # a tile cuts a long name; here it is whole
            line.configure(text=games[grid.index].name)

        line = wrapped(self.body, "", fg=THEME.text_secondary)
        if games:
            line.pack(before=grid, fill="x")
            grid.on_select = name
            name()
        return grid if games else right[-1]

    def _jump(self) -> None:
        grid = next(i for i in self._items if i.key == "games")
        if grid.tiles:
            grid.select(jump(self._games(), grid.index, self.backend.view()[0]))
            self.set_focus(grid)

    def _first_game(self) -> None:
        """A changed list starts at its top; the next rebuild reads this."""
        self._indexes["games"] = 0
        for item in self._items:
            if item.key == "games" and isinstance(item, TileGrid):
                item.index = 0

    def _view(self, sort: str, store: str, status: str) -> None:
        self._first_game()
        self.backend.set_view(sort, store, status)

    def pick_sort(self) -> None:
        sort, store, status = self.backend.view()
        self.choose("Sort games by",
                    [(f"\u2713 {text}" if key == sort else text,) for key, text in SORTS],
                    columns=(0.0,), buttons=(("Cancel", None),),
                    on_pick=lambda i: self._view(SORTS[i][0], store, status))

    def pick_filter(self) -> None:
        sort, store, status = self.backend.view()
        games = self.backend.library()
        choices = [("Show every game", ("", ""))]
        choices += [(f"Store: {name}", (name, status))
                    for name in sorted({g.store for g in games} | ({store} - {""}))]
        choices += [(f"Status: {name}", (store, name)) for name in STATUS_GROUPS]
        ticked = {f"Store: {store}", f"Status: {status}"}
        self.choose("Show which games?",
                    [(f"\u2713 {text}" if text in ticked else text,) for text, _ in choices],
                    columns=(0.0,), buttons=(("Cancel", None),),
                    on_pick=lambda i: self._view(sort, *choices[i][1]))

    def search_games(self) -> None:
        """Type a name with the D-pad, touch or a keyboard; results are counted live."""
        card = self._open_overlay("search", "Search by name", height=0.94)
        names = [g.name for g in self.backend.library()]
        shown = label(card, "", font=TITLE)
        shown.pack(fill="x")
        found = wrapped(card, "", fg=THEME.text_secondary)
        found.pack(fill="x", pady=(0, px(self, 6)))

        def show(text: str) -> None:
            if text[:60] != self.search:
                self.search = text[:60]
                self._first_game()
            matches = find_games([Game(n, n, "", Status.PROVEN) for n in names], self.search)
            shown.configure(text=(self.search or "Type a name") + " \u258f")
            found.configure(text=f"{len(matches)} match: "
                            + ",  ".join(g.name for g in matches[:3]) if self.search
                            else f"{len(names)} games")

        def clear() -> None:
            show("")

        self._search_show = show
        keys = tk.Frame(card, bg=THEME.bg_surface)
        keys.pack(fill="both", expand=True)
        letters = list(string.ascii_uppercase + string.digits)
        for number, char in enumerate(letters):
            row, column = divmod(number, 9)
            key = Button(keys, char, lambda c=char: show(self.search + c.lower()),
                         key=f"type:{char}", height=30)
            key.grid(row=row, column=column, sticky="nsew")
            keys.columnconfigure(column, weight=1, uniform="key")
            keys.rowconfigure(row, weight=1, uniform="key")
            self._overlay_items.append(key)
        self._overlay_buttons(card, (("Space", lambda: show(self.search + " ")),
                                     ("Delete", lambda: show(self.search[:-1])),
                                     ("Clear", clear),
                                     ("Show results", self._close_search)))
        show(self.search)
        self.set_focus(self._overlay_items[0])

    def _close_search(self) -> None:
        self._search_show = None
        self._close_overlay()
        self.refresh()
        grid = next((i for i in self._items if i.key == "games" and i.tiles), None)
        if grid is not None:
            self.set_focus(grid)

    def _game_grid(self, games: Sequence[Game], key: str, **kw) -> TileGrid:
        widget = TileGrid(self.body, [game_tile(g) for g in games], key=key, art=self.art,
                          index=self._indexes.get(key, 0), **kw,
                          on_open=lambda i: self.show("game", games[i].id))
        self._items.append(widget)
        widget.pack(fill="both", expand=True)
        return widget

    def _card(self, parent, title: str, pad: int = 12) -> tk.Frame:
        card = make_card(parent, pad=px(self, pad))
        card.configure(highlightcolor=THEME.border)     # only controls show focus
        if title:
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
        compact = self._compact
        words, icon, tint = tile_status(game)
        line = "  \u00b7  ".join(filter(None, (game.store, page.size, f"{icon} {words[0]}")))
        if game.to_prepare:             # a rehearsal of it could only say nothing was done
            text, command = "Prepare this game", lambda: self._run(self.backend.prepare, game.id)
        else:
            text, command = "Rehearse offline", lambda: self._run(self.backend.rehearse, game.id)

        if not compact:
            height = self.winfo_height()
            tall = (min(max(height // 5, px(self, 90)), px(self, 170)) if height > 1
                    else px(self, 140))
            Banner(self.body, game.name, line, game.appid, self.art, tall).pack(
                fill="x")
        head = tk.Frame(self.body, bg=THEME.bg_root)
        head.pack(fill="x", pady=px(self, 2 if compact else 6))
        play = self._button(head, "\u25b6  Play", lambda: self._run(self.backend.play, game.id),
                            "play", primary=True)
        rehearse = self._button(head, text, command, "rehearse")
        more = self._button(head, "More", lambda: self.menu(game.name, "game", game.id), "more")
        why = game.explanation or game.reason
        if compact:
            more.pack(side="right")
            rehearse.pack(side="right", padx=px(self, 6))
            play.pack(side="right")
            wrapped(head, f"{game.name}\n{line}", font=BOLD).pack(
                side="left", fill="x", expand=True)
        else:
            play.pack(side="left")
            rehearse.pack(side="left", padx=px(self, 6))
            more.pack(side="right")
            wrapped(head, why, fg=_TINT[tint]).pack(side="left", fill="x", expand=True,
                                                    padx=px(self, 8))

        card = make_card(self.body, pad=px(self, 4 if compact else 10))
        card.configure(highlightcolor=THEME.border)
        card.pack(fill="both", expand=True)
        self._presets(card, settings.preset,
                      lambda k: self._run(self.backend.select_preset, game.id, k))
        actions = tk.Frame(card, bg=THEME.bg_surface)
        actions.pack(side="bottom", fill="x")
        blocked = bool(settings.blocked_reason)
        apply = settings.writes_something
        noted = apply and bool(settings.safety)     # said beside Apply, on the same line
        if apply:
            changes = sum(r.applicable and r.changed for r in settings.rows)
            self._button(actions, f"Apply {changes} change{'' if changes == 1 else 's'}",
                         lambda: self._run(self.backend.apply, game.id), "apply",
                         primary=True).pack(side="left", fill="x", expand=not noted)
        if settings.can_undo:
            def undo() -> None:
                self._run(self.backend.undo, game.id)

            ask = (lambda: self.dialog("Undo?", settings.undo_warning,
                                       (("Cancel", None), ("Undo", undo))))
            self._button(actions, "Undo", ask if settings.undo_warning else undo,
                         "undo").pack(side="left", fill="x", expand=not apply,
                                      padx=(px(self, 6), 0))
        if noted:
            wrapped(actions, settings.safety, fg=THEME.text_secondary).pack(
                side="left", fill="x", expand=True, padx=(px(self, 10), 0))
        notes = [text for text in (settings.advice, settings.source) if text]
        shown = [] if compact else [wrapped(card, text, fg=THEME.text_secondary)
                                    for text in notes]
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
        cramped = (notes or status) and table.winfo_height() < 3 * table.row_h  # rows come first
        if cramped:
            for note in shown:
                note.pack_forget()
            self.update_idletasks()
            if status and table.winfo_height() < 3 * table.row_h:
                status.pack_forget()
                notes.insert(0, settings.status)
        if compact and why:
            notes.insert(0, why)
        if (cramped or compact) and notes:
            button = self._button(head, "Notes",
                                  lambda: self.dialog("Notes", "\n\n".join(notes)), "notes")
            # Before the words between the buttons, which take what is left.
            button.pack(side="right", padx=px(self, 6), before=head.pack_slaves()[-1])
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
            mark = (("Will change", THEME.accent, None) if will else
                    ("No change", muted, None) if not r.changed else
                    # A value read from the file proves the game has the setting.
                    ("Set in the game's menu" if r.current is not None else
                     "Set in the game's menu, if it has it", THEME.warning, None))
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

        # On a low screen the cards close up, so the buttons under them stay in view.
        pad, gap = (6, 4) if self._compact else (12, 8)
        device = self._card(left, "" if self._compact else "Device", pad)
        device.pack(fill="x", pady=(0, px(self, gap)))
        wrapped(device, f"Device: {data.device}" if self._compact else data.device).pack(fill="x")

        launchers = self._card(left, "Launchers", pad)
        launchers.pack(fill="x", pady=(0, px(self, gap)))
        grid = tk.Frame(launchers, bg=THEME.bg_surface)
        grid.pack(fill="x")
        grid.columnconfigure((0, 1), weight=1, uniform="store")
        for index, (name, state) in enumerate(data.launchers):
            label(grid, f"{name}: {state}").grid(row=index // 2, column=index % 2, sticky="w")

        if self._compact:
            sources = tk.Frame(left, bg=THEME.bg_root)
        else:
            sources = self._card(left, "Settings sources", pad)
        sources.pack(fill="x")
        for source in data.sources:
            self._button(
                sources, f"{'Settings from ' if self._compact else ''}"
                f"{source.name}: {'On' if source.enabled else 'Off'}",
                lambda s=source: self._run(self.backend.set_source, s.id, not s.enabled),
                f"source:{source.id}",
            ).pack(fill="x", pady=1)
        tools = tk.Frame(left, bg=THEME.bg_root)
        tools.pack(fill="x", pady=(px(self, gap), 0))
        tools.columnconfigure((0, 1), weight=1, uniform="tool")
        self._button(tools, "Tools and diagnostics",
                     lambda: self.menu("Trip tools", "tools"), "tools").grid(
            row=0, column=0, sticky="ew")
        self._button(tools, "Save a problem report",
                     lambda: self._run(self.backend.problem_report), "report").grid(
            row=0, column=1, sticky="ew", padx=(px(self, 6), 0))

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
            entries = _listing(folder)
            if entries is None:
                self.dialog("This drive is not answering",
                            "Check that it is connected, then try again.")
                return
            parent = os.path.dirname(folder)
            choices = [(".. up one level", "" if parent == folder else parent, True)]
            choices += [(name + os.sep, path, True) for name, path, is_dir in entries if is_dir]
            choices += [(name, path, False) for name, path, is_dir in entries
                        if not is_dir and suffixes and name.lower().endswith(tuple(suffixes))]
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
