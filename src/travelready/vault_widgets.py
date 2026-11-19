"""vault_widgets.py — Gaming-first tactical widgets for TravelReady Command Vault.

Provides high-contrast, OLED-dark, touch- and gamepad-friendly canvas components
with zero external runtime dependencies (native Tkinter vector drawing).
"""
from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional, Sequence, Tuple
import tkinter as tk
from tkinter import ttk

# Palette definitions
BG_DEEP = "#080B10"
SURFACE_BASE = "#0E131C"
SURFACE_RAISED = "#161D2B"
SURFACE_BORDER = "#212A3E"
FOCUS_GLOW = "#00D2FF"

COLOR_READY = "#00E599"
COLOR_ACTION = "#FFB300"
COLOR_BLOCKED = "#FF3B30"
COLOR_MANUAL = "#5AC8FA"
COLOR_UNTESTED = "#8E8E93"

FONT_HUGE = ("Segoe UI", 16, "bold")
FONT_TITLE = ("Segoe UI", 12, "bold")
FONT_CARD = ("Segoe UI", 10, "bold")
FONT_BADGE = ("Segoe UI", 8, "bold")
FONT_SUB = ("Segoe UI", 9)
FONT_TINY = ("Segoe UI", 8)
FONT_CONSOLE = ("Segoe UI", 8, "bold")

POSTER_THEMES = [
    {"bg_top": "#162B48", "bg_bottom": "#0B1524", "accent": "#00D2FF", "symbol": "⚔"},
    {"bg_top": "#2D173C", "bg_bottom": "#14081E", "accent": "#BF5AF2", "symbol": "⚡"},
    {"bg_top": "#38240E", "bg_bottom": "#1A0E04", "accent": "#FFB300", "symbol": "★"},
    {"bg_top": "#143A24", "bg_bottom": "#081B10", "accent": "#00E599", "symbol": "🛡"},
    {"bg_top": "#3B1518", "bg_bottom": "#1C0709", "accent": "#FF453A", "symbol": "🔥"},
    {"bg_top": "#1E2B3D", "bg_bottom": "#0D1520", "accent": "#38BDF8", "symbol": "🎮"},
]


def get_dpi_scale(widget: Optional[tk.Widget] = None) -> float:
    """Return display scaling factor relative to baseline 96 DPI."""
    if widget is None:
        return 1.0
    try:
        return max(1.0, float(widget.winfo_fpixels('1i')) / 96.0)
    except Exception:
        return 1.0



def draw_rounded_rect(
    canvas: tk.Canvas,
    x1: float, y1: float, x2: float, y2: float,
    radius: float = 10,
    **kwargs
) -> int:
    """Draw a vector rounded rectangle on a Tkinter canvas with smooth corners."""
    r = min(radius, (x2 - x1) / 2, (y2 - y1) / 2)
    points = [
        x1 + r, y1,
        x1 + r, y1,
        x2 - r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class ReadinessRingMeter(tk.Canvas):
    """Circular HUD radial gauge displaying trip readiness percentage."""

    def __init__(
        self,
        parent: tk.Widget,
        size: int = 140,
        bg: str = SURFACE_BASE,
        command: Optional[Callable[[], None]] = None,
        **kwargs
    ) -> None:
        super().__init__(
            parent,
            width=size,
            height=size,
            bg=bg,
            highlightthickness=0,
            cursor="hand2" if command else "arrow",
            **kwargs
        )
        self.size = size
        self.command = command
        self._pct = 0
        self._total = 0
        self._ready = 0
        if command:
            self.bind("<Button-1>", lambda _e: self.command())
        self.render(0, 0, 0)

    def set_size(self, new_size: int) -> None:
        if new_size != self.size:
            self.size = new_size
            self.configure(width=new_size, height=new_size)
            self.render(self._pct, self._ready, self._total)

    def render(self, pct: int, ready: int, total: int) -> None:
        self.delete("all")
        self._pct = max(0, min(100, pct))
        self._ready = ready
        self._total = total

        compact = self.size <= 72
        pad = max(4, int(self.size * 0.12)) if compact else max(8, int(self.size * 0.10))
        stroke = max(3, int(self.size * 0.10)) if compact else max(6, int(self.size * 0.08))

        cx, cy = self.size / 2, self.size / 2
        r = (self.size - pad * 2) / 2
        x1, y1 = cx - r, cy - r
        x2, y2 = cx + r, cy + r

        # Background track
        self.create_arc(
            x1, y1, x2, y2,
            start=0, extent=359,
            style="arc", outline="#1A2333", width=stroke
        )

        # Foreground arc
        if self._pct > 0:
            color = COLOR_READY if self._pct >= 80 else (COLOR_ACTION if self._pct >= 40 else COLOR_BLOCKED)
            extent = -(self._pct / 100.0) * 359.0
            self.create_arc(
                x1, y1, x2, y2,
                start=90, extent=extent,
                style="arc", outline=color, width=stroke
            )

        # Center typography
        if compact:
            self.create_text(
                cx, cy,
                text=f"{self._pct}%",
                font=FONT_BADGE, fill="#FFFFFF"
            )
        else:
            self.create_text(
                cx, cy - int(self.size * 0.08),
                text=f"{self._pct}%",
                font=FONT_TITLE, fill="#FFFFFF"
            )
            sub_text = "ready" if self.size <= 105 else (f"{self._ready}/{self._total} Ready" if self._total > 0 else "No Games")
            self.create_text(
                cx, cy + int(self.size * 0.14),
                text=sub_text,
                font=FONT_TINY, fill="#8B949E"
            )


class GameCard:
    """Descriptor for an item in the game library grid."""
    def __init__(
        self,
        key: str,
        title: str,
        launcher: str,
        readiness: str,
        settings_state: str = "-",
        can_verify: bool = True,
        profile_hint: str = "",
        tested: bool = True,
        verify_label: str = "",
        artwork: Optional[object] = None,
    ) -> None:
        self.key = key
        self.title = title
        self.launcher = launcher
        self.readiness = readiness
        self.settings_state = settings_state
        self.can_verify = can_verify
        self.profile_hint = profile_hint
        self.tested = tested
        self.verify_label = verify_label
        self.artwork = artwork


LAUNCHER_ACCENTS: Dict[str, str] = {
    "all": "#00D2FF",
    "xbox": "#107C10",
    "ea": "#FF4747",
    "ubisoft": "#4B8BFF",
    "epic": "#E2E8F0",
    "steam": "#66C0F4",
    "gog": "#A855F7",
    "battle.net": "#00AEFF",
    "battlenet": "#00AEFF",
    "other": "#94A3B8",
}


def draw_launcher_icon(
    canvas: tk.Canvas,
    launcher: str,
    cx: float,
    cy: float,
    size: float,
    color: str,
) -> None:
    """Draw a crisp vector launcher emblem centered at ``(cx, cy)``."""
    kind = str(launcher or "other").strip().lower().split("+")[0]
    r = max(4.0, size / 2.0)

    if kind == "all":
        q = r * 0.42
        gap = r * 0.16
        for dx in (-1, 1):
            for dy in (-1, 1):
                x0 = cx + (gap if dx > 0 else -gap - q * 1.4)
                y0 = cy + (gap if dy > 0 else -gap - q * 1.4)
                canvas.create_rectangle(
                    x0, y0, x0 + q * 1.4, y0 + q * 1.4,
                    fill=color, outline="",
                )
    elif kind == "xbox":
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=color, width=1.6)
        d = r * 0.56
        canvas.create_line(cx - d, cy - d, cx + d, cy + d, fill=color, width=1.6)
        canvas.create_line(cx - d, cy + d, cx + d, cy - d, fill=color, width=1.6)
    elif kind == "steam":
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=color, width=1.5)
        canvas.create_oval(
            cx + r * 0.05, cy - r * 0.45, cx + r * 0.55, cy + r * 0.05,
            fill=color, outline="",
        )
        canvas.create_line(cx - r * 0.55, cy + r * 0.35, cx + r * 0.25, cy - r * 0.18, fill=color, width=2.0)
        canvas.create_oval(
            cx - r * 0.65, cy + r * 0.15, cx - r * 0.25, cy + r * 0.55,
            fill=color, outline="",
        )
    elif kind == "epic":
        pts = [
            cx - r * 0.72, cy - r * 0.85,
            cx + r * 0.72, cy - r * 0.85,
            cx + r * 0.72, cy + r * 0.18,
            cx, cy + r * 0.90,
            cx - r * 0.72, cy + r * 0.18,
        ]
        canvas.create_polygon(pts, outline=color, fill="", width=1.5)
        canvas.create_line(cx - r * 0.3, cy - r * 0.25, cx + r * 0.3, cy - r * 0.25, fill=color, width=1.4)
        canvas.create_line(cx - r * 0.3, cy + r * 0.1, cx + r * 0.2, cy + r * 0.1, fill=color, width=1.4)
    elif kind == "ea":
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=color, width=1.5)
        canvas.create_text(cx, cy, text="EA", font=("Segoe UI", max(6, int(size * 0.44)), "bold"), fill=color)
    elif kind == "ubisoft":
        canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=color, width=1.5)
        canvas.create_arc(
            cx - r * 0.65, cy - r * 0.65, cx + r * 0.65, cy + r * 0.65,
            start=40, extent=250, style="arc", outline=color, width=1.5,
        )
        canvas.create_oval(cx - r * 0.2, cy - r * 0.2, cx + r * 0.2, cy + r * 0.2, fill=color, outline="")
    elif kind == "gog":
        pts = [cx, cy - r, cx + r, cy, cx, cy + r, cx - r, cy]
        canvas.create_polygon(pts, outline=color, fill="", width=1.5)
        canvas.create_text(cx, cy, text="G", font=("Segoe UI", max(6, int(size * 0.46)), "bold"), fill=color)
    elif kind in ("battle.net", "battlenet"):
        canvas.create_oval(cx - r * 0.9, cy - r * 0.45, cx + r * 0.9, cy + r * 0.45, outline=color, width=1.3)
        canvas.create_oval(cx - r * 0.45, cy - r * 0.9, cx + r * 0.45, cy + r * 0.9, outline=color, width=1.3)
        canvas.create_oval(cx - r * 0.22, cy - r * 0.22, cx + r * 0.22, cy + r * 0.22, fill=color, outline="")
    else:
        pts = [cx, cy - r * 0.85, cx + r * 0.85, cy, cx, cy + r * 0.85, cx - r * 0.85, cy]
        canvas.create_polygon(pts, outline=color, fill="", width=1.4)
        canvas.create_oval(cx - r * 0.2, cy - r * 0.2, cx + r * 0.2, cy + r * 0.2, fill=color, outline="")


