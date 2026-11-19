"""Game Library view matching Template 2: filter pills, Cards/Table, right inspector."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, Optional, Sequence

from ...vault_widgets import GameCard, GameCardGrid
from ..theme import FONT_FAMILY, THEME, make_button, make_card

LAUNCHER_FILTERS = ("All", "Steam", "Epic", "GOG", "Xbox", "EA", "Ubisoft", "Battle.net", "Other")
READINESS_FILTERS = ("All", "Ready", "Attention", "Untested")
SORT_OPTIONS = ("Name (A-Z)", "Readiness", "Launcher")


class LibraryView(tk.Frame):
    """Template-styled Game Library with Cards/Table toggle and right-hand Inspector."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_select_game: Callable[[str], None],
        on_optimise_game: Callable[[str], None],
        on_test_game: Callable[[str], None],
        on_filter_changed: Callable[[], None],
        on_scan: Callable[[], None],
        on_test_selected: Optional[Callable[[], None]] = None,
        on_select_all: Optional[Callable[[], None]] = None,
        on_select_none: Optional[Callable[[], None]] = None,
        on_select_not_ready: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent, bg=THEME.bg_root)
        self._on_select_game = on_select_game
        self._on_optimise_game = on_optimise_game
        self._on_test_game = on_test_game
        self._on_filter_changed = on_filter_changed
        self._active_launcher = "All"
        self._active_readiness = "All"
        self._view_mode = "cards"
        self._launcher_buttons: Dict[str, tk.Button] = {}
        self._readiness_buttons: Dict[str, tk.Button] = {}
        self._selected_key: Optional[str] = None
        self._updating_tree: bool = False
        self._cards_by_key: Dict[str, GameCard] = {}

        # Main 2-column split: Left (Library Grid/Table), Right (Inspector Panel)
        root_split = tk.Frame(self, bg=THEME.bg_root, padx=24, pady=18)
        root_split.pack(fill="both", expand=True)
        root_split.columnconfigure(0, weight=3)
        root_split.columnconfigure(1, weight=1, minsize=290)
        root_split.rowconfigure(0, weight=1)

        left_pane = tk.Frame(root_split, bg=THEME.bg_root)
        left_pane.grid(row=0, column=0, sticky="nsew", padx=(0, 16))

        # Top header: Title + Search + Cards|Table + Sort
        top = tk.Frame(left_pane, bg=THEME.bg_root)
        top.pack(fill="x", pady=(0, 12))
        tk.Label(
            top,
            text="Game library",
            bg=THEME.bg_root,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 20, "bold"),
        ).pack(side="left")

        right_bar = tk.Frame(top, bg=THEME.bg_root)
        right_bar.pack(side="right")

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._on_filter_changed())
        search_entry = tk.Entry(
            right_bar,
            textvariable=self.search_var,
            bg=THEME.bg_surface,
            fg=THEME.text_primary,
            insertbackground=THEME.text_primary,
            relief="flat",
            highlightbackground=THEME.border,
            highlightthickness=1,
            width=20,
            font=(FONT_FAMILY, 10),
        )
        search_entry.pack(side="left", ipady=5, padx=(0, 8))

        self.sort_var = tk.StringVar(value=SORT_OPTIONS[0])
        sort_box = ttk.Combobox(
            right_bar,
            textvariable=self.sort_var,
            values=SORT_OPTIONS,
            state="readonly",
            width=12,
        )
        sort_box.pack(side="left", padx=(0, 8))
        sort_box.bind("<<ComboboxSelected>>", lambda _e: self._on_filter_changed())

        self.view_toggle_btn = make_button(
            right_bar,
            "Cards | Table",
            self.toggle_view_mode,
            variant="secondary",
        )
        self.view_toggle_btn.pack(side="left")

        # Filter pills
        pills_bar = tk.Frame(left_pane, bg=THEME.bg_root)
        pills_bar.pack(fill="x", pady=(0, 10))
        for name in LAUNCHER_FILTERS:
            btn = tk.Button(
                pills_bar,
                text=name,
                relief="flat",
                bd=0,
                padx=10,
                pady=4,
                font=(FONT_FAMILY, 9, "bold"),
                cursor="hand2",
                command=lambda n=name: self.set_launcher_filter(n),
            )
            btn.pack(side="left", padx=(0, 5))
            self._launcher_buttons[name] = btn

        r_bar = tk.Frame(left_pane, bg=THEME.bg_root)
        r_bar.pack(fill="x", pady=(0, 10))
        for r_name in READINESS_FILTERS:
            r_btn = tk.Button(
                r_bar,
                text=r_name,
                relief="flat",
                bd=0,
                padx=10,
                pady=4,
                font=(FONT_FAMILY, 8, "bold"),
                cursor="hand2",
                command=lambda n=r_name: self.set_readiness_filter(n),
            )
            r_btn.pack(side="left", padx=(0, 6))
            self._readiness_buttons[r_name] = r_btn
        self._style_launcher_pills()

        # Cards / Table stack
        self.content = tk.Frame(left_pane, bg=THEME.bg_root)
        self.content.pack(fill="both", expand=True)

        self.card_grid = GameCardGrid(
            self.content,
            on_select=self._handle_card_select,
            on_action=self._handle_card_activate,
            bg=THEME.bg_root,
        )
        self.card_grid.pack(fill="both", expand=True)

        self.table_frame = tk.Frame(self.content, bg=THEME.bg_root)
        cols = ("name", "launcher", "readiness", "optimisation")
        self.tree = ttk.Treeview(self.table_frame, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("name", text="Game")
        self.tree.heading("launcher", text="Launcher")
        self.tree.heading("readiness", text="Travel Readiness")
        self.tree.heading("optimisation", text="Optimisation")
        self.tree.column("name", width=260, minwidth=150)
        self.tree.column("launcher", width=95, minwidth=70)
        self.tree.column("readiness", width=130, minwidth=100)
        self.tree.column("optimisation", width=160, minwidth=110)
        vsb = ttk.Scrollbar(self.table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._handle_tree_select)
        self.tree.bind("<Double-1>", lambda _e: self._selected_key and self._on_optimise_game(self._selected_key))

        # Bottom selection strip (Template 2: 1 of 24 selected | All | None | Not ready | Test selected)
        sel_bar = make_card(left_pane, pad=10)
        sel_bar.pack(fill="x", pady=(10, 0))
        self.selection_label = tk.Label(
            sel_bar,
            text="0 games shown",
            bg=THEME.bg_surface,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 9),
        )
        self.selection_label.pack(side="left")

        make_button(
            sel_bar,
            "Test selected",
            on_test_selected or (lambda: self._selected_key and self._on_test_game(self._selected_key)),
            variant="secondary",
        ).pack(side="right")
        if on_select_not_ready is not None:
            make_button(sel_bar, "Not ready", on_select_not_ready, variant="ghost").pack(side="right", padx=(0, 4))
        if on_select_none is not None:
            make_button(sel_bar, "None", on_select_none, variant="ghost").pack(side="right", padx=(0, 4))
        if on_select_all is not None:
            make_button(sel_bar, "All", on_select_all, variant="ghost").pack(side="right", padx=(0, 4))

        # Right Inspector Card (Template 2)
        inspector = make_card(root_split, pad=18)
        inspector.grid(row=0, column=1, sticky="nsew")
        self.insp_kicker = tk.Label(
            inspector,
            text="SELECT A GAME",
            bg=THEME.bg_surface,
            fg=THEME.warning,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        )
        self.insp_kicker.pack(fill="x")
        self.insp_title = tk.Label(
            inspector,
            text="No game selected",
            bg=THEME.bg_surface,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 16, "bold"),
            anchor="w",
            wraplength=260,
            justify="left",
        )
        self.insp_title.pack(fill="x", pady=(4, 12))

        self.insp_status_banner = tk.Label(
            inspector,
            text="Choose a game card to inspect readiness & settings",
            bg=THEME.bg_surface_alt,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 9, "bold"),
            padx=12,
            pady=10,
            anchor="w",
            wraplength=250,
            justify="left",
        )
        self.insp_status_banner.pack(fill="x", pady=(0, 14))

        self.insp_meta_lbl = tk.Label(
            inspector,
            text="",
            bg=THEME.bg_surface,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 9),
            anchor="nw",
            justify="left",
            wraplength=260,
        )
        self.insp_meta_lbl.pack(fill="x", pady=(0, 14))

        tk.Frame(inspector, bg=THEME.border, height=1).pack(fill="x", pady=(0, 12))
        tk.Label(
            inspector,
            text="OPTIMISATION SUMMARY",
            bg=THEME.bg_surface,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).pack(fill="x")
        self.insp_opt_lbl = tk.Label(
            inspector,
            text="Click 'Review settings' to discover multi-source profiles and apply safe changes.",
            bg=THEME.bg_surface,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 9),
            anchor="nw",
            justify="left",
            wraplength=260,
        )
        self.insp_opt_lbl.pack(fill="both", expand=True, pady=(6, 14))

        self.optimise_btn = make_button(
            inspector,
            "Review settings",
            lambda: self._selected_key and self._on_optimise_game(self._selected_key),
            variant="primary",
        )
        self.optimise_btn.pack(fill="x", pady=(0, 8))
        self.test_btn = make_button(
            inspector,
            "▶  Run smoke test (15 s)",
            lambda: self._selected_key and self._on_test_game(self._selected_key),
            variant="secondary",
        )
        self.test_btn.pack(fill="x")

    def _style_launcher_pills(self) -> None:
        for name, btn in self._launcher_buttons.items():
            if name == self._active_launcher:
                btn.configure(bg=THEME.bg_surface_alt, fg=THEME.text_primary, highlightbackground=THEME.accent, highlightthickness=1)
            else:
                btn.configure(bg=THEME.bg_surface, fg=THEME.text_secondary, highlightthickness=0)
        for name, btn in self._readiness_buttons.items():
            if name == self._active_readiness:
                btn.configure(bg=THEME.info_bg, fg=THEME.accent)
            else:
                btn.configure(bg=THEME.bg_surface, fg=THEME.text_muted)

    def set_launcher_filter(self, name: str) -> None:
        self._active_launcher = name
        self._style_launcher_pills()
        self._on_filter_changed()

    def set_readiness_filter(self, name: str) -> None:
        self._active_readiness = name
        self._style_launcher_pills()
        self._on_filter_changed()

    @property
    def active_launcher(self) -> str:
        return self._active_launcher

    @property
    def active_readiness(self) -> str:
        return self._active_readiness

    def set_launcher_counts(self, counts: Dict[str, int]) -> None:
        for name, btn in self._launcher_buttons.items():
            c = counts.get(name, 0)
            btn.configure(text=f"{name} {c}" if c or name == "All" else name)

    def toggle_view_mode(self) -> None:
        if self._view_mode == "cards":
            self._view_mode = "table"
            self.card_grid.pack_forget()
            self.table_frame.pack(fill="both", expand=True)
        else:
            self._view_mode = "cards"
            self.table_frame.pack_forget()
            self.card_grid.pack(fill="both", expand=True)

    def _handle_card_select(self, key: str) -> None:
        self._selected_key = key
        self._update_inspector(key)
        self._on_select_game(key)

    def _handle_card_activate(self, key: str) -> None:
        self._selected_key = key
        self._on_optimise_game(key)

    def _handle_tree_select(self, _event=None) -> None:
        if self._updating_tree:
            return
        sel = self.tree.selection()
        if sel and sel[0] != self._selected_key:
            self._selected_key = sel[0]
            self._update_inspector(sel[0])
            self._on_select_game(sel[0])

    def _update_inspector(self, key: Optional[str]) -> None:
        c = self._cards_by_key.get(key) if key else None
        if c is None:
            return
        self.insp_kicker.configure(text=c.launcher.upper())
        self.insp_title.configure(text=c.title)
        if c.readiness in ("READY", "READY_WITH_WARNINGS"):
            self.insp_status_banner.configure(
                text=f"✓  Ready for offline travel",
                bg=THEME.success_bg,
                fg=THEME.success,
            )
        elif c.readiness in ("ACTION_REQUIRED", "NOT_READY"):
            self.insp_status_banner.configure(
                text=f"▲  {c.readiness.replace('_', ' ').title()}",
                bg=THEME.danger_bg,
                fg=THEME.danger,
            )
        else:
            self.insp_status_banner.configure(
                text=f"◌  {c.readiness.replace('_', ' ').title()}",
                bg=THEME.bg_surface_alt,
                fg=THEME.text_secondary,
            )
        self.insp_meta_lbl.configure(
            text=f"Verification:   {c.verify_label}\nTested:   {'Yes' if c.tested else 'Not yet'}"
        )
        self.insp_opt_lbl.configure(
            text=c.profile_hint or "Multi-source discovery ready. Click Review settings to inspect Battery, Balanced & Performance profiles."
        )

    def set_games(
        self,
        cards: Sequence[GameCard],
        selected_key: Optional[str] = None,
    ) -> None:
        self._selected_key = selected_key
        self._cards_by_key = {c.key: c for c in cards}
        self.card_grid.set_games(cards, selected_key=selected_key)

        self._updating_tree = True
        try:
            for item in self.tree.get_children():
                self.tree.delete(item)
            for c in cards:
                self.tree.insert(
                    "",
                    "end",
                    iid=c.key,
                    values=(c.title, c.launcher.title(), c.readiness, c.profile_hint or "Ready to discover"),
                )
                if c.key == selected_key:
                    self.tree.selection_set(c.key)
        finally:
            self._updating_tree = False

        if selected_key and selected_key in self._cards_by_key:
            self._update_inspector(selected_key)
            matched = self._cards_by_key[selected_key]
            self.selection_label.configure(
                text=f"Selected: {matched.title} · {len(cards)} shown",
                fg=THEME.text_primary,
            )
        else:
            self.selection_label.configure(
                text=f"{len(cards)} game(s) shown",
                fg=THEME.text_secondary,
            )
