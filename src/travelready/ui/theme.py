"""Modern dark handheld gaming design system matching the TravelReady template."""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    bg_root: str = "#0B0E14"
    bg_sidebar: str = "#0E121A"
    bg_surface: str = "#121722"
    bg_surface_alt: str = "#181F2D"
    bg_hover: str = "#20293B"
    bg_input: str = "#090C11"
    border: str = "#1F2838"
    border_active: str = "#8AB4F8"
    text_primary: str = "#F1F5F9"
    text_secondary: str = "#94A3B8"
    text_muted: str = "#64748B"
    accent: str = "#8AB4F8"
    accent_fg: str = "#0B0E14"
    success: str = "#34D399"
    success_bg: str = "#0F261E"
    warning: str = "#FBBF24"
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