class LauncherNavBar(tk.Frame):
    """Compact, touch-friendly launcher navigation pills with icons and counts."""

    def __init__(
        self,
        parent: tk.Widget,
        tabs: Sequence[str],
        on_select: Callable[[str], None],
        bg: str = BG_DEEP,
        **kwargs
    ) -> None:
        super().__init__(parent, bg=bg, **kwargs)
        self.tabs = list(tabs)
        self.on_select = on_select
        self.bg = bg
        self.active_tab: str = self.tabs[0] if self.tabs else "All"
        self.counts: Dict[str, int] = {}
        self._hitboxes: List[Tuple[float, float, float, float, str]] = []
        self._hover_tab: Optional[str] = None
        self._tooltip_win: Optional[tk.Toplevel] = None
        self._tooltip_tab: Optional[str] = None

        scale = get_dpi_scale(self)
        self.canvas = tk.Canvas(
            self, bg=bg, highlightthickness=0, height=max(32, int(34 * scale)),
        )
        self.canvas.pack(fill="x", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self.render())
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.render()

    def set_counts(self, counts: Dict[str, int]) -> None:
        self.counts = dict(counts)
        self.render()

    def set_active(self, tab_name: str) -> None:
        if tab_name in self.tabs and tab_name != self.active_tab:
            self.active_tab = tab_name
            self.render()

    def _on_click(self, event) -> None:
        for x1, y1, x2, y2, tab in self._hitboxes:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                self.active_tab = tab
                self.render()
                self.on_select(tab)
                return

    def _on_motion(self, event) -> None:
        hovered = None
        for x1, y1, x2, y2, tab in self._hitboxes:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                hovered = tab
                break
        if hovered != self._hover_tab:
            self._hover_tab = hovered
            self.canvas.configure(cursor="hand2" if hovered else "arrow")
            self.render()
            if hovered:
                self._show_tooltip(hovered, event.x_root, event.y_root)
            else:
                self._hide_tooltip()

    def _on_leave(self, _event) -> None:
        if self._hover_tab is not None:
            self._hover_tab = None
            self.render()
        self._hide_tooltip()

    def _show_tooltip(self, tab: str, x_root: int, y_root: int) -> None:
        self._hide_tooltip()
        cnt = self.counts.get(tab, 0)
        tip = f"{tab} ({cnt} games)" if tab != "All" else f"All launchers ({cnt} games)"
        try:
            tw = tk.Toplevel(self)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x_root + 10}+{y_root + 16}")
            lbl = tk.Label(
                tw, text=tip, font=FONT_TINY, bg="#141A26", fg="#E6EDF3",
                relief="solid", borderwidth=1, padx=6, pady=2,
            )
            lbl.pack()
            self._tooltip_win = tw
            self._tooltip_tab = tab
        except Exception:
            self._tooltip_win = None

    def _hide_tooltip(self) -> None:
        if self._tooltip_win is not None:
            try:
                self._tooltip_win.destroy()
            except Exception:
                pass
            self._tooltip_win = None
            self._tooltip_tab = None

    def render(self) -> None:
        self.canvas.delete("all")
        self._hitboxes.clear()
        scale = get_dpi_scale(self.canvas)
        h = max(30, self.canvas.winfo_height() or int(34 * scale))
        x = int(2 * scale)
        y1 = int(2 * scale)
        y2 = h - int(2 * scale)
        gap = int(3 * scale)

        for tab in self.tabs:
            cnt = self.counts.get(tab, 0)
            is_active = (tab == self.active_tab)
            is_hover = (tab == self._hover_tab)
            accent = LAUNCHER_ACCENTS.get(tab.lower(), FOCUS_GLOW)

            icon_w = int(11 * scale)
            txt_w = int(len(tab) * 5.8 * scale)
            cnt_txt = str(cnt) if cnt > 0 else ""
            cnt_w = int(len(cnt_txt) * 5.2 * scale + 7 * scale) if cnt_txt else 0
            pill_w = int(8 * scale) + icon_w + int(4 * scale) + txt_w + (cnt_w + int(3 * scale) if cnt_txt else 0) + int(5 * scale)
            x2 = x + pill_w

            fill = SURFACE_RAISED if is_active else ("#121824" if is_hover else SURFACE_BASE)
            outline = FOCUS_GLOW if is_active else ("#334155" if is_hover else SURFACE_BORDER)
            draw_rounded_rect(
                self.canvas, x, y1, x2, y2, radius=int(6 * scale),
                fill=fill, outline=outline, width=1.5 if is_active else 1,
            )
            if is_active:
                self.canvas.create_line(
                    x + int(6 * scale), y2 - 1, x2 - int(6 * scale), y2 - 1,
                    fill=FOCUS_GLOW, width=2,
                )

            cy = (y1 + y2) / 2
            icx = x + int(8 * scale) + icon_w / 2
            draw_launcher_icon(
                self.canvas, tab, icx, cy, int(11 * scale),
                accent if (is_active or is_hover) else "#94A3B8",
            )

            tx = icx + icon_w / 2 + int(5 * scale)
            self.canvas.create_text(
                tx, cy, text=tab,
                font=("Segoe UI", 8, "bold") if is_active else FONT_TINY,
                fill="#FFFFFF" if is_active else "#CBD5E1",
                anchor="w",
            )

            if cnt_txt:
                cx1 = x2 - cnt_w - int(5 * scale)
                cx2 = x2 - int(5 * scale)
                draw_rounded_rect(
                    self.canvas, cx1, cy - int(7 * scale), cx2, cy + int(7 * scale),
                    radius=4, fill="#0B111A" if not is_active else "#1B2838", outline="",
                )
                self.canvas.create_text(
                    (cx1 + cx2) / 2, cy, text=cnt_txt,
                    font=("Segoe UI", 7, "bold"),
                    fill="#94A3B8" if not is_active else "#00D2FF",
                )

            self._hitboxes.append((x, y1, x2, y2, tab))
            x = x2 + gap


