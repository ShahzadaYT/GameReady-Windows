"""Modern dark handheld gaming design system matching the TravelReady template."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    bg_root: str = "#0d1118"
    bg_sidebar: str = "#10151e"
    bg_surface: str = "#171d29"
    bg_surface_alt: str = "#1d2535"
    bg_hover: str = "#24304a"
    bg_input: str = "#090C11"
    border: str = "#273044"
    border_active: str = "#8AB4F8"
    text_primary: str = "#F1F5F9"
    text_secondary: str = "#94A3B8"
    text_muted: str = "#64748B"
    accent: str = "#8AB4F8"
    accent_fg: str = "#0B0E14"
    success: str = "#6fdca4"
    success_bg: str = "#0F261E"
    warning: str = "#ffc857"
    warning_bg: str = "#2A200E"
    danger: str = "#F87171"
    danger_bg: str = "#2A1519"
    info_bg: str = "#142238"
    purple: str = "#A78BFA"


THEME = Palette()

FONT_FAMILY = "Segoe UI"
FONT_MONO = "Consolas"


def make_card(
    parent: tk.Misc,
    *,
    bg: str = THEME.bg_surface,
    border: str = THEME.border,
    pad: int = 16,
) -> tk.Frame:
    """Create a dark card container with subtle 1px border."""
    return tk.Frame(
        parent,
        bg=bg,
        highlightbackground=border,
        highlightthickness=1,
        padx=pad,
        pady=pad,
    )
