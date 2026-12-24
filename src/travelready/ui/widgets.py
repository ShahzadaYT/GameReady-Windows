"""Controller-friendly widgets: scaled buttons and a list that stays fast."""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, List, Optional, Sequence, Tuple

from .theme import FONT_FAMILY, THEME

BODY = (FONT_FAMILY, 12)
BOLD = (FONT_FAMILY, 12, "bold")
TITLE = (FONT_FAMILY, 18, "bold")
RING = 3


def px(widget: tk.Misc, value: float) -> int:
    """A size written for 100% scaling, in pixels of this display."""
    return round(value * max(1.0, widget.winfo_fpixels("1i") / 96.0))


def label(parent: tk.Misc, text: str, *, fg: str = THEME.text_primary, font=BODY, **kw) -> tk.Label:
    kw.setdefault("bg", parent.cget("bg"))
    kw.setdefault("anchor", "w")
    kw.setdefault("justify", "left")
    return tk.Label(parent, text=text, fg=fg, font=font, **kw)


def wrapped(parent: tk.Misc, text: str, **kw) -> tk.Label:
    """A label that wraps to whatever width it is given."""
    widget = label(parent, text, **kw)
    widget.bind("<Configure>", lambda e: widget.configure(wraplength=max(1, e.width - 4)))
    return widget


class Button(tk.Frame):
    """A target at least 44 px high with a focus ring that does not rely on Tk focus.

    A frame holds the height in pixels; a ``tk.Button`` alone sizes itself in
    text lines.
    """

    def __init__(self, parent: tk.Misc, text: str, command: Callable[[], None], *,
                 key: str, primary: bool = False, selected: bool = False,
                 height: int = 46) -> None:
        bg = THEME.accent if primary else THEME.bg_hover if selected else THEME.bg_surface_alt
        fg = THEME.accent_fg if primary else THEME.text_primary
        super().__init__(parent, bg=bg, highlightthickness=RING,
                         highlightbackground=parent.cget("bg"), highlightcolor=THEME.text_primary)
        self.key = key
        self._idle_ring = parent.cget("bg")
        self.button = tk.Button(
            self, text=text, command=command, bg=bg, fg=fg, activebackground=bg,
            activeforeground=fg, relief="flat", bd=0, padx=px(self, 14), pady=0,
            font=BOLD if primary or selected else BODY, cursor="hand2", highlightthickness=0,
            takefocus=1,
        )
        self.button.pack(fill="both", expand=True)
        self.configure(height=px(self, height), width=self.button.winfo_reqwidth() + 2 * RING)
        self.pack_propagate(False)

    @property
    def text(self) -> str:
        return self.button.cget("text")

    def focus_target(self) -> tk.Widget:
        return self.button

    def set_ring(self, on: bool) -> None:
        # White, not the accent: it has to show on the accent-coloured button too.
        color = THEME.text_primary if on else self._idle_ring
        self.configure(highlightbackground=color, highlightcolor=color)

    def activate(self) -> None:
        self.button.invoke()

    def step(self, _direction: str) -> bool:
        return False


class Card(tk.Frame):
    """A card that opens: A, a click or a tap. A mark and words, then a line under them."""

    def __init__(self, parent: tk.Misc, title: str, detail: str, colour: str,
                 command: Callable[[], None], *, key: str, pad: int) -> None:
        super().__init__(parent, bg=THEME.bg_surface, highlightthickness=RING,
                         highlightbackground=parent.cget("bg"), highlightcolor=THEME.text_primary,
                         padx=pad, pady=pad, takefocus=1, cursor="hand2")
        self.key = key
        self._idle_ring = parent.cget("bg")
        self._command = command
        head = wrapped(self, title, font=BOLD, fg=colour)
        body = wrapped(self, detail, fg=THEME.text_secondary)
        for widget in (self, head, body):
            widget.bind("<ButtonRelease-1>", self._clicked)
        for widget in (head, body):
            widget.pack(fill="x")
        self.bind("<space>", lambda _e: self.activate())

    def _clicked(self, event) -> None:
        # Not dragged away. Geometry, not winfo_containing: that fails under another window.
        x, y = event.x_root - self.winfo_rootx(), event.y_root - self.winfo_rooty()
        if 0 <= x < self.winfo_width() and 0 <= y < self.winfo_height():
            self.focus_set()
            self.activate()

    def focus_target(self) -> tk.Widget:
        return self

    def set_ring(self, on: bool) -> None:
        color = THEME.text_primary if on else self._idle_ring
        self.configure(highlightbackground=color, highlightcolor=color)

    def activate(self) -> None:
        self._command()

    def step(self, _direction: str) -> bool:
        return False