class GameCardGrid(tk.Frame):
    """Responsive, touch-friendly, controller-navigable game cover card grid."""

    def __init__(
        self,
        parent: tk.Widget,
        on_select: Callable[[str], None],
        on_action: Optional[Callable[[str], None]] = None,
        bg: str = BG_DEEP,
        **kwargs
    ) -> None:
        super().__init__(parent, bg=bg, **kwargs)
        self.on_select = on_select
        self.on_action = on_action
        self.bg = bg

        self.cards: List[GameCard] = []
        self.selected_key: Optional[str] = None
        self.focused_idx: int = 0

        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, height=120)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")

        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Double-Button-1>", self._on_double_click)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self._drag_start_x = 0
        self._drag_start_y = 0
        self._has_dragged = False

        # Keyboard / Gamepad bindings
        self.canvas.bind("<Left>", lambda e: self._navigate(-1, 0))
        self.canvas.bind("<Right>", lambda e: self._navigate(1, 0))
        self.canvas.bind("<Up>", lambda e: self._navigate(0, -1))
        self.canvas.bind("<Down>", lambda e: self._navigate(0, 1))
        self.canvas.bind("<Prior>", lambda e: self.canvas.yview_scroll(-1, "pages"))
        self.canvas.bind("<Next>", lambda e: self.canvas.yview_scroll(1, "pages"))
        self.canvas.bind("<Home>", lambda e: self._jump_to(0))
        self.canvas.bind("<End>", lambda e: self._jump_to(len(self.cards) - 1))
        self.canvas.bind("<Return>", lambda e: self._activate_focused())
        self.canvas.bind("<space>", lambda e: self._activate_focused())

        self.cols = 3
        self.gap = 12
        self.item_hitboxes: List[Tuple[float, float, float, float, str]] = []

    def set_games(self, cards: Sequence[GameCard], selected_key: Optional[str] = None) -> None:
        self.cards = list(cards)
        self.selected_key = selected_key
        # Keep focused index in range
        if self.cards and self.selected_key:
            for idx, c in enumerate(self.cards):
                if c.key == self.selected_key:
                    self.focused_idx = idx
                    break
        else:
            self.focused_idx = 0
        self.render()

    def _on_configure(self, event) -> None:
        scale = get_dpi_scale(self.canvas)
        avail_w = max(200, event.width - int(24 * scale))
        logical_w = avail_w / scale
        if logical_w < 540:
            cols = 2
        elif logical_w < 960:
            cols = 3
        elif logical_w < 1340:
            cols = 4
        elif logical_w < 1700:
            cols = 5
        else:
            cols = 6

        if cols != self.cols:
            self.cols = cols
        self.render()

    def _on_mousewheel(self, event) -> None:
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def render(self) -> None:
        self.canvas.delete("all")
        self.item_hitboxes.clear()

        scale = get_dpi_scale(self.canvas)
        if not self.cards:
            w = self.canvas.winfo_width() or 800
            h = self.canvas.winfo_height() or 500
            self.canvas.create_text(
                w / 2, h / 2,
                text="No games match the current filter.\nChoose another category or clear the search.",
                font=FONT_TITLE, fill="#8B949E", justify="center"
            )
            self.canvas.configure(scrollregion=(0, 0, w, h))
            return

        w = self.canvas.winfo_width() or 800
        pad_x = int(10 * scale)
        pad_y = int(6 * scale)
        gap = int(8 * scale)
        self.gap = gap

        # Calculate card dimensions using compact landscape card with cover art
        avail_w = max(240, w - pad_x * 2 - (self.cols - 1) * gap)
        card_w = max(int(180 * scale), int(avail_w / self.cols))
        card_h = max(int(96 * scale), min(int(108 * scale), int(card_w * 0.44)))

        x = pad_x
        y = pad_y
        row_max_y = y + card_h

        for idx, card in enumerate(self.cards):
            col = idx % self.cols
            if col == 0 and idx > 0:
                x = pad_x
                y += card_h + gap

            x1 = x + col * (card_w + gap)
            y1 = y
            x2 = x1 + card_w
            y2 = y1 + card_h
            row_max_y = max(row_max_y, y2)

            self.item_hitboxes.append((x1, y1, x2, y2, card.key))

            is_sel = (card.key == self.selected_key) or (idx == self.focused_idx and self.selected_key is None)
            badge_color, badge_text = self._badge_info(card.readiness, tested=card.tested)
            launcher_key = str(card.launcher or "other").strip().lower().split("+")[0]
            launcher_accent = LAUNCHER_ACCENTS.get(launcher_key, "#94A3B8")

            # Card background & border
            bg_card = SURFACE_RAISED if is_sel else SURFACE_BASE
            border_color = FOCUS_GLOW if is_sel else SURFACE_BORDER
            border_width = 2 if is_sel else 1

            draw_rounded_rect(
                self.canvas, x1, y1, x2, y2, radius=int(8 * scale),
                fill=bg_card, outline=border_color, width=border_width
            )

            # Left status accent strip
            strip_w = max(3, int(3 * scale))
            draw_rounded_rect(
                self.canvas, x1 + 2, y1 + int(8 * scale), x1 + 2 + strip_w, y2 - int(8 * scale),
                radius=2, fill=badge_color, outline=""
            )

            # Cover Artwork / Monogram Tile (left side)
            art_w = max(44, int(50 * scale))
            art_h = max(58, card_h - int(16 * scale))
            art_x1 = x1 + strip_w + int(7 * scale)
            art_y1 = y1 + int((card_h - art_h) / 2)
            art_x2 = art_x1 + art_w
            art_y2 = art_y1 + art_h
            draw_rounded_rect(
                self.canvas, art_x1, art_y1, art_x2, art_y2,
                radius=int(6 * scale), fill="#0A101B", outline="#1E293B",
            )
            if card.artwork is not None:
                self.canvas.create_image(
                    (art_x1 + art_x2) / 2, (art_y1 + art_y2) / 2,
                    image=card.artwork, anchor="center",
                )
            else:
                theme = POSTER_THEMES[sum(ord(ch) for ch in card.title) % len(POSTER_THEMES)]
                draw_rounded_rect(
                    self.canvas, art_x1 + 2, art_y1 + 2, art_x2 - 2, art_y2 - 2,
                    radius=int(5 * scale), fill=theme["bg_bottom"], outline="",
                )
                initials = "".join(w[0].upper() for w in card.title.split()[:2] if w and w[0].isalnum()) or "G"
                self.canvas.create_text(
                    (art_x1 + art_x2) / 2, (art_y1 + art_y2) / 2 - int(4 * scale),
                    text=initials, font=("Segoe UI", 12, "bold"), fill=theme["accent"],
                )
                self.canvas.create_line(
                    art_x1 + int(8 * scale), art_y2 - int(8 * scale),
                    art_x2 - int(8 * scale), art_y2 - int(8 * scale),
                    fill=launcher_accent, width=2,
                )

            inner_x1 = art_x2 + int(9 * scale)
            inner_x2 = x2 - int(9 * scale)
            top_y = y1 + int(8 * scale)

            # Row 1 Left: Mini Launcher Icon + Compact Name
            draw_launcher_icon(
                self.canvas, launcher_key,
                inner_x1 + int(6 * scale), top_y + int(8 * scale),
                int(10 * scale), launcher_accent,
            )
            chip_text = card.launcher.upper()
            self.canvas.create_text(
                inner_x1 + int(15 * scale), top_y + int(8 * scale),
                text=chip_text, font=FONT_TINY, fill="#94A3B8", anchor="w",
            )

            # Row 1 Right: Single Readiness Status Pill (no duplication)
            badge_w = max(int(58 * scale), int(len(badge_text) * 6.0 * scale + 12 * scale))
            badge_h = int(16 * scale)
            bx1 = inner_x2 - badge_w
            draw_rounded_rect(
                self.canvas, bx1, top_y, bx1 + badge_w, top_y + badge_h,
                radius=4, fill=badge_color, outline=""
            )
            pill_fg = "#F8FAFC" if badge_color in (COLOR_BLOCKED, COLOR_UNTESTED) else "#05080C"
            self.canvas.create_text(
                bx1 + badge_w / 2, top_y + badge_h / 2,
                text=badge_text, font=FONT_BADGE, fill=pill_fg,
            )

            # Row 2: Prominent Game Title
            title_y = top_y + badge_h + int(5 * scale)
            disp_title = card.title if len(card.title) <= 50 else card.title[:49] + "…"
            self.canvas.create_text(
                inner_x1, title_y,
                text=disp_title, font=FONT_CARD, fill="#F8FAFC",
                anchor="nw", width=max(80, inner_x2 - inner_x1)
            )

            # Row 3: Bottom Telemetry Bar (Verification state left + Profile indicator right)
            bottom_y = y2 - int(7 * scale)
            v_str = card.verify_label or ("Auto-verify" if card.can_verify else "Manual verify")
            self.canvas.create_text(
                inner_x1, bottom_y,
                text=v_str,
                font=FONT_TINY, fill="#94A3B8", anchor="sw",
            )
            max_hint_chars = max(12, int((inner_x2 - inner_x1) / (6.5 * scale)) - 12)
            if card.profile_hint:
                hint_disp = (
                    card.profile_hint
                    if len(card.profile_hint) <= max_hint_chars
                    else card.profile_hint[: max_hint_chars - 1] + "…"
                )
                self.canvas.create_text(
                    inner_x2, bottom_y,
                    text=hint_disp,
                    font=("Segoe UI", 8, "bold"), fill=FOCUS_GLOW, anchor="se",
                )

        scroll_h = row_max_y + pad_y + int(10 * scale)
        self.canvas.configure(scrollregion=(0, 0, w, scroll_h))

    def _badge_info(self, verdict: str, *, tested: bool = True) -> Tuple[str, str]:
        v = str(verdict).upper()
        if not tested and v not in ("NOT_READY", "UNSUPPORTED", "BLOCKED", "FAIL"):
            return COLOR_UNTESTED, "Not tested"
        if v in ("READY", "VERIFIED", "OFFLINE_READY", "PREPARED"):
            return COLOR_READY, "Ready"
        if "WARN" in v or v == "STALE":
            return COLOR_ACTION, "Warning"
        if "ACTION" in v:
            return COLOR_ACTION, "Requires action"
        if "NOT_READY" in v or "UNSUPPORTED" in v or "BLOCKED" in v or "FAIL" in v:
            return COLOR_BLOCKED, "Blocked"
        if "UNKNOWN" in v:
            return COLOR_MANUAL, "Cannot determine"
        if "MANUAL" in v:
            return COLOR_MANUAL, "Manual"
        return COLOR_UNTESTED, "Not tested"

    def _on_press(self, event) -> None:
        self.canvas.focus_set()
        self._drag_start_x = event.x
        self._drag_start_y = event.y
        self._has_dragged = False
        self.canvas.scan_mark(0, event.y)

    def _on_motion(self, event) -> None:
        dy = abs(event.y - self._drag_start_y)
        dx = abs(event.x - self._drag_start_x)
        if dy > 6 or dx > 6:
            self._has_dragged = True
            self.canvas.scan_dragto(0, event.y, gain=1)

    def _on_release(self, event) -> None:
        if not self._has_dragged:
            self._handle_click(event)
        self._has_dragged = False

    def _handle_click(self, event) -> None:
        canvas_x = self.canvas.canvasx(event.x)
        canvas_y = self.canvas.canvasy(event.y)
        for idx, (x1, y1, x2, y2, key) in enumerate(self.item_hitboxes):
            if x1 <= canvas_x <= x2 and y1 <= canvas_y <= y2:
                self.selected_key = key
                self.focused_idx = idx
                self.render()
                self.on_select(key)
                return

    def _on_double_click(self, event) -> None:
        self._handle_click(event)
        if self.selected_key and self.on_action:
            self.on_action(self.selected_key)

    def _jump_to(self, idx: int) -> None:
        if not self.cards:
            return
        new_idx = max(0, min(len(self.cards) - 1, idx))
        self.focused_idx = new_idx
        self.selected_key = self.cards[new_idx].key
        self.on_select(self.selected_key)
        self.render()
        if new_idx == 0:
            self.canvas.yview_moveto(0.0)
        elif new_idx == len(self.cards) - 1:
            self.canvas.yview_moveto(1.0)

    def _navigate(self, dx: int, dy: int) -> None:
        if not self.cards:
            return
        new_idx = self.focused_idx + dx + (dy * self.cols)
        if 0 <= new_idx < len(self.cards):
            self.focused_idx = new_idx
            self.selected_key = self.cards[new_idx].key
            self.render()
            self.on_select(self.selected_key)

    def _activate_focused(self) -> None:
        if self.selected_key and self.on_action:
            self.on_action(self.selected_key)


