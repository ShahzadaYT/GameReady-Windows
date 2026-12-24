"""The game pictures: a grid of tiles for Trip and Games, and the game page's banner."""
from __future__ import annotations

import tkinter as tk
import zlib
from dataclasses import dataclass
from tkinter import font as tkfont
from typing import Callable, List, Optional, Sequence, Tuple

from .art import ArtCache
from .theme import THEME
from .widgets import BODY, BOLD, RING, TITLE, measuring_fonts, px

#: Backgrounds for games without a picture; white text reads on each.
FALLBACKS = ("#2b4c7e", "#5b3a6e", "#1f5f5b", "#6e3b3b", "#4d5a2a", "#3d3f7a", "#6b4a24")


def colour_for(name: str) -> str:
    return FALLBACKS[zlib.crc32(name.encode("utf-8", "replace")) % len(FALLBACKS)]


def fit(text: str, font: tkfont.Font, width: int) -> str:
    """``text``, cut with an ellipsis if it is wider than ``width``."""
    if font.measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if font.measure(text[:mid] + "…") <= width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + "…"


def wrap_lines(text: str, font: tkfont.Font, width: int, lines: int) -> List[str]:
    """At most ``lines`` lines of ``width``; the last one is cut if there is more."""
    out: List[str] = []
    words = text.split()
    while words and len(out) < lines - 1:
        line = words.pop(0)
        while words and font.measure(f"{line} {words[0]}") <= width:
            line += " " + words.pop(0)
        out.append(fit(line, font, width))
    if words:
        out.append(fit(" ".join(words), font, width))
    return out


@dataclass(frozen=True)
class Tile:
    name: str
    store: str
    appid: str                  # "": there is no picture to look for
    status: Tuple[str, ...]     # the words, longest first: the first that fits is shown
    icon: str
    tint: str                   # the colour of the status line


#: A window taller than this (at 100% scaling) is not a handheld's screen.
LARGE = 850


