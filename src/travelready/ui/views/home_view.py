"""Home / Trip Readiness view matching the TravelReady template."""

from __future__ import annotations

import tkinter as tk
from dataclasses import replace
from typing import Callable, Dict, Optional, Sequence, Tuple

from ...vault_widgets import ReadinessRingMeter
from ..theme import THEME as BASE, make_button, make_card

# Home only: "departure board" look (ink navy, signage yellow, condensed type).
THEME = replace(
    BASE, bg_root="#0A1020", bg_surface="#121B30", bg_surface_alt="#1C2845",
    border="#263556", text_primary="#F6F3E8", text_secondary="#B4BDD3",
    text_muted="#8793AE", accent="#FFD23F",
)
FONT_FAMILY = "Bahnschrift"
FONT_DISPLAY = "Bahnschrift SemiBold Condensed"


class HomeView(tk.Frame):
    """Trip readiness overview: KPI row, Before You Leave queue, Launchers & Last Check."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_scan: Callable[[], None],
        on_prepare_travel: Callable[[], None],
        on_open_library: Callable[[Optional[str]], None],
        on_open_game: Callable[[str], None],
        on_test_game: Optional[Callable[[str], None]] = None,
        on_sync_all_sources: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent, bg=THEME.bg_root)
        self._on_open_game = on_open_game
        self._on_test_game = on_test_game or on_open_game

        # Header
        header = tk.Frame(self, bg=THEME.bg_root, padx=26, pady=18)
        header.pack(fill="x")
        actions = tk.Frame(header, bg=THEME.bg_root)
        actions.pack(side="right", anchor="n")
        title_col = tk.Frame(header, bg=THEME.bg_root)
        title_col.pack(side="left", fill="x", expand=True)
        self.trip_kicker = tk.Label(
            title_col,
            text="TRIP READINESS · 0 GAMES",
            bg=THEME.bg_root,
            fg=THEME.accent,
            font=(FONT_FAMILY, 9, "bold"),
            anchor="w",
        )
        self.trip_kicker.pack(fill="x")
        self.hero_headline = tk.Label(
            title_col,
            text="Get ready to go offline",
            bg=THEME.bg_root,
            fg=THEME.text_primary,
            font=(FONT_DISPLAY, 24),
            anchor="w",
        )
        self.hero_headline.pack(fill="x", pady=(2, 0))

        if on_sync_all_sources is not None:
            self.sync_all_btn = make_button(
                actions, "Sync sources", on_sync_all_sources, variant="secondary"
            )
            self.sync_all_btn.pack(side="left", padx=(0, 8))
        make_button(actions, "↻ Re-scan", on_scan, variant="secondary").pack(side="left", padx=(0, 8))
        make_button(actions, "✈ Prepare for Travel", on_prepare_travel, variant="primary").pack(side="left")
        for btn in actions.winfo_children():
            primary = btn.cget("text").endswith("Travel")
            btn.configure(
                bg=THEME.accent if primary else THEME.bg_surface_alt,
                fg=THEME.bg_root if primary else THEME.text_primary,
                activebackground="#FFE17A" if primary else THEME.border,
                activeforeground=THEME.bg_root if primary else THEME.text_primary,
                font=(FONT_FAMILY, 10, "bold"),
            )

        kpi_labels = []

        def _reflow(event):
            narrow = event.width < 1000
            actions.pack_forget()
            title_col.pack_forget()
            if narrow:
                title_col.pack(side="top", fill="x")
                actions.pack(side="top", anchor="w", pady=(8, 0))
            else:
                actions.pack(side="right", anchor="n")
                title_col.pack(side="left", fill="x", expand=True)
            self.readiness_sub.configure(wraplength=150 if narrow else 220)
            for label in kpi_labels:
                label.configure(font=(FONT_FAMILY, 7 if narrow else 9))

        header.bind("<Configure>", _reflow)

        # KPI Row (Ring Card + 5 Stat Cards)
        kpi_row = tk.Frame(self, bg=THEME.bg_root, padx=26)
        kpi_row.pack(fill="x", pady=(0, 14))
        kpi_row.columnconfigure(0, weight=3)
        for col in range(1, 6):
            kpi_row.columnconfigure(col, weight=1)

        ring_card = make_card(kpi_row, bg=THEME.bg_surface, border=THEME.border, pad=10)
        ring_card.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        ring_inner = tk.Frame(ring_card, bg=THEME.bg_surface)
        ring_inner.pack(fill="both", expand=True)
        self.ring = ReadinessRingMeter(ring_inner, size=92, bg=THEME.bg_surface)
        self.ring.pack(side="left", padx=(0, 14))
        ring_txt = tk.Frame(ring_inner, bg=THEME.bg_surface)
        ring_txt.pack(side="left", fill="both", expand=True)
        self.readiness_headline = tk.Label(
            ring_txt,
            text="0 of 0",
            bg=THEME.bg_surface,
            fg=THEME.text_primary,
            font=(FONT_DISPLAY, 22),
            anchor="w",
        )
        self.readiness_headline.pack(fill="x", pady=(6, 2))
        self.readiness_sub = tk.Label(
            ring_txt,
            text="Scan your library to verify offline readiness.",
            bg=THEME.bg_surface,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 9),
            anchor="w",
            wraplength=220,
            justify="left",
        )
        self.readiness_sub.pack(fill="x")

        self._kpi_vals: Dict[str, tk.Label] = {}
        kpi_defs = (
            ("ready", "READY", THEME.success),
            ("warn", "WARNINGS", THEME.warning),
            ("attn", "ACTION", THEME.danger),
            ("unk", "UNKNOWN", THEME.text_muted),
            ("blk", "BLOCKED", THEME.purple),
        )
        for idx, (k, lbl, colour) in enumerate(kpi_defs, start=1):
            col = tk.Frame(kpi_row, bg=THEME.bg_root)
            col.grid(row=0, column=idx, sticky="nsew", padx=(0, 10 if idx < 5 else 0))
            tk.Frame(col, bg=colour, height=4).pack(fill="x")
            name = tk.Label(col, text=lbl, bg=THEME.bg_root, fg=THEME.text_secondary,
                            font=(FONT_FAMILY, 9), anchor="w")
            name.pack(fill="x", pady=(6, 0))
            kpi_labels.append(name)
            val_lbl = tk.Label(col, text="0", bg=THEME.bg_root,
                               fg=colour if k == "attn" else THEME.text_primary,
                               font=(FONT_DISPLAY, 34), anchor="w")
            val_lbl.pack(fill="x")
            self._kpi_vals[k] = val_lbl

        # Bottom shortcut hint bar with crisp keycap pills
        hint_bar = tk.Frame(self, bg=THEME.bg_root, padx=26, pady=8)
        hint_bar.pack(fill="x", side="bottom")
        for key_txt, lbl_txt in (
            ("Enter", "Test"),
            ("Ctrl P", "Prepare"),
            ("/", "Search"),
            ("T", "Cards / table"),
            ("LB/RB", "Switch tabs"),
        ):
            tk.Label(
                hint_bar,
                text=key_txt,
                bg=THEME.bg_surface_alt,
                fg=THEME.text_primary,
                font=(FONT_FAMILY, 8, "bold"),
                padx=6,
                pady=2,
            ).pack(side="left", padx=(0, 4))
            tk.Label(
                hint_bar,
                text=lbl_txt,
                bg=THEME.bg_root,
                fg=THEME.text_muted,
                font=(FONT_FAMILY, 8),
            ).pack(side="left", padx=(0, 12))

        self.cache_hint_lbl = tk.Label(
            hint_bar,
            text="Multi-source cache ready",
            bg=THEME.bg_root,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 8),
        )
        self.cache_hint_lbl.pack(side="right")

        # Lower split: Left (Before you leave), Right (Launchers + Last full check)
        body = tk.Frame(self, bg=THEME.bg_root, padx=26)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        # Before you leave
        byl_card = make_card(body, bg=THEME.bg_surface, border=THEME.border, pad=14)
        byl_card.grid(row=0, column=0, sticky="nsew", padx=(0, 14), pady=(0, 10))
        byl_hdr = tk.Frame(byl_card, bg=THEME.bg_surface)
        byl_hdr.pack(fill="x", pady=(0, 10))
        tk.Label(
            byl_hdr,
            text="Before you leave",
            bg=THEME.bg_surface,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 12, "bold"),
        ).pack(side="left")
        make_button(
            byl_hdr,
            "Open in library →",
            lambda: on_open_library("ATTENTION"),
            variant="ghost",
        ).pack(side="right")
        byl_hdr.winfo_children()[-1].configure(bg=THEME.bg_surface, fg=THEME.accent, activebackground=THEME.bg_surface_alt)

        self.attn_list_frame = tk.Frame(byl_card, bg=THEME.bg_surface)
        self.attn_list_frame.pack(fill="both", expand=True)

        # Right column: Launchers + Last full check / Device summary
        right_col = tk.Frame(body, bg=THEME.bg_root)
        right_col.grid(row=0, column=1, sticky="nsew", pady=(0, 10))
        right_col.rowconfigure(0, weight=2)
        right_col.rowconfigure(1, weight=1)
        right_col.columnconfigure(0, weight=1)

        launch_card = make_card(right_col, bg=THEME.bg_surface, border=THEME.border, pad=12)
        launch_card.grid(row=0, column=0, sticky="nsew", pady=(0, 12))
        tk.Label(
            launch_card,
            text="Launchers",
            bg=THEME.bg_surface,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 12, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
        self.launchers_frame = tk.Frame(launch_card, bg=THEME.bg_surface)
        self.launchers_frame.pack(fill="both", expand=True)

        meta_card = make_card(right_col, bg=THEME.bg_surface, border=THEME.border, pad=12)
        meta_card.grid(row=1, column=0, sticky="nsew")
        tk.Label(
            meta_card,
            text="LAST FULL CHECK",
            bg=THEME.bg_surface,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).pack(fill="x")
        self.device_title = tk.Label(
            meta_card,
            text="Ready to check",
            bg=THEME.bg_surface,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 13, "bold"),
            anchor="w",
            wraplength=320,
            justify="left",
        )
        self.device_title.pack(fill="x", pady=(6, 4))
        self.device_details = tk.Label(
            meta_card,
            text="Passes go stale after 7 days.",
            bg=THEME.bg_surface,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 9),
            anchor="w",
            wraplength=320,
            justify="left",
        )
        self.device_details.pack(fill="x")

        # Keep activity_list accessible (compat for _log)
        self.activity_list = tk.Listbox(meta_card, height=2, bg=THEME.bg_surface, fg=THEME.text_muted, bd=0, highlightthickness=0)

    def update_summary(
        self,
        *,
        total: int,
        ready: int,
        attention: int,
        untested: int,
        attention_games: Sequence[Tuple[str, str, str]],
        device_title: str,
        device_details: str,
        device_note: str = "",
        warnings: int = 0,
        blocked: int = 0,
        launcher_counts: Optional[Dict[str, int]] = None,
    ) -> None:
        self.trip_kicker.configure(text=f"TRIP READINESS · {total} GAMES")
        pct = int(round((ready / total) * 100)) if total else 0
        self.ring.render(pct, ready, total)

        if total == 0:
            self.hero_headline.configure(text="Scan your library to begin")
            self.readiness_headline.configure(text="0 of 0")
            self.readiness_sub.configure(text="Click Re-scan to discover installed games.")
        elif attention == 0 and untested == 0:
            self.hero_headline.configure(text="Ready to go offline")
            self.readiness_headline.configure(text=f"{ready} of {total}")
            self.readiness_sub.configure(text="All discovered games are verified for offline travel.")
        else:
            self.hero_headline.configure(text="Almost ready to go offline" if ready > 0 else "Get ready to go offline")
            self.readiness_headline.configure(text=f"{ready} of {total}")
            self.readiness_sub.configure(
                text=f"games launch offline. {attention + untested} need you before you leave."
            )

        self._kpi_vals["ready"].configure(text=str(ready))
        self._kpi_vals["warn"].configure(text=str(warnings))
        self._kpi_vals["attn"].configure(text=str(attention))
        self._kpi_vals["unk"].configure(text=str(untested))
        self._kpi_vals["blk"].configure(text=str(blocked))

        self.device_title.configure(text="Not run yet" if ready == 0 else f"{ready} verified")
        self.device_details.configure(text="Passes go stale after 7 days.")

        # Before you leave rows
        for w in self.attn_list_frame.winfo_children():
            w.destroy()
        if not attention_games:
            tk.Label(
                self.attn_list_frame,
                text="Everything looks good — no games currently flagged.",
                bg=THEME.bg_surface,
                fg=THEME.text_secondary,
                font=(FONT_FAMILY, 10),
                anchor="w",
            ).pack(fill="x", pady=12)
        else:
            for item in attention_games[:3]:
                key, name, reason = item[0], item[1], item[2]
                launcher_tag = item[3] if len(item) > 3 else ""
                row = tk.Frame(self.attn_list_frame, bg=THEME.bg_surface, pady=6)
                row.pack(fill="x")
                tk.Label(row, text="▲", bg=THEME.bg_surface, fg=THEME.danger, font=(FONT_FAMILY, 10)).pack(
                    side="left", padx=(0, 10)
                )
                info = tk.Frame(row, bg=THEME.bg_surface)
                info.pack(side="left", fill="x", expand=True)
                tk.Label(
                    info,
                    text=name,
                    bg=THEME.bg_surface,
                    fg=THEME.text_primary,
                    font=(FONT_FAMILY, 10, "bold"),
                    anchor="w",
                ).pack(fill="x")
                tk.Label(
                    info,
                    text=reason,
                    bg=THEME.bg_surface,
                    fg=THEME.text_secondary,
                    font=(FONT_FAMILY, 9),
                    anchor="w",
                ).pack(fill="x")
                make_button(
                    row,
                    "Test",
                    lambda k=key: self._on_test_game(k),
                    variant="secondary",
                ).pack(side="right")
                row.winfo_children()[-1].configure(
                    bg=THEME.bg_surface_alt, fg=THEME.accent, activebackground=THEME.border,
                    activeforeground=THEME.accent,
                )
                if launcher_tag:
                    tk.Label(
                        row,
                        text=launcher_tag.upper(),
                        bg=THEME.bg_surface,
                        fg=THEME.text_muted,
                        font=(FONT_FAMILY, 8, "bold"),
                        padx=12,
                    ).pack(side="right")
                tk.Frame(self.attn_list_frame, bg=THEME.border, height=1).pack(fill="x")

        # Launchers counts
        pretty_launchers = {
            "Steam": "Steam",
            "Epic": "Epic Games",
            "Gog": "GOG Galaxy",
            "Xbox": "Xbox",
            "Ea": "EA app",
            "Ubisoft": "Ubisoft Connect",
            "Battlenet": "Battle.net",
        }
        for w in self.launchers_frame.winfo_children():
            w.destroy()
        for l_name, cnt in (launcher_counts or {}).items():
            if l_name == "All" or cnt <= 0:
                continue
            r = tk.Frame(self.launchers_frame, bg=THEME.bg_surface)
            r.pack(fill="x")
            tk.Label(
                r,
                text=pretty_launchers.get(l_name, l_name),
                bg=THEME.bg_surface,
                fg=THEME.text_secondary,
                font=(FONT_FAMILY, 9),
            ).pack(side="left")
            tk.Label(r, text=str(cnt), bg=THEME.bg_surface, fg=THEME.text_primary, font=(FONT_FAMILY, 9, "bold")).pack(
                side="right"
            )

    def add_activity(self, message: str) -> None:
        self.activity_list.insert(0, message)
        if self.activity_list.size() > 30:
            self.activity_list.delete(30, "end")