class HeroInspectionBay(tk.Frame):
    """Cinematic hero panel displaying the selected game's readiness HUD and facts."""

    def __init__(
        self,
        parent: tk.Widget,
        on_test: Callable[[], None],
        on_settings: Callable[[], None],
        on_open_source: Optional[Callable[[], None]] = None,
        bg: str = SURFACE_BASE,
        **kwargs
    ) -> None:
        super().__init__(parent, bg=bg, **kwargs)
        self.on_test = on_test
        self.on_settings = on_settings
        self.on_open_source = on_open_source
        self.bg = bg

        # Top Header Frame + Inline Status HUD Banner
        header = tk.Frame(self, bg=bg)
        header.pack(fill="x", padx=10, pady=(2, 1))

        self.title_label = tk.Label(
            header, text="Select a game to inspect readiness",
            font=FONT_TITLE, fg="#FFFFFF", bg=bg, anchor="w"
        )
        self.title_label.pack(side="left")

        self.meta_label = tk.Label(
            header, text="", font=FONT_SUB, fg="#8B949E", bg=bg
        )
        self.meta_label.pack(side="left", padx=10)

        self.hud_frame = tk.Frame(header, bg="#161D2B", padx=8, pady=2)
        self.hud_frame.pack(side="right")

        self.hud_indicator = tk.Label(
            self.hud_frame, text="●", font=FONT_CARD, fg=COLOR_UNTESTED, bg="#161D2B"
        )
        self.hud_indicator.pack(side="left", padx=(0, 6))

        self.hud_text = tk.Label(
            self.hud_frame, text="NO GAME SELECTED", font=FONT_BADGE, fg="#E6EDF3", bg="#161D2B"
        )
        self.hud_text.pack(side="left")

        # Two-column tactical breakdown cards
        cards_frame = tk.Frame(self, bg=bg)
        cards_frame.pack(fill="both", expand=True, padx=10, pady=1)

        # Left Card: Offline Verification
        self.card_verif = tk.LabelFrame(
            cards_frame, text=" OFFLINE VERIFICATION & PRE-FLIGHT ", font=FONT_BADGE,
            fg="#58A6FF", bg=SURFACE_RAISED, relief="flat", padx=6, pady=1
        )
        self.card_verif.pack(side="left", fill="both", expand=True, padx=(0, 4))

        self.verif_text = tk.Label(
            self.card_verif, text="No verification data.", font=FONT_TINY,
            fg="#CBD5E1", bg=SURFACE_RAISED, justify="left", anchor="nw"
        )
        self.verif_text.pack(fill="both", expand=True)
        self.card_verif.bind(
            "<Configure>",
            lambda e: self.verif_text.configure(wraplength=max(220, e.width - 20)),
        )

        # Right Card: ROG Ally Life Optimization
        self.card_perf = tk.LabelFrame(
            cards_frame, text=" ROG ALLY LIFE OPTIMIZATION ", font=FONT_BADGE,
            fg="#FFB300", bg=SURFACE_RAISED, relief="flat", padx=6, pady=1
        )
        self.card_perf.pack(side="right", fill="both", expand=True, padx=(4, 0))

        self.perf_text = tk.Label(
            self.card_perf, text="No profile data.", font=FONT_TINY,
            fg="#CBD5E1", bg=SURFACE_RAISED, justify="left", anchor="nw"
        )
        self.perf_text.pack(fill="both", expand=True)
        self.card_perf.bind(
            "<Configure>",
            lambda e: self.perf_text.configure(wraplength=max(220, e.width - 20)),
        )

        # Action Buttons Row
        btn_bar = tk.Frame(self, bg=bg)
        btn_bar.pack(fill="x", padx=10, pady=(2, 2))

        self.test_btn = tk.Button(
            btn_bar, text="▶ Run Smoke Test (15s)", font=FONT_CARD,
            bg=COLOR_READY, fg="#090C10", activebackground="#00C782",
            relief="flat", padx=10, pady=2, cursor="hand2", command=self.on_test
        )
        self.test_btn.pack(side="left", padx=(0, 6))

        self.settings_btn = tk.Button(
            btn_bar, text="⚙ Review Settings", font=FONT_CARD,
            bg="#212A3E", fg="#E6EDF3", activebackground="#2D3748",
            relief="flat", padx=10, pady=2, cursor="hand2", command=self.on_settings
        )
        self.settings_btn.pack(side="left", padx=4)

        if self.on_open_source:
            self.source_btn = tk.Button(
                btn_bar, text="🌐 View ROG Ally Life Page", font=FONT_SUB,
                bg=SURFACE_RAISED, fg="#58A6FF", activebackground="#212A3E",
                relief="flat", padx=8, pady=2, cursor="hand2", command=self.on_open_source
            )
            self.source_btn.pack(side="right")

    def update_hero(
        self,
        title: str,
        launcher: str,
        readiness_verdict: str,
        verif_summary: str,
        profile_summary: str,
        can_test: bool = True,
        has_source: bool = False
    ) -> None:
        self.title_label.configure(text=title)
        self.meta_label.configure(text=f"Launcher: {launcher.upper()}")

        v = str(readiness_verdict).upper()
        if "READY" in v and "WARN" not in v:
            hud_color = COLOR_READY
            hud_msg = "READY FOR OFFLINE TRAVEL — All pre-flight checks passed"
        elif "WARN" in v:
            hud_color = COLOR_ACTION
            hud_msg = "READY WITH WARNINGS — Review advisory notes"
        elif "ACTION" in v or "NOT_READY" in v:
            hud_color = COLOR_ACTION
            hud_msg = "ACTION REQUIRED — Launch once while online"
        elif "UNSUPPORTED" in v:
            hud_color = COLOR_BLOCKED
            hud_msg = "BLOCKED — Persistent online or anti-cheat required"
        elif "MANUAL" in v:
            hud_color = COLOR_MANUAL
            hud_msg = "MANUAL CHECK NEEDED — Confirm offline launch"
        else:
            hud_color = COLOR_UNTESTED
            hud_msg = "UNTESTED — Run smoke test to verify"

        self.hud_indicator.configure(fg=hud_color)
        self.hud_text.configure(text=hud_msg)

        self.verif_text.configure(text=verif_summary)
        self.perf_text.configure(text=profile_summary)
        self.test_btn.configure(state="normal" if can_test else "disabled")
        if hasattr(self, "source_btn"):
            self.source_btn.configure(state="normal" if has_source else "disabled")