class TileGrid(tk.Canvas):
    """A scrolling grid drawn on one canvas; only whole rows are ever shown."""

    def __init__(self, parent: tk.Misc, tiles: Sequence[Tile], *, key: str, art: ArtCache,
                 on_open: Callable[[int], None], index: int = 0,
                 empty: str = "No games yet. Press Scan for games.",
                 dense: bool = False) -> None:
        # No border: the tiles' left edge lines up with the cards above.
        super().__init__(parent, bg=parent.cget("bg"), highlightthickness=0, takefocus=1,
                         width=1, height=1)
        self.key = key
        self.tiles = list(tiles)
        self.art = art
        self.on_open = on_open
        self.on_select: Optional[Callable[[], None]] = None
        self.index = max(0, min(index, len(self.tiles) - 1))
        self.first = 0                  # the row at the top
        self.empty = empty
        self.dense = dense              # many games: two rows before large covers
        self.focused = False
        self._font, self._bold, _title = measuring_fonts(self)
        self._shown: list = []          # keeps the drawn pictures alive
        self._press: Optional[Tuple[int, int]] = None
        self._dragged = False
        self._pending = False
        self.bind("<Configure>", lambda _e: self._reveal())
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<MouseWheel>", lambda e: self.scroll_rows(-1 if e.delta > 0 else 1))
        self.bind("<space>", lambda _e: self.activate())

    # -- shape ---------------------------------------------------------------
    def layout(self) -> dict:
        """Where tiles go for the size the grid has now."""
        width, height = self.winfo_width(), self.winfo_height() - 2 * RING
        gap, bar = px(self, 10), px(self, 8)
        line = self._bold.metrics("linespace")
        # A second line for long names, where the window is tall enough.
        names = 2 if height >= px(self, 190) + 4 * line else 1
        text_h = (names + 2) * line + px(self, 10)      # name, store, status
        natural = px(self, 215) + text_h
        # A large window (more than a handheld has at any scaling) keeps a poster's
        # shape: a wider cover cuts off the titles at the top and bottom of the art.
        large = self.winfo_toplevel().winfo_height() > px(self, LARGE)
        # A long list on a handheld: two rows with one-line names, where they fit.
        short = 2 * line + line + px(self, 10)
        crowded = (self.dense and not large
                   and len(self.tiles) * (px(self, 150) + gap) > width - bar + gap
                   and height >= 2 * (px(self, 150) + short) + gap)
        if crowded:
            names, text_h, natural = 1, short, px(self, 215) + short
        # Another row only while each cover stays tall enough for a poster's shape.
        smallest_cover = 150 if crowded else 225 if large else 170
        rows = max(1, (height + gap) // (px(self, smallest_cover) + text_h + gap))
        tile_h = max(text_h, min((height - gap * (rows - 1)) // rows, natural * 5 // 4))
        cover = tile_h - text_h
        if cover < px(self, 48):        # too little room for a picture worth seeing
            cover, tile_h = 0, text_h
            rows = max(1, (height + gap) // (tile_h + gap))
        room = max(1, width - bar)
        wanted = max(px(self, 150), cover * 2 // 3)
        cols = max(1, (room + gap) // (wanted + gap))
        tile_w = min(wanted, room)
        if len(self.tiles) >= cols:     # spread the spare width over full rows
            spread = (room - gap * (cols - 1)) // cols
            tile_w = spread if crowded else min(spread, max(wanted, cover * 22 // 25))
        # Few enough to show them all with larger covers? Then choose the rows from that.
        best, smallest, count = tile_w * cover, cover, len(self.tiles)
        for r in range(1, count + 1):
            h = (height - gap * (r - 1)) // r
            if h - text_h < max(smallest, px(self, 48)):
                break
            c = -(-count // r)
            w = (room - gap * (c - 1)) // c
            tall = min(h - text_h, px(self, 360), w * 3 // 2)
            wide = min(w, max(px(self, 150), tall * 22 // 25))
            if w >= px(self, 150) and tall >= smallest and wide * tall > best:
                best, cover, tile_h, tile_w = wide * tall, tall, tall + text_h, wide
                cols, rows = c, r
        if cover and large:
            if len(self.tiles) >= cols and tile_w * 3 // 2 < cover:
                across = -(-(room + gap) // (wanted + gap))     # one more, narrower
                narrow = (room - gap * (across - 1)) // across
                if narrow >= px(self, 150):
                    cols, tile_w = across, narrow
                    cover = min(cover, tile_w * 3 // 2)
                    tile_h = cover + text_h
                    rows = max(1, (height + gap) // (tile_h + gap))
            tile_w = max(min(tile_w, cover * 2 // 3), min(px(self, 150), tile_w))
        return {"cols": cols, "rows": rows, "w": tile_w, "h": tile_h, "cover": cover,
                "gap": gap, "line": line, "names": names, "width": width, "height": height}

    def box(self, index: int, shape: Optional[dict] = None) -> Tuple[int, int, int, int]:
        """A tile's rectangle on the canvas, scrolled as it is now."""
        s = shape or self.layout()
        row, col = divmod(index, s["cols"])
        x = col * (s["w"] + s["gap"])
        y = RING + (row - self.first) * (s["h"] + s["gap"])
        return x, y, x + s["w"], y + s["h"]

    # -- controller ----------------------------------------------------------
    def focus_target(self) -> tk.Widget:
        return self

    def set_ring(self, on: bool) -> None:
        self.focused = on
        self.redraw()

    def step(self, direction: str) -> bool:
        """Move the selection; ``False`` where focus may leave the grid."""
        if not self.tiles:
            return False
        cols, last = self.layout()["cols"], len(self.tiles) - 1
        row, col = divmod(self.index, cols)
        if direction == "left":
            new = self.index - 1 if col else self.index
        elif direction == "right":
            new = self.index + 1 if col < cols - 1 and self.index < last else self.index
        elif direction == "up":
            if not row:
                return False
            new = self.index - cols
        else:
            if row == last // cols:
                return False
            new = min(self.index + cols, last)      # a short last row: its last tile
        if new != self.index:
            self.index = new
            self._reveal()
            if self.on_select:
                self.on_select()
        return True

    def select(self, index: int) -> None:
        self.index = max(0, min(index, len(self.tiles) - 1))
        self._reveal()
        if self.on_select:
            self.on_select()

    def activate(self) -> None:
        if self.tiles:
            self.on_open(self.index)

    # -- pointer and touch ---------------------------------------------------
    def scroll_rows(self, rows: int) -> None:
        self._scroll_to(self.first + rows)
        self.redraw()

    def _scroll_to(self, first: int) -> None:
        s = self.layout()
        total = -(-len(self.tiles) // s["cols"])
        self.first = max(0, min(first, total - s["rows"]))

    def _reveal(self) -> None:
        s = self.layout()
        row = self.index // s["cols"]
        self._scroll_to(min(max(self.first, row - s["rows"] + 1), row))
        self.redraw()

    def _on_press(self, event) -> None:
        self._press = (event.y, self.first)
        self._dragged = False

    def _on_drag(self, event) -> None:
        if self._press and (self._dragged or abs(event.y - self._press[0]) > px(self, 16)):
            self._dragged = True
            s = self.layout()
            self._scroll_to(self._press[1] + round((self._press[0] - event.y)
                                                   / (s["h"] + s["gap"])))
            self.redraw()

    def _on_release(self, event) -> None:
        if self._press is None or self._dragged:
            return
        s = self.layout()
        for index in range(self.first * s["cols"],
                           min(len(self.tiles), (self.first + s["rows"]) * s["cols"])):
            x0, y0, x1, y1 = self.box(index, s)
            if x0 <= event.x < x1 and y0 <= event.y < y1:
                self.index = index
                self.redraw()
                if self.on_select:
                    self.on_select()
                self.activate()
                return

    # -- drawing -------------------------------------------------------------
    def _later(self) -> None:
        """Pictures arrive in bunches: draw once for all of them."""
        if not self._pending and self.winfo_exists():
            self._pending = True
            self.after_idle(self.redraw)

    def redraw(self) -> None:
        if not self.winfo_exists():
            return
        self._pending = False
        self.delete("all")
        self._shown = []
        s = self.layout()
        if s["width"] <= 1:
            return
        if not self.tiles:
            self.create_text(px(self, 4), RING + px(self, 16), text=self.empty,
                             anchor="w", fill=THEME.text_secondary, font=BODY,
                             width=s["width"] - px(self, 8))
            if self.focused:
                self.create_rectangle(1, RING + 1, s["width"] - 1, px(self, 34),
                                      outline=THEME.text_primary, width=2)
            return
        cols = s["cols"]
        start, stop = self.first * cols, (self.first + s["rows"]) * cols
        # The rows either side are asked for too, so scrolling meets them ready. They go
        # first: the newest request is decoded first, and that must be one on screen.
        if s["cover"]:
            for index in (*range(start - cols, start), *range(stop, stop + cols)):
                if 0 <= index < len(self.tiles) and self.tiles[index].appid:
                    self.art.get(self._art_key(self.tiles[index], s), self._later)
        for index in range(start, min(len(self.tiles), stop)):
            self._tile(index, s)
        total = -(-len(self.tiles) // cols)
        if total > s["rows"]:
            view = s["height"]
            bar = max(px(self, 24), view * s["rows"] // total)
            y = RING + (view - bar) * self.first // (total - s["rows"])
            x = s["width"]
            self.create_rectangle(x - px(self, 4), y, x, y + bar, fill=THEME.text_muted,
                                  outline="")

    def _art_key(self, tile: Tile, s: dict):
        kind = "wide" if s["w"] * 10 > s["cover"] * 9 else "tile"
        return tile.appid, kind, s["w"], s["cover"], colour_for(tile.name)

    def _tile(self, index: int, s: dict) -> None:
        tile = self.tiles[index]
        x0, y0, x1, y1 = self.box(index, s)
        pad, width, line = px(self, 8), s["w"], s["line"]
        current = index == self.index and self.focused
        self.create_rectangle(x0, y0, x1, y1, outline="",
                              fill=THEME.bg_hover if current else THEME.bg_surface)
        image = None
        if s["cover"]:
            if tile.appid:
                image = self.art.get(self._art_key(tile, s), self._later)
            if image:
                self._shown.append(image)
                self.create_image(x0, y0, image=image, anchor="nw", tags="art")
            else:
                self.create_rectangle(x0, y0, x1, y0 + s["cover"], fill=colour_for(tile.name),
                                      outline="")
        # Name, store and status are always under the picture, so no label hides a logo.
        top, room = y0 + s["cover"] + px(self, 4), width - 2 * pad
        for n, text in enumerate(wrap_lines(tile.name, self._bold, room, s["names"])):
            self.create_text(x0 + pad, top + n * line, text=text, anchor="nw",
                             fill=THEME.text_primary, font=BOLD)
        low = top + s["names"] * line
        self.create_text(x0 + pad, low, text=fit(tile.store, self._font, room), anchor="nw",
                         fill=THEME.text_secondary, font=BODY)
        words = next((w for w in tile.status
                      if self._bold.measure(f"{tile.icon} {w}") <= room), tile.status[-1])
        self.create_text(x0 + pad, low + line, text=fit(f"{tile.icon} {words}", self._bold, room),
                         anchor="nw", fill=tile.tint, font=BOLD)
        if current:
            edge = max(2, px(self, 3))
            half = edge // 2
            self.create_rectangle(x0 + half, y0 + half, x1 - half, y1 - half,
                                  outline=THEME.text_primary, width=edge, tags="current")


class Banner(tk.Canvas):
    """The game page's wide picture, with the name and a line about the game on it."""

    def __init__(self, parent: tk.Misc, name: str, line: str, appid: str, art: ArtCache,
                 height: int) -> None:
        super().__init__(parent, bg=colour_for(name), height=height, width=1,
                         highlightthickness=0, takefocus=0)
        self.name, self.line, self.appid, self.art = name, line, appid, art
        self._shown = None
        self.bind("<Configure>", lambda _e: self.redraw())

    def redraw(self) -> None:
        if not self.winfo_exists():
            return
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1:
            return
        self.delete("all")
        if self.appid:
            self._shown = self.art.get((self.appid, "hero", width, height, self.cget("bg")),
                                       self.redraw)
            if self._shown:
                self.create_image(0, 0, image=self._shown, anchor="nw", tags="art")
        _font, bold, big = measuring_fonts(self)
        pad, line = px(self, 14), bold.metrics("linespace")
        title = self.create_text(pad, height - pad - line, anchor="sw", fill="#ffffff",
                                 font=TITLE, text="")
        room = width - 2 * pad
        self.itemconfigure(title, text=fit(self.name, big, room))
        small = self.create_text(pad, height - pad, anchor="sw", fill="#ffffff", font=BOLD,
                                 text=fit(self.line, bold, room))
        a, b = self.bbox(title)[:2]
        right, bottom = max(self.bbox(title)[2], self.bbox(small)[2]), self.bbox(small)[3]
        back = self.create_rectangle(a - 8, b - 4, right + 8, bottom + 4, fill=THEME.bg_root,
                                     outline="")
        self.tag_lower(back, title)
