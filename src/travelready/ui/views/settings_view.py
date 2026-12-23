"""Settings view: hardware, launchers, optimisation sources, backups, appearance."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, Optional, Sequence

from ..theme import FONT_FAMILY, THEME, make_button, make_card

ALL_DISCOVERY_SOURCES = (
    ("rogallylife", "ROG Ally Life (Local Cache + Live)"),
    ("deckverified", "Deck Verified / DeckSettings"),
    ("steamdeckhq", "Steam Deck HQ"),
    ("pcgamingwiki", "PCGamingWiki"),
    ("steam_community", "Steam Community & Store"),
    ("github_community", "GitHub Community Repos"),
)


class SettingsView(tk.Frame):
    """Unified Settings workspace replacing scattered modal dialogs."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_save_sources: Callable[[Sequence[str]], None],
        on_clear_cache: Callable[[], None],
        on_restore_backup: Callable[[str], None],
        on_open_doctor: Callable[[], None],
        on_open_classification: Callable[[], None],
        on_open_settings: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent, bg=THEME.bg_root)
        self._on_save_sources = on_save_sources
        self._on_restore_backup = on_restore_backup
        self._source_vars: Dict[str, tk.BooleanVar] = {}

        header = tk.Frame(self, bg=THEME.bg_root, padx=24, pady=20)
        header.pack(fill="x")
        tk.Label(
            header,
            text="Settings",
            bg=THEME.bg_root,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 20, "bold"),
        ).pack(side="left")

        btns = tk.Frame(header, bg=THEME.bg_root)
        btns.pack(side="right")
        make_button(btns, "Run Doctor", on_open_doctor, variant="secondary").pack(side="left", padx=(0, 8))
        make_button(btns, "Classification & Exclusions", on_open_classification, variant="secondary").pack(side="left")
        if on_open_settings:
            make_button(btns, "Device & Sync", on_open_settings, variant="secondary").pack(side="left", padx=(8, 0))

        grid = tk.Frame(self, bg=THEME.bg_root, padx=24)
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)
        grid.rowconfigure(1, weight=1)

        # Card 1: Optimisation Sources
        src_card = make_card(grid, pad=14)
        src_card.grid(row=0, column=0, sticky="nsew", padx=(0, 12), pady=(0, 12))
        tk.Label(
            src_card,
            text="OPTIMISATION DISCOVERY SOURCES",
            bg=THEME.bg_surface,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 9, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        for sid, label in ALL_DISCOVERY_SOURCES:
            var = tk.BooleanVar(value=True)
            self._source_vars[sid] = var
            cb = tk.Checkbutton(
                src_card,
                text=label,
                variable=var,
                bg=THEME.bg_surface,
                fg=THEME.text_primary,
                selectcolor=THEME.bg_input,
                activebackground=THEME.bg_surface,
                activeforeground=THEME.text_primary,
                font=(FONT_FAMILY, 10),
                anchor="w",
                command=self._emit_sources,
            )
            cb.pack(fill="x", pady=2)

        make_button(src_card, "Clear Discovery Cache", on_clear_cache, variant="secondary").pack(
            anchor="w", pady=(10, 0)
        )

        # Card 2: Hardware & Launchers Summary
        hw_card = make_card(grid, pad=14)
        hw_card.grid(row=0, column=1, sticky="nsew", pady=(0, 12))
        tk.Label(
            hw_card,
            text="DEVICE & LAUNCHER INTEGRATIONS",
            bg=THEME.bg_surface,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 9, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
        self.sys_info_label = tk.Label(
            hw_card,
            text="Loading hardware & launcher status...",
            bg=THEME.bg_surface,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 9),
            justify="left",
            anchor="nw",
            wraplength=420,
        )
        self.sys_info_label.pack(fill="both", expand=True)

        # Card 3: Backup & Rollback Manager (full width)
        bak_card = make_card(grid, pad=14)
        bak_card.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(0, 20))
        bak_hdr = tk.Frame(bak_card, bg=THEME.bg_surface)
        bak_hdr.pack(fill="x", pady=(0, 8))
        tk.Label(
            bak_hdr,
            text="BACKUP & ROLLBACK HISTORY",
            bg=THEME.bg_surface,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 9, "bold"),
        ).pack(side="left")
        make_button(
            bak_hdr,
            "Restore Selected Backup",
            self._restore_selected,
            variant="danger",
        ).pack(side="right")

        cols = ("game", "created", "original_path")
        self.backup_tree = ttk.Treeview(bak_card, columns=cols, show="headings", height=6)
        self.backup_tree.heading("game", text="Game")
        self.backup_tree.heading("created", text="Created")
        self.backup_tree.heading("original_path", text="Config File")
        self.backup_tree.column("game", width=180)
        self.backup_tree.column("created", width=170)
        self.backup_tree.column("original_path", width=440)
        self.backup_tree.pack(fill="both", expand=True)

    def _emit_sources(self) -> None:
        enabled = [sid for sid, var in self._source_vars.items() if var.get()]
        self._on_save_sources(enabled)

    def _restore_selected(self) -> None:
        sel = self.backup_tree.selection()
        if sel:
            self._on_restore_backup(sel[0])

    def set_enabled_sources(self, enabled: Sequence[str]) -> None:
        allowed = set(enabled)
        for sid, var in self._source_vars.items():
            var.set(sid in allowed)

    def update_system_info(self, text: str) -> None:
        self.sys_info_label.configure(text=text)

    def update_backups(self, backups: Sequence[tuple]) -> None:
        for iid in self.backup_tree.get_children():
            self.backup_tree.delete(iid)
        for bid, game, created, orig_path in backups:
            self.backup_tree.insert("", "end", iid=bid, values=(game, created, orig_path))