class ConsoleFooterBar(tk.Frame):
    """Bottom console/handheld shortcut helper bar inspired by gaming consoles."""

    def __init__(self, parent: tk.Widget, bg: str = "#06090E", **kwargs) -> None:
        super().__init__(parent, bg=bg, padx=10, pady=1, **kwargs)
        self.bg = bg

        # Shortcuts list
        shortcuts = [
            ("Enter", "Test", COLOR_READY),
            ("Ctrl+S", "Settings", "#5AC8FA"),
            ("/", "Search", "#FFB300"),
            ("T", "Toggle View", "#BF5AF2"),
            ("Ctrl+P", "Prepare", COLOR_READY),
        ]

        left = tk.Frame(self, bg=bg)
        left.pack(side="left")

        for key_hint, action_name, tint in shortcuts:
            item = tk.Frame(left, bg=bg)
            item.pack(side="left", padx=(0, 6))
            tk.Label(
                item, text=key_hint, font=FONT_CONSOLE,
                fg=tint, bg="#141A26", padx=3, pady=0
            ).pack(side="left", padx=(0, 3))
            tk.Label(
                item, text=action_name, font=FONT_TINY,
                fg="#8B949E", bg=bg
            ).pack(side="left")

        # Right status/progress host slot (populated by TravelReadyGUI)
        self.right_slot = tk.Frame(self, bg=bg)
        self.right_slot.pack(side="right")
        tk.Label(
            self.right_slot, text="KEYBOARD / TOUCH NAVIGATION  •  CONTROLLER (DESKTOP MODE)",
            font=FONT_TINY, fg="#6E7B8F", bg=bg
        ).pack(side="right", padx=(8, 0))


def host_matches_profile_device(device_ctx, profile_device: str) -> bool:
    """Return True only when ``device_ctx`` is an authoritative match for ``profile_device``."""
    if device_ctx is None:
        return False
    dev_id = getattr(device_ctx, "device_id", "unknown") or "unknown"
    if dev_id == "unknown":
        return False
    p_dev = (profile_device or "").strip().lower()
    if dev_id == p_dev:
        return True
    if p_dev == "rog_ally_x" and dev_id == "asus_rog_ally_x":
        return True
    if p_dev == "rog_ally" and dev_id in ("asus_rog_ally", "asus_rog_ally_rc73"):
        return True
    return False


def format_host_hardware_summary(
    device_ctx,
    *,
    error: Optional[str] = None,
    detecting: bool = False,
) -> Dict[str, str]:
    """Format G1 ``DeviceContext`` fields honestly without inferring missing values."""
    if detecting and device_ctx is None:
        return {
            "badge": "Detecting hardware…",
            "device": "Detecting host hardware…",
            "cpu": "Detecting…",
            "gpu": "Detecting…",
            "memory": "Detecting…",
            "display": "Detecting…",
            "battery": "Detecting…",
        }
    if error and device_ctx is None:
        return {
            "badge": "Hardware: Unavailable",
            "device": "Unavailable (hardware detection failed)",
            "cpu": "Unavailable",
            "gpu": "Unavailable",
            "memory": "Unavailable",
            "display": "Unavailable",
            "battery": "Unavailable",
        }
    if device_ctx is None:
        return {
            "badge": "Host: Unknown",
            "device": "Unknown",
            "cpu": "Unknown",
            "gpu": "Unknown",
            "memory": "Unknown",
            "display": "Unknown",
            "battery": "Unknown",
        }

    dev_id = getattr(device_ctx, "device_id", "unknown") or "unknown"
    dev_label = getattr(device_ctx, "device_label", "Unknown") or "Unknown"
    form_factor = getattr(device_ctx, "form_factor", "unknown") or "unknown"
    if dev_id == "unknown":
        badge = "Host: Unknown"
        device_str = f"Unknown ({dev_label})" if dev_label and dev_label.lower() != "unknown" else "Unknown"
    else:
        badge = dev_label
        device_str = f"{dev_label} [{dev_id} · {form_factor}]"

    cpu_name = getattr(device_ctx, "processor_name", "unknown") or "unknown"
    fam = getattr(device_ctx, "processor_family", None)
    fam_id = getattr(fam, "family_id", "unknown") if fam is not None else "unknown"
    fam_name = getattr(fam, "display_name", "Unknown") if fam is not None else "Unknown"
    if cpu_name == "unknown" and fam_id == "unknown":
        cpu_str = "Unknown"
    elif fam_id == "unknown":
        cpu_str = f"{cpu_name} [Family: unknown]"
    elif cpu_name == "unknown":
        cpu_str = f"Unknown CPU [{fam_name}]"
    else:
        cpu_str = f"{cpu_name} [{fam_name}]"

    gpus = tuple(getattr(device_ctx, "gpus", ()) or ())
    mem = getattr(device_ctx, "memory", None)
    if not gpus:
        gpu_str = "Unavailable / Unknown"
    else:
        seen_gpu = set()
        gpu_parts: List[str] = []
        ordered = sorted(
            gpus,
            key=lambda g: (0 if getattr(g, "adapter_type", "") == "discrete" else (1 if getattr(g, "adapter_type", "") == "integrated" else 2)),
        )
        for g in ordered:
            g_name = getattr(g, "name", "") or "Unknown GPU"
            g_type = getattr(g, "adapter_type", "unknown")
            vram = getattr(g, "dedicated_vram_mb", None)
            uma = getattr(g, "configured_uma_mb", None)
            shared = getattr(g, "shared_gpu_memory_mb", None)
            sig = (g_name, g_type, vram, uma, shared)
            if sig in seen_gpu:
                continue
            seen_gpu.add(sig)
            mem_bits: List[str] = []
            if vram is not None:
                mem_bits.append(f"{vram} MB VRAM")
            if uma is not None:
                mem_bits.append(f"{uma} MB UMA")
            if shared is not None:
                mem_bits.append(f"{shared} MB shared")
            if not mem_bits:
                mem_bits.append("GPU memory unknown")
            gpu_parts.append(f"{g_name} ({', '.join(mem_bits)})")
        gpu_str = "; ".join(gpu_parts[:2])
        if len(gpu_parts) > 2:
            gpu_str += f" (+{len(gpu_parts) - 2} more)"

    if mem is None or (mem.physical_ram_mb is None and mem.available_ram_mb is None):
        mem_str = "Unknown"
    else:
        phys = f"{mem.physical_ram_mb} MB" if mem.physical_ram_mb is not None else "total unknown"
        avail = f"{mem.available_ram_mb} MB avail" if mem.available_ram_mb is not None else "available unknown"
        extra_mem: List[str] = []
        if mem.dedicated_vram_mb is not None:
            extra_mem.append(f"VRAM {mem.dedicated_vram_mb} MB")
        if mem.configured_uma_mb is not None:
            extra_mem.append(f"UMA {mem.configured_uma_mb} MB")
        if mem.shared_gpu_memory_mb is not None:
            extra_mem.append(f"Shared GPU {mem.shared_gpu_memory_mb} MB")
        mem_str = f"{phys} ({avail})" + (f" · {' / '.join(extra_mem)}" if extra_mem else "")

    disp = getattr(device_ctx, "display", None)
    if disp is not None and disp.width and disp.height:
        hz = f" @ {disp.refresh_hz} Hz" if disp.refresh_hz is not None else " (refresh unknown)"
        disp_str = f"{disp.width}x{disp.height}{hz}"
    else:
        disp_str = "Unavailable / Unknown"

    bat = getattr(device_ctx, "battery", None)
    if bat is None or bat.present is None:
        bat_str = "Unknown / Unavailable"
    elif bat.present is False:
        pwr = bat.power_source.upper() if bat.power_source and bat.power_source != "unknown" else "power unknown"
        bat_str = f"No battery ({pwr})"
    else:
        b_parts = [f"Present ({bat.power_source})"]
        if bat.charge_percent is not None:
            b_parts.append(f"{bat.charge_percent}%")
        if bat.full_charged_capacity_mwh is not None:
            b_parts.append(f"{bat.full_charged_capacity_mwh} mWh")
        elif bat.design_capacity_mwh is not None:
            b_parts.append(f"{bat.design_capacity_mwh} mWh design")
        if bat.discharge_rate_mw is not None:
            b_parts.append(f"{bat.discharge_rate_mw} mW")
        bat_str = " · ".join(b_parts)

    return {
        "badge": badge,
        "device": device_str,
        "cpu": cpu_str,
        "gpu": gpu_str,
        "memory": mem_str,
        "display": disp_str,
        "battery": bat_str,
    }


