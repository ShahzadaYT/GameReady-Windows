"""5-section left navigation rail matching the TravelReady template."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Sequence

from .theme import FONT_FAMILY, THEME


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    icon: str
    shortcut: str = ""


DEFAULT_NAV_ITEMS: Sequence[NavItem] = (
    NavItem("home", "Home", "⌂", "1"),
    NavItem("library", "Game library", "▦", "2"),
    NavItem("optimisation", "Optimisation", "sliders", "3"),
    NavItem("travel", "Travel prep", "✈", "4"),
    NavItem("settings", "Settings", "⚙", "5"),
)

_ICON_GLYPHS = {
    "⌂": "⌂",
    "▦": "⊞",
    "sliders": "⊶",
    "✈": "✈",
    "⚙": "⚙",
}


class SidebarNav(tk.Frame):
    """Template-styled 5-section navigation rail with bottom THIS DEVICE + Perf/Balanced/Battery card."""

    def __init__(
        self,
        parent: tk.Misc,
        on_select: Callable[[str], None],
        on_mode_change: Optional[Callable[[str], None]] = None,
        items: Sequence[NavItem] = DEFAULT_NAV_ITEMS,
    ) -> None:
        super().__init__(parent, bg=THEME.bg_sidebar, width=244)
        self.pack_propagate(False)
        self._on_select = on_select
        self._on_mode_change = on_mode_change
        self._items = list(items)
        self._active_key = self._items[0].key if self._items else "home"
        self._active_mode = "balanced"
        self._buttons: Dict[str, tk.Button] = {}
        self._indicators: Dict[str, tk.Frame] = {}
        self._mode_pills: Dict[str, tk.Button] = {}

        # Brand header
        brand = tk.Frame(self, bg=THEME.bg_sidebar, padx=16, pady=18)
        brand.pack(fill="x")
        tk.Label(
            brand,
            text="🧳  TravelReady",
            bg=THEME.bg_sidebar,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 12, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            brand,
            text="Handheld prep & optimiser",
            bg=THEME.bg_sidebar,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 8),
            anchor="w",
            padx=24,
        ).pack(fill="x", pady=(1, 0))

        # Nav items
        for item in self._items:
            row = tk.Frame(self, bg=THEME.bg_sidebar)
            row.pack(fill="x", padx=10, pady=3)

            indicator = tk.Frame(row, bg=THEME.bg_sidebar, width=3)
            indicator.pack(side="left", fill="y")
            self._indicators[item.key] = indicator

            glyph = _ICON_GLYPHS.get(item.icon, item.icon)
            btn = tk.Button(
                row,
                text=f"  {glyph}   {item.label}",
                anchor="w",
                relief="flat",
                bd=0,
                padx=12,
                pady=10,
                font=(FONT_FAMILY, 10, "bold"),
                cursor="hand2",
                command=lambda k=item.key: self._select(k),
            )
            btn.pack(side="left", fill="x", expand=True)
            self._buttons[item.key] = btn

        # Spacer
        tk.Frame(self, bg=THEME.bg_sidebar).pack(fill="both", expand=True)

        # Bottom THIS DEVICE card with Perf | Balanced | Battery toggle
        dev_card = tk.Frame(
            self,
            bg=THEME.bg_surface,
            highlightbackground=THEME.border,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        dev_card.pack(fill="x", padx=12, pady=12)

        tk.Label(
            dev_card,
            text="THIS DEVICE",
            bg=THEME.bg_surface,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 7, "bold"),
            anchor="w",
        ).pack(fill="x")
        self.device_label = tk.Label(
            dev_card,
            text="Detecting device...",
            bg=THEME.bg_surface,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 9, "bold"),
            anchor="w",
            wraplength=192,
            justify="left",
        )
        self.device_label.pack(fill="x", pady=(2, 2))
        self.device_sub = tk.Label(
            dev_card,
            text="TDP & battery guidance tailored.",
            bg=THEME.bg_surface,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 8),
            anchor="w",
            wraplength=192,
            justify="left",
        )
        self.device_sub.pack(fill="x", pady=(0, 8))

        mode_bar = tk.Frame(dev_card, bg=THEME.bg_input, padx=2, pady=2)
        mode_bar.pack(fill="x")
        for m_key, m_lbl in (("performance", "Perf"), ("balanced", "Balanced"), ("battery", "Battery")):
            mb = tk.Button(
                mode_bar,
                text=m_lbl,
                relief="flat",
                bd=0,
                padx=4,
                pady=4,
                font=(FONT_FAMILY, 8, "bold"),
                cursor="hand2",
                command=lambda mk=m_key: self._select_mode(mk),
            )
            mb.pack(side="left", fill="x", expand=True)
            self._mode_pills[m_key] = mb

        self.set_active(self._active_key)
        self.set_mode(self._active_mode)

    def _select(self, key: str) -> None:
        self.set_active(key)
        self._on_select(key)

    def _select_mode(self, mode: str) -> None:
        self.set_mode(mode)
        if self._on_mode_change:
            self._on_mode_change(mode)

    def set_mode(self, mode: str) -> None:
        if mode not in self._mode_pills:
            return
        self._active_mode = mode
        for mk, btn in self._mode_pills.items():
            if mk == mode:
                btn.configure(bg=THEME.bg_hover, fg=THEME.text_primary)
            else:
                btn.configure(bg=THEME.bg_input, fg=THEME.text_muted)

    def set_active(self, key: str) -> None:
        self._active_key = key
        for k, btn in self._buttons.items():
            ind = self._indicators[k]
            if k == key:
                btn.configure(
                    bg=THEME.bg_surface_alt,
                    fg=THEME.text_primary,
                    activebackground=THEME.bg_hover,
                    activeforeground=THEME.text_primary,
                )
                ind.configure(bg=THEME.accent)
            else:
                btn.configure(
                    bg=THEME.bg_sidebar,
                    fg=THEME.text_secondary,
                    activebackground=THEME.bg_surface,
                    activeforeground=THEME.text_primary,
                )
                ind.configure(bg=THEME.bg_sidebar)

    def set_device_summary(self, text: str) -> None:
        short = (text or "Unknown Device").split("[")[0].strip()
        self.device_label.configure(text=short)
