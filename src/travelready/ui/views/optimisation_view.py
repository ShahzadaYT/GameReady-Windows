"""Game Optimisation view matching Template 3: clean table, segmented modes, source bar."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, List, Optional, Sequence

from ...optimiser.sources.models import DiscoveryReport, DiscoveredProfile
from ..theme import FONT_FAMILY, FONT_MONO, THEME, make_badge, make_button, make_card

OBJECTIVES = (
    ("performance", "Max performance", "Prioritise higher frame rates, responsiveness and visual quality."),
    ("balanced", "Balanced", "Balance performance, visual quality and battery consumption."),
    ("battery", "Max battery", "Prioritise battery life, power efficiency and stable gameplay."),
)

_SETTING_LABELS: Dict[str, str] = {
    "resolution": "Resolution",
    "display_mode": "Display Mode",
    "vsync": "V-Sync",
    "frame_rate_limit": "Frame-rate limit",
    "texture_quality": "Texture quality",
    "shadow_quality": "Shadow quality",
    "reflection_quality": "Reflection quality",
    "ambient_occlusion": "Ambient occlusion",
    "anti_aliasing": "Anti-aliasing",
    "volumetric_effects": "Volumetric effects",
    "motion_blur": "Motion blur",
    "frame_generation": "Frame generation",
    "fsr_mode": "AMD FSR upscaling",
    "upscaling_mode": "Upscaling mode",
    "tdp_watts": "TDP · device",
    "refresh_hz": "Refresh rate · device",
    "target_fps": "Target FPS",
    "vram_gb": "VRAM · device",
}


def human_setting_label(key: str) -> str:
    low = str(key or "").strip().lower()
    if low in _SETTING_LABELS:
        return _SETTING_LABELS[low]
    return str(key or "").replace("_", " ").strip().capitalize()


class OptimisationView(tk.Frame):
    """Template-3 Game Settings & Multi-Source Optimisation workspace."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_mode_changed: Callable[[str], None],
        on_discover_online: Callable[[], None],
        on_preview_diff: Callable[[], None],
        on_apply_safe: Callable[[], None],
        on_rollback: Callable[[], None],
        on_open_source: Callable[[str], None],
        on_profile_selected: Optional[Callable[[int], None]] = None,
        on_run_benchmark: Optional[Callable[[], None]] = None,
        on_back_to_library: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent, bg=THEME.bg_root)
        self._on_mode_changed = on_mode_changed
        self._on_discover_online = on_discover_online
        self._on_preview_diff = on_preview_diff
        self._on_apply_safe = on_apply_safe
        self._on_rollback = on_rollback
        self._on_open_source = on_open_source
        self._on_profile_selected_cb = on_profile_selected
        self._on_run_benchmark = on_run_benchmark
        self._on_back_to_library = on_back_to_library
        self._active_mode = "balanced"
        self._mode_buttons: Dict[str, tk.Button] = {}
        self._best_source_url = ""
        self._profiles_list: List[DiscoveredProfile] = []
        self._selected_profile_idx: int = 0

        # Top breadcrumb + Header
        top = tk.Frame(self, bg=THEME.bg_root, padx=26, pady=14)
        top.pack(fill="x")

        if self._on_back_to_library is not None:
            tk.Button(
                top,
                text="<  Game library",
                bg=THEME.bg_root,
                fg=THEME.accent,
                activebackground=THEME.bg_root,
                activeforeground=THEME.text_primary,
                relief="flat",
                bd=0,
                font=(FONT_FAMILY, 9, "bold"),
                cursor="hand2",
                command=self._on_back_to_library,
            ).pack(anchor="w", pady=(0, 6))

        hdr_row = tk.Frame(top, bg=THEME.bg_root)
        hdr_row.pack(fill="x")

        title_col = tk.Frame(hdr_row, bg=THEME.bg_root)
        title_col.pack(side="left", fill="x", expand=True)
        self.game_meta_lbl = tk.Label(
            title_col,
            text="GAME SETTINGS",
            bg=THEME.bg_root,
            fg=THEME.text_muted,
            font=(FONT_FAMILY, 8, "bold"),
            anchor="w",
        )
        self.game_meta_lbl.pack(fill="x")
        self.game_title_lbl = tk.Label(
            title_col,
            text="Select a game from your library",
            bg=THEME.bg_root,
            fg=THEME.text_primary,
            font=(FONT_FAMILY, 20, "bold"),
            anchor="w",
        )
        self.game_title_lbl.pack(fill="x")

        # Segmented mode pill on right (Max performance | Balanced | Max battery)
        mode_pill = tk.Frame(
            hdr_row,
            bg=THEME.bg_surface,
            highlightbackground=THEME.border,
            highlightthickness=1,
            padx=3,
            pady=3,
        )
        mode_pill.pack(side="right", pady=(6, 0))
        for key, label, _desc in OBJECTIVES:
            btn = tk.Button(
                mode_pill,
                text=label,
                relief="flat",
                bd=0,
                padx=14,
                pady=7,
                font=(FONT_FAMILY, 9, "bold"),
                cursor="hand2",
                command=lambda k=key: self.set_mode(k),
            )
            btn.pack(side="left", padx=1)
            self._mode_buttons[key] = btn
        self._style_mode_buttons()

        # Source Strip (Template 3)
        src_strip = make_card(self, pad=10)
        src_strip.pack(fill="x", padx=26, pady=(0, 12))
        self.tier_badge = make_badge(src_strip, "SOURCE", fg=THEME.text_muted, bg=THEME.bg_surface_alt)
        self.tier_badge.pack(side="left", padx=(0, 10))

        self.profile_var = tk.StringVar(value="")
        self.profile_combo = ttk.Combobox(
            src_strip,
            textvariable=self.profile_var,
            state="disabled",
            values=(),
            width=42,
        )
        self.profile_combo.pack(side="left", padx=(0, 10))
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_selected)

        self.open_source_btn = make_button(
            src_strip,
            "Open source page",
            lambda: self._best_source_url and self._on_open_source(self._best_source_url),
            variant="ghost",
        )
        self.open_source_btn.pack(side="right")
        self.open_source_btn.configure(state="disabled")

        self.discover_btn = make_button(
            src_strip,
            "Discover Sources",
            self._on_discover_online,
            variant="secondary",
        )
        self.discover_btn.pack(side="right", padx=(0, 6))

        # Main workspace: Clean Template-Style Unified Comparison Table
        body = tk.Frame(self, bg=THEME.bg_root, padx=26)
        body.pack(fill="both", expand=True)

        table_card = make_card(body, pad=0)
        table_card.pack(fill="both", expand=True, pady=(0, 8))

        # Header row
        tbl_hdr = tk.Frame(table_card, bg=THEME.bg_surface, padx=18, pady=12)
        tbl_hdr.pack(fill="x")
        for col_i, (col_txt, wt) in enumerate(
            (("SETTING", 3), ("ON THIS DEVICE", 2), ("RECOMMENDED", 2), ("RESULT", 2))
        ):
            tbl_hdr.columnconfigure(col_i, weight=wt, uniform="optcol")
            tk.Label(
                tbl_hdr,
                text=col_txt,
                bg=THEME.bg_surface,
                fg=THEME.text_muted,
                font=(FONT_FAMILY, 8, "bold"),
                anchor="w",
            ).grid(row=0, column=col_i, sticky="w")
        tk.Frame(table_card, bg=THEME.border, height=1).pack(fill="x")

        self.rows_canvas = tk.Canvas(
            table_card, bg=THEME.bg_surface, highlightthickness=0, bd=0
        )
        self.rows_scroll = ttk.Scrollbar(table_card, orient="vertical", command=self.rows_canvas.yview)
        self.rows_frame = tk.Frame(self.rows_canvas, bg=THEME.bg_surface)
        self.rows_frame.bind(
            "<Configure>",
            lambda _e: self.rows_canvas.configure(scrollregion=self.rows_canvas.bbox("all")),
        )
        self._rows_win = self.rows_canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
        self.rows_canvas.bind(
            "<Configure>",
            lambda e: self.rows_canvas.itemconfigure(self._rows_win, width=e.width),
        )
        self.rows_canvas.configure(yscrollcommand=self.rows_scroll.set)
        self.rows_canvas.pack(side="left", fill="both", expand=True)
        self.rows_scroll.pack(side="right", fill="y")

        # Hidden backing widgets for test compatibility & source details popup
        self._compat_bak = tk.Frame(self)
        self.apply_status_badge = make_badge(self._compat_bak, "Advisory")
        self.in_game_tree = ttk.Treeview(self._compat_bak, columns=("setting", "current", "recommended", "source", "safety"), show="headings")
        self.hw_tree = ttk.Treeview(self._compat_bak, columns=("setting", "recommended", "how"), show="headings")
        self.sources_text = tk.Text(self._compat_bak, state="disabled")

        # Footer action bar (Template 3)
        footer = tk.Frame(self, bg=THEME.bg_root, padx=26, pady=12)
        footer.pack(fill="x", side="bottom")
        self.config_path_lbl = tk.Label(
            footer,
            text="🛡  A verified backup of the config file is taken before anything changes.",
            bg=THEME.bg_root,
            fg=THEME.text_secondary,
            font=(FONT_FAMILY, 9),
        )
        self.config_path_lbl.pack(side="left")

        self.apply_btn = make_button(footer, "Apply safe changes", self._on_apply_safe, variant="primary")
        self.apply_btn.pack(side="right")
        self.apply_btn.configure(state="disabled")

        self.rollback_btn = make_button(footer, "Restore backup", self._on_rollback, variant="secondary")
        self.rollback_btn.pack(side="right", padx=(0, 8))
        self.rollback_btn.configure(state="disabled")

        self.preview_btn = make_button(footer, "Preview Diff", self._on_preview_diff, variant="secondary")
        self.preview_btn.pack(side="right", padx=(0, 8))
        self.preview_btn.configure(state="disabled")

        if self._on_run_benchmark is not None:
            self.bench_btn = make_button(
                footer, "Run 15s Benchmark", self._on_run_benchmark, variant="ghost"
            )
            self.bench_btn.pack(side="right", padx=(0, 8))

    def _add_template_row(self, setting: str, cur: str, rec: str, result: str, res_fg: str) -> None:
        r = tk.Frame(self.rows_frame, bg=THEME.bg_surface, padx=18, pady=11)
        r.pack(fill="x")
        for col_i, wt in enumerate((3, 2, 2, 2)):
            r.columnconfigure(col_i, weight=wt, uniform="optcol")
        tk.Label(r, text=setting, bg=THEME.bg_surface, fg=THEME.text_primary, font=(FONT_FAMILY, 10, "bold"), anchor="w").grid(row=0, column=0, sticky="w")
        tk.Label(r, text=cur, bg=THEME.bg_surface, fg=THEME.text_secondary, font=(FONT_MONO, 10), anchor="w").grid(row=0, column=1, sticky="w")
        tk.Label(r, text=rec, bg=THEME.bg_surface, fg=THEME.accent, font=(FONT_MONO, 10, "bold"), anchor="w").grid(row=0, column=2, sticky="w")
        tk.Label(r, text=result, bg=THEME.bg_surface, fg=res_fg, font=(FONT_FAMILY, 9, "bold"), anchor="w").grid(row=0, column=3, sticky="w")
        tk.Frame(self.rows_frame, bg=THEME.border, height=1).pack(fill="x", padx=18)

    def _style_mode_buttons(self) -> None:
        for key, btn in self._mode_buttons.items():
            if key == self._active_mode:
                btn.configure(bg=THEME.bg_hover, fg=THEME.text_primary)
            else:
                btn.configure(bg=THEME.bg_surface, fg=THEME.text_secondary)

    def set_mode(self, mode: str, *, notify: bool = True) -> None:
        if mode not in self._mode_buttons:
            return
        self._active_mode = mode
        self._style_mode_buttons()
        if notify:
            self._on_mode_changed(mode)

    @property
    def active_mode(self) -> str:
        return self._active_mode

    def render_game_optimisation(
        self,
        *,
        game_title: str,
        meta_line: str,
        in_game_rows: Sequence[tuple],
        hardware_rows: Sequence[tuple],
        discovery_report: Optional[DiscoveryReport],
        config_path: str = "",
        can_apply: bool = False,
        can_rollback: bool = False,
        applied_verified: bool = False,
    ) -> None:
        self.game_title_lbl.configure(text=game_title)
        self.game_meta_lbl.configure(text=meta_line.upper())

        for tree in (self.in_game_tree, self.hw_tree):
            for iid in tree.get_children():
                tree.delete(iid)

        for w in self.rows_frame.winfo_children():
            w.destroy()

        for row in in_game_rows:
            label = human_setting_label(row[0])
            cur = str(row[1] if len(row) > 1 else "—")
            rec = str(row[2] if len(row) > 2 else "")
            safety = str(row[4] if len(row) > 4 else "IN-GAME MENU").upper()
            self.in_game_tree.insert("", "end", values=(label, *row[1:]))

            if cur and cur != "—" and cur.lower() == rec.lower():
                res_txt, res_fg = "Already matches", THEME.text_muted
            elif "SAFE" in safety:
                res_txt, res_fg = "● Safe change", THEME.success
            else:
                res_txt, res_fg = "● In-game menu", THEME.accent
            self._add_template_row(label, cur, rec, res_txt, res_fg)

        for row in hardware_rows:
            label = human_setting_label(row[0])
            rec = str(row[1] if len(row) > 1 else "")
            where = str(row[2] if len(row) > 2 else "Set in Armoury Crate")
            self.hw_tree.insert("", "end", values=(label, *row[1:]))
            self._add_template_row(label, "—", rec, where, THEME.warning)

        if applied_verified:
            self.apply_status_badge.configure(text="Applied & Verified", fg=THEME.success, bg=THEME.success_bg)
        elif can_apply:
            self.apply_status_badge.configure(text="● Safe changes ready", fg=THEME.success, bg=THEME.success_bg)
        else:
            self.apply_status_badge.configure(text="Advisory / In-game menu", fg=THEME.text_secondary, bg=THEME.bg_surface_alt)

        self.config_path_lbl.configure(
            text=f"🛡  Target: {config_path} (verified backup taken before write)"
            if config_path
            else "🛡  A verified backup of the config file is taken before anything changes."
        )
        self.preview_btn.configure(state="normal" if config_path else "disabled")
        self.apply_btn.configure(state="normal" if can_apply else "disabled")
        self.rollback_btn.configure(state="normal" if can_rollback else "disabled")
        self._render_discovery_report(discovery_report)

    def _render_discovery_report(self, report: Optional[DiscoveryReport]) -> None:
        lines: List[str] = []
        self._best_source_url = ""
        if report is None:
            self.tier_badge.configure(text="Awaiting discovery", fg=THEME.accent, bg=THEME.info_bg)
            lines.append("No discovery run yet for this game.")
        else:
            if report.has_exact_device_profile:
                self.tier_badge.configure(text="Verified Device", fg=THEME.success, bg=THEME.success_bg)
            elif report.has_game_specific_profile:
                self.tier_badge.configure(text="Community / PC", fg=THEME.accent, bg=THEME.info_bg)
            else:
                self.tier_badge.configure(text="Analytical Guide", fg=THEME.warning, bg=THEME.warning_bg)

            for c in report.sources_checked:
                icon = "✓" if c.status in ("found", "cached") else ("–" if c.status in ("no_match", "skipped") else "!")
                lines.append(f"{icon} {c.source_name}: {c.status} ({c.message})")

            if report.limitations:
                lines.append("")
                lines.append("LIMITATIONS:")
                for lim in report.limitations:
                    lines.append(f"• {lim}")

        self._profiles_list = list(report.profiles) if report else []
        self._selected_profile_idx = 0
        if self._profiles_list:
            labels = [
                f"{p.source_name} · {p.device_label} ({p.profile_label or 'Profile'})"
                for p in self._profiles_list
            ]
            self.profile_combo.configure(values=labels, state="readonly")
            self.profile_var.set(labels[0])
            self._best_source_url = self._profiles_list[0].source_url
        else:
            self.profile_combo.configure(values=(), state="disabled")
            self.profile_var.set("")

        self.open_source_btn.configure(state="normal" if self._best_source_url else "disabled")
        self.sources_text.configure(state="normal")
        self.sources_text.delete("1.0", "end")
        self.sources_text.insert("1.0", "\n".join(lines))
        self.sources_text.configure(state="disabled")

    def _on_profile_selected(self, _event=None) -> None:
        idx = self.profile_combo.current()
        if 0 <= idx < len(self._profiles_list):
            self._selected_profile_idx = idx
            prof = self._profiles_list[idx]
            self._best_source_url = prof.source_url
            self.open_source_btn.configure(state="normal" if self._best_source_url else "disabled")
            if self._on_profile_selected_cb is not None:
                self._on_profile_selected_cb(idx)

    def set_discovering(self, active: bool) -> None:
        if active:
            self.discover_btn.configure(state="disabled", text="Discovering…")
            self.tier_badge.configure(text="Searching 6 sources…", fg=THEME.accent, bg=THEME.info_bg)
        else:
            self.discover_btn.configure(state="normal", text="Discover Sources")