def format_g2_g3_g4_report(
    *,
    entry_name: str = "",
    catalog_entry=None,
    inspection=None,
    rec_set=None,
    kb_error: Optional[str] = None,
    opt_error: Optional[str] = None,
    g4_mode: str = "balanced",
) -> str:
    """Format G2 Knowledge Base, G3 Inspection, and G4 RecommendationSet as read-only text."""
    lines: List[str] = []

    # --- G2 Knowledge Base ---
    lines.append("=== G2 KNOWLEDGE BASE & EVIDENCE (READ-ONLY) ===")
    if kb_error:
        lines.append(f"KB Load Warning: {kb_error}")
    if catalog_entry is None:
        lines.append(f"Catalog Entry: Unavailable / not indexed for '{entry_name or 'selected game'}'")
    else:
        versions = ", ".join(getattr(catalog_entry, "known_versions", ()) or ()) or "unknown"
        schemas = ", ".join(getattr(catalog_entry, "supported_schemas", ()) or ()) or "none"
        lines.append(f"Game ID: {catalog_entry.game_id}  |  Title: {catalog_entry.title}")
        lines.append(f"Engine: {catalog_entry.engine}  |  Demand: {catalog_entry.demand_tier}  |  Known Versions: {versions}")
        lines.append(f"Supported Schemas: {schemas}")
        seed = getattr(catalog_entry, "mode_profiles", {}).get(g4_mode)
        if seed is not None and seed.evidence_ids:
            lines.append(f"Mode ({g4_mode}) Seed Evidence IDs: {', '.join(seed.evidence_ids)}")

    # --- G3 Configuration Inspection ---
    lines.append("")
    lines.append("=== G3 CONFIGURATION INSPECTION (READ-ONLY) ===")
    if opt_error:
        lines.append(f"Inspection/Recommendation Error: {opt_error}")
    if inspection is None:
        lines.append("Inspection: Not available")
    else:
        if not inspection.files:
            lines.append("Detected Config Files: None found")
        for f in inspection.files:
            schema_desc = (
                f"{f.schema.name} ({f.schema.filename})"
                if f.schema is not None
                else "unrecognised/unsupported"
            )
            if f.authoritative_schema_id:
                mapping_desc = f"authoritative ({f.authoritative_schema_id})"
            elif f.candidate_schema_id:
                mapping_desc = f"provisional/candidate ({f.candidate_schema_id})"
            else:
                mapping_desc = "unmapped"
            edit_desc = "editable" if f.editable else "read-only"
            lines.append(f"File: {f.path}")
            lines.append(f"  Readable: {'yes' if f.readable else 'no'}  |  Schema: {schema_desc}  |  Mapping: {mapping_desc}  |  {edit_desc}")
            if f.note:
                lines.append(f"  Note: {f.note}")
            if f.values:
                vals = ", ".join(f"{k}={v.display()}" for k, v in sorted(f.values.items()))
                lines.append(f"  Current Values: {vals}")
        for w in getattr(inspection, "warnings", ()):
            lines.append(f"  Warning: {w}")

    # --- G4 Recommendations ---
    lines.append("")
    lines.append(f"=== G4 RECOMMENDATIONS ({g4_mode.upper()} · READ-ONLY) ===")
    if rec_set is None:
        lines.append("Recommendations: Unavailable (no G2 catalog match for this game)")
    else:
        lines.append(f"Objective: {rec_set.mode_objective}")
        hw = rec_set.hardware
        lines.append(f"Target Hardware: {hw.device_label} [{hw.device_id}] | Family: {hw.processor_family_id} | Form: {hw.form_factor}")
        if hw.unknown_factors:
            lines.append(f"Unknown Host Factors: {', '.join(hw.unknown_factors)}")
        for w in rec_set.warnings:
            lines.append(f"Warning: {w}")
        if rec_set.unsupported_settings:
            lines.append(f"Unsupported Settings: {', '.join(rec_set.unsupported_settings)}")
        if rec_set.evidence_decisions:
            lines.append("Evidence Audit:")
            for dec in rec_set.evidence_decisions:
                status = "ACCEPTED" if dec.accepted else "REJECTED"
                lines.append(f"  - [{status}] {dec.evidence_id} ({dec.provenance}, {dec.outcome}) [{dec.gate}]: {dec.reason}")
        if rec_set.recommendations:
            lines.append("Setting Recommendations:")
            for rec in rec_set.recommendations:
                cur = rec.current_value if rec.current_value is not None else "unavailable"
                lines.append(
                    f"  - {rec.canonical_setting}: {cur} -> {rec.recommended_value} "
                    f"[{rec.provenance} | {rec.applicability} | conf={rec.confidence}]"
                )
                if rec.performance_transferability is not None:
                    pt = rec.performance_transferability
                    t_state = "transferable" if pt.transferable else "non-transferable (advisory)"
                    lines.append(f"    Transferability: {t_state} — {pt.reason}")
                if rec.rationale:
                    lines.append(f"    Rationale: {rec.rationale}")
    return "\n".join(lines)


