"""Modern dark handheld gaming design system matching the TravelReady template."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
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


def apply_modern_ttk_style(root: tk.Misc) -> None:
    """Configure ttk styles for the TravelReady dark template."""
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    p = THEME
    style.configure(".", background=p.bg_root, foreground=p.text_primary, font=(FONT_FAMILY, 10))
    style.configure("TFrame", background=p.bg_root)
    style.configure("Card.TFrame", background=p.bg_surface)
    style.configure("TLabel", background=p.bg_root, foreground=p.text_primary, font=(FONT_FAMILY, 10))
    style.configure("Muted.TLabel", background=p.bg_root, foreground=p.text_secondary, font=(FONT_FAMILY, 9))
    style.configure(
        "TEntry",
        fieldbackground=p.bg_input,
        foreground=p.text_primary,
        insertcolor=p.text_primary,
        bordercolor=p.border,
        lightcolor=p.border,
        darkcolor=p.border,
    )
    style.configure(
        "TCombobox",
        fieldbackground=p.bg_input,
        background=p.bg_surface_alt,
        foreground=p.text_primary,
        arrowcolor=p.text_secondary,
        bordercolor=p.border,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", p.bg_input)],
        foreground=[("readonly", p.text_primary)],
    )
    style.configure(
        "Treeview",
        background=p.bg_surface,
        fieldbackground=p.bg_surface,
        foreground=p.text_primary,
        bordercolor=p.border,
        rowheight=round(34 * max(1.0, root.winfo_fpixels("1i") / 96.0)),
        font=(FONT_FAMILY, 10),
    )
    style.configure(
        "Treeview.Heading",
        background=p.bg_surface,
        foreground=p.text_muted,
        bordercolor=p.border,
        relief="flat",
        font=(FONT_FAMILY, 8, "bold"),
    )
    style.map(
        "Treeview",
        background=[("selected", p.bg_hover)],
        foreground=[("selected", p.text_primary)],
    )
    style.configure(
        "Vertical.TScrollbar",
        background=p.bg_surface_alt,
        troughcolor=p.bg_root,
        bordercolor=p.bg_root,
        arrowcolor=p.text_secondary,
    )
    style.configure(
        "Horizontal.TScrollbar",
        background=p.bg_surface_alt,
        troughcolor=p.bg_root,
        bordercolor=p.bg_root,
        arrowcolor=p.text_secondary,
    )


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


def make_badge(
    parent: tk.Misc,
    text: str,
    *,
    fg: str = THEME.accent,
    bg: str = THEME.info_bg,
) -> tk.Label:
    """Create a compact status pill."""
    return tk.Label(
        parent,
        text=text,
        fg=fg,
        bg=bg,
        font=(FONT_FAMILY, 8, "bold"),
        padx=8,
        pady=3,
    )


def make_button(
    parent: tk.Misc,
    text: str,
    command,
    *,
    variant: str = "secondary",
    width: int = 0,
) -> tk.Button:
    """Create a touch-friendly flat button ('primary' | 'secondary' | 'danger' | 'ghost')."""
    p = THEME
    if variant == "primary":
        bg, fg, active_bg = p.accent, p.accent_fg, "#A8C7FA"
    elif variant == "danger":
        bg, fg, active_bg = p.danger_bg, p.danger, "#3E1C21"
    elif variant == "ghost":
        bg, fg, active_bg = p.bg_surface, p.accent, p.bg_hover
    else:
        bg, fg, active_bg = p.bg_surface_alt, p.text_primary, p.bg_hover

    kw = {
        "text": text,
        "command": command,
        "bg": bg,
        "fg": fg,
        "activebackground": active_bg,
        "activeforeground": fg,
        "disabledforeground": p.text_muted,
        "relief": "flat",
        "bd": 0,
        "padx": 14,
        "pady": 8,
        "font": (FONT_FAMILY, 10, "bold" if variant == "primary" else "normal"),
        "cursor": "hand2",
    }
    if width:
        kw["width"] = width
    return tk.Button(parent, **kw)