def measuring_fonts(widget: tk.Misc):
    """Body, bold and title, one set per window. A Font per list would be garbage after every redraw, and
    whichever thread collected it, a worker included, would then call into Tk."""
    root = widget._root()
    if not hasattr(root, "_row_fonts"):
        root._row_fonts = tuple(tkfont.Font(root, font=f) for f in (BODY, BOLD, TITLE))
    return root._row_fonts


class RowList(tk.Canvas):
    """A scrolling list drawn on one canvas, so 150 rows cost the same as ten.

    ``columns`` are fractions of the width where each cell starts. A cell is
    ``(text, colour, pill_background_or_None)``; a pill is right-aligned.
    """

    def __init__(self, parent: tk.Misc, rows: Sequence[Sequence[Tuple[str, str, Optional[str]]]],
                 *, columns: Sequence[float], key: str,
                 on_open: Optional[Callable[[int], None]] = None,
                 height: int = 52, index: int = 0, empty: str = "Nothing here yet.") -> None:
        super().__init__(parent, bg=THEME.bg_surface, highlightthickness=RING,
                         highlightbackground=parent.cget("bg"), highlightcolor=THEME.accent,
                         takefocus=1, width=1, height=1)
        self.key = key
        self._idle_ring = parent.cget("bg")
        self.rows: List = list(rows)
        self.columns = columns
        self.on_open = on_open
        self.on_select: Optional[Callable[[], None]] = None
        self.row_h = px(self, height)
        self.index = max(0, min(index, len(self.rows) - 1))
        self.offset = 0
        self.empty = empty
        self.focused = False
        self._font, self._bold, _title = measuring_fonts(self)
        self._press: Optional[Tuple[int, int]] = None
        self._dragged = False
        self.bind("<Configure>", lambda _e: self._reveal())
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<MouseWheel>", lambda e: self.scroll(-e.delta // 120 * self.row_h))
        self.bind("<space>", lambda _e: self.activate())

    # -- controller ----------------------------------------------------------
    def focus_target(self) -> tk.Widget:
        return self

    def set_ring(self, on: bool) -> None:
        color = THEME.accent if on else self._idle_ring
        self.focused = on
        self.configure(highlightbackground=color, highlightcolor=color)
        self.redraw()

    def step(self, direction: str) -> bool:
        return direction in ("up", "down") and self.move(-1 if direction == "up" else 1)

    def move(self, delta: int) -> bool:
        """Move the selection; ``False`` at the ends, so focus can leave."""
        new = self.index + delta
        if not 0 <= new < len(self.rows):
            return False
        self.index = new
        self._reveal()
        if self.on_select:
            self.on_select()
        return True

    def cut_off(self, index: int) -> bool:
        """Whether a cell of this row is shown with an ellipsis."""
        width, pad = self._view()[0], px(self, 14)
        if not self.rows or width <= 1:
            return False
        ends = list(self.columns[1:]) + [1.0]
        return any(self._font.measure(text) > int((end - start) * width) - 2 * pad
                   for (text, _c, pill), start, end in zip(self.rows[index], self.columns, ends)
                   if not pill and len(text) > 1)

    def activate(self) -> None:
        if self.on_open and self.rows:
            self.on_open(self.index)

    # -- pointer and touch ---------------------------------------------------
    def _on_press(self, event) -> None:
        self._press = (event.y, self.offset)
        self._dragged = False

    def _on_drag(self, event) -> None:
        if self._press and (self._dragged or abs(event.y - self._press[0]) > px(self, 10)):
            self._dragged = True
            self.offset = self._press[1]
            self.scroll(self._press[0] - event.y)

    def _on_release(self, event) -> None:
        if self._press is None or self._dragged:
            return
        row = (event.y - RING + self.offset) // self.row_h
        if event.y - RING < self._view()[1] and 0 <= row < len(self.rows):
            self.index = row
            self.redraw()
            if self.on_select:
                self.on_select()
            self.activate()

    # -- drawing -------------------------------------------------------------
    def _view(self) -> Tuple[int, int]:
        """Width, and the height of the whole rows that fit: never part of a row."""
        height = self.winfo_height() - 2 * RING
        return self.winfo_width() - 2 * RING, max(1, height // self.row_h) * self.row_h

    @property
    def overflows(self) -> bool:
        return len(self.rows) * self.row_h > self._view()[1]

    def scroll(self, delta: int) -> None:
        limit = max(0, len(self.rows) * self.row_h - self._view()[1])
        whole = round((self.offset + delta) / self.row_h) * self.row_h
        self.offset = max(0, min(whole, limit))
        self.redraw()

    def _reveal(self) -> None:
        top = self.index * self.row_h
        view = self._view()[1]
        if top < self.offset:
            self.offset = top
        elif top + self.row_h > self.offset + view:
            self.offset = top + self.row_h - view
        self.scroll(0)

    def _fit(self, text: str, font: tkfont.Font, width: int) -> str:
        if len(text) <= 1 or font.measure(text) <= width:   # an arrow is never an ellipsis
            return text
        while text and font.measure(text + "…") > width:
            text = text[:-1]
        return text.rstrip() + "…"

    def redraw(self) -> None:
        self.delete("all")
        width, view = self._view()
        pad, o = px(self, 14), RING
        if not self.rows:
            self.create_text(o + pad, o + self.row_h // 2, text=self.empty, anchor="w",
                             fill=THEME.text_secondary, font=BODY)
            return
        first = self.offset // self.row_h
        for i in range(first, min(len(self.rows), first + view // self.row_h)):
            top = o + i * self.row_h - self.offset
            mid = top + self.row_h // 2
            current = i == self.index and self.focused
            if current:
                self.create_rectangle(o, top, o + width, top + self.row_h, fill=THEME.bg_hover,
                                      outline=THEME.accent, width=px(self, 2), tags="current")
            else:
                self.create_line(o, top + self.row_h - 1, o + width, top + self.row_h - 1,
                                 fill=THEME.border)
            ends = list(self.columns[1:]) + [1.0]
            for (text, colour, pill), start, end in zip(self.rows[i], self.columns, ends):
                x = o + int(start * width) + pad
                room = int((end - start) * width) - 2 * pad
                if pill:
                    text = self._fit(text, self._bold, room - 2 * pad)
                    right = o + int(end * width) - pad
                    left = right - self._bold.measure(text) - 2 * pad
                    half = self._bold.metrics("linespace") // 2 + px(self, 4)
                    self.create_rectangle(left, mid - half, right, mid + half, fill=pill, outline="")
                    self.create_text(left + pad, mid, text=text, anchor="w", fill=colour, font=BOLD)
                else:
                    self.create_text(x, mid, text=self._fit(text, self._font, room), anchor="w",
                                     fill=colour, font=BODY)
        total = len(self.rows) * self.row_h
        if total > view:
            bar = max(px(self, 24), view * view // total)
            y = o + (view - bar) * self.offset // (total - view)
            self.create_rectangle(o + width - px(self, 5), y, o + width, y + bar,
                                  fill=THEME.text_muted, outline="")