class OptimisationView(tk.Frame):
    """Structured 4-section Optimisation workspace (Profiles, Performance, Graphics, Settings Management)."""

    def __init__(
        self,
        parent: tk.Widget,
        mode_var: tk.StringVar,
        on_mode_change: Callable[[], None],
        on_review: Callable[[], None],
        on_apply: Callable[[], None],
        on_restore: Callable[[], None],
        on_view_source: Callable[[], None],
        on_update_source: Callable[[], None],
        source_name: str = "ROG Ally Life",
        on_back: Optional[Callable[[], None]] = None,
        on_refresh_hardware: Optional[Callable[[], None]] = None,
        compact: bool = False,
        bg: str = SURFACE_BASE,
        **kwargs,
    ) -> None:
        super().__init__(parent, bg=bg, **kwargs)
        self.bg = bg

        # 0. Compact Host Hardware Card (G1 DeviceContext)
        host_card = tk.LabelFrame(
            self, text=" HOST HARDWARE ", font=FONT_BADGE,
            fg="#00D2FF", bg=SURFACE_RAISED, relief="flat", padx=8, pady=3,
        )
        host_card.pack(fill="x", padx=8, pady=(4, 2))
        self._host_values: Dict[str, tk.Label] = {}
        host_grid = tk.Frame(host_card, bg=SURFACE_RAISED)
        host_grid.pack(fill="x")
        if on_refresh_hardware is not None:
            ttk.Button(
                host_grid, text="↻ Refresh", style="Chip.TButton",
                command=on_refresh_hardware,
            ).pack(side="right", anchor="ne", padx=(4, 0))
        host_rows = (
            ("device", "Host"),
            ("cpu", "CPU / Family"),
            ("gpu", "GPU / VRAM"),
            ("memory", "Memory"),
            ("display", "Display"),
            ("battery", "Battery"),
        )
        cols = tk.Frame(host_grid, bg=SURFACE_RAISED)
        cols.pack(side="left", fill="x", expand=True)
        for idx, (h_key, h_title) in enumerate(host_rows):
            if compact:
                parent_row = tk.Frame(cols, bg=SURFACE_RAISED)
                parent_row.pack(fill="x")
            else:
                if idx % 2 == 0:
                    pair_row = tk.Frame(cols, bg=SURFACE_RAISED)
                    pair_row.pack(fill="x")
                parent_row = tk.Frame(pair_row, bg=SURFACE_RAISED)
                parent_row.pack(side="left", fill="x", expand=True, padx=(0, 6 if idx % 2 == 0 else 0))
            tk.Label(
                parent_row, text=f"{h_title}:", font=FONT_TINY,
                fg="#8B949E", bg=SURFACE_RAISED, width=11, anchor="w",
            ).pack(side="left")
            h_val = tk.Label(
                parent_row, text="Unknown", font=FONT_TINY,
                fg="#E6EDF3", bg=SURFACE_RAISED, anchor="w",
            )
            h_val.pack(side="left", fill="x", expand=True)
            self._host_values[h_key] = h_val

        # 1. Game Profiles Header Card
        prof_card = tk.LabelFrame(
            self, text=" 1. GAME PROFILES ", font=FONT_BADGE,
            fg="#58A6FF", bg=SURFACE_RAISED, relief="flat", padx=8, pady=4,
        )
        prof_card.pack(fill="x", padx=8, pady=(4, 3))

        top_row = tk.Frame(prof_card, bg=SURFACE_RAISED)
        top_row.pack(fill="x")
        if on_back is not None:
            ttk.Button(top_row, text="← Library", style="Chip.TButton",
                       command=on_back).pack(side="left", padx=(0, 8))
        self.profile_title = tk.Label(
            top_row, text="Select a game to inspect optimisation",
            font=FONT_CARD, fg="#FFFFFF", bg=SURFACE_RAISED, anchor="w",
        )
        self.profile_title.pack(side="left", fill="x", expand=True)
        self.profile_badge = tk.Label(
            top_row, text="NO PROFILE", font=FONT_BADGE,
            fg="#05080C", bg=COLOR_UNTESTED, padx=6, pady=1,
        )
        self.profile_badge.pack(side="right")

        meta_row = tk.Frame(prof_card, bg=SURFACE_RAISED)
        meta_row.pack(fill="x", pady=(3, 0))
        self.source_label = tk.Label(
            meta_row, text=f"{source_name}: —", font=FONT_TINY,
            fg="#94A3B8", bg=SURFACE_RAISED, anchor="w",
        )
        self.source_label.pack(side="left", fill="x", expand=True)
        mode_host = tk.Frame(prof_card, bg=SURFACE_RAISED) if compact else meta_row
        if compact:
            mode_host.pack(fill="x", pady=(2, 0))
        for label, value in (("Battery", "battery"), ("Balanced", "balanced"), ("Performance", "performance")):
            ttk.Radiobutton(
                mode_host, text=label, value=value, variable=mode_var,
                command=on_mode_change,
            ).pack(side="right" if not compact else "left", padx=3)
        if not compact:
            tk.Label(mode_host, text="Mode:", font=FONT_TINY, fg="#94A3B8", bg=SURFACE_RAISED).pack(side="right", padx=(4, 2))

        self.summary_label = tk.Label(
            prof_card, text="Recommended vs Applied: —", font=FONT_TINY,
            fg="#CBD5E1", bg=SURFACE_RAISED, anchor="w",
        )
        self.summary_label.pack(fill="x", pady=(2, 0))

        # Middle split: 2. Performance + 3. Graphics
        mid = tk.Frame(self, bg=bg)
        mid.pack(fill="x", padx=8, pady=2)

        perf_card = tk.LabelFrame(
            mid, text=" 2. PERFORMANCE (ADVISORY) ", font=FONT_BADGE,
            fg="#FFB300", bg=SURFACE_RAISED, relief="flat", padx=8, pady=3,
        )
        if compact:
            perf_card.pack(fill="x", pady=(0, 3))
        else:
            perf_card.pack(side="left", fill="both", expand=True, padx=(0, 4))
        self._perf_values: Dict[str, tk.Label] = {}
        for key, title in (
            ("tdp", "TDP / Power"),
            ("fps", "FPS Target"),
            ("res", "Resolution"),
            ("upscale", "Upscaling / FG"),
            ("hw", "Hardware Note"),
        ):
            r = tk.Frame(perf_card, bg=SURFACE_RAISED)
            r.pack(fill="x", pady=1)
            tk.Label(r, text=f"{title}:", font=FONT_TINY, fg="#8B949E", bg=SURFACE_RAISED, width=14, anchor="w").pack(side="left")
            val = tk.Label(r, text="—", font=FONT_TINY, fg="#E6EDF3", bg=SURFACE_RAISED, anchor="w")
            val.pack(side="left", fill="x", expand=True)
            self._perf_values[key] = val

        gfx_card = tk.LabelFrame(
            mid, text=" 3. GRAPHICS (VERIFIED VS ADVISORY) ", font=FONT_BADGE,
            fg=COLOR_READY, bg=SURFACE_RAISED, relief="flat", padx=8, pady=3,
        )
        if compact:
            gfx_card.pack(fill="x")
        else:
            gfx_card.pack(side="right", fill="both", expand=True, padx=(4, 0))
        self.gfx_tree = ttk.Treeview(
            gfx_card, columns=("current", "recommended", "safety"),
            show="tree headings", height=3 if compact else 5,
        )
        self.gfx_tree.heading("#0", text="Setting")
        self.gfx_tree.heading("current", text="Current (G3)")
        self.gfx_tree.heading("recommended", text="Recommended")
        self.gfx_tree.heading("safety", text="Evidence / Status")
        self.gfx_tree.column("#0", width=130, anchor="w")
        self.gfx_tree.column("current", width=85, anchor="w")
        self.gfx_tree.column("recommended", width=95, anchor="w")
        self.gfx_tree.column("safety", width=110, anchor="w")
        self.gfx_tree.pack(fill="both", expand=True)

        # 4. Settings Management Card
        mgmt_card = tk.LabelFrame(
            self, text=" 4. SETTINGS MANAGEMENT & ROLLBACK ", font=FONT_BADGE,
            fg="#38BDF8", bg=SURFACE_RAISED, relief="flat", padx=8, pady=4,
        )
        mgmt_card.pack(fill="both", expand=True, padx=8, pady=(2, 4))

        bar = tk.Frame(mgmt_card, bg=SURFACE_RAISED)
        bar.pack(fill="x", pady=(0, 3))
        ttk.Button(bar, text="Inspect & Preview Diff", style="Chip.TButton" if compact else "Slim.TButton", command=on_review).pack(side="left", padx=2)
        self.apply_button = ttk.Button(bar, text="Apply (Read-Only)", style="Accent.TButton", command=on_apply, state="disabled")
        self.apply_button.pack(side="left", padx=2)
        self.restore_button = ttk.Button(bar, text="Restore (Read-Only)", style="Chip.TButton" if compact else "Slim.TButton", command=on_restore, state="disabled")
        self.restore_button.pack(side="left", padx=2)
        bar2 = tk.Frame(mgmt_card, bg=SURFACE_RAISED) if compact else bar
        if compact:
            bar2.pack(fill="x", pady=(0, 3))
        self.view_source_button = ttk.Button(bar2, text="View Source", style="Chip.TButton" if compact else "Slim.TButton", command=on_view_source, state="disabled")
        self.view_source_button.pack(side="left" if compact else "right", padx=2)
        ttk.Button(bar2, text=f"Update {source_name}", style="Chip.TButton" if compact else "Slim.TButton", command=on_update_source).pack(side="left" if compact else "right", padx=2)

        self.settings_text = tk.Text(
            mgmt_card, wrap="word", font=("Consolas", 9), height=6,
            relief="flat", background="#0D131F", foreground="#E6EDF3", insertbackground="#00D2FF",
        )
        self.settings_text.pack(fill="both", expand=True)

    def set_host_context(
        self,
        device_ctx,
        *,
        error: Optional[str] = None,
        detecting: bool = False,
    ) -> None:
        """Update the Host Hardware card from G1 ``DeviceContext``."""
        summary = format_host_hardware_summary(device_ctx, error=error, detecting=detecting)
        for key, lbl in self._host_values.items():
            txt = summary.get(key, "Unknown")
            lbl.configure(text=txt[:90] + ("…" if len(txt) > 90 else ""))

    def render_plan(
        self,
        plan,
        entry_name: str = "",
        *,
        device_ctx=None,
        hardware_error: Optional[str] = None,
        catalog_entry=None,
        inspection=None,
        rec_set=None,
        kb_error: Optional[str] = None,
        opt_error: Optional[str] = None,
        g4_mode: str = "balanced",
    ) -> None:
        """Populate all structured cards read-only from G2/G3/G4 and ``ChangePlan`` without inventing values."""
        title = entry_name or (plan.game_name if plan else "Select a game")
        self.profile_title.configure(text=title)
        self.apply_button.configure(state="disabled")
        if hasattr(self, "restore_button"):
            self.restore_button.configure(state="disabled")

        if rec_set is not None and rec_set.recommendations:
            provs = {r.provenance for r in rec_set.recommendations}
            if "verified" in provs:
                badge_txt, badge_bg = "G4 · VERIFIED", COLOR_READY
            elif "benchmark_backed" in provs:
                badge_txt, badge_bg = "G4 · BENCHMARKED", "#38BDF8"
            elif "community_recommended" in provs:
                badge_txt, badge_bg = "G4 · COMMUNITY", "#5AC8FA"
            else:
                badge_txt, badge_bg = "G4 · ESTIMATED", COLOR_ACTION
            self.profile_badge.configure(text=badge_txt, bg=badge_bg)
            files_n = len(getattr(inspection, "files", ()) or ())
            vers = ", ".join(getattr(catalog_entry, "known_versions", ()) or ()) or "unknown"
            kb_note = f"  |  KB err: {kb_error}" if kb_error else ""
            self.summary_label.configure(
                text=f"Mode: {g4_mode}  |  G2 versions: {vers}  |  G3 files: {files_n}  |  Settings: {len(rec_set.recommendations)}{kb_note}"
            )
            by_rec = {r.canonical_setting.lower(): r.recommended_value for r in rec_set.recommendations}
            if plan is not None and plan.profile is not None:
                for r in plan.profile.recommendations:
                    by_rec.setdefault(r.key.lower(), str(r.value))
            self._perf_values["tdp"].configure(text=by_rec.get("tdp_watts") or by_rec.get("tdp") or "— (not in profile)")
            self._perf_values["fps"].configure(text=by_rec.get("frame_rate_limit") or by_rec.get("fps_target") or "— (not in profile)")
            self._perf_values["res"].configure(
                text=by_rec.get("resolution")
                or (
                    f"{by_rec['resolution_width']}x{by_rec['resolution_height']}"
                    if "resolution_width" in by_rec and "resolution_height" in by_rec
                    else "— (not in profile)"
                )
            )
            self._perf_values["upscale"].configure(text=by_rec.get("upscaling_mode") or by_rec.get("fsr_mode") or "— (not in profile)")
            hw_note = rec_set.warnings[0] if rec_set.warnings else f"Target: {rec_set.hardware.device_label}"
            self._perf_values["hw"].configure(text=hw_note[:64] + ("…" if len(hw_note) > 64 else ""))
            for item in self.gfx_tree.get_children():
                self.gfx_tree.delete(item)
            for rec in rec_set.recommendations:
                cur = rec.current_value if rec.current_value is not None else "unavailable"
                tag = f"{rec.provenance.upper()} · {rec.applicability.upper()}"
                self.gfx_tree.insert("", "end", text=rec.canonical_setting, values=(cur, rec.recommended_value, tag))
            return

        if plan is None or plan.profile is None:
            self.profile_badge.configure(text="NO PROFILE", bg=COLOR_UNTESTED)
            files_n = len(getattr(inspection, "files", ()) or ()) if inspection is not None else 0
            if opt_error or kb_error:
                self.summary_label.configure(text=f"Read-only status: {opt_error or kb_error}")
            elif catalog_entry is not None:
                self.summary_label.configure(
                    text=f"G2: {catalog_entry.title}  |  G3 files: {files_n}  |  No G4/RAL profile"
                )
            else:
                self.summary_label.configure(
                    text=f"G3 files: {files_n}  |  No cached ROG Ally Life or G2 catalog profile found."
                )
            for lbl in self._perf_values.values():
                lbl.configure(text="— (not in profile)")
            for item in self.gfx_tree.get_children():
                self.gfx_tree.delete(item)
            return

        prof = plan.profile
        applicable = plan.applicable()
        already_ok = [c for c in plan.changes if not c.is_change]
        advisory = [c for c in plan.changes if c.safety == "MANUAL"]
        self.profile_badge.configure(
            text=f"{prof.source.upper()} · AVAILABLE",
            bg=COLOR_READY if applicable else "#38BDF8",
        )
        self.summary_label.configure(
            text=(
                f"Source: {prof.source} ({prof.source_date or 'undated'})  |  "
                f"Safe to apply: {len(applicable)}  ·  Already matched: {len(already_ok)}  ·  Advisory: {len(advisory)}"
            )
        )

        by_key = {c.key.lower(): c.recommended for c in plan.changes}
        for rec in prof.recommendations:
            by_key.setdefault(rec.key.lower(), str(rec.value))

        tdp_val = by_key.get("tdp") or by_key.get("tdp_watts") or by_key.get("power_profile") or "— (not in profile)"
        fps_val = by_key.get("frame_rate_limit") or by_key.get("fps_target") or by_key.get("target_fps") or "— (not in profile)"
        res_val = by_key.get("resolution") or (
            f"{by_key['resolution_width']}x{by_key['resolution_height']}"
            if "resolution_width" in by_key and "resolution_height" in by_key
            else "— (not in profile)"
        )
        up_val = by_key.get("upscaling_mode") or by_key.get("fsr_mode") or by_key.get("frame_generation") or "— (not in profile)"
        if host_matches_profile_device(device_ctx, prof.device):
            hw_val = prof.hardware_assumptions or prof.device_notes or f"Host match: {device_ctx.device_label}"
        elif device_ctx is not None and getattr(device_ctx, "device_id", "unknown") != "unknown":
            hw_val = f"Cross-device advisory (host: {device_ctx.device_label}; profile: {prof.device})"
        elif hardware_error:
            hw_val = f"Advisory only (host hardware unavailable; profile: {prof.device})"
        else:
            hw_val = f"Advisory only (host hardware unknown; profile: {prof.device})"

        self._perf_values["tdp"].configure(text=tdp_val)
        self._perf_values["fps"].configure(text=fps_val)
        self._perf_values["res"].configure(text=res_val)
        self._perf_values["upscale"].configure(text=up_val)
        self._perf_values["hw"].configure(text=hw_val[:64] + ("…" if len(hw_val) > 64 else ""))

        for item in self.gfx_tree.get_children():
            self.gfx_tree.delete(item)
        for c in plan.changes:
            tag = "VERIFIED · SAFE" if c.safety == "SAFE" else f"ADVISORY · {c.safety}"
            self.gfx_tree.insert(
                "", "end", text=c.key,
                values=(c.current.display(), str(c.recommended), tag),
            )
