"""Modern 5-section UI shell for TravelReady."""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Dict, Optional, Sequence

from .navigation import SidebarNav
from .theme import THEME, apply_modern_ttk_style
from .views.home_view import HomeView
from .views.library_view import LibraryView
from .views.optimisation_view import OptimisationView
from .views.settings_view import SettingsView
from .views.travel_view import TravelView


class ModernShell(tk.Frame):
    """Hosts the 5-section SidebarNav + stacked workspace views."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        on_scan: Callable[[], None],
        on_prepare_travel: Callable[[bool], None],
        on_select_game: Callable[[str], None],
        on_test_game: Callable[[str], None],
        on_filter_changed: Callable[[], None],
        on_mode_changed: Callable[[str], None],
        on_discover_online: Callable[[], None],
        on_preview_diff: Callable[[], None],
        on_apply_safe: Callable[[], None],
        on_rollback: Callable[[], None],
        on_open_source: Callable[[str], None],
        on_toggle_travel_game: Callable[[str], None],
        on_export_report: Callable[[], None],
        on_try_stores: Optional[Callable[[], None]] = None,
        on_save_sources: Callable[[Sequence[str]], None],
        on_clear_cache: Callable[[], None],
        on_restore_backup: Callable[[str], None],
        on_open_doctor: Callable[[], None],
        on_open_classification: Callable[[], None],
        on_open_settings: Optional[Callable[[], None]] = None,
        on_section_changed: Optional[Callable[[str], None]] = None,
        on_sync_all_sources: Optional[Callable[[], None]] = None,
        on_profile_selected: Optional[Callable[[int], None]] = None,
        on_run_benchmark: Optional[Callable[[], None]] = None,
        on_test_selected: Optional[Callable[[], None]] = None,
        on_select_all: Optional[Callable[[], None]] = None,
        on_select_none: Optional[Callable[[], None]] = None,
        on_select_not_ready: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent, bg=THEME.bg_root)
        apply_modern_ttk_style(parent)
        self._on_section_changed = on_section_changed
        self._active_section = "home"
        self._section_order = ("home", "library", "optimisation", "travel", "settings")

        self.sidebar = SidebarNav(
            self,
            on_select=self.show_section,
            on_mode_change=on_mode_changed,
        )
        self.sidebar.pack(side="left", fill="y")

        tk.Frame(self, bg=THEME.border, width=1).pack(side="left", fill="y")

        self.stage = tk.Frame(self, bg=THEME.bg_root)
        self.stage.pack(side="left", fill="both", expand=True)

        self.home_view = HomeView(
            self.stage,
            on_scan=on_scan,
            on_prepare_travel=lambda: self.show_section("travel"),
            on_open_library=self._open_library_filtered,
            on_open_game=self._open_game_optimisation,
            on_test_game=on_test_game,
            on_sync_all_sources=on_sync_all_sources,
        )
        self.library_view = LibraryView(
            self.stage,
            on_select_game=on_select_game,
            on_optimise_game=self._open_game_optimisation,
            on_test_game=on_test_game,
            on_filter_changed=on_filter_changed,
            on_scan=on_scan,
            on_test_selected=on_test_selected,
            on_select_all=on_select_all,
            on_select_none=on_select_none,
            on_select_not_ready=on_select_not_ready,
        )
        self.optimisation_view = OptimisationView(
            self.stage,
            on_mode_changed=on_mode_changed,
            on_discover_online=on_discover_online,
            on_preview_diff=on_preview_diff,
            on_apply_safe=on_apply_safe,
            on_rollback=on_rollback,
            on_open_source=on_open_source,
            on_profile_selected=on_profile_selected,
            on_run_benchmark=on_run_benchmark,
            on_back_to_library=lambda: self.show_section("library"),
        )
        self.travel_view = TravelView(
            self.stage,
            on_start_prepare=on_prepare_travel,
            on_toggle_travel_game=on_toggle_travel_game,
            on_export_report=on_export_report,
            on_try_stores=on_try_stores,
            on_sync_all_sources=on_sync_all_sources,
        )
        self.settings_view = SettingsView(
            self.stage,
            on_save_sources=on_save_sources,
            on_clear_cache=on_clear_cache,
            on_restore_backup=on_restore_backup,
            on_open_doctor=on_open_doctor,
            on_open_classification=on_open_classification,
            on_open_settings=on_open_settings,
        )

        self._views: Dict[str, tk.Frame] = {
            "home": self.home_view,
            "library": self.library_view,
            "optimisation": self.optimisation_view,
            "travel": self.travel_view,
            "settings": self.settings_view,
        }
        self._on_select_game = on_select_game
        self.show_section("home")

    def show_section(self, key: str) -> None:
        if key not in self._views:
            return
        self._active_section = key
        self.sidebar.set_active(key)
        for view in self._views.values():
            view.pack_forget()
        self._views[key].pack(fill="both", expand=True)
        if self._on_section_changed:
            self._on_section_changed(key)

    @property
    def active_section(self) -> str:
        return self._active_section

    def cycle_section(self, delta: int) -> None:
        idx = self._section_order.index(self._active_section)
        next_idx = (idx + delta) % len(self._section_order)
        self.show_section(self._section_order[next_idx])

    def _open_library_filtered(self, _filter_name: Optional[str]) -> None:
        self.show_section("library")

    def _open_game_optimisation(self, key: str) -> None:
        self._on_select_game(key)
        self.show_section("optimisation")
