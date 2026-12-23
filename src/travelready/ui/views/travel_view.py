"""Travel Preparation view matching Template 4: 3-step stepper + Queue panel."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional, Sequence, Tuple

from ..theme import FONT_FAMILY, THEME, make_badge, make_button, make_card


class TravelView(tk.Frame):
    """Template-4 Travel Preparation workspace with 3-step verification view & Queue."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_start_prepare: Callable[[bool], None],
        on_toggle_travel_game: Callable[[str], None],
        on_export_report: Callable[[], None],
        on_sync_all_sources: Optional[Callable[[], None]] = None,
        on_try_stores: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent, bg=THEME.bg_root)
        self._on_toggle_travel_game = on_toggle_travel_game

        # Header
        header = tk.Frame(self, bg=THEME.bg_root, padx=26, pady=18)
        header.pack(fill="x")
        title_col = tk.Frame(header, bg=THEME.bg_root)
        title_col.pack(side="left", fill="x", expand=True)
        self.kicker_lbl = tk.Label(
            title_col,
            text="PREPARE FOR TRAVEL",
            bg=THEME.bg_root,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        )
        self.kicker_lbl.pack(fill="x")
        self.headline_lbl = tk.Label(
            title_col,
            text="Check your games run offline",
            bg=THEME.bg_root,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 20, "bold"),
            anchor="w",
        )
        self.headline_lbl.pack(fill="x")

        btns = tk.Frame(header, bg=THEME.bg_root)
        btns.pack(side="right", pady=(6, 0))
        if on_sync_all_sources is not None:
            self.sync_all_btn = make_button(
                btns, "Sync All Sources", on_sync_all_sources, variant="secondary"
            )
            self.sync_all_btn.pack(side="left", padx=(0, 8))
        make_button(btns, "Trip Report", on_export_report, variant="secondary").pack(side="left", padx=(0, 8))
        if on_try_stores is not None:
            make_button(btns, "Try 1 per store", on_try_stores,
                        variant="secondary").pack(side="left", padx=(0, 8))
        self.resume_btn = make_button(
            btns, "Resume Run", lambda: on_start_prepare(True), variant="secondary"
        )
        self.resume_btn.pack(side="left", padx=(0, 8))
        make_button(
            btns, "✈ Prepare Unready", lambda: on_start_prepare(False), variant="primary"
        ).pack(side="left")

        # Main 2-column split: Left (3-step workflow + Trip list), Right (Queue & Checklist)
        body = tk.Frame(self, bg=THEME.bg_root, padx=26)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)

        # Left column: Active Game 3-Step Card + Games for this trip
        left_col = tk.Frame(body, bg=THEME.bg_root)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 14), pady=(0, 16))
        left_col.rowconfigure(1, weight=1)
        left_col.columnconfigure(0, weight=1)

        step_card = make_card(left_col, pad=16)
        step_card.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self.active_game_kicker = tk.Label(
            step_card,
            text="NOW TESTING · READY",
            bg=THEME.bg_surface,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        )
        self.active_game_kicker.pack(fill="x")
        self.active_game_title = tk.Label(
            step_card,
            text="Select Prepare Unready to start",
            bg=THEME.bg_surface,
            fg=THEME.accent,
            font=(FONT_FAMILY, 16, "bold"),
            anchor="w",
        )
        self.active_game_title.pack(fill="x", pady=(2, 10))

        steps_row = tk.Frame(step_card, bg=THEME.bg_surface)
        steps_row.pack(fill="x")
        self._step_boxes = []
        for idx, (s_title, s_sub) in enumerate(
            (
                ("STEP 1 · LAUNCH", "Starts via native launcher"),
                ("STEP 2 · CONFIRM", "Verifies process survives"),
                ("STEP 3 · CLEANUP", "Closes cleanly & logs pass"),
            )
        ):
            steps_row.columnconfigure(idx, weight=1)
            box = make_card(steps_row, bg=THEME.bg_surface_alt, pad=10)
            box.grid(row=0, column=idx, sticky="nsew", padx=(0, 8 if idx < 2 else 0))
            t_lbl = tk.Label(
                box, text=s_title, bg=THEME.bg_surface_alt, fg=THEME.accent, font=(FONT_FAMILY, 8, "bold"), anchor="w"
            )
            t_lbl.pack(fill="x")
            s_lbl = tk.Label(
                box, text=s_sub, bg=THEME.bg_surface_alt, fg=THEME.text_secondary, font=(FONT_FAMILY, 9), anchor="w"
            )
            s_lbl.pack(fill="x", pady=(2, 0))
            self._step_boxes.append((box, t_lbl, s_lbl))

        self.smoke_progress = ttk.Progressbar(step_card, mode="determinate", maximum=100, value=0)
        self.smoke_progress.pack(fill="x", pady=(10, 0))

        list_card = make_card(left_col, pad=14)
        list_card.grid(row=1, column=0, sticky="nsew")
        tk.Label(
            list_card,
            text="GAMES FOR THIS TRIP (DOUBLE-CLICK TO INCLUDE / EXCLUDE)",
            bg=THEME.bg_surface,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        cols = ("included", "game", "launcher", "status", "action")
        self.tree = ttk.Treeview(list_card, columns=cols, show="headings")
        self.tree.heading("included", text="TRIP")
        self.tree.heading("game", text="GAME")
        self.tree.heading("launcher", text="LAUNCHER")
        self.tree.heading("status", text="READINESS")
        self.tree.heading("action", text="STATUS")
        self.tree.column("included", width=50, anchor="center")
        self.tree.column("game", width=190)
        self.tree.column("launcher", width=85)
        self.tree.column("status", width=110)
        self.tree.column("action", width=170)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self._handle_double_click)

        # Right column: Queue / Checklist summary
        right_card = make_card(body, pad=16)
        right_card.grid(row=0, column=1, sticky="nsew", pady=(0, 16))
        tk.Label(
            right_card,
            text="Queue & readiness",
            bg=THEME.bg_surface,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 12, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
        self.trip_status_badge = make_badge(
            right_card, "Checking...", fg=THEME.accent, bg=THEME.info_bg
        )
        self.trip_status_badge.pack(anchor="w", pady=(0, 12))

        self.checklist_label = tk.Label(
            right_card,
            text="",
            bg=THEME.bg_surface,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 10),
            justify="left",
            anchor="nw",
            wraplength=310,
        )
        self.checklist_label.pack(fill="both", expand=True)

    def _handle_double_click(self, _event=None) -> None:
        sel = self.tree.selection()
        if sel:
            self._on_toggle_travel_game(sel[0])

    def update_travel_state(
        self,
        *,
        rows: Sequence[Tuple[str, bool, str, str, str, str]],
        ready_count: int,
        total_included: int,
        has_resumable: bool,
        guidance_lines: Sequence[str],
    ) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for key, inc, name, launcher, verdict, action in rows:
            self.tree.insert(
                "",
                "end",
                iid=key,
                values=("✓" if inc else "—", name, launcher.title(), verdict, action),
            )

        self.kicker_lbl.configure(text=f"PREPARE FOR TRAVEL · {ready_count} OF {total_included} READY")
        self.resume_btn.configure(state="normal" if has_resumable else "disabled")
        if total_included == 0:
            self.trip_status_badge.configure(
                text="No games selected", fg=THEME.text_secondary, bg=THEME.bg_surface_alt
            )
        elif ready_count == total_included:
            self.trip_status_badge.configure(
                text=f"Trip Ready ({ready_count}/{total_included})", fg=THEME.success, bg=THEME.success_bg
            )
        else:
            self.trip_status_badge.configure(
                text=f"{total_included - ready_count} Action(s) Needed", fg=THEME.warning, bg=THEME.warning_bg
            )

        self.checklist_label.configure(text="\n\n".join(guidance_lines))

    def update_live_queue(self, qstate) -> None:
        """Update the 3-step active card & progress bar from SequentialQueueState."""
        name = getattr(qstate, "current_name", "") or "Queue"
        phase = getattr(qstate, "phase", "idle")
        idx = getattr(qstate, "current_index", 0)
        total = max(1, getattr(qstate, "total", 1))
        self.kicker_lbl.configure(text=f"PREPARE FOR TRAVEL · {idx} OF {total}")
        self.active_game_kicker.configure(text=f"NOW TESTING · {phase.upper()}")
        self.active_game_title.configure(text=name)
        pct = int(round((idx / total) * 100))
        self.smoke_progress.configure(value=pct)
        step_map = {"launching": 0, "verifying": 1, "closing": 2, "completed": 3}
        active_step = step_map.get(phase, 0)
        for s_idx, (box, t_lbl, _s_lbl) in enumerate(self._step_boxes):
            if s_idx < active_step:
                box.configure(highlightbackground=THEME.success)
                t_lbl.configure(fg=THEME.success)
            elif s_idx == active_step:
                box.configure(highlightbackground=THEME.accent)
                t_lbl.configure(fg=THEME.accent)
            else:
                box.configure(highlightbackground=THEME.border)
                t_lbl.configure(fg=THEME.text_muted)
