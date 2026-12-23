"""gui_app.py — the TravelReady desktop interface.

Built for a 7" 1920x1080 handheld touchscreen: large hit targets, a readable
base font, no hover-only affordances, and a layout that still works when
Windows display scaling is 150% or 200%.

Everything the previous build offered is preserved — launcher tabs with live
counts, library filtering, background scanning, batch testing, Prepare for
Travel, the readiness dashboard, diagnostics, the trip report, history,
settings and import/export — with the game-settings optimiser added as a
further tab.
"""

from __future__ import annotations

import json
import os
import queue
import threading
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import (
    __version__, appstate, artwork, classification, device as device_mod,
    discovery, doctor as doctor_mod, environment, hardware, history,
    identity as identity_mod, launch_tester as lt, launchers, preferences,
    offline, preparation, prepare_run, readiness, tasks,
)
from . import apppaths
from . import vault_widgets
from .apppaths import data_file
from .textnorm import redact_paths
from .library import (
    LIBRARY_FILE, SCAN_FOLDERS_FILE, GameEntry, export_games, import_games,
    infrastructure_entries, load_library, load_scan_folders, merge_library_updates,
    save_library,
)
from .optimiser import diff as opt_diff
from .optimiser import inspector as opt_inspector
from .optimiser import kb as opt_kb
from .optimiser import profiles as opt_profiles
from .optimiser import recommender as opt_recommender
from .optimiser import transaction as opt_tx
from .optimiser import model as opt_model
from .optimiser.model import DEVICE_UNKNOWN, KNOWN_DEVICES, device_name
from .optimiser.rogallylife import SOURCE_BASE, SOURCE_NAME
from .optimiser.rogallylife import bridge as ral_bridge
from .optimiser.rogallylife import sync as ral_sync
from .optimiser.rogallylife.cache import ProfileCache
from .optimiser.rogallylife.client import RogAllyLifeClient
from .optimiser.rogallylife import select as ral_select
from .optimiser.rogallylife.select import (
    MODE_BALANCED, MODE_BATTERY, MODE_PERFORMANCE, OPERATING_MODES,
)
from .optimiser.sources import (
    DiscoveryReport,
    batch_discover_sources,
    discover_optimisation_sources,
)
from .optimiser.sources.aggregator import source_cache_dir
from .ui.gamepad import GamepadPoller
from .ui.shell import ModernShell

SETTINGS_FILE = "gui_settings.json"


def _to_g4_mode(mode: str) -> str:
    """Map GUI / ROG Ally Life mode names to G4 recommender modes."""
    m = (mode or "").strip().lower()
    if m in ("performance", opt_recommender.MODE_MAX_PERFORMANCE):
        return opt_recommender.MODE_MAX_PERFORMANCE
    if m in ("battery", opt_recommender.MODE_MAX_BATTERY):
        return opt_recommender.MODE_MAX_BATTERY
    return opt_recommender.MODE_BALANCED


def _unknown_device_context() -> hardware.DeviceContext:
    """Return an explicit UNKNOWN DeviceContext when host hardware is unavailable."""
    return hardware.DeviceContext(
        device_id=hardware.UNKNOWN,
        device_label="Unknown",
        manufacturer=hardware.UNKNOWN,
        product_name=hardware.UNKNOWN,
        form_factor=hardware.UNKNOWN,
        processor_name=hardware.UNKNOWN,
        processor_family=hardware.PROCESSOR_FAMILIES[hardware.UNKNOWN],
        memory=hardware.MemoryContext(),
    )


def _preview_list(names, limit: int = 12) -> str:
    """The first few names, bulleted, with an honest tail count.

    A confirmation dialog that lists 150 games is as unreadable as one that
    lists none, but "and 138 more" is still an accurate account of what was
    agreed to.
    """
    names = list(names)
    shown = [f"  \u2022 {name}" for name in names[:limit]]
    if len(names) > limit:
        shown.append(f"  \u2026 and {len(names) - limit} more")
    return "\n".join(shown)

BASE_FONT = ("Segoe UI", 10)
HEAD_FONT = ("Segoe UI", 13, "bold")
SUB_FONT = ("Segoe UI", 9)
MONO_FONT = ("Consolas", 9)
TOUCH_PAD = 8           # calibrated compact padding across 100%-200% DPI

#: Pixels per inch at 100% Windows display scaling. Pixel sizes are written for
#: it; the ones that must keep up with the text (row heights, button and tab
#: padding, column widths, window sizes) go through ``TravelReadyGUI.px``.
#: Small gaps between widgets are left as they are.
BASE_DPI = 96.0


def ui_scale(pixels_per_inch: float) -> float:
    """The factor for pixel sizes on a display with this many pixels per inch.

    Fonts are given in points, and Tk scales those itself. Row heights,
    padding, column widths and window sizes are pixels and do not grow with
    them: at 150% a 32 px row held 30 px of text, and at 200% it clipped it.
    1.0 at 100% scaling, 1.5 at 150% (the ROG Ally's default), never below 1.
    """
    return max(1.0, round(pixels_per_inch / BASE_DPI, 2))


def enable_dpi_awareness() -> bool:
    """Ask Windows for real pixels. Must run before ``tk.Tk()``.

    Tk reads the display's DPI when it starts. Asked afterwards, Windows still
    stopped stretching the window, but Tk had already assumed 96 DPI, so at
    150% everything was drawn at two-thirds of its intended size. ``False``
    where the call does not exist, which leaves Windows to stretch the window
    instead: blurrier, but the right size.
    """
    try:
        from ctypes import windll
    except ImportError:
        return False
    try:
        windll.shcore.SetProcessDpiAwareness(1)        # system DPI aware
    except (AttributeError, OSError):
        try:
            windll.user32.SetProcessDPIAware()         # before Windows 8.1
        except (AttributeError, OSError):
            return False
    return True


@dataclass
class Settings:
    """User preferences, persisted next to the library."""

    smoke_duration: float = lt.SMOKE_DEFAULT_DURATION
    reverify_ready: bool = False
    cleanup_after_test: bool = True
    confirm_manual: bool = True
    scan_folders: List[str] = field(default_factory=list)
    operating_mode: str = MODE_BALANCED
    max_watts: int = 0
    layout_mode: str = "auto"
    enabled_sources: List[str] = field(
        default_factory=lambda: [
            "rogallylife",
            "deckverified",
            "steamdeckhq",
            "pcgamingwiki",
            "steam_community",
            "github_community",
        ]
    )
    travel_selected_keys: List[str] = field(default_factory=list)

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(data_file(SETTINGS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    def save(self) -> None:
        payload = {k: getattr(self, k) for k in self.__dataclass_fields__}
        data_file(SETTINGS_FILE).write_text(json.dumps(payload, indent=2), encoding="utf-8")


class TravelReadyGUI:
    """The main window."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        device_ctx: Optional[hardware.DeviceContext] = None,
        hardware_probe: Optional[hardware.HardwareProbeBackend] = None,
        kb: Optional[opt_kb.KnowledgeBase] = None,
        inspect_fn=None,
        recommend_fn=None,
        synchronous_opt: bool = False,
    ) -> None:
        self.root = root
        self.settings = Settings.load()
        self.ui_queue: "queue.Queue[tuple]" = queue.Queue()
        #: One runner for every background operation: scanning, testing,
        #: preparing and refreshing the source. It owns the threads and turns
        #: each outcome into exactly one of succeeded, cancelled or failed.
        self.runner = tasks.TaskRunner()
        self.cancel_event = threading.Event()
        self.worker: Optional[threading.Thread] = None
        #: tree row id -> the game it shows. Rows are identities (a game),
#: not entries (one installation of it).
        self.iid_to_identity: Dict[str, identity_mod.GameIdentity] = {}
        self.profile_store = opt_profiles.ProfileStore.load()
        self.current_plan = None
        self.source_cache = ProfileCache()
        self.kb: Optional[opt_kb.KnowledgeBase] = None
        self._kb_error: Optional[str] = None
        self._inspect_fn = inspect_fn or opt_inspector.inspect_catalog_game
        self._recommend_fn = recommend_fn or opt_recommender.recommend_for_mode
        self._synchronous_opt = synchronous_opt
        self._opt_sync_gen: int = 0
        self._opt_inspecting: bool = False
        self._current_g234 = None
        self._load_knowledge_base(kb)
        self.tray_visible = False
        self._resize_after: Optional[str] = None
        self.ui_mode = "handheld"

        #: The single owner of the library and everything derived from it.
        #: The window holds no second copy: `entries`, `identities` and the
        #: readiness cache below are views onto this object, so no handler can
        #: change the library and leave the tree showing the old one. Readiness
        #: is still computed once per game and cached — repainting used to cost
        #: 149 fuzzy matches on the UI thread per tab switch.
        self.device_ctx: Optional[hardware.DeviceContext] = device_ctx
        self._hardware_probe = hardware_probe
        self._hardware_error: Optional[str] = None
        self._hardware_detecting: bool = device_ctx is None
        self._hardware_probe_gen: int = 0
        if device_ctx is not None:
            self.detected_device_id = device_ctx.device_id
            self.detected_device_label = device_ctx.device_label
        else:
            self.detected_device_id = hardware.UNKNOWN
            self.detected_device_label = "Detecting hardware…"
        env = environment.current(check_network=False)
        #: Which device recommendations are judged against: the user's choice,
        #: else detection, else unknown (reference only). Never a fixed model.
        self.device = device_mod.resolve_device(
            spec=env.device if env.device is not None else device_mod.DeviceSpec(
                problems=["not probed: not running on Windows"]))
        self.state = appstate.AppState(
            environment=env,
            resolver=self._build_resolver())
        self.state.bus.subscribe(appstate.LIBRARY_CHANGED,
                                 lambda payload: self._refresh())
        self.state.bus.subscribe(appstate.LIBRARY_CHANGED,
                                 lambda payload: self._refresh_not_counted())
        self.state.bus.subscribe(appstate.READINESS_CHANGED,
                                 lambda payload: self._update_dashboard())

        #: Multiplies every pixel size; see :func:`ui_scale`.
        self.scale = ui_scale(root.winfo_fpixels("1i"))

        root.title(f"TravelReady {__version__}")
        self._init_w, self._init_h = (
            int(v) for v in self._fit("1280x720").split("x"))
        root.geometry(f"{self._init_w}x{self._init_h}")
        max_width, max_height = self._screen_limits()
        root.minsize(min(self.px(640), max_width), min(self.px(480), max_height))
        self._build_style()
        self._build_widgets()
        self._sync_hardware_widgets()
        self._bind_shortcuts()
        self._apply_responsive_mode()
        self.root.bind("<Configure>", self._on_window_configure)
        self._load_library()
        if device_ctx is None:
            self.refresh_hardware_context()
        self.root.after(120, self._poll_ui_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- state: one owner, no second copies --------------------------------
    #
    # These delegate to `self.state` rather than shadowing it. Assigning to
    # `self.entries` anywhere in this file therefore invalidates the derived
    # data and repaints, which is what the scan handler previously failed to
    # do by hand.

    @property
    def entries(self) -> List[GameEntry]:
        return self.state.entries

    @entries.setter
    def entries(self, value: Sequence[GameEntry]) -> None:
        self.state.set_entries(value)

    @property
    def identities(self) -> List[identity_mod.GameIdentity]:
        return self.state.identities

    @property
    def current_tab(self) -> str:
        return self.state.tab

    @current_tab.setter
    def current_tab(self, value: str) -> None:
        self.state.set_view(tab=value)

    @property
    def environment(self):
        return self.state.environment

    @environment.setter
    def environment(self, value) -> None:
        self.state.environment = value

    @property
    def resolver(self) -> ral_bridge.SourceResolver:
        return self.state.resolver

    @resolver.setter
    def resolver(self, value) -> None:
        self.state.resolver = value
        self.state.invalidate_readiness()

    def _load_knowledge_base(self, kb: Optional[opt_kb.KnowledgeBase] = None) -> None:
        """Load bundled and local Knowledge Base safely without crashing the GUI."""
        if kb is not None:
            self.kb = kb
            self._kb_error = None
            return
        try:
            self.kb = opt_kb.KnowledgeBase.load(include_local_verified=True)
            self._kb_error = None
        except Exception as exc:
            # Fall back to bundled KB only if local_verified.json is invalid, or empty KB
            self._kb_error = str(exc)
            try:
                self.kb = opt_kb.KnowledgeBase.load(include_local_verified=False)
            except Exception as bundled_exc:
                self._kb_error = f"{exc}; bundled KB failed: {bundled_exc}"
                self.kb = opt_kb.KnowledgeBase()

    def _build_resolver(self) -> ral_bridge.SourceResolver:
        target = self.device.device_class
        ctx = getattr(self, "device_ctx", None)
        if (self.device.origin not in ("override", "environment")
                and (ctx is not None or getattr(self, "_hardware_error", None))
                and getattr(ctx, "device_id", "") not in KNOWN_DEVICES):
            # The host probe disagrees or failed: advise only, never assume.
            target = DEVICE_UNKNOWN
        return ral_bridge.SourceResolver(
            self.source_cache, target_device=target,
            mode=self.settings.operating_mode,
            max_watts=(self.settings.max_watts or None),
            store=getattr(self, "profile_store", None))

    def refresh_hardware_context(
        self,
        *,
        probe: Optional[hardware.HardwareProbeBackend] = None,
        synchronous: bool = False,
    ) -> None:
        """Probe G1 host hardware context without blocking the GUI thread."""
        probe_backend = probe if probe is not None else self._hardware_probe
        self._hardware_probe_gen += 1
        gen = self._hardware_probe_gen
        self._hardware_detecting = True
        self._sync_hardware_widgets()

        if synchronous:
            try:
                ctx = hardware.detect_device_context(probe=probe_backend)
            except Exception as exc:
                self._apply_hardware_error(str(exc), generation=gen)
            else:
                self._apply_device_context(ctx, generation=gen)
            return

        def _worker() -> None:
            try:
                ctx = hardware.detect_device_context(probe=probe_backend)
                self.ui_queue.put(("hardware_context", (gen, ctx, None)))
            except Exception as exc:
                self.ui_queue.put(("hardware_context", (gen, None, str(exc))))

        threading.Thread(target=_worker, name="travelready-hw-probe", daemon=True).start()

    def _apply_device_context(
        self,
        ctx: hardware.DeviceContext,
        *,
        generation: Optional[int] = None,
    ) -> None:
        if generation is not None and generation != self._hardware_probe_gen:
            return
        self.device_ctx = ctx
        self._hardware_error = None
        self._hardware_detecting = False
        self.detected_device_id = ctx.device_id
        self.detected_device_label = ctx.device_label
        if hasattr(self, "state"):
            self.state.resolver = self._build_resolver()
        self._sync_hardware_widgets()
        self._sync_optimisation_for_selection()

    def _apply_hardware_error(
        self,
        error: str,
        *,
        generation: Optional[int] = None,
    ) -> None:
        if generation is not None and generation != self._hardware_probe_gen:
            return
        self.device_ctx = None
        self._hardware_error = error or "Hardware detection failed"
        self._hardware_detecting = False
        self.detected_device_id = hardware.UNKNOWN
        self.detected_device_label = "Hardware Unavailable"
        if hasattr(self, "state"):
            self.state.resolver = self._build_resolver()
        self._sync_hardware_widgets()
        self._sync_optimisation_for_selection()

    def _sync_hardware_widgets(self) -> None:
        summary = vault_widgets.format_host_hardware_summary(
            getattr(self, "device_ctx", None),
            error=getattr(self, "_hardware_error", None),
            detecting=getattr(self, "_hardware_detecting", False),
        )
        if hasattr(self, "device_badge_label"):
            dev_id = getattr(self, "detected_device_id", hardware.UNKNOWN)
            if getattr(self, "_hardware_error", None) and self.device_ctx is None:
                fg = "#FFB300"
            elif dev_id == hardware.UNKNOWN:
                fg = "#94A3B8"
            else:
                fg = "#00D2FF"
            self.device_badge_label.configure(text=f" [{summary['badge']}]", foreground=fg)
        if hasattr(self, "desktop_opt_view"):
            self.desktop_opt_view.set_host_context(
                self.device_ctx,
                error=self._hardware_error,
                detecting=self._hardware_detecting,
            )
        if hasattr(self, "handheld_opt_view"):
            self.handheld_opt_view.set_host_context(
                self.device_ctx,
                error=self._hardware_error,
                detecting=self._hardware_detecting,
            )
        if hasattr(self, "shell"):
            self.shell.sidebar.set_device_summary(summary["badge"])
            self._sync_shell_home_and_settings()

    # -- display scaling ---------------------------------------------------

    def px(self, pixels: int) -> int:
        """A size written for 100% scaling, in pixels on this display."""
        return round(pixels * self.scale)

    def _screen_limits(self) -> Tuple[int, int]:
        """The largest window that still fits on the screen with its frame."""
        return (int(self.root.winfo_screenwidth() * 0.95),
                int(self.root.winfo_screenheight() * 0.9))

    def _fit(self, size: str) -> str:
        """``"WxH"`` written for 100% scaling, scaled and kept on the screen.

        At 150%, 1280x800 becomes 1920x1200, taller than a 1920x1080 display.
        """
        width, height = (int(part) for part in size.split("x"))
        max_width, max_height = self._screen_limits()
        return f"{min(self.px(width), max_width)}x{min(self.px(height), max_height)}"

    # -- chrome ------------------------------------------------------------

    def _build_style(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", font=BASE_FONT, background=vault_widgets.SURFACE_BASE, foreground="#E6EDF3")
        scale = self.scale
        pad_y = max(2, int(round(3 * scale)))
        pad_x = self.px(TOUCH_PAD)

        style.configure("TFrame", background=vault_widgets.SURFACE_BASE)
        style.configure("TLabel", background=vault_widgets.SURFACE_BASE, foreground="#E6EDF3")

        style.configure("TButton", background="#1C2436", foreground="#E6EDF3",
                        bordercolor="#2B364E", padding=(pad_x, pad_y), font=BASE_FONT)
        style.map("TButton",
                  background=[("active", "#2D3748"), ("disabled", "#111622")],
                  foreground=[("disabled", "#64748B")])

        style.configure("Slim.TButton", background="#1C2436", foreground="#E6EDF3",
                        bordercolor="#2B364E",
                        padding=(max(3, int(round(3 * scale))), max(1, pad_y - 1)), font=SUB_FONT)
        style.map("Slim.TButton",
                  background=[("active", "#2D3748"), ("disabled", "#111622")],
                  foreground=[("disabled", "#556275")])

        style.configure("Chip.TButton", background="#1C2436", foreground="#E6EDF3",
                        bordercolor="#2B364E",
                        padding=(2, 1), font=("Segoe UI", 8))
        style.map("Chip.TButton",
                  background=[("active", "#2D3748"), ("disabled", "#111622")],
                  foreground=[("disabled", "#556275")])

        style.configure("Accent.TButton", background=vault_widgets.COLOR_READY, foreground="#090C10",
                        bordercolor=vault_widgets.COLOR_READY,
                        padding=(pad_x + 3, pad_y + 1), font=("Segoe UI", 10, "bold"))
        style.map("Accent.TButton",
                  background=[("active", "#00C782"), ("disabled", "#144A39")],
                  foreground=[("disabled", "#090C10")])

        style.configure("TMenubutton", background="#1C2436", foreground="#E6EDF3",
                        bordercolor="#2B364E", arrowcolor="#E6EDF3",
                        padding=(max(4, int(round(4 * scale))), max(1, pad_y - 1)), font=SUB_FONT)
        style.map("TMenubutton",
                  background=[("active", "#2D3748")],
                  foreground=[("active", "#FFFFFF")])
        style.configure("TRadiobutton", background=vault_widgets.SURFACE_BASE, foreground="#E6EDF3")
        style.map("TRadiobutton",
                  background=[("active", "#1C2436")],
                  foreground=[("active", "#FFFFFF")])

        style.configure("TEntry", fieldbackground="#141A26", foreground="#E6EDF3",
                        bordercolor="#2B364E", insertcolor="#00D2FF")
        style.configure("TCombobox", fieldbackground="#141A26", background="#1C2436",
                        foreground="#E6EDF3", arrowcolor="#E6EDF3",
                        bordercolor="#2B364E", selectbackground="#212A3E",
                        selectforeground="#FFFFFF")
        style.map("TCombobox",
                  fieldbackground=[("readonly", "#141A26"), ("disabled", "#0E131C")],
                  background=[("readonly", "#1C2436"), ("active", "#2D3748")],
                  foreground=[("readonly", "#E6EDF3"), ("disabled", "#64748B")],
                  selectbackground=[("readonly", "#141A26")],
                  selectforeground=[("readonly", "#E6EDF3")],
                  arrowcolor=[("readonly", "#E6EDF3")])
        self.root.option_add("*TCombobox*Listbox.background", "#141A26")
        self.root.option_add("*TCombobox*Listbox.foreground", "#E6EDF3")
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#212A3E")
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#00D2FF")

        row_height = self.px(32)
        style.configure("Treeview", rowheight=row_height, font=BASE_FONT,
                        background="#141A26", foreground="#E6EDF3", fieldbackground="#141A26",
                        bordercolor="#212A3E")
        style.configure("Treeview.Heading", background="#1C2436", foreground="#58A6FF",
                        font=("Segoe UI", 10, "bold"))
        style.configure("TNotebook", background=vault_widgets.SURFACE_BASE, bordercolor="#212A3E")
        style.configure("TNotebook.Tab", background="#161D2B", foreground="#8B949E",
                        padding=(3, 1), font=("Segoe UI", 8))
        style.map("TNotebook.Tab", background=[("selected", "#212A3E")],
                  foreground=[("selected", vault_widgets.FOCUS_GLOW)])
        style.layout("Hidden.TNotebook.Tab", [])
        style.configure("Hidden.TNotebook", background=vault_widgets.BG_DEEP,
                        borderwidth=0, tabmargins=0)
        style.configure("TPanedwindow", background=vault_widgets.SURFACE_BASE)

        for state, colour in readiness.STATE_COLORS.items():
            style.configure(f"{state}.TLabel", foreground=colour, font=SUB_FONT)
        # Readiness verdicts get the same treatment, so the tree can colour a
        # row by its verdict rather than leaving the user to read every cell.
        for verdict, colour in preparation.READINESS_COLORS.items():
            self.root.option_add(f"*{verdict}", colour)

    def _build_widgets(self) -> None:
        self._discovery_reports: Dict[str, DiscoveryReport] = {}
        self._selected_profile_indices: Dict[str, int] = {}
        self._gamepad = GamepadPoller()
        self.shell = ModernShell(
            self.root,
            on_scan=self._on_scan,
            on_prepare_travel=self._on_prepare_travel,
            on_select_game=self._on_card_selected,
            on_test_game=self._on_shell_test_game,
            on_filter_changed=self._on_shell_filter_changed,
            on_mode_changed=self._on_shell_mode_changed,
            on_discover_online=self._on_discover_online,
            on_preview_diff=self._on_preview_diff,
            on_apply_safe=self._on_apply_settings,
            on_rollback=self._on_restore_backup,
            on_open_source=lambda url: webbrowser.open(url),
            on_toggle_travel_game=self._on_toggle_travel_game,
            on_export_report=self._show_trip_report,
            on_try_stores=self._on_try_stores,
            on_save_sources=self._on_save_sources,
            on_clear_cache=self._on_clear_discovery_cache,
            on_restore_backup=self._on_restore_backup_by_id,
            on_open_doctor=self._show_doctor,
            on_open_classification=self._show_classification_manager,
            on_open_settings=self._open_settings,
            on_section_changed=self._on_shell_section_changed,
            on_sync_all_sources=self._on_sync_all_sources,
            on_profile_selected=self._on_shell_profile_selected,
            on_run_benchmark=self._on_run_shell_benchmark,
            on_test_selected=self._on_test_selected,
            on_select_all=self._on_select_all,
            on_select_none=self._on_select_none,
            on_select_not_ready=self._on_select_not_ready,
        )
        self.shell.pack(fill="both", expand=True)
        self.shell.settings_view.set_enabled_sources(self.settings.enabled_sources)

        # Unpacked compatibility host for G1-G4 backend-to-GUI test attributes
        self._compat_host = tk.Frame(self.root)
        # Top Header Bar (compat)
        header = ttk.Frame(self._compat_host, padding=(10, 2))
        header.pack(fill="x")
        self.header_frame = header

        # Pack right-side controls FIRST so action buttons never clip at 1280px
        self.prepare_button = ttk.Button(header, text="Prepare for Travel",
                                         style="Accent.TButton",
                                         command=self._on_prepare_travel)
        self.prepare_button.pack(side="right", padx=(4, 0))

        self.test_button = ttk.Button(header, text="Test selected",
                                      style="Chip.TButton",
                                      command=self._on_test_selected)
        self.test_button.pack(side="right", padx=1)

        self.view_toggle_btn = ttk.Button(header, text="View: [Table]",
                                          style="Chip.TButton",
                                          command=self._toggle_view_mode)
        self.view_toggle_btn.pack(side="right", padx=1)

        self.readiness_meter = vault_widgets.ReadinessRingMeter(
            header, size=44, bg=vault_widgets.SURFACE_BASE,
            command=self._on_select_not_ready)
        self.readiness_meter.pack(side="right", padx=(4, 2))

        self.dashboard_label = ttk.Label(header, text="", font=SUB_FONT,
                                         justify="right")
        self.dashboard_label.pack(side="right", padx=(2, 2))

        tools_btn = ttk.Menubutton(header, text="Tools", style="TMenubutton", width=5)
        tools_menu = tk.Menu(
            tools_btn, tearoff=False, background="#141A26", foreground="#E6EDF3",
            activebackground="#212A3E", activeforeground="#00D2FF",
        )
        tools_menu.add_command(label="Launchers…", command=self._show_launchers)
        tools_menu.add_command(label="Classification & exclusions…", command=self._show_classification_manager)
        tools_menu.add_command(label="Diagnostics…", command=self._show_doctor)
        tools_menu.add_command(label="Refresh Host Hardware", command=self.refresh_hardware_context)
        tools_menu.add_command(label="Rehearse offline…", command=self._on_rehearse)
        tools_menu.add_command(label="Trip report…", command=self._show_trip_report)
        tools_menu.add_command(label="Test history…", command=self._show_history)
        tools_menu.add_separator()
        layout_menu = tk.Menu(
            tools_menu, tearoff=False, background="#141A26", foreground="#E6EDF3",
            activebackground="#212A3E", activeforeground="#00D2FF",
        )
        self.layout_mode_var = tk.StringVar(value=self.settings.layout_mode)
        for label_txt, mode_val in (
            ("Auto (Handheld <1360 DIP)", "auto"),
            ("Handheld Mode (Cards + Tray)", "handheld"),
            ("Desktop Mode (Split View)", "desktop"),
        ):
            layout_menu.add_radiobutton(
                label=label_txt, variable=self.layout_mode_var, value=mode_val,
                command=lambda m=mode_val: self._set_layout_mode(m),
            )
        tools_menu.add_cascade(label="Layout mode", menu=layout_menu)
        tools_btn["menu"] = tools_menu
        tools_btn.pack(side="right", padx=2)
        self.tools_button = tools_btn

        ttk.Button(header, text="Settings", style="Chip.TButton",
                   command=self._open_settings).pack(side="right", padx=1)

        self.cancel_button = ttk.Button(header, text="Stop", style="Chip.TButton",
                                        command=self._on_cancel,
                                        state="disabled")
        self.cancel_button.pack(side="right", padx=1)

        self.resume_button = ttk.Button(header, text="Resume", style="Chip.TButton",
                                        command=self._on_resume_travel,
                                        state="disabled")
        self.resume_button.pack(side="right", padx=1)

        self.scan_button = ttk.Button(header, text="Re-scan", style="Chip.TButton",
                                      command=self._on_scan)
        self.scan_button.pack(side="right", padx=1)

        left = ttk.Frame(header)
        left.pack(side="left", fill="x", expand=True)
        ttk.Label(left, text="TravelReady", font=("Segoe UI", 12, "bold")).pack(side="left", anchor="w")
        self.device_badge_label = ttk.Label(left, text="", font=SUB_FONT, foreground="#00D2FF")
        self.device_badge_label.pack(side="left", padx=(4, 0))
        self.verdict_label = ttk.Label(left, text="", font=("Segoe UI", 8))

        # Unified Navigation & Readiness Bar (compat)
        self.artwork = artwork.ArtworkManager(master=self.root)
        toolbar = ttk.Frame(self._compat_host, padding=(10, 2, 10, 2))
        toolbar.pack(fill="x")
        self.toolbar_frame = toolbar

        # Preserve ttk.Notebook contract (mapped & selectable) while rendering
        # compact icon+text LauncherNavBar pills for the user.
        nb_holder = tk.Frame(toolbar, width=1, height=1, bg=vault_widgets.BG_DEEP)
        nb_holder.pack_propagate(False)
        nb_holder.pack(side="left", padx=0)
        self.notebook = ttk.Notebook(nb_holder, style="Hidden.TNotebook", width=1, height=1)
        self.notebook.pack(fill="both", expand=True)
        self.tab_frames: Dict[str, ttk.Frame] = {}
        for tab in readiness.TAB_ORDER:
            frame = ttk.Frame(self.notebook, height=0)
            self.tab_frames[tab] = frame
            self.notebook.add(frame, text=tab)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        self.launcher_nav = vault_widgets.LauncherNavBar(
            toolbar, readiness.TAB_ORDER, on_select=self._on_launcher_nav_select,
            bg=vault_widgets.BG_DEEP,
        )
        self.launcher_nav.pack(side="left", fill="x", expand=True, padx=(0, 6))

        # Dashboard readiness category chips
        self.dashboard_bar = ttk.Frame(toolbar)
        self.dashboard_bar.pack(side="right", padx=(4, 0))
        self.dashboard_buttons: Dict[str, ttk.Button] = {}

        self._build_selection_bar()

        # Pack ALL bottom dock bars (compat)
        self.footer_bar = vault_widgets.ConsoleFooterBar(self._compat_host)
        self.footer_bar.pack(side="bottom", fill="x")

        self.progress = ttk.Progressbar(self.footer_bar.right_slot, mode="determinate", length=60)
        self.progress.pack(side="right", padx=(4, 0))
        self.status_label = tk.Label(
            self.footer_bar.right_slot, text="Ready.", font=vault_widgets.FONT_TINY,
            fg="#94A3B8", bg=self.footer_bar.bg, anchor="w",
        )
        self.status_label.pack(side="right", padx=(4, 0))

        self.bottom_bar = ttk.Frame(self._compat_host, padding=(10, 2))
        self.bottom_bar.pack(side="bottom", fill="x")

        left_bottom = ttk.Frame(self.bottom_bar)
        left_bottom.pack(side="left", fill="x", expand=True)
        self.quick_title = ttk.Label(left_bottom, text="Select a game to inspect readiness",
                                     font=("Segoe UI", 10, "bold"), foreground="#FFFFFF")
        self.quick_title.pack(side="left")
        self.quick_status = ttk.Label(left_bottom, text="", font=SUB_FONT)
        self.quick_status.pack(side="left", padx=8)

        right_bottom = ttk.Frame(self.bottom_bar)
        right_bottom.pack(side="right")
        self.optimisation_btn = ttk.Button(right_bottom, text="Optimisation",
                                           style="Slim.TButton",
                                           command=self._toggle_optimisation_view)
        self.optimisation_btn.pack(side="right", padx=2)
        self.tray_toggle_btn = ttk.Button(right_bottom, text="Details & Telemetry ⌃",
                                          style="Slim.TButton",
                                          command=self._toggle_inspection_tray)
        self.tray_toggle_btn.pack(side="right", padx=2)
        self.quick_smoke_btn = ttk.Button(right_bottom, text="▶ Start check",
                                          style="Slim.TButton",
                                          command=self._on_test_selected)
        self.quick_smoke_btn.pack(side="right", padx=2)

        # Collapsible Inspection Tray (compat)
        self.inspection_tray = ttk.Frame(self._compat_host, padding=(8, 2))
        self.hero_bay = vault_widgets.HeroInspectionBay(
            self.inspection_tray, on_test=self._on_test_selected,
            on_settings=self._open_game_settings,
            on_open_source=self._open_source_url,
            bg=vault_widgets.SURFACE_BASE)
        self.hero_bay.pack(fill="both", expand=True)
        self.inspection_tray.pack_forget()

        # Body (compat)
        body = ttk.PanedWindow(self._compat_host, orient="horizontal")
        self.body = body
        body.pack(fill="both", expand=True, padx=10, pady=2)

        # Handheld Optimisation Workspace (compat)
        self.optimisation_visible = False
        self.handheld_opt_frame = ttk.Frame(self._compat_host)
        self.mode_var = tk.StringVar(value=self.settings.operating_mode)
        self.handheld_opt_view = vault_widgets.OptimisationView(
            self.handheld_opt_frame,
            mode_var=self.mode_var,
            on_mode_change=self._on_mode_changed,
            on_review=self._on_review_settings,
            on_apply=self._on_apply_settings,
            on_restore=self._on_restore_backup,
            on_view_source=self._open_rog_ally_life,
            on_update_source=self._on_update_source,
            source_name=SOURCE_NAME,
            on_back=self._toggle_optimisation_view,
            on_refresh_hardware=self.refresh_hardware_context,
        )
        self.handheld_opt_view.pack(fill="both", expand=True)

        left = ttk.Frame(body)
        body.add(left, weight=3)
        columns = ("launcher", "readiness", "verify", "settings", "last")
        self.tree = ttk.Treeview(left, columns=columns, show="tree headings",
                                 height=5, selectmode="extended")
        self.tree.heading("#0", text="Game")
        self.tree.column("#0", width=self.px(380), minwidth=self.px(220))
        for name, title, width in (("launcher", "Launcher", 96),
                                   ("readiness", "Travel readiness", 150),
                                   ("verify", "Can verify", 96),
                                   ("settings", "Settings", 100),
                                   ("last", "Last checked", 116)):
            self.tree.heading(name, text=title)
            self.tree.column(name, width=self.px(width), anchor="w")
        self.tree_scroll = ttk.Scrollbar(left, orient="vertical",
                                         command=self.tree.yview)
        self.tree.configure(yscrollcommand=self.tree_scroll.set)
        self.card_grid = vault_widgets.GameCardGrid(
            left, on_select=self._on_card_selected,
            on_action=(lambda _k: self._on_test_selected()),
            bg=vault_widgets.BG_DEEP)
        self.view_mode = "cards"
        self.card_grid.pack(side="left", fill="both", expand=True)
        # Note: self.tree remains instantiated and synchronized for tests and Table mode
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        #: Shown in place of the table when there is nothing to list, so an
        #: empty view always explains itself.
        self.empty_label = ttk.Label(left, text="", font=SUB_FONT,
                                     justify="center", anchor="center",
                                     foreground="#94A3B8")

        right = ttk.Notebook(body)
        self.right_notebook = right
        body.add(right, weight=2)

        detail = ttk.Frame(right, padding=8)
        right.add(detail, text="Details")
        self.detail_text = tk.Text(detail, wrap="word", font=BASE_FONT, height=8,
                                   relief="flat", background="#141A26", foreground="#E6EDF3", insertbackground="#00D2FF")
        self.detail_text.pack(fill="both", expand=True)

        optimise = ttk.Frame(right, padding=8)
        self.optimiser_frame = optimise
        right.add(optimise, text="Game settings")
        self._build_optimiser_panel(optimise)

        find = ttk.Frame(right, padding=8)
        right.add(find, text=f"Find in {SOURCE_NAME}")
        self._build_source_search_panel(find)

        diag = ttk.Frame(right, padding=8)
        right.add(diag, text="Diagnostics")
        self._build_diagnostics_bar(diag)
        self.diag_text = tk.Text(diag, wrap="word", font=MONO_FONT, height=8,
                                 relief="flat", background="#1e1e1e", foreground="#e6e6e6")
        self.diag_text.pack(fill="both", expand=True)

        uncounted = ttk.Frame(right, padding=8)
        right.add(uncounted, text="Not counted")
        self._build_not_counted_panel(uncounted)

        try:
            self.body.forget(self.right_notebook)
        except Exception:
            pass

    def _toggle_inspection_tray(self) -> None:
        """Toggle the collapsible inspection telemetry tray."""
        if getattr(self, "tray_visible", False):
            self.inspection_tray.pack_forget()
            self.tray_visible = False
            self.tray_toggle_btn.configure(text="Details & Telemetry ⌃")
        else:
            self.inspection_tray.pack(side="bottom", fill="x", before=self.body,
                                      padx=10, pady=(0, 2))
            self.tray_visible = True
            self.tray_toggle_btn.configure(text="Hide Details ⌄")

    def _set_layout_mode(self, mode: str) -> None:
        self.settings.layout_mode = mode
        if hasattr(self, "layout_mode_var"):
            self.layout_mode_var.set(mode)
        self.settings.save()
        self._apply_responsive_mode()

    def _bind_shortcuts(self) -> None:
        """Bind console/handheld keyboard shortcuts shown in ConsoleFooterBar."""
        def _in_text_input() -> bool:
            w = self.root.focus_get()
            return isinstance(w, (tk.Entry, ttk.Entry, tk.Text))

        def _focus_search(_event=None):
            if _in_text_input():
                return None
            if hasattr(self, "search_box"):
                self.search_box.focus_set()
                self.search_box.selection_range(0, "end")
            return "break"

        def _toggle_view(_event=None):
            if _in_text_input():
                return None
            self._toggle_view_mode()
            return "break"

        def _escape(_event=None):
            if hasattr(self, "search_box") and self.root.focus_get() == self.search_box:
                self.search_var.set("")
                self.card_grid.canvas.focus_set()
                return "break"
            if getattr(self, "tray_visible", False):
                self._toggle_inspection_tray()
                return "break"
            return None

        self.root.bind("<Control-s>", lambda _e: self._open_settings())
        self.root.bind("<Control-p>", lambda _e: self._on_prepare_travel())
        self.root.bind("<slash>", _focus_search)
        self.root.bind("<Key-t>", _toggle_view)
        self.root.bind("<Key-T>", _toggle_view)
        self.root.bind("<Escape>", _escape)

    def _on_window_configure(self, event=None) -> None:
        """Debounced responsive mode evaluator on window resizing."""
        if event and event.widget == self.root:
            if self._resize_after is not None:
                self.root.after_cancel(self._resize_after)
            self._resize_after = self.root.after(120, self._apply_responsive_mode)

    def _apply_responsive_mode(self) -> None:
        """Adapt presentation between Handheld Mode and Desktop Split Mode."""
        self._resize_after = None
        pref = getattr(self.settings, "layout_mode", "auto")
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        if w <= 1:
            w = getattr(self, "_init_w", 1280)
        if h <= 1:
            h = getattr(self, "_init_h", 760)
        scale = vault_widgets.get_dpi_scale(self.root)
        lw = w / scale
        lh = h / scale
        if pref == "desktop" or (
            pref == "auto" and lw >= 1360 and lh >= 760
        ):
            target = "desktop"
        else:
            target = "handheld"

        panes = list(self.body.panes()) if hasattr(self, "body") else []
        right_mapped = str(self.right_notebook) in panes if hasattr(self, "right_notebook") else False

        if target == "desktop":
            if getattr(self, "optimisation_visible", False):
                self.handheld_opt_frame.pack_forget()
                self.body.pack(fill="both", expand=True, padx=10, pady=2)
                self.optimisation_visible = False
                self.optimisation_btn.configure(text="Optimisation")
            if getattr(self, "tray_visible", False):
                self.inspection_tray.pack_forget()
                self.tray_visible = False
                self.tray_toggle_btn.configure(text="Details & Telemetry ⌃")
            if hasattr(self, "right_notebook") and not right_mapped:
                self.body.add(self.right_notebook, weight=2)
                self.root.after(20, self._position_desktop_split)
        else:
            if getattr(self, "view_mode", "cards") != "table" and hasattr(self, "right_notebook") and right_mapped:
                try:
                    self.body.forget(self.right_notebook)
                except Exception:
                    pass

        self.ui_mode = target

    def _position_desktop_split(self) -> None:
        """Keep card grid around 62% width when desktop split view opens."""
        if getattr(self, "ui_mode", "handheld") != "desktop" or not hasattr(self, "body"):
            return
        try:
            self.body.update_idletasks()
            if len(self.body.panes()) < 2:
                return
            bw = self.body.winfo_width()
            if bw > 400:
                self.body.sashpos(0, int(bw * 0.62))
        except Exception:
            pass

    def _build_selection_bar(self) -> None:
        """Search, filter, sort and bulk selection.

        A library of 150 games is not usable if preparing a subset means
        clicking each one, so every control here works on the *visible* games:
        selecting all while the Steam tab and a search are active selects those
        games and no others.
        """
        bar = ttk.Frame(self._compat_host, padding=(10, 2))
        bar.pack(fill="x")
        self.selection_bar = bar

        ttk.Label(bar, text="Search:", font=SUB_FONT).pack(side="left", padx=(0, 3))
        self.search_var = tk.StringVar()
        search_box = ttk.Entry(bar, textvariable=self.search_var, width=14)
        self.search_box = search_box
        search_box.pack(side="left", padx=(0, 6))
        # Filtering is cheap (it reads cached verdicts), but rebuilding the
        # tree on every keystroke is not: coalesce bursts of typing.
        self.search_var.trace_add("write", lambda *_: self._on_search_typed())
        self._search_after: Optional[str] = None

        ttk.Label(bar, text="Show:", font=SUB_FONT).pack(side="left", padx=(0, 3))
        self.filter_var = tk.StringVar(value=appstate.FILTER_ALL)
        filter_box = ttk.Combobox(bar, textvariable=self.filter_var, width=12,
                                  state="readonly", values=list(appstate.FILTERS))
        filter_box.pack(side="left", padx=(0, 6))
        filter_box.bind("<<ComboboxSelected>>",
                        lambda _e: self._on_view_changed(filter=self.filter_var.get()))

        ttk.Label(bar, text="Sort:", font=SUB_FONT).pack(side="left", padx=(0, 3))
        self.sort_var = tk.StringVar(value=appstate.SORT_NAME)
        sort_box = ttk.Combobox(bar, textvariable=self.sort_var, width=8,
                                state="readonly", values=list(appstate.SORTS))
        sort_box.pack(side="left", padx=(0, 6))
        sort_box.bind("<<ComboboxSelected>>",
                      lambda _e: self._on_view_changed(sort=self.sort_var.get()))

        ttk.Button(bar, text="All", style="Slim.TButton",
                   command=self._on_select_all).pack(side="left", padx=2)
        ttk.Button(bar, text="None", style="Slim.TButton",
                   command=self._on_select_none).pack(side="left", padx=2)
        ttk.Button(bar, text="Invert", style="Slim.TButton",
                   command=self._on_invert_selection).pack(side="left", padx=2)
        ttk.Button(bar, text="Not ready", style="Slim.TButton",
                   command=self._on_select_not_ready).pack(side="left", padx=2)

        self.selection_label = ttk.Label(bar, text="0 selected",
                                         font=SUB_FONT)
        self.selection_label.pack(side="right")

        # Ctrl+A anywhere in the window selects everything currently visible.
        self.root.bind_all("<Control-a>", self._on_ctrl_a)
        self.root.bind_all("<Control-A>", self._on_ctrl_a)
        self.root.bind_all("<Control-s>", self._on_ctrl_s)
        self.root.bind_all("<Control-S>", self._on_ctrl_s)
        self.root.bind_all("<Control-p>", self._on_ctrl_p)
        self.root.bind_all("<Control-P>", self._on_ctrl_p)
        self.root.bind_all("<t>", self._on_key_t)
        self.root.bind_all("<T>", self._on_key_t)
        self.root.bind_all("<slash>", self._on_key_slash)

    # -- view controls -----------------------------------------------------

    def _on_search_typed(self) -> None:
        if self._search_after is not None:
            self.root.after_cancel(self._search_after)
        self._search_after = self.root.after(
            180, lambda: self._on_view_changed(search=self.search_var.get()))

    def _on_view_changed(self, **change) -> None:
        self._search_after = None
        self.state.set_view(**change)
        self._refresh()

    def _on_ctrl_a(self, event=None):
        """Select every visible game — unless the user is typing in a box."""
        # Tk delivers a key press to the focused widget, so the event names it.
        # Asking the window system instead returns None whenever the window is
        # not in the foreground, which Windows does not guarantee.
        widget = getattr(event, "widget", None) or self.root.focus_get()
        if isinstance(widget, (ttk.Entry, tk.Entry, tk.Text)):
            return None
        self._on_select_all()
        return "break"

    def _on_ctrl_s(self, _event=None) -> str:
        self._open_settings()
        return "break"

    def _on_ctrl_p(self, _event=None) -> str:
        self._on_prepare_travel()
        return "break"

    def _on_key_t(self, event=None) -> Optional[str]:
        widget = getattr(event, "widget", None) or self.root.focus_get()
        if isinstance(widget, (ttk.Entry, tk.Entry, tk.Text)):
            return None
        self._toggle_view_mode()
        return "break"

    def _on_key_slash(self, event=None) -> Optional[str]:
        widget = getattr(event, "widget", None) or self.root.focus_get()
        if isinstance(widget, (ttk.Entry, tk.Entry, tk.Text)):
            return None
        if hasattr(self, "search_box"):
            self.search_box.focus_set()
            self.search_box.select_range(0, tk.END)
        return "break"

    def _on_select_all(self) -> None:
        self.state.select_all_visible()
        self._apply_selection_to_tree()

    def _on_select_none(self) -> None:
        self.state.select_none()
        self._apply_selection_to_tree()

    def _on_invert_selection(self) -> None:
        self.state.invert_selection()
        self._apply_selection_to_tree()

    def _on_select_not_ready(self) -> None:
        """Select what still needs work — never what merely could not be checked.

        UNKNOWN is not NOT-READY: a game whose readiness could not be
        determined is not silently swept into a batch of fixes.
        """
        self.state.select_where(
            lambda i: self.state.report_for(i).readiness in (
                preparation.ACTION_REQUIRED, preparation.READY_WITH_WARNINGS))
        self._apply_selection_to_tree()
        self._on_select()

    def _apply_selection_to_tree(self) -> None:
        """Mirror the model's selection into the tree widget and card grid."""
        wanted = self.state.selection
        iids = [iid for iid, ident in self.iid_to_identity.items()
                if ident.key in wanted]
        self.tree.selection_set(iids)
        self._update_selection_label()
        if hasattr(self, "card_grid"):
            sel_k = list(wanted)[0] if wanted else None
            self.card_grid.selected_key = sel_k
            if sel_k:
                for idx, c in enumerate(self.card_grid.cards):
                    if c.key == sel_k:
                        self.card_grid.focused_idx = idx
                        break
            self.card_grid.render()

    def _update_selection_label(self) -> None:
        count = self.state.selection_count
        visible = len(self.state.visible())
        if count == 0:
            text = f"0/{visible} selected"
        else:
            text = f"{count}/{visible} selected"
        self.selection_label.configure(text=text)

    def _build_diagnostics_bar(self, parent: ttk.Frame) -> None:
        """Controls for getting the activity log out of the application."""
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Button(bar, text="Copy log", style="Slim.TButton",
                   command=self._on_copy_log).pack(side="left", padx=2)
        ttk.Button(bar, text="Open data folder", style="Slim.TButton",
                   command=self._on_open_log_folder).pack(side="left", padx=2)
        ttk.Button(bar, text="Save log…", style="Slim.TButton",
                   command=self._on_save_log).pack(side="left", padx=2)
        ttk.Button(bar, text="Clear", style="Slim.TButton",
                   command=self._on_clear_log).pack(side="left", padx=2)
        ttk.Label(parent, text="Logs never contain credentials or tokens.",
                  font=SUB_FONT, foreground="#8B949E").pack(anchor="w", pady=(0, 4))

    def diagnostics_text(self) -> str:
        """The activity log, with an environment header, ready to share.

        TravelReady holds no credentials or tokens — it reads a public site
        anonymously and never authenticates — so there is nothing of that kind
        to leak here. What the log *does* contain is file paths, which include
        the Windows user name, so the home directory is abbreviated before
        this text leaves the application.
        """
        header = [
            f"TravelReady {__version__}",
            f"Frozen executable: {'yes' if apppaths.is_frozen() else 'no'}",
            f"Data folder: {redact_paths(str(apppaths.data_dir()))}",
            f"Library: {redact_paths(str(self._library_path()))}",
            f"Device: {self.device.name} ({self.device.origin}: {self.device.reason})",
            f"{SOURCE_NAME} sync: "
            f"{'on' if preferences.rogallylife_sync_allowed() else 'off'}",
            f"Operating mode: {self.settings.operating_mode}",
            f"Games in library: {len(self.entries)} "
            f"({len(self.identities)} games, {len(self.state.non_games)} other)",
            f"{SOURCE_NAME} cache: {self.source_cache.stats().get('entries', 0)} games",
            "",
        ]
        body = self.diag_text.get("1.0", "end").rstrip()
        return "\n".join(header) + "\n" + redact_paths(body) + "\n"

    def _on_copy_log(self) -> None:
        text = self.diagnostics_text()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._set_status(f"Diagnostics copied to the clipboard "
                         f"({len(text.splitlines())} lines).")

    def _on_open_log_folder(self) -> None:
        """Show the data folder in Explorer.

        Uses the same shell-open route as launching a game: no command line is
        built, so nothing in the path can be interpreted as a second command.
        """
        folder = apppaths.data_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            opener = getattr(os, "startfile", None)
            if opener is not None:
                opener(str(folder))
            else:
                webbrowser.open(folder.as_uri())
            self._set_status(f"Opened {redact_paths(str(folder))}.")
        except OSError as exc:
            messagebox.showerror(
                "Could not open the folder",
                f"{folder}\n\n{type(exc).__name__}: {exc}")

    def _on_save_log(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save diagnostics", defaultextension=".txt",
            initialfile="travelready-diagnostics.txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            Path(path).write_text(self.diagnostics_text(), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Could not save the log",
                                 f"{path}\n\n{type(exc).__name__}: {exc}")
            return
        self._set_status(f"Diagnostics saved to {Path(path).name}.")

    def _on_clear_log(self) -> None:
        self.diag_text.configure(state="normal")
        self.diag_text.delete("1.0", "end")
        self.diag_text.configure(state="disabled")
        self._set_status("Activity log cleared.")

    def _build_source_search_panel(self, parent: ttk.Frame) -> None:
        """Search the recommendation source, whether or not a game is installed.

        This is a *reference* view. Looking up a game you do not own, or that
        TravelReady did not detect, must never add it to the library: the
        library records what is installed on this device, and a search result
        is not evidence of that. Nothing here writes ``games.json``.
        """
        ttk.Label(parent, text=f"Search {SOURCE_NAME} for a game's recommended "
                               f"settings.", font=SUB_FONT).pack(anchor="w")

        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=6)
        self.source_search_var = tk.StringVar()
        box = ttk.Entry(bar, textvariable=self.source_search_var)
        box.pack(side="left", fill="x", expand=True)
        box.bind("<Return>", lambda _e: self._on_source_search())
        ttk.Button(bar, text="Search",
                   command=self._on_source_search).pack(side="left", padx=4)

        columns = ("installed", "profiles", "updated")
        self.source_results = ttk.Treeview(parent, columns=columns,
                                           show="tree headings", height=8,
                                           selectmode="browse")
        self.source_results.heading("#0", text="Game")
        self.source_results.column("#0", width=self.px(240), minwidth=self.px(160))
        for name, title, width in (("installed", "In your library", 110),
                                   ("profiles", "Profiles", 70),
                                   ("updated", "Source updated", 110)):
            self.source_results.heading(name, text=title)
            self.source_results.column(name, width=self.px(width), anchor="w")
        self.source_results.pack(fill="both", expand=True)
        self.source_results.bind("<<TreeviewSelect>>", self._on_source_result_selected)
        #: row id -> the catalogue entry it shows. Kept apart from the library
        #: on purpose: these games are not claimed to be installed.
        self.source_result_games: Dict[str, object] = {}

        self.source_detail = tk.Text(parent, wrap="word", font=BASE_FONT, height=12,
                                     relief="flat", background="#141A26", foreground="#E6EDF3", insertbackground="#00D2FF")
        self.source_detail.pack(fill="both", expand=True, pady=(6, 0))
        self._set_text(self.source_detail,
                       f"Type a game's name and press Search.\n\n"
                       f"This searches the {SOURCE_NAME} data cached on this "
                       f"device, so it works offline. Results are for reference: "
                       f"looking a game up here never adds it to your library.")

    def _on_source_search(self) -> None:
        term = self.source_search_var.get().strip()
        self.source_results.delete(*self.source_results.get_children())
        self.source_result_games.clear()
        if not term:
            return

        matches = self.resolver.search(term, limit=25)
        # Which results correspond to games already in the library? Reported,
        # never acted on.
        installed = {m.canonical_title.lower() for m in self.identities}
        for confidence, game in matches:
            mine = "yes" if game.title.lower() in installed else "no"
            iid = self.source_results.insert(
                "", "end", text=game.title,
                values=(mine, len(game.profiles), game.last_updated or "unknown"))
            self.source_result_games[iid] = game

        if not matches:
            stats = self.source_cache.stats()
            if not stats.get("entries"):
                message = (
                    f"No {SOURCE_NAME} data is cached on this device yet, so "
                    f"there is nothing to search.\n\n"
                    f"Press “Update {SOURCE_NAME}” to download it. "
                    f"This is not a statement that these games have no "
                    f"recommendations — nothing has been checked yet.")
            else:
                message = (
                    f"No game matching “{term}” is in the "
                    f"{SOURCE_NAME} data cached here ({stats['entries']} games).\n\n"
                    f"The source may cover it without this cache being current; "
                    f"run an update, or try a shorter part of the name.")
            self._set_text(self.source_detail, message)
            self._set_status(f"No {SOURCE_NAME} match for “{term}”.")
        else:
            self._set_status(f"{len(matches)} {SOURCE_NAME} result(s) "
                             f"for “{term}”.")

    def _on_source_result_selected(self, _event=None) -> None:
        selected = self.source_results.selection()
        if not selected:
            return
        game = self.source_result_games.get(selected[0])
        if game is None:
            return
        self._set_text(self.source_detail, self._describe_source_game(game))

    def _describe_source_game(self, game) -> str:
        """The published recommendation for one catalogue game, verbatim.

        Settings are shown exactly as the source published them. Nothing is
        extrapolated for a device or a profile the source did not cover.
        """
        lines = [game.title, ""]
        lines.append(f"Source:         {SOURCE_NAME}")
        lines.append(f"URL:            {game.source_url}")
        if game.last_updated:
            lines.append(f"Source updated: {game.last_updated}")
        lines.append(f"Device family:  {game.device_family}")
        lines.append("")

        if not game.profiles:
            lines.append("This page is in the cache, but no usable settings table "
                         "could be read from it.")
            lines.append("")
            lines.append("That is a fact about the page, not a recommendation to "
                         "leave the game unconfigured.")
            return "\n".join(lines)

        selection = ral_select.select_profile(
            game, self.settings.operating_mode,
            max_watts=self.settings.max_watts or None)
        for profile in game.profiles:
            marker = ("  ← best for "
                      f"{self.settings.operating_mode}"
                      if selection.profile is profile else "")
            lines.append(f"{profile.label}{marker}")
            for setting in profile.settings:
                lines.append(f"    {setting.label:<26} {setting.value}")
            lines.append("")

        if selection.reason:
            lines.append(f"Chosen profile: {selection.reason}")
            lines.append("")

        if game.title.lower() in {i.canonical_title.lower() for i in self.identities}:
            lines.append("This game is in your library — open it in the game list "
                         "to compare these settings with the ones on disk.")
        else:
            lines.append("This game is not in your library. TravelReady only "
                         "changes settings for games it found installed on this "
                         "device, and searching here does not add it.")
        return "\n".join(lines)

    def _build_optimiser_panel(self, parent: ttk.Frame) -> None:
        if not hasattr(self, "mode_var"):
            self.mode_var = tk.StringVar(value=self.settings.operating_mode)
        view = vault_widgets.OptimisationView(
            parent,
            mode_var=self.mode_var,
            on_mode_change=self._on_mode_changed,
            on_review=self._on_review_settings,
            on_apply=self._on_apply_settings,
            on_restore=self._on_restore_backup,
            on_view_source=self._open_rog_ally_life,
            on_update_source=self._on_update_source,
            source_name=SOURCE_NAME,
            on_refresh_hardware=self.refresh_hardware_context,
            compact=True,
        )
        # Which device recommendations are judged against: every status badge
        # in a plan depends on it.
        device_bar = ttk.Frame(parent)
        device_bar.pack(fill="x", pady=(0, 6))
        ttk.Button(device_bar, text="Change device…",
                   command=self._open_settings).pack(side="right", padx=3)
        self.device_label = ttk.Label(device_bar, text=self._device_summary(),
                                      font=SUB_FONT, wraplength=440, justify="left")
        self.device_label.pack(side="left", fill="x", expand=True)
        view.pack(fill="both", expand=True)
        self.desktop_opt_view = view
        self.source_label = view.source_label
        self.apply_button = view.apply_button
        self.view_source_button = view.view_source_button
        self.settings_text = view.settings_text
        self._update_source_label()
        intro = (
            "Select a game, then choose 'Inspect & Preview Diff'.\n\n"
            "Recommendations come from ROG Ally Life. Nothing is ever "
            "changed without showing you the exact diff and asking first."
        )
        self._set_text(self.settings_text, intro)
        if hasattr(self, "handheld_opt_view"):
            self._set_text(self.handheld_opt_view.settings_text, intro)

    def _update_source_label(self) -> None:
        stats = self.source_cache.stats()
        last = stats["last_sync"][:10] if stats["last_sync"] else "never synced"
        sync = "" if preferences.rogallylife_sync_allowed() else " · sync off"
        msg = f"{SOURCE_NAME}: {stats['files']} games, {last}{sync}"
        self.source_label.configure(text=msg)
        if hasattr(self, "handheld_opt_view"):
            self.handheld_opt_view.source_label.configure(text=msg)

    def _device_summary(self) -> str:
        """``Device: ROG Ally X · Ryzen Z1 Extreme · 24 GB · on battery``."""
        parts = [f"Device: {self.device.name}"]
        spec = self.environment.device
        if spec is not None:
            if spec.cpu:
                parts.append(spec.cpu.replace("AMD ", "").split(" w/")[0])
            if spec.ram_installed_gb:
                parts.append(f"{spec.ram_installed_gb:g} GB")
            if spec.power_source == device_mod.POWER_BATTERY:
                parts.append("on battery")
            elif spec.power_source == device_mod.POWER_AC:
                parts.append("plugged in")
        if self.device.origin in ("override", "environment"):
            parts.append("chosen in Settings")
        if self.device.device_class == DEVICE_UNKNOWN:
            parts.append("reference only")
        return " · ".join(parts)

    def _set_device(self, device_class: str) -> None:
        """Store the device choice ('' = detect) and re-judge every plan."""
        preferences.set_device_override(device_class)
        self.refresh_hardware_context()     # so the badge and views follow
        env = self.environment
        self.device = device_mod.resolve_device(
            spec=env.device if env.device is not None else device_mod.DeviceSpec())
        self.resolver = self._build_resolver()
        self.current_plan = None
        if hasattr(self, "apply_button"):
            self.apply_button.configure(state="disabled")
        if hasattr(self, "device_label"):
            self.device_label.configure(text=self._device_summary())
        self._log(f"Device: {self.device.name} ({self.device.reason})")

    def _on_mode_changed(self) -> None:
        self.settings.operating_mode = self.mode_var.get()
        self.settings.save()
        self.resolver = self._build_resolver()
        self.current_plan = None
        self.apply_button.configure(state="disabled")
        self._log(f"Operating mode set to {self.settings.operating_mode}.")
        self._sync_optimisation_for_selection()

    def _on_update_source(self) -> None:
        """Refresh the recommendation cache in the background.

        The stop event reaches ``sync`` itself, so Cancel stops the run at its
        next checkpoint instead of merely greying out a button; the deadline
        means an unresponsive source ends the run rather than the session.

        Nothing is requested while ROG Ally Life sync is off; the button then
        explains why and where to change it.
        """
        if not preferences.rogallylife_sync_allowed():
            messagebox.showinfo(
                f"{SOURCE_NAME} sync is off",
                f"GameReady does not download from {SOURCE_NAME} until you record "
                f"that you have permission to.\n\nThe site asks automated agents not "
                f"to reuse its content, says it depends on direct visits, and offers "
                f"no API or licence.\n\nYou can still open any game's page with "
                f"'View source'. Recommendations already cached keep working.\n\n"
                f"To turn sync on after you have permission, use Settings.")
            self._set_status(f"{SOURCE_NAME} sync is off — nothing was downloaded.")
            return
        family = ral_bridge.reference_family_for(self.device.device_class)

        def work() -> None:
            try:
                cache = ProfileCache()
                report = ral_sync.sync(
                    RogAllyLifeClient(), cache,
                    device_family=family,
                    # Stages go to the status line as well as the log, so the
                    # window says what it is doing rather than only "Updating…".
                    progress=lambda m: self.ui_queue.put(("stage", m)),
                    on_item=lambda done, total:
                        self.ui_queue.put(("progress", (done, total))),
                    stop_event=self.cancel_event)
                self.ui_queue.put(("source_synced", report))
            except Exception as exc:
                # Report the failure; never let it read as "no recommendations".
                self.ui_queue.put(("source_failed", exc))

        self._start_worker(work, f"Updating {SOURCE_NAME}\u2026")

    def _on_source_synced(self, report) -> None:
        """A sync finished \u2014 possibly partially. The library is untouched.

        This handler once contained lines spliced in from ``__init__`` by a bad
        search-and-replace, including ``self.identities = []``, so a successful
        update emptied the game list. Re-reading the cache invalidates only
        what depends on the source: the resolver and the cached verdicts.
        """
        self._worker_finished()
        self._log(report.describe())
        self.source_cache = ProfileCache()
        self.resolver = self._build_resolver()
        self.state.source_synced(report)
        self._update_source_label()

        if getattr(report, "not_permitted", False):
            # Sync was turned off between the click and the run.
            self._set_status(f"{SOURCE_NAME} sync is off — nothing was downloaded.")
            return
        if report.blocked:
            messagebox.showwarning(
                f"{SOURCE_NAME} unreachable",
                f"Could not reach {SOURCE_BASE}.\n\nAnything already cached still "
                f"works offline. Check your connection and try again.")
            self._set_status(f"{SOURCE_NAME} unreachable \u2014 using cached data.")
        elif report.cancelled:
            self._set_status(f"Update cancelled after {report.duration:.0f}s. "
                             f"{report.changed} profile(s) updated before stopping.")
        elif report.timed_out:
            messagebox.showwarning(
                f"{SOURCE_NAME} update incomplete",
                f"The update stopped after {report.duration:.0f}s without "
                f"finishing.\n\nWhat was fetched has been saved, and the rest of "
                f"the cache is unchanged. Running the update again will carry on "
                f"from where it stopped.")
            self._set_status("Update incomplete \u2014 run it again to continue.")
        else:
            messagebox.showinfo(f"{SOURCE_NAME} updated", report.describe())
            self._set_status(f"Update finished in {report.duration:.0f}s: "
                             f"{report.changed} changed, "
                             f"{len(report.unchanged)} unchanged.")

    def _on_source_failed(self, exc: BaseException) -> None:
        """The update raised. Say what went wrong, and keep the cached data.

        "We could not reach the source" is not "this game has no
        recommendations", and the two must never look the same.
        """
        self._worker_finished()
        detail = f"{type(exc).__name__}: {exc}".strip()
        self._log(f"{SOURCE_NAME} update failed. {detail}")
        self._set_status(f"{SOURCE_NAME} update failed \u2014 cached data still in use.")
        messagebox.showerror(
            f"{SOURCE_NAME} update failed",
            f"The update could not be completed.\n\n{detail}\n\n"
            f"Your cached recommendations are unchanged and still available "
            f"offline. This is a problem reaching the source, not a sign that "
            f"these games have no recommendations.")

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _set_text(widget: tk.Text, content: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        widget.configure(state="disabled")

    def _log(self, message: str) -> None:
        self.diag_text.configure(state="normal")
        self.diag_text.insert("end", message.rstrip() + "\n")
        self.diag_text.see("end")
        self.diag_text.configure(state="disabled")

    def _set_status(self, message: str) -> None:
        self.status_label.configure(text=message)

    def _library_path(self) -> Path:
        return data_file(LIBRARY_FILE)

    @property
    def _busy(self) -> bool:
        """Is a background operation running?

        The runner is the authority. Asking the thread would report a worker
        that has returned but whose outcome has not been delivered yet as
        finished, and a second task started in that window would race the
        first one's handler.
        """
        return self.runner.busy

    # -- library -----------------------------------------------------------

    def _load_library(self) -> None:
        entries, message = load_library(self._library_path())
        self.entries = entries
        self._report_non_games()
        self._log(message)
        self._set_status(message)
        self._refresh()
        saved = prepare_run.load_run()
        self.resume_button.configure(
            state="normal" if (saved and saved.resumable) else "disabled")
        if saved and saved.resumable:
            self._log(f"An interrupted preparation run is saved: "
                      f"{saved.completed} of {saved.total} done. Press Resume.")
            self.root.after(800, lambda: self._offer_resume(saved))

    def _offer_resume(self, saved) -> None:
        if messagebox.askyesno(
                "Continue?", f"A preparation run stopped at {saved.completed} of "
                             f"{saved.total} games. Continue it now?"):
            self._on_resume_travel()

    # -- not counted as games ------------------------------------------------

    def _build_not_counted_panel(self, parent: ttk.Frame) -> None:
        """Everything found that is not counted as a game, with the reason.

        A game needs positive evidence to be counted, so a real game without
        any can land here. Marking it counts it from then on: a re-scan never
        clears the mark.
        """
        ttk.Label(parent, font=SUB_FONT, justify="left", wraplength=self.px(440),
                  text="Found on this PC but not counted as games, so TravelReady "
                       "never tests or starts them. If one is a game, select it "
                       "and press Count as a game.").pack(anchor="w")
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=self.px(6))
        ttk.Button(bar, text="Count as a game",
                   command=self._on_count_as_game).pack(side="left")
        ttk.Button(bar, text="Don't count the selected game",
                   command=self._on_dont_count_selected).pack(side="left", padx=4)
        self.uncounted_tree = ttk.Treeview(parent, columns=("reason",),
                                           show="tree headings", selectmode="extended")
        self.uncounted_tree.heading("#0", text="Name")
        self.uncounted_tree.heading("reason", text="Why it is not counted")
        self.uncounted_tree.column("#0", width=self.px(220), minwidth=self.px(140))
        self.uncounted_tree.column("reason", width=self.px(420), anchor="w")
        self.uncounted_tree.pack(fill="both", expand=True)
        #: row id -> the library entry it shows.
        self.iid_to_uncounted: Dict[str, GameEntry] = {}

    def _refresh_not_counted(self) -> None:
        self.uncounted_tree.delete(*self.uncounted_tree.get_children())
        self.iid_to_uncounted.clear()
        for entry in sorted(self.state.non_games, key=lambda e: e.name.lower()):
            reason = classification.classify_entry(entry).reason
            iid = self.uncounted_tree.insert("", "end", text=entry.name,
                                             values=(reason,))
            self.iid_to_uncounted[iid] = entry

    def _set_category_override(self, entries: Sequence[GameEntry], value: str,
                               done: str, store=None) -> None:
        for entry in entries:
            classification.set_override(entry, value, store)
        self.entries = list(self.entries)        # rebuilds games and non-games
        self._save_library()
        names = ", ".join(sorted({e.name for e in entries}))
        self._log(f"{done}: {names}")
        self._set_status(f"{done}: {names}")

    def _on_count_as_game(self) -> None:
        entries = [self.iid_to_uncounted[iid] for iid in self.uncounted_tree.selection()
                   if iid in self.iid_to_uncounted]
        if not entries:
            messagebox.showinfo("Nothing selected",
                                "Select one or more entries in the Not counted list first.")
            return
        self._set_category_override(entries, classification.OVERRIDE_GAME,
                                    "Now counted as a game")

    def _on_dont_count_selected(self) -> None:
        entries = [installation.entry for identity in self._selected_identities()
                   for installation in identity.installations]
        if not entries:
            messagebox.showinfo("Nothing selected",
                                "Select one or more games in the game list first.")
            return
        self._set_category_override(entries, classification.OVERRIDE_NOT_GAME,
                                    "No longer counted as a game")

    def _report_non_games(self) -> None:
        non_games = self.state.non_games
        if non_games:
            self._log(f"{len(non_games)} entries are not counted as games (launchers, "
                      f"Windows tools, other software, or nothing showed they are "
                      f"games). The Not counted tab lists them, and can count one.")

    def _report_for(self, identity) -> preparation.PreparationReport:
        """Readiness for one game, computed once and cached by the model."""
        return self.state.report_for(identity)

    def _save_library(self) -> None:
        save_library(self.entries, self._library_path())

    def _visible_identities(self):
        """The games the current tab, search and filter admit."""
        return self.state.visible()

    def _restore_selection(self) -> None:
        """Re-apply the model's selection after the tree is rebuilt."""
        wanted = self.state.selection
        iids = [iid for iid, ident in self.iid_to_identity.items()
                if ident.key in wanted]
        if iids:
            self.tree.selection_set(iids)
        self._update_selection_label()

    def _update_empty_state(self) -> None:
        """Say why the list is empty, and what to do about it.

        An empty table with no explanation is indistinguishable from a broken
        one, and the three reasons need three different actions.
        """
        if self.tree.get_children():
            if self.empty_label.winfo_manager():
                self.empty_label.pack_forget()
                self.tree.pack(side="left", fill="both", expand=True)
                self.tree_scroll.pack(side="right", fill="y")
            return
        # Replace the table rather than leaving an empty one below the text:
        # an empty grid reads as a failure even when the message explains it.
        self.tree.pack_forget()
        self.tree_scroll.pack_forget()
        if not self.identities:
            text = ("No games in the library yet.\n\n"
                    "Press Re-scan to look for installed games.")
        elif self.state.search.strip():
            text = (f"No game matches “{self.state.search.strip()}” "
                    f"in this tab.\n\nClear the search, or choose the All tab.")
        elif self.state.filter != appstate.FILTER_ALL:
            text = (f"No game in this tab is “{self.state.filter}”.\n\n"
                    f"Choose a different filter to see the rest.")
        else:
            text = ("No games for this launcher.\n\n"
                    "The All tab shows everything in the library.")
        self.empty_label.configure(text=text)
        if not self.empty_label.winfo_ismapped():
            self.empty_label.pack(fill="both", expand=True, pady=24)

    def _visible_entries(self) -> List[GameEntry]:
        return [i.best_installation().entry for i in self._visible_identities()
                if i.best_installation()]

    def _selected_identities(self):
        return [self.iid_to_identity[iid] for iid in self.tree.selection()
                if iid in self.iid_to_identity]

    def _selected_entries(self) -> List[GameEntry]:
        return [i.best_installation().entry for i in self._selected_identities()
                if i.best_installation()]

    def _refresh(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self.iid_to_identity.clear()
        settings_labels = {
            "PREPARATION_COMPLETE": "optimised",
            "CHANGES_AVAILABLE": "changes",
            "CONFIG_UNSUPPORTED": "advisory",
            "CONFIG_NOT_FOUND": "missing cfg",
            "CONFIG_INSPECTED": "inspected",
            "PROFILE_AVAILABLE": "profile",
            "NO_PROFILE": "none",
            "NOT_CHECKED": "not checked",
            "PASS": "profile",
            "WARN": "none",
            "UNKNOWN": "not checked",
            "NOT_APPLICABLE": "-",
        }
        cards_list = []
        for identity in self.state.visible():
            installation = identity.best_installation()
            if installation is None:
                continue
            report = self._report_for(identity)
            verify = "yes" if installation.can_verify else "manual"
            launcher = "+".join(identity.launchers)
            cfg_state = getattr(report, "config_state", "")
            s_label = settings_labels.get(cfg_state, settings_labels.get(report.settings_state, "-"))
            iid = self.tree.insert(
                "", "end", text=identity.canonical_title,
                values=(launcher, report.readiness.replace("_", " ").title(),
                        verify,
                        s_label,
                        readiness.age_text(installation.entry)),
                tags=(report.readiness,))
            self.iid_to_identity[iid] = identity
            if hasattr(self, "card_grid"):
                prof_hint = ""
                if cfg_state == "PREPARATION_COMPLETE":
                    prof_hint = "Optimised"
                elif cfg_state == "CHANGES_AVAILABLE":
                    prof_hint = "Ally profile"
                elif s_label not in ("-", "none", "not checked"):
                    prof_hint = f"Cfg: {s_label}"
                art_photo = self.artwork.get_photo(installation.entry) if hasattr(self, "artwork") else None
                verify_str = (
                    "Auto-verify" if installation.can_verify
                    else ("Hybrid verify" if installation.entry.verification == "hybrid" else "Manual verify")
                )
                cards_list.append(vault_widgets.GameCard(
                    key=identity.key,
                    title=identity.canonical_title,
                    launcher=launcher,
                    readiness=report.readiness,
                    settings_state=cfg_state or report.settings_state,
                    can_verify=bool(installation.can_verify),
                    profile_hint=prof_hint,
                    tested=bool(installation.entry.last_result),
                    verify_label=verify_str,
                    artwork=art_photo,
                ))
        for verdict, colour in preparation.READINESS_COLORS.items():
            self.tree.tag_configure(verdict, foreground=colour)
        # A repaint must not silently drop the user's selection: re-apply it
        # to the rows that are still on screen.
        self._restore_selection()
        if hasattr(self, "card_grid"):
            sel_keys = list(self.state.selection)
            sel_k = sel_keys[0] if sel_keys else None
            self.card_grid.set_games(cards_list, selected_key=sel_k)
        self._update_empty_state()
        self._update_tab_labels()
        self._update_dashboard()
        if hasattr(self, "shell"):
            self._sync_shell_views()

    def _update_tab_labels(self) -> None:
        counts = readiness.tab_counts(
            [i.best_installation().entry for i in self.identities
             if i.best_installation()])
        for index, tab in enumerate(readiness.TAB_ORDER):
            label = f"{tab} ({counts[tab]})" if counts[tab] else tab
            self.notebook.tab(index, text=label)
        if hasattr(self, "launcher_nav"):
            self.launcher_nav.set_counts(counts)

    def _on_launcher_nav_select(self, tab_name: str) -> None:
        if tab_name in readiness.TAB_ORDER:
            idx = readiness.TAB_ORDER.index(tab_name)
            self.notebook.select(idx)

    def _update_dashboard(self) -> None:
        """Counts for the current tab, by readiness, each one clickable.

        "Cannot determine" is its own category throughout. A game that has not
        been checked is never counted as not ready, never folded into the
        number needing attention, and never blocks the all-clear on its own —
        it is reported as exactly what it is.
        """
        # Count against the tab, not the active filter: a dashboard that only
        # counted what the filter already showed would always read 100%.
        identities = self._tab_identities()
        reports = [self._report_for(i) for i in identities]
        counts = preparation.summarise(reports)
        self.dashboard_label.configure(text=f"{counts['total']} game(s)")
        if hasattr(self, "readiness_meter"):
            total_cnt = counts.get("total", 0)
            ready_cnt = counts.get(preparation.READY, 0) + counts.get(preparation.READY_WITH_WARNINGS, 0)
            ready_pct = int(round((ready_cnt / total_cnt) * 100)) if total_cnt > 0 else 0
            self.readiness_meter.render(ready_pct, ready_cnt, total_cnt)

        categories = [
            ("Ready", preparation.READY, appstate.FILTER_READY),
            ("Warnings", preparation.READY_WITH_WARNINGS, appstate.FILTER_WARNINGS),
            ("Action required", preparation.ACTION_REQUIRED, appstate.FILTER_ACTION),
            ("Cannot determine", preparation.READINESS_UNKNOWN, appstate.FILTER_UNKNOWN),
        ]
        if counts[preparation.UNSUPPORTED]:
            categories.append(("Unsupported", preparation.UNSUPPORTED, None))

        for child in self.dashboard_bar.winfo_children():
            child.destroy()
        self.dashboard_buttons.clear()
        for label, verdict, filter_name in categories:
            count = counts.get(verdict, 0)
            button = ttk.Button(
                self.dashboard_bar, text=f"{label}: {count}",
                style="Chip.TButton",
                command=(lambda f=filter_name: self._on_dashboard_click(f)))
            if filter_name is None or not count:
                button.state(["disabled"])
            button.pack(side="left", padx=1)
            self.dashboard_buttons[verdict] = button

        needs_attention = counts[preparation.ACTION_REQUIRED] + counts[preparation.NOT_READY]
        unknown = counts[preparation.READINESS_UNKNOWN]
        if not reports:
            verdict_text = "No games yet — press Re-scan."
        elif needs_attention:
            verdict_text = f"{needs_attention} need attention before travel."
        elif unknown:
            verdict_text = f"{unknown} could not be checked from here."
        else:
            verdict_text = "Everything in this tab is ready."
        self.verdict_label.configure(text=verdict_text)

    def _tab_identities(self):
        """Games in the current launcher tab, ignoring search and filter."""
        if self.current_tab == "All":
            return self.identities
        return [i for i in self.identities
                if any(readiness.tab_for_launcher(l) == self.current_tab
                       for l in i.launchers)]

    def _on_dashboard_click(self, filter_name: Optional[str]) -> None:
        if not filter_name:
            return
        self.filter_var.set(filter_name)
        self._on_view_changed(filter=filter_name)

    # -- events ------------------------------------------------------------

    def _on_tab_changed(self, _event=None) -> None:
        index = self.notebook.index(self.notebook.select())
        self.current_tab = readiness.TAB_ORDER[index]
        if hasattr(self, "launcher_nav"):
            self.launcher_nav.set_active(self.current_tab)
        self._refresh()

    def _on_select(self, _event=None) -> None:
        # The tree is the user's input; the model is the record. Clicking rows
        # updates the model so bulk actions and the count agree with what is
        # highlighted.
        selected = self._selected_identities()
        self.state.set_selection([i.key for i in selected])
        self._update_selection_label()
        if not selected:
            return
        identity = selected[0]
        installation = identity.best_installation()
        report = self._report_for(identity)
        lines = [identity.canonical_title, ""]
        for launcher in identity.launchers:
            copy = identity.installation_for(launcher)
            mark = "\u2713" if copy and copy.can_verify else "\u26a0"
            lines.append(f"{mark} {launcher}"
                         f"{'' if copy and copy.can_verify else '  (verify manually)'}")
        lines += ["", f"Travel readiness: {report.readiness.replace('_', ' ')}", ""]
        for check in report.checks:
            if check.outcome != preparation.NOT_APPLICABLE:
                lines.append(check.line())
        if report.actions:
            lines += ["", "What to do:"]
            lines += [f"  {i}. {a}" for i, a in enumerate(report.actions, 1)]
        if installation is not None:
            lines += ["", "Installation", "-" * 40,
                      f"Launch target     {installation.launch_target or '(none)'}",
                      f"Verify by         "
                      f"{', '.join(installation.verification_targets) or '(nothing)'}",
                      f"Install folder    {installation.install_dir or '(unknown)'}"]
        self._set_text(self.detail_text, "\n".join(lines))
        self.apply_button.configure(state="disabled")
        self.current_plan = None
        if hasattr(self, "card_grid"):
            if self.card_grid.selected_key != identity.key:
                self.card_grid.selected_key = identity.key
                for idx, c in enumerate(self.card_grid.cards):
                    if c.key == identity.key:
                        self.card_grid.focused_idx = idx
                        break
                self.card_grid.render()
        if hasattr(self, "hero_bay"):
            v_lines = []
            if installation:
                t_disp = installation.launch_target or "(none)"
                if len(t_disp) > 42:
                    t_disp = "..." + t_disp[-39:]
                v_lines.append(f"Target: {t_disp}")
                v_lines.append(f"Verify by: {', '.join(installation.verification_targets) or '(process)'}")
                v_lines.append(f"Checked: {readiness.age_text(installation.entry)}")
                for c in report.checks:
                    if c.outcome == preparation.NOT_APPLICABLE:
                        continue
                    if c.id in ("installed", "authentication", "first_launch", "offline_support"):
                        v_lines.append(f"[{c.outcome}] {c.label}: {c.reason}")
                v_sum = "\n".join(v_lines)
            else:
                v_sum = "No installation data."
            try:
                g_plan = opt_diff.plan_for_game(installation.entry, resolver=self.resolver) if installation else None
            except Exception:
                g_plan = None
            has_src = False
            if g_plan and g_plan.profile:
                p_prof = g_plan.profile
                has_src = bool(p_prof.source_url)
                self._source_url = p_prof.source_url or ""
                dev_adv = ""
                if self.device_ctx is None or self.device_ctx.device_id == hardware.UNKNOWN:
                    if getattr(self, "_hardware_error", None):
                        dev_adv = " (Advisory - Host hardware unavailable)"
                    else:
                        dev_adv = " (Advisory - Host hardware unknown)"
                elif not vault_widgets.host_matches_profile_device(self.device_ctx, p_prof.device):
                    dev_adv = f" (Cross-device advisory - Host is {self.device_ctx.device_label})"
                p_lines = [
                    f"Profile: {p_prof.game_name} ({p_prof.device}{dev_adv})",
                    f"Source: {p_prof.source} ({p_prof.source_date})",
                ]
                rec_hints = []
                for r in getattr(p_prof, "recommendations", []):
                    if r.key in ("operating_mode", "fps_target", "resolution", "graphics_preset"):
                        rec_hints.append(f"{r.key}: {r.value}")
                if rec_hints:
                    p_lines.append("  • " + " | ".join(rec_hints[:3]))
                p_lines.append(f"Safe changes: {len(g_plan.applicable())} (Advisory)")
                p_sum = "\n".join(p_lines)
            else:
                self._source_url = ""
                p_sum = "No ROG Ally Life profile cached for this title.\nRecommendations not published."
            self.hero_bay.update_hero(
                identity.canonical_title,
                "+".join(identity.launchers),
                report.readiness,
                v_sum, p_sum,
                can_test=bool(installation and installation.can_verify),
                has_source=has_src
            )
            if hasattr(self, "quick_title"):
                self.quick_title.configure(text=identity.canonical_title)
            if hasattr(self, "quick_status"):
                self.quick_status.configure(text=f"● {report.readiness.replace('_', ' ').title()}")
        self._sync_optimisation_for_selection()

    def _on_close(self) -> None:
        self.cancel_event.set()
        try:
            self.settings.save()
            self._save_library()
        finally:
            self.root.destroy()

    def _on_cancel(self) -> None:
        self.cancel_event.set()
        self._set_status("Stopping…")

    # -- background work ---------------------------------------------------

    def _start_worker(self, work: Callable[[], None], label: str) -> None:
        """Run ``work`` on a worker thread through the shared task runner.

        The runner owns the thread, the cancellation flag and the outcome.
        Every background operation goes through here, so none of them can
        quietly swallow an exception or leave the toolbar disabled: a worker
        that raises is reported, and the controls are restored whatever
        happened.
        """
        if self._busy:
            messagebox.showinfo("Busy", "A background task is already running.")
            return
        self.scan_button.configure(state="disabled")
        self.test_button.configure(state="disabled")
        self.prepare_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        # Until the work reports a total, the bar sweeps rather than sitting at
        # zero: "working, no idea how long" and "not started" must look
        # different, or a long first stage reads as a hang.
        self.progress.configure(mode="indeterminate", value=0)
        self.progress.start(15)
        self._set_status(label)

        # Workers read self.cancel_event when they call into the core, so the
        # task must adopt that flag before its thread starts — assigning the
        # task's own event afterwards would race the worker's first read.
        task = self.runner.start(
            label.rstrip("… ").rstrip(),
            lambda ctx: work(),
            on_failure=self._on_task_failed,
            on_finished=lambda t: self._worker_finished(),
            stop_event=self.cancel_event)
        if task is None:                       # the runner refused: stay honest
            self._worker_finished()
            return
        self.worker = self.runner.thread_for(task)

    def _on_task_failed(self, task) -> None:
        """A background operation raised. Say so; never fail silently."""
        self._log(f"{task.name} failed after {task.duration:.1f}s: "
                  f"{task.error_summary}")
        if task.traceback_text:
            self._log(task.traceback_text.rstrip())
        self._set_status(f"{task.name} failed: {task.error_summary}")
        messagebox.showerror(
            f"{task.name} failed",
            f"{task.error_summary}\n\nNothing was changed by the part that "
            f"failed. The Diagnostics tab has the details, and Copy log puts "
            f"them on the clipboard.")

    def _worker_finished(self) -> None:
        self.scan_button.configure(state="normal")
        self.test_button.configure(state="normal")
        self.prepare_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)

    def _poll_ui_queue(self) -> None:
        # Deliver task outcomes first, so a failure is reported before any
        # domain message that a half-finished worker may have queued.
        self.runner.pump()
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "status":
                    self._set_status(payload)
                elif kind == "stage":
                    # A stage is worth both: the status line for "what now",
                    # the log for "what happened".
                    self._log(payload)
                    self._set_status(payload)
                elif kind == "progress":
                    # A known total turns the sweep into a real measure.
                    done, total = payload
                    if str(self.progress.cget("mode")) == "indeterminate":
                        self.progress.stop()
                        self.progress.configure(mode="determinate")
                    self.progress.configure(maximum=max(total, 1), value=done)
                elif kind == "scanned":
                    self._on_scanned(payload)
                elif kind == "tested":
                    self._on_tested(payload)
                elif kind == "source_synced":
                    self._on_source_synced(payload)
                elif kind == "source_failed":
                    self._on_source_failed(payload)
                elif kind == "prepared":
                    self._on_prepared(payload)
                elif kind == "rehearsed":
                    self._worker_finished()
                    self._save_library()
                    self.state.invalidate_readiness()
                    self._refresh()
                    self._set_status(payload or "Rehearsal finished.")
                    if payload:
                        messagebox.showwarning("Rehearsal stopped", payload)
                elif kind == "doctor":
                    self._on_doctor(payload)
                elif kind == "hardware_context":
                    gen, ctx, err = payload
                    if err is not None:
                        self._apply_hardware_error(err, generation=gen)
                    elif ctx is not None:
                        self._apply_device_context(ctx, generation=gen)
                elif kind == "opt_context":
                    gen, entry_name, g4_mode, plan, base_ral_text, catalog_entry, inspection, rec_set, opt_err = payload
                    if gen != self._opt_sync_gen:
                        continue
                    self._apply_g234_result(
                        entry_name=entry_name,
                        g4_mode=g4_mode,
                        plan=plan,
                        base_ral_text=base_ral_text,
                        catalog_entry=catalog_entry,
                        inspection=inspection,
                        rec_set=rec_set,
                        opt_error=opt_err,
                    )
                elif kind == "shell_discovery":
                    ident_key, rep = payload
                    self._discovery_reports[ident_key] = rep
                    self.shell.optimisation_view.set_discovering(False)
                    self._set_status(f"Found {len(rep.profiles)} profile(s) for {rep.game_title}.")
                    self._sync_shell_views()
                    if self._selected_entries():
                        self._sync_optimisation_for_selection()
                elif kind == "shell_batch_discovery":
                    reports_map = payload
                    self._discovery_reports.update(reports_map)
                    self._set_status(f"Synced discovery sources for {len(reports_map)} game(s).")
                    self._log(f"Batch source sync complete: {len(reports_map)} game(s) cached.")
                    self._sync_shell_views()
                    if self._selected_entries():
                        self._sync_optimisation_for_selection()
                elif kind == "shell_benchmark":
                    title_txt, body_txt = payload
                    self._set_status("Benchmark check complete.")
                    self._show_text_window(title_txt, body_txt)
                elif kind == "done":
                    self._worker_finished()
                    self._set_status(payload)
        except queue.Empty:
            pass
        if hasattr(self, "_gamepad") and hasattr(self, "shell"):
            self._handle_gamepad_buttons(self._gamepad.poll_pressed())
        self.root.after(120, self._poll_ui_queue)

    def _on_scan(self) -> None:
        folders = load_scan_folders(data_file(SCAN_FOLDERS_FILE)) or self.settings.scan_folders

        def work() -> None:
            try:
                found = discovery.auto_scan(
                    cancel_event=self.cancel_event,
                    progress=lambda m: self.ui_queue.put(("log", m)),
                    custom_folders=folders)
                self.ui_queue.put(("scanned", found))
            except Exception as exc:                      # never kill the UI thread
                self.ui_queue.put(("log", f"Scan failed: {exc}"))
                self.ui_queue.put(("done", "Scan failed."))

        self._start_worker(work, "Scanning for installed games…")

    def _on_scanned(self, found: Sequence[GameEntry]) -> None:
        """A scan finished: the new games must be on screen immediately.

        Regression: this merged into the entry list but repainted from a
        separately-built identity list, so scanned games only appeared after
        restarting. Handing the merged entries to the model rebuilds the
        derived data and repaints as one step.
        """
        merged, added, updated = merge_library_updates(self.entries, found)
        result = appstate.ScanResult(
            found=len(found), added=added, updated=updated,
            total_entries=len(merged))
        self.state.scan_completed(merged, result)
        result.games = len(self.state.identities)
        result.non_games = len(self.state.non_games)
        self._save_library()
        self._worker_finished()
        message = (f"Scan complete: {len(found)} found, {added} new, "
                   f"{updated} updated, {len(merged)} in library "
                   f"({result.games} games shown).")
        self._log(message)
        self._set_status(message)

    def _run_tests(self, entries: Sequence[GameEntry], mode: str, cleanup: bool) -> None:
        total = len(entries)
        self._open_queue_window(entries)

        def confirm(entry: GameEntry) -> bool:
            if not self.settings.confirm_manual:
                return False
            answer: List[bool] = []
            done = threading.Event()

            def ask() -> None:
                answer.append(bool(messagebox.askyesno(
                    "Manual check",
                    f"TravelReady launched '{entry.name}' but cannot detect its "
                    f"process.\n\nDid the game start correctly?")))
                done.set()

            self.root.after(0, ask)
            done.wait(timeout=300)
            return bool(answer and answer[0])

        def progress(message: str) -> None:
            self.ui_queue.put(("log", message))
            if "still open" in message:
                self.ui_queue.put(("status", message))

        def on_queue_update(qstate: lt.SequentialQueueState) -> None:
            self.root.after(0, lambda s=qstate: self._update_queue_window(s))
            if qstate.current_name:
                self.ui_queue.put((
                    "status",
                    f"[{qstate.current_index}/{qstate.total}] {qstate.current_name} ({qstate.phase})",
                ))
            self.ui_queue.put(("progress", (len(qstate.completed), qstate.total)))

        def work() -> None:
            try:
                qstate = lt.run_sequential_queue(
                    entries,
                    mode=mode,
                    cleanup=cleanup,
                    stop_event=self.cancel_event,
                    smoke_duration=self.settings.smoke_duration,
                    manual_confirm=confirm,
                    on_progress=progress,
                    on_queue_update=on_queue_update,
                    on_result=lambda e, r: self.ui_queue.put(("tested", (e, r))),
                )
                self.ui_queue.put(("progress", (len(qstate.completed), total)))
                if qstate.halted_reason:
                    self.ui_queue.put(("log", f"Queue halted: {qstate.halted_reason}"))
                    self.ui_queue.put(("done", f"Queue halted: {qstate.halted_reason}"))
                else:
                    self.ui_queue.put(("done", "Finished."))
            except Exception as exc:
                self.ui_queue.put(("log", f"Test run failed: {exc}"))
                self.ui_queue.put(("done", "Test run failed."))

        self._start_worker(work, f"Testing {total} game(s)…")

    def _open_queue_window(self, entries: Sequence[GameEntry]) -> None:
        """Show a sequential test queue monitor with Stop/Cancel and halt status."""
        if getattr(self, "_queue_win", None) is not None:
            try:
                self._queue_win.destroy()
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        win.title("Sequential Test Queue")
        win.configure(background=vault_widgets.SURFACE_BASE)
        win.geometry(self._fit("560x420"))
        self._queue_win = win

        self._queue_header_lbl = ttk.Label(
            win, text=f"Preparing {len(entries)} game(s)…",
            font=("Segoe UI", 10, "bold"),
        )
        self._queue_header_lbl.pack(anchor="w", padx=12, pady=(10, 2))

        self._queue_phase_lbl = ttk.Label(
            win, text="Phase: idle", font=SUB_FONT, foreground="#00D2FF",
        )
        self._queue_phase_lbl.pack(anchor="w", padx=12, pady=(0, 6))

        self._queue_progress = ttk.Progressbar(win, mode="determinate", maximum=max(1, len(entries)))
        self._queue_progress.pack(fill="x", padx=12, pady=(0, 8))

        self._queue_halt_lbl = ttk.Label(
            win, text="", font=SUB_FONT, foreground="#FFB300", wraplength=530,
        )
        self._queue_halt_lbl.pack(anchor="w", padx=12, pady=(0, 6))

        self._queue_list = tk.Text(
            win, height=12, wrap="word", font=MONO_FONT,
            background="#141A26", foreground="#E6EDF3", relief="flat",
            highlightthickness=1, highlightbackground=vault_widgets.SURFACE_BORDER,
        )
        self._queue_list.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        for idx, entry in enumerate(entries, start=1):
            self._queue_list.insert("end", f"[{idx}/{len(entries)}] [PENDING] {entry.name} ({entry.launcher})\n")
        self._queue_list.configure(state="disabled")

        btn_row = ttk.Frame(win)
        btn_row.pack(fill="x", padx=12, pady=(0, 10))
        ttk.Button(btn_row, text="Stop Queue", style="Slim.TButton",
                   command=self._on_cancel).pack(side="right")

    def _update_queue_window(self, qstate: lt.SequentialQueueState) -> None:
        if hasattr(self, "shell"):
            self.shell.travel_view.update_live_queue(qstate)
        win = getattr(self, "_queue_win", None)
        if win is None or not win.winfo_exists():
            return
        cur = qstate.current_name or "Done"
        self._queue_header_lbl.configure(
            text=f"Queue [{qstate.current_index}/{qstate.total}]: {cur}"
        )
        self._queue_phase_lbl.configure(text=f"Phase: {qstate.phase}")
        self._queue_progress.configure(value=len(qstate.completed))
        self._queue_halt_lbl.configure(text=qstate.halted_reason)

        lines = ["Completed:"]
        if qstate.completed:
            for e, r in qstate.completed:
                lines.append(f"  [{r.status}] {e.name} ({r.cause or r.outcome or 'done'})")
        else:
            lines.append("  (none yet)")
        lines.append("")
        lines.append("Pending:")
        if qstate.pending:
            for name in qstate.pending:
                lines.append(f"  • {name}")
        else:
            lines.append("  (none)")
        self._set_text(self._queue_list, "\n".join(lines))

    def _on_tested(self, payload) -> None:
        entry, result = payload
        learned = result.corrected_process and not entry.expected_process
        lt.record(entry, result)
        if learned:
            self._log(f"Learned the real process name for {entry.name}: "
                      f"{result.corrected_process}")
        history.append_results([result], data_file("history.json"))
        self._save_library()
        self.state.invalidate_readiness()
        self._refresh()
        selected = self._selected_identities()
        if selected and any(entry == inst.entry for inst in selected[0].installations):
            self._on_select()

    def _on_test_selected(self) -> None:
        entries = self._selected_entries() or self._visible_entries()
        if not entries:
            messagebox.showinfo("Nothing to test", "No games in the current tab.")
            return
        self._run_tests(entries, lt.MODE_STANDARD, self.settings.cleanup_after_test)

    def _on_try_stores(self) -> None:
        """Start one game from each store: sign-in windows show up early."""
        entries = lt.one_per_store(
            [i.best_installation().entry for i in self.identities
             if i.best_installation()])
        if not entries:
            messagebox.showinfo("Nothing to check", "Scan for games first.")
            return
        if messagebox.askyesno(
                "Try one game per store",
                "TravelReady will start and then close:\n\n"
                + _preview_list([f"{e.name} ({e.launcher})" for e in entries])
                + "\n\nContinue?"):
            self._run_tests(entries, lt.MODE_SMOKE, True)

    def _on_prepare_travel(self, resume: bool = False, retry: Sequence[str] = ()) -> None:
        # A resumed run covers its own games, whichever tab is showing.
        identities = (self.identities if resume
                      else [i for i in self.identities if i.key in retry] if retry
                      else self._selected_identities() or self._visible_identities())
        if not identities:
            messagebox.showinfo("Nothing to prepare", "No games in this tab.")
            return
        options = prepare_run.PrepareOptions(
            launch=self.environment.windows.available,
            cleanup=self.settings.cleanup_after_test,
            smoke_duration=self.settings.smoke_duration,
            reverify_ready=self.settings.reverify_ready,
            resume=resume,
        )
        asked = False
        if not resume:
            targets, skipped = prepare_run.plan_run(
                identities, options, env=self.environment, resolver=self.resolver)
            if not targets and options.launch:
                # A later return date can make a launch worth doing again.
                if not self._ask_trip(identities):
                    return
                asked = True
                targets, skipped = prepare_run.plan_run(
                    identities, options, env=self.environment, resolver=self.resolver)
            if not targets:
                messagebox.showinfo(
                    "Nothing to launch",
                    "Another launch would not change any game's status here.\n\n"
                    "To prove them, use Tools > Rehearse offline. Enable "
                    "'Re-verify' in Settings to launch them again.")
                return
            # Show exactly which games will be touched, not just how many.
            # This run starts and closes real games, so the user should be
            # able to recognise the list before agreeing to it.
            if options.launch:
                detail = (f"TravelReady will work through {len(targets)} game(s), "
                          f"starting each one, confirming it runs, then closing "
                          f"it:")
            else:
                detail = (f"Launching needs Windows, so {len(targets)} game(s) "
                          f"will be assessed without being started:")
            detail += "\n\n" + _preview_list(
                [t.canonical_title for t in targets])
            if skipped:
                # skipped maps identity key -> why, so each line can say which
                # game and for what reason rather than just a count.
                by_key = {i.key: i for i in identities}
                detail += (f"\n\n{len(skipped)} game(s) will be skipped:\n"
                           + _preview_list(
                               [f"{by_key[k].canonical_title if k in by_key else k}"
                                f" — {why}" for k, why in skipped.items()],
                               limit=6))
            if not messagebox.askyesno("Prepare for Travel", detail + "\n\nContinue?"):
                self._set_status("Preparation cancelled before it started.")
                return

        if options.launch:
            if not asked and not self._ask_trip(identities):
                return
            blockers, warnings = prepare_run.preflight()
            if blockers:
                messagebox.showwarning("Not ready to start", "\n\n".join(blockers))
                return
            if not messagebox.askyesno("Before you walk away",
                                       "\n\n".join(warnings) + "\n\nStart now?"):
                self._set_status("Preparation cancelled before it started.")
                return

        def work() -> None:
            try:
                run = prepare_run.run_preparation(
                    identities, options, env=self.environment,
                    resolver=self.resolver,
                    # Also on the status bar, so a game left open is named there.
                    on_progress=lambda m: (self.ui_queue.put(("log", m)),
                                           self.ui_queue.put(("status", m.strip()))),
                    stop_event=self.cancel_event,
                    # Saved after every game, so a crash loses nothing.
                    on_game=lambda _e: self.root.after(0, self._save_library))
                self.ui_queue.put(("prepared", run))
            except Exception as exc:
                self.ui_queue.put(("log", f"Preparation failed: {exc}"))
                self.ui_queue.put(("done", "Preparation failed."))

        self._start_worker(work, f"Preparing {len(identities)} game(s)\u2026")

    def _ask_trip(self, identities) -> bool:
        """The return date, and once the Xbox permission date. False = cancelled."""
        trip = offline.Trip.load()
        back = simpledialog.askstring(
            "Your trip", "Which day are you back? (YYYY-MM-DD, may be left empty)",
            initialvalue=str(trip.return_date or ""), parent=self.root)
        if back is None:
            return False
        allowed = None
        xbox = any(e.launcher == "xbox" for i in identities for e in i.entries)
        if xbox and not trip.xbox_offline_since and messagebox.askyesno(
                "Xbox offline play",
                "Is Xbox app > Settings > App > Offline permissions enabled on "
                "this device?\n\nOnly launches after it was turned on count."):
            allowed = simpledialog.askstring(
                "Xbox offline play", "Since which day? (YYYY-MM-DD)",
                initialvalue=trip.today.isoformat(), parent=self.root)
        try:
            offline.set_trip(return_date=back, xbox_offline_since=allowed)
        except ValueError as exc:
            messagebox.showwarning("Date not understood", f"Use YYYY-MM-DD: {exc}")
            return False
        self.state.invalidate_readiness()
        return True

    def _on_rehearse(self) -> None:
        if self._busy:
            return
        identities = self._selected_identities() or self._visible_identities()
        if not identities:
            messagebox.showinfo("Nothing to rehearse", "No games in this tab.")
            return
        offline.open_airplane_settings()
        if not messagebox.askokcancel(
                "Rehearse offline",
                "Turn on airplane mode (and unplug any network cable), then press "
                "OK.\n\nGames already launched online are started and closed one "
                "at a time."):
            return

        def work() -> None:
            try:
                state = prepare_run.run_rehearsal(
                    identities, stop_event=self.cancel_event,
                    on_progress=lambda m: (self.ui_queue.put(("log", m)),
                                           self.ui_queue.put(("status", m.strip()))),
                    on_game=lambda _e: self.root.after(0, self._save_library))
                self.ui_queue.put(("rehearsed", state.halted_reason))
            except Exception as exc:
                self.ui_queue.put(("log", f"Rehearsal failed: {exc}"))
                self.ui_queue.put(("done", "Rehearsal failed."))

        self._start_worker(work, "Rehearsing offline\u2026")

    def _on_resume_travel(self) -> None:
        self._on_prepare_travel(resume=True)

    def _on_prepared(self, run) -> None:
        self._worker_finished()
        self._save_library()
        # Preparation records results on the entries themselves, so the
        # verdicts derived from them are now stale.
        self.state.invalidate_readiness()
        self._refresh()
        self.resume_button.configure(state="normal" if run.resumable else "disabled")
        text = prepare_run.render_run_report(run, self.identities,
                                             resolver=self.resolver)
        self._log(text)
        self._set_status("Preparation finished."
                         if run.status == prepare_run.STATUS_COMPLETE
                         else "Preparation interrupted — press Resume.")
        self._show_text_window("Travel preparation", text)
        if run.causes and messagebox.askyesno(
                "Retry", f"{len(run.causes)} game(s) need you. Sort out what the "
                         f"report says first.\n\nRetry just those now?"):
            self._on_prepare_travel(retry=list(run.causes))

    # -- settings optimiser ---    # -- settings optimiser ------------------------------------------------

    def _sync_optimisation_for_selection(
        self,
        *,
        reload_store: bool = False,
        synchronous: Optional[bool] = None,
    ) -> bool:
        """Render read-only G2/G3/G4 and ROG Ally Life state for the selected game."""
        selected = self._selected_entries()
        if not selected:
            return False
        entry = selected[0]
        if reload_store or not hasattr(self, "profile_store"):
            self.profile_store = opt_profiles.ProfileStore.load()
        plan = opt_diff.plan_for_game(
            entry,
            self.profile_store,
            resolver=self.resolver,
            mode=self.settings.operating_mode,
        )
        self.current_plan = plan
        self._source_url = (plan.profile.source_url if plan.profile else "")
        self.view_source_button.configure(
            state="normal" if self._source_url else "disabled")
        base_ral_text = opt_diff.render_plan(plan)
        if plan.profile is None:
            stats = self.source_cache.stats()
            base_ral_text += (
                f"\n\nCached {SOURCE_NAME} games: {stats['files']}"
                f"   locally imported profiles: {len(self.profile_store)}\n"
                f"Last sync: {stats['last_sync'] or 'never'}\n\n"
                f"Use 'Update {SOURCE_NAME}' above to refresh, or look this "
                f"game up at:\n  "
                f"{opt_profiles.rog_ally_life_search_url(entry.name)}"
            )
        else:
            for path in sorted({c.file_path for c in plan.applicable()}):
                run = opt_tx.dry_run(plan, path)
                base_ral_text += f"\n\n--- exact changes to {path} ---\n"
                base_ral_text += run.diff if run.ok else "  " + "; ".join(run.errors)

        # Strict Step 2 read-only safety boundary: apply remains disabled
        self.apply_button.configure(state="disabled")
        if hasattr(self, "handheld_opt_view"):
            self.handheld_opt_view.apply_button.configure(state="disabled")
            self.handheld_opt_view.view_source_button.configure(
                state="normal" if self._source_url else "disabled"
            )

        g4_mode = _to_g4_mode(self.settings.operating_mode)
        sel_identities = self._selected_identities()
        identity = sel_identities[0] if sel_identities else identity_mod.GameIdentity(
            identity_key=identity_mod.identity_key(entry.name),
            canonical_title=entry.name,
            installations=(entry,),
        )
        effective_ctx = self.device_ctx if getattr(self, "device_ctx", None) is not None else _unknown_device_context()
        kb_ref = getattr(self, "kb", None)

        self._opt_sync_gen += 1
        gen = self._opt_sync_gen
        self._opt_inspecting = True

        # Render immediate ROG Ally Life view while G2/G3/G4 loads asynchronously
        loading_text = f"Inspecting G2 Knowledge Base, G3 configs & G4 ({g4_mode})…\n\n{base_ral_text}"
        self._set_text(self.settings_text, loading_text)
        for view_attr in ("desktop_opt_view", "handheld_opt_view"):
            if hasattr(self, view_attr):
                getattr(self, view_attr).render_plan(
                    plan,
                    entry.name,
                    device_ctx=getattr(self, "device_ctx", None),
                    hardware_error=getattr(self, "_hardware_error", None),
                    kb_error=getattr(self, "_kb_error", None),
                    g4_mode=g4_mode,
                )
        if hasattr(self, "handheld_opt_view"):
            self._set_text(self.handheld_opt_view.settings_text, loading_text)

        def _compute():
            catalog_entry = None
            inspection = None
            rec_set = None
            opt_err = None
            try:
                if kb_ref is not None:
                    catalog_entry = kb_ref.find_for_entry(entry)
                inspection = self._inspect_fn(entry, catalog_entry)
                if catalog_entry is not None and kb_ref is not None:
                    rec_set = self._recommend_fn(
                        identity,
                        catalog_entry,
                        effective_ctx,
                        kb_ref,
                        mode=g4_mode,
                        inspection=inspection,
                    )
            except Exception as exc:
                opt_err = str(exc)
            return catalog_entry, inspection, rec_set, opt_err

        run_sync = self._synchronous_opt if synchronous is None else synchronous
        if run_sync:
            catalog_entry, inspection, rec_set, opt_err = _compute()
            self._apply_g234_result(
                entry_name=entry.name,
                g4_mode=g4_mode,
                plan=plan,
                base_ral_text=base_ral_text,
                catalog_entry=catalog_entry,
                inspection=inspection,
                rec_set=rec_set,
                opt_error=opt_err,
            )
            return True

        def _worker() -> None:
            catalog_entry, inspection, rec_set, opt_err = _compute()
            self.ui_queue.put((
                "opt_context",
                (gen, entry.name, g4_mode, plan, base_ral_text, catalog_entry, inspection, rec_set, opt_err),
            ))

        threading.Thread(target=_worker, name="travelready-opt-sync", daemon=True).start()
        return True

    def _apply_g234_result(
        self,
        *,
        entry_name: str,
        g4_mode: str,
        plan,
        base_ral_text: str,
        catalog_entry,
        inspection,
        rec_set,
        opt_error: Optional[str],
    ) -> None:
        self._opt_inspecting = False
        self._current_g234 = {
            "entry_name": entry_name,
            "g4_mode": g4_mode,
            "catalog_entry": catalog_entry,
            "inspection": inspection,
            "rec_set": rec_set,
            "opt_error": opt_error,
        }
        g234_text = vault_widgets.format_g2_g3_g4_report(
            entry_name=entry_name,
            catalog_entry=catalog_entry,
            inspection=inspection,
            rec_set=rec_set,
            kb_error=getattr(self, "_kb_error", None),
            opt_error=opt_error,
            g4_mode=g4_mode,
        )
        full_text = f"{g234_text}\n\n=== ROG ALLY LIFE ADVISORY ===\n{base_ral_text}"
        self._set_text(self.settings_text, full_text)
        self.apply_button.configure(state="disabled")
        for view_attr in ("desktop_opt_view", "handheld_opt_view"):
            if hasattr(self, view_attr):
                getattr(self, view_attr).render_plan(
                    plan,
                    entry_name,
                    device_ctx=getattr(self, "device_ctx", None),
                    hardware_error=getattr(self, "_hardware_error", None),
                    catalog_entry=catalog_entry,
                    inspection=inspection,
                    rec_set=rec_set,
                    kb_error=getattr(self, "_kb_error", None),
                    opt_error=opt_error,
                    g4_mode=g4_mode,
                )
        if hasattr(self, "handheld_opt_view"):
            self._set_text(self.handheld_opt_view.settings_text, full_text)
            self.handheld_opt_view.apply_button.configure(state="disabled")
        if hasattr(self, "shell"):
            self._sync_shell_optimisation(
                entry_name=entry_name,
                g4_mode=g4_mode,
                plan=plan,
                catalog_entry=catalog_entry,
                inspection=inspection,
                rec_set=rec_set,
            )

    def _on_review_settings(self) -> None:
        if not self._sync_optimisation_for_selection(reload_store=True):
            messagebox.showinfo("Select a game", "Choose a game first.")
            return

    def _on_apply_settings(self) -> None:
        plan = self.current_plan
        selected = self._selected_entries()
        if plan is None or not selected:
            return
        entry = selected[0]
        applicable = plan.applicable()
        if not applicable:
            messagebox.showinfo("Nothing to apply", "There are no SAFE changes to make.")
            return
        listing = "\n".join(f"  • {c.describe()}" for c in applicable)
        if not messagebox.askyesno(
                "Apply safe settings",
                f"Apply these {len(applicable)} change(s) to '{entry.name}'?\n\n"
                f"{listing}\n\nA verified backup is taken first and can be restored "
                f"at any time."):
            return
        for change in applicable:
            change.approved = True
        for path in sorted({c.file_path for c in applicable}):
            try:
                record = opt_tx.apply_plan(entry, plan, path, applicable)
                self._log(f"Applied {', '.join(record.applied)} to {path}")
                self._log(f"Backup: {record.backup['backup_path']}")
                messagebox.showinfo("Applied",
                                    f"Applied {len(record.applied)} setting(s).\n\n"
                                    f"Backup:\n{record.backup['backup_path']}")
            except opt_tx.CriticalRestoreError as exc:
                messagebox.showerror("Critical", str(exc))
                return
            except opt_tx.TransactionError as exc:
                self._log(f"Not applied: {exc}")
                messagebox.showwarning("Not applied", str(exc))
        self._on_review_settings()

    def _on_restore_backup(self) -> None:
        backups = opt_tx.list_backups()
        if not backups:
            messagebox.showinfo("No backups", "No configuration backups have been taken.")
            return
        selected = self._selected_entries()
        if selected:
            name = selected[0].name.lower()
            backups = [b for b in backups if name in b.game_name.lower()] or backups
        backup = backups[0]
        if not messagebox.askyesno(
                "Restore backup",
                f"Restore this file from the backup taken {backup.created_at}?\n\n"
                f"{backup.original_path}"):
            return
        try:
            opt_tx.restore_game_settings(backup)
        except opt_tx.CriticalRestoreError as exc:
            messagebox.showerror("Critical", str(exc))
            return
        self._log(f"Restored {backup.original_path}")
        messagebox.showinfo("Restored", f"Restored:\n{backup.original_path}")

    def _open_rog_ally_life(self) -> None:
        """Open the exact page a recommendation came from, when one is loaded."""
        url = getattr(self, "_source_url", "")
        if not url:
            selected = self._selected_entries()
            url = (opt_profiles.rog_ally_life_search_url(selected[0].name)
                   if selected else SOURCE_BASE)
        webbrowser.open(url)

    # -- dialogs -----------------------------------------------------------

    def _style_dialog(self, window: tk.Toplevel) -> None:
        window.configure(bg=vault_widgets.BG_DEEP)

    def _style_text_widget(self, text: tk.Text) -> None:
        text.configure(
            bg=vault_widgets.SURFACE_BASE, fg="#E6EDF3",
            insertbackground=vault_widgets.FOCUS_GLOW,
            selectbackground="#1E3A5F", selectforeground="#FFFFFF",
            relief="flat", highlightthickness=1,
            highlightbackground=vault_widgets.SURFACE_BORDER,
        )

    def _show_text_window(self, title: str, content: str,
                          *, width: str = "900x680") -> None:
        window = tk.Toplevel(self.root)
        window.title(title)
        window.geometry(self._fit(width))
        self._style_dialog(window)
        text = tk.Text(window, wrap="word", font=MONO_FONT, padx=16, pady=16)
        self._style_text_widget(text)
        text.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        text.insert("1.0", content)
        text.configure(state="disabled")
        bar = ttk.Frame(window, padding=(10, 6, 10, 10))
        bar.pack(fill="x")
        ttk.Button(bar, text="Save as\u2026",
                   command=lambda: self._save_report(content)).pack(side="right")
        ttk.Button(bar, text="Close",
                   command=window.destroy).pack(side="right", padx=6)

    def _show_doctor(self) -> None:
        self._set_status("Running diagnostics\u2026")

        def work() -> None:
            try:
                report = doctor_mod.run_doctor(library_path=self._library_path())
                self.ui_queue.put(("doctor", report))
            except Exception as exc:
                self.ui_queue.put(("log", f"Diagnostics failed: {exc}"))
                self.ui_queue.put(("done", "Diagnostics failed."))

        self._start_worker(work, "Running diagnostics\u2026")

    def _on_doctor(self, report) -> None:
        self._worker_finished()
        self._set_status("Diagnostics finished.")
        window = tk.Toplevel(self.root)
        window.title("Diagnostics")
        window.geometry(self._fit("900x720"))
        self._style_dialog(window)
        text = tk.Text(window, wrap="word", font=MONO_FONT, padx=16, pady=16)
        self._style_text_widget(text)
        text.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        text.insert("1.0", report.describe())
        text.configure(state="disabled")
        bar = ttk.Frame(window, padding=(10, 6, 10, 10))
        bar.pack(fill="x")

        def repair() -> None:
            done = doctor_mod.apply_fixes(report)
            messagebox.showinfo(
                "Repairs",
                ("\n".join(done) if done else "Nothing needed repairing.")
                + "\n\nCredentials, DRM, anti-cheat and account state are never "
                  "changed automatically.")
            window.destroy()

        if report.repairable:
            ttk.Button(bar, text=f"Repair {len(report.repairable)} item(s)",
                       style="Accent.TButton", command=repair).pack(side="left")
        ttk.Button(bar, text="Close", command=window.destroy).pack(side="right")

    def _show_classification_manager(self) -> None:
        """Review Verified/Probable/Unclassified/Excluded items and persist overrides."""
        win = tk.Toplevel(self.root)
        win.title("Classification & Exclusions")
        win.configure(background=vault_widgets.SURFACE_BASE)
        win.geometry(self._fit("760x480"))

        store = classification.ManualClassificationStore.load()
        filter_var = tk.StringVar(value="ALL")

        top = ttk.Frame(win, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="Filter:", font=SUB_FONT).pack(side="left", padx=(0, 6))
        for lbl, val in (
            ("All", "ALL"),
            ("Verified", classification.VERIFIED_GAME),
            ("Probable", classification.PROBABLE_GAME),
            ("Unclassified", classification.UNCLASSIFIED),
            ("Excluded", classification.EXCLUDED),
        ):
            ttk.Radiobutton(
                top, text=lbl, value=val, variable=filter_var,
                command=lambda: _populate(),
            ).pack(side="left", padx=4)

        tree = ttk.Treeview(
            win, columns=("launcher", "state", "source", "reason"),
            show="tree headings", height=14,
        )
        tree.heading("#0", text="Application / Game")
        tree.heading("launcher", text="Launcher")
        tree.heading("state", text="Classification")
        tree.heading("source", text="Source")
        tree.heading("reason", text="Reason")
        tree.column("#0", width=210, anchor="w")
        tree.column("launcher", width=80, anchor="w")
        tree.column("state", width=130, anchor="w")
        tree.column("source", width=80, anchor="w")
        tree.column("reason", width=230, anchor="w")
        tree.pack(fill="both", expand=True, padx=10, pady=4)

        row_map: Dict[str, GameEntry] = {}

        def _populate() -> None:
            for item in tree.get_children():
                tree.delete(item)
            row_map.clear()
            want = filter_var.get()
            for idx, entry in enumerate(self.entries):
                res = classification.classify_entry(entry, manual_store=store)
                if want != "ALL" and res.state != want:
                    continue
                iid = f"cls_{idx}"
                row_map[iid] = entry
                tree.insert(
                    "", "end", iid=iid, text=entry.name,
                    values=(entry.launcher, res.state, entry.source or "-", res.reason),
                )

        def _apply_override(value: str) -> None:
            entries = [row_map[iid] for iid in tree.selection() if iid in row_map]
            if not entries:
                return
            self._set_category_override(entries, value, "Classification updated",
                                        store=store)
            _populate()

        btns = ttk.Frame(win, padding=(10, 8))
        btns.pack(fill="x")
        ttk.Button(btns, text="Mark as Game", style="Accent.TButton",
                   command=lambda: _apply_override(classification.OVERRIDE_GAME)).pack(side="left", padx=3)
        ttk.Button(btns, text="Exclude from Library", style="Slim.TButton",
                   command=lambda: _apply_override(classification.OVERRIDE_NOT_GAME)).pack(side="left", padx=3)
        ttk.Button(btns, text="Reset to Auto", style="Slim.TButton",
                   command=lambda: _apply_override("")).pack(side="left", padx=3)
        ttk.Button(btns, text="Close", style="Slim.TButton",
                   command=win.destroy).pack(side="right", padx=3)

        _populate()

    def _show_launchers(self) -> None:
        lines = [launchers.capability_matrix(), "",
                 "FULL = reliable   PARTIAL = works when a precondition holds",
                 "NONE = cannot     UNKNOWN = not established", ""]
        if self.environment.windows:
            lines.append("Installed on this machine:")
            for key in ("steam", "xbox", "ea", "epic", "ubisoft", "gog", "battlenet"):
                adapter = launchers.ADAPTERS[key]
                present = adapter.launcher_installed(refresh=True)
                lines.append(f"  {adapter.display_name:<26}"
                             f"{ {True: 'yes', False: 'no', None: 'unknown'}[present]}")
        else:
            lines.append("Launcher detection needs Windows.")
        self._show_text_window("Launchers", "\n".join(lines), width="760x560")

    def _show_trip_report(self) -> None:
        identities = self._visible_identities()
        reports = [self._report_for(i) for i in identities]
        counts = preparation.summarise(reports)
        lines = ["TRAVELREADY TRIP REPORT", "=" * 58, ""]
        lines.append(f"Games: {counts['total']}")
        lines.append("")
        for verdict in preparation.READINESS_ORDER:
            if counts.get(verdict):
                lines.append(f"  {verdict.replace('_', ' '):<24}{counts[verdict]:>4}")
        for verdict in preparation.READINESS_ORDER:
            rows = [r for r in reports if r.readiness == verdict]
            if not rows:
                continue
            lines += ["", verdict.replace("_", " "), "-" * 58]
            for report in sorted(rows, key=lambda r: r.game.lower()):
                lines.append(f"  {report.game} [{report.launcher}]")
                for check in report.failures + report.warnings:
                    lines.append(f"      {check.mark} {check.label}: {check.reason}")
        lines += ["", "Settings and launch readiness are separate: a game with no",
                  "published profile is still ready to travel."]
        self._show_text_window("Trip report", "\n".join(lines))

    def _save_report(self, content: str) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".txt",
                                            filetypes=[("Text", "*.txt")])
        if path:
            Path(path).write_text(content, encoding="utf-8")
            self._log(f"Saved trip report to {path}")

    def _show_history(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("Test history")
        window.geometry(self._fit("900x560"))
        self._style_dialog(window)
        columns = ("when", "status", "outcome")
        tree = ttk.Treeview(window, columns=columns, show="tree headings")
        tree.heading("#0", text="Game")
        for name, title in zip(columns, ("When", "Status", "Outcome")):
            tree.heading(name, text=title)
        tree.column("#0", width=self.px(300))
        tree.pack(fill="both", expand=True)
        for row in history.recent(data_file("history.json"), 300):
            tree.insert("", "end", text=row.get("name", ""),
                        values=(row.get("finished_at", ""), row.get("status", ""),
                                row.get("outcome", "")))

    def _device_choices(self) -> List[tuple]:
        """``(label, device class)`` pairs for the device chooser; '' = detect."""
        spec = self.environment.device
        detected = device_mod.classify(spec) if spec is not None else None
        auto = (f"Automatic: {detected.name}" if detected is not None
                else "Automatic")
        return [(auto, "")] + [(device_name(d), d) for d in KNOWN_DEVICES]

    def _open_settings(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("Settings")
        window.geometry(self._fit("640x600"))
        self._style_dialog(window)
        frame = ttk.Frame(window, padding=20)
        frame.pack(fill="both", expand=True)

        smoke = tk.DoubleVar(value=self.settings.smoke_duration)
        reverify = tk.BooleanVar(value=self.settings.reverify_ready)
        cleanup = tk.BooleanVar(value=self.settings.cleanup_after_test)
        confirm = tk.BooleanVar(value=self.settings.confirm_manual)
        layout_mode = tk.StringVar(value=self.settings.layout_mode)
        prefs = preferences.Preferences.load()
        choices = self._device_choices()
        current_label = next((label for label, value in choices
                              if value == prefs.device_override), choices[0][0])
        device_var = tk.StringVar(value=current_label)
        sync_var = tk.BooleanVar(value=prefs.rogallylife_sync_allowed)

        ttk.Label(frame, text="Smoke test duration (seconds)").grid(row=1, column=0,
                                                                   sticky="w", pady=8)
        ttk.Spinbox(frame, values=lt.SMOKE_PRESETS, textvariable=smoke,
                    width=8).grid(row=1, column=1, sticky="w")
        ttk.Checkbutton(frame, text="Re-verify games that are already READY",
                        variable=reverify).grid(row=2, column=0, columnspan=2,
                                                sticky="w", pady=8)
        ttk.Checkbutton(frame, text="Close games automatically after testing",
                        variable=cleanup).grid(row=3, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(frame, text="Ask me to confirm games that cannot be detected",
                        variable=confirm).grid(row=4, column=0, columnspan=2,
                                               sticky="w", pady=8)
        ttk.Label(frame, text="Layout mode").grid(row=5, column=0, sticky="w", pady=8)
        ttk.Combobox(frame, textvariable=layout_mode, state="readonly", width=12,
                     values=("auto", "handheld", "desktop")).grid(row=5, column=1, sticky="w")

        ttk.Label(frame, text="This device").grid(row=6, column=0, sticky="w", pady=8)
        ttk.Combobox(frame, textvariable=device_var, state="readonly", width=40,
                     values=[label for label, _ in choices]).grid(row=6, column=1,
                                                                  sticky="w")
        ttk.Checkbutton(
            frame, text=f"Allow downloading from {SOURCE_NAME} (only with the site's "
                        f"permission)",
            variable=sync_var).grid(row=7, column=0, columnspan=2, sticky="w", pady=8)

        def save() -> None:
            self.settings.smoke_duration = float(smoke.get())
            self.settings.reverify_ready = bool(reverify.get())
            self.settings.cleanup_after_test = bool(cleanup.get())
            self.settings.confirm_manual = bool(confirm.get())
            self.settings.layout_mode = str(layout_mode.get())
            if hasattr(self, "layout_mode_var"):
                self.layout_mode_var.set(self.settings.layout_mode)
            self.settings.save()
            self._apply_responsive_mode()

            chosen = dict(choices).get(device_var.get(), "")
            if chosen != prefs.device_override:
                self._set_device(chosen)

            allow = bool(sync_var.get())
            if allow != prefs.rogallylife_sync_allowed:
                if allow and not messagebox.askyesno(
                        f"Allow {SOURCE_NAME} sync?",
                        f"Turn this on only if {SOURCE_NAME} has given you permission "
                        f"to download its recommendations.\n\nIts robots.txt asks "
                        f"automated agents not to reuse its content, and it offers no "
                        f"API or licence.\n\nDo you have permission?", parent=window):
                    allow = False
                if allow != prefs.rogallylife_sync_allowed:
                    preferences.set_rogallylife_sync(allow, note="set in Settings")
                    self._update_source_label()
                    self._log(f"{SOURCE_NAME} sync turned {'on' if allow else 'off'}.")
            self._refresh()
            window.destroy()

        buttons = ttk.Frame(frame)
        buttons.grid(row=9, column=0, columnspan=2, pady=20, sticky="e")
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="right", padx=6)
        ttk.Button(buttons, text="Save", style="Accent.TButton",
                   command=save).pack(side="right")

        io_frame = ttk.Frame(frame)
        io_frame.grid(row=8, column=0, columnspan=2, sticky="w", pady=12)
        ttk.Button(io_frame, text="Import games…",
                   command=self._on_import).pack(side="left", padx=4)
        ttk.Button(io_frame, text="Export library…",
                   command=self._on_export).pack(side="left", padx=4)

    def _on_import(self) -> None:
        path = filedialog.askopenfilename(
            filetypes=[("Library", "*.json"), ("CSV", "*.csv"), ("Text", "*.txt")])
        if not path:
            return
        try:
            imported, message = import_games(Path(path))
        except (ValueError, OSError) as exc:
            messagebox.showerror("Import failed", str(exc))
            return
        self.entries, added, updated = merge_library_updates(self.entries, imported)
        self._save_library()
        self._refresh()
        self._log(f"{message} {added} new, {updated} updated.")

    def _on_export(self) -> None:
        path = filedialog.asksaveasfilename(
            defaultextension=".json",
            filetypes=[("Library", "*.json"), ("CSV", "*.csv")])
        if path:
            self._log(export_games(self.entries, Path(path)))



    def _toggle_view_mode(self) -> None:
        """Switch between the gaming Card Grid and the classic table view."""
        if getattr(self, "view_mode", "cards") == "cards":
            self.view_mode = "table"
            if hasattr(self, "card_grid") and self.card_grid.winfo_ismapped():
                self.card_grid.pack_forget()
            self.tree.pack(side="left", fill="both", expand=True)
            self.tree_scroll.pack(side="right", fill="y")
            if hasattr(self, "body") and hasattr(self, "right_notebook"):
                try:
                    self.body.add(self.right_notebook, weight=2)
                except Exception:
                    pass
            if hasattr(self, "view_toggle_btn"):
                self.view_toggle_btn.configure(text="View: [Cards]")
            self._sync_optimisation_for_selection()
        else:
            self.view_mode = "cards"
            if self.tree.winfo_ismapped():
                self.tree.pack_forget()
                self.tree_scroll.pack_forget()
            if (
                getattr(self, "ui_mode", "handheld") != "desktop"
                and hasattr(self, "body")
                and hasattr(self, "right_notebook")
            ):
                try:
                    self.body.forget(self.right_notebook)
                except Exception:
                    pass
            if hasattr(self, "card_grid"):
                self.card_grid.pack(side="left", fill="both", expand=True)
            if hasattr(self, "view_toggle_btn"):
                self.view_toggle_btn.configure(text="View: [Table]")
            self._sync_optimisation_for_selection()

    def _toggle_optimisation_view(self) -> None:
        """Toggle the full-width Optimisation workspace in Handheld mode (or switch tab in Desktop)."""
        if getattr(self, "ui_mode", "handheld") == "desktop":
            if hasattr(self, "right_notebook") and hasattr(self, "optimiser_frame"):
                self.right_notebook.select(self.optimiser_frame)
            if self._selected_entries():
                self._on_review_settings()
            return
        if getattr(self, "optimisation_visible", False):
            self.handheld_opt_frame.pack_forget()
            self.body.pack(fill="both", expand=True, padx=10, pady=2)
            self.optimisation_visible = False
            self.optimisation_btn.configure(text="Optimisation")
        else:
            if getattr(self, "tray_visible", False):
                self._toggle_inspection_tray()
            self.body.pack_forget()
            self.handheld_opt_frame.pack(fill="both", expand=True, padx=10, pady=2)
            self.optimisation_visible = True
            self.optimisation_btn.configure(text="← Library")
            if self._selected_entries():
                self._on_review_settings()

    def _open_game_settings(self) -> None:
        """Open the Optimisation workspace directly for the selected game."""
        if getattr(self, "ui_mode", "handheld") == "desktop":
            if hasattr(self, "right_notebook") and hasattr(self, "optimiser_frame"):
                self.right_notebook.select(self.optimiser_frame)
            if self._selected_entries():
                self._on_review_settings()
        else:
            if not getattr(self, "optimisation_visible", False):
                self._toggle_optimisation_view()
            elif self._selected_entries():
                self._on_review_settings()

    def _open_source_url(self) -> None:
        """Open the ROG Ally Life recommendations page for the selected game."""
        url = getattr(self, "_source_url", "")
        if url:
            webbrowser.open(url)

    def _on_card_selected(self, key: str) -> None:
        """Handle selection from the modern game card grid."""
        match = None
        for identity in self.identities:
            if identity.key == key:
                match = identity
                break
        if match:
            self.state.set_selection([key])
            self._apply_selection_to_tree()
            self._on_select()
            if hasattr(self, "shell"):
                self._sync_shell_views()

    # -- modern 5-section shell integration --------------------------------

    def _sync_shell_home_and_settings(self) -> None:
        if not hasattr(self, "shell"):
            return
        all_idents = list(self.identities)
        ready_cnt = 0
        warn_cnt = 0
        attn_cnt = 0
        untested_cnt = 0
        blk_cnt = 0
        attn_games = []
        l_counts: Dict[str, int] = {}
        for ident in all_idents:
            inst = ident.best_installation()
            if inst is not None:
                lname = (inst.entry.launcher or "Other").title()
                l_counts[lname] = l_counts.get(lname, 0) + 1
            rep = self._report_for(ident)
            r = rep.readiness
            if r == "READY":
                ready_cnt += 1
            elif r == "READY_WITH_WARNINGS":
                ready_cnt += 1
                warn_cnt += 1
            elif r in ("ACTION_REQUIRED", "NOT_READY"):
                attn_cnt += 1
                reason = ""
                for chk in getattr(rep, "checks", ()) or ():
                    if chk.outcome in ("FAIL", "WARN") and chk.reason:
                        reason = chk.reason
                        break
                if not reason:
                    reason = "Launch once while online to verify offline play"
                l_tag = inst.entry.launcher if inst is not None else ""
                attn_games.append((ident.key, ident.canonical_title, reason, l_tag))
            elif r == "UNSUPPORTED":
                blk_cnt += 1
            else:
                untested_cnt += 1

        ctx = getattr(self, "device_ctx", None)
        hw_summary = vault_widgets.format_host_hardware_summary(
            ctx,
            error=getattr(self, "_hardware_error", None),
            detecting=getattr(self, "_hardware_detecting", False),
        )
        dev_title = (hw_summary.get("device") or "Unknown Device").split("[")[0].strip()
        dev_details = " · ".join(
            p for p in (hw_summary.get("display"), hw_summary.get("battery"))
            if p and p != "—"
        ) or "How long a launch counts depends on the store."
        dev_note = (
            "Handheld profile active — TDP & battery guidance tailored to this device."
            if (ctx and getattr(ctx, "device_category", "") == "handheld")
            else (hw_summary.get("note") or "Desktop/laptop host — handheld TDP recommendations shown as advisory.")
        )

        self.shell.home_view.update_summary(
            total=len(all_idents),
            ready=ready_cnt,
            attention=attn_cnt,
            untested=untested_cnt,
            attention_games=attn_games,
            device_title=dev_title,
            device_details=dev_details,
            device_note=dev_note,
            warnings=warn_cnt,
            blocked=blk_cnt,
            launcher_counts=l_counts,
        )

        if not hasattr(self, "_cached_launchers"):
            try:
                self._cached_launchers = [
                    f"• {st.name}: {'Installed' if st.installed else 'Not found'}"
                    for st in launchers.probe_all()
                ]
            except Exception:
                self._cached_launchers = []
        installed_launchers = self._cached_launchers
        sys_lines = [
            f"Device: {dev_title}",
            dev_details or "Hardware details unavailable",
            "",
            "Launchers:",
            *installed_launchers,
        ]
        self.shell.settings_view.update_system_info("\n".join(sys_lines))
        try:
            backups = [
                (str(i), b.game_name or "Unknown", b.created_at, b.original_path)
                for i, b in enumerate(opt_tx.list_backups())
            ]
        except Exception:
            backups = []
        self.shell.settings_view.update_backups(backups)

    def _sync_shell_views(self) -> None:
        if not hasattr(self, "shell"):
            return
        self._sync_shell_home_and_settings()

        # Filter & sort for modern LibraryView
        launcher_filter = self.shell.library_view.active_launcher
        readiness_filter = self.shell.library_view.active_readiness
        query = self.shell.library_view.search_var.get().strip().lower()
        sort_by = self.shell.library_view.sort_var.get()

        display_idents = identity_mod._fold_dlc_identities(list(self.identities))
        counts: Dict[str, int] = {"All": len(display_idents)}
        filtered = []
        for ident in display_idents:
            inst = ident.best_installation()
            if inst is None:
                continue
            l_name = (inst.entry.launcher or "other").strip()
            l_key = "Battle.net" if l_name.lower() in ("battlenet", "battle.net") else (
                "EA" if l_name.lower() == "ea" else l_name.title()
            )
            if l_key not in ("Steam", "Xbox", "Epic", "GOG", "EA", "Ubisoft", "Battle.net"):
                l_key = "Other"
            counts[l_key] = counts.get(l_key, 0) + 1
            if launcher_filter != "All" and l_key != launcher_filter:
                continue
            if query and query not in ident.canonical_title.lower():
                continue
            rep = self._report_for(ident)
            if readiness_filter == "Ready" and rep.readiness not in ("READY", "READY_WITH_WARNINGS"):
                continue
            if readiness_filter == "Attention" and rep.readiness not in ("ACTION_REQUIRED", "NOT_READY"):
                continue
            if readiness_filter == "Untested" and rep.readiness in ("READY", "READY_WITH_WARNINGS", "ACTION_REQUIRED", "NOT_READY"):
                continue
            filtered.append((ident, inst, rep))

        if sort_by == "Readiness":
            order = {"READY": 0, "READY_WITH_WARNINGS": 1, "ACTION_REQUIRED": 2, "NOT_READY": 3}
            filtered.sort(key=lambda t: (order.get(t[2].readiness, 9), t[0].canonical_title.lower()))
        elif sort_by == "Launcher":
            filtered.sort(key=lambda t: (t[1].entry.launcher.lower(), t[0].canonical_title.lower()))
        else:
            filtered.sort(key=lambda t: t[0].canonical_title.lower())

        cards = []
        for ident, inst, rep in filtered:
            art = self.artwork.get_photo(inst.entry) if hasattr(self, "artwork") else None
            disc = self._discovery_reports.get(ident.key)
            hint = f"{len(disc.profiles)} source(s)" if (disc and disc.profiles) else ""
            cards.append(
                vault_widgets.GameCard(
                    key=ident.key,
                    title=ident.canonical_title,
                    launcher="+".join(ident.launchers),
                    readiness=rep.readiness,
                    settings_state=getattr(rep, "config_state", "") or rep.settings_state,
                    can_verify=bool(inst.can_verify),
                    profile_hint=hint,
                    tested=bool(inst.entry.last_result),
                    verify_label="Auto-verify" if inst.can_verify else "Manual verify",
                    artwork=art,
                )
            )
        self.shell.library_view.set_launcher_counts(counts)
        sel_keys = list(self.state.selection)
        self.shell.library_view.set_games(cards, selected_key=sel_keys[0] if sel_keys else None)

        # TravelView
        selected_set = set(self.settings.travel_selected_keys)
        travel_rows = []
        ready_inc = 0
        total_inc = 0
        for ident in self.identities:
            inst = ident.best_installation()
            if inst is None:
                continue
            rep = self._report_for(ident)
            inc = (ident.key in selected_set) if selected_set else True
            if inc:
                total_inc += 1
                if rep.readiness in ("READY", "READY_WITH_WARNINGS"):
                    ready_inc += 1
            next_act = getattr(rep, "summary", "") or "Ready"
            travel_rows.append(
                (ident.key, inc, ident.canonical_title, inst.entry.launcher, rep.readiness, next_act)
            )
        has_resumable = False
        try:
            has_resumable = getattr(prepare_run.load_run(), "resumable", False)
        except Exception:
            pass
        guidance = [
            "1. Launch each selected game online at least once so DRM/launchers cache offline tokens.",
            "2. Review Battery or Balanced optimisation profiles for long flights.",
            "3. Sync discovery sources before going offline — cached profiles stay available on the plane.",
        ]
        self.shell.travel_view.update_travel_state(
            rows=travel_rows,
            ready_count=ready_inc,
            total_included=total_inc,
            has_resumable=has_resumable,
            guidance_lines=guidance,
        )

    def _sync_shell_optimisation(
        self,
        *,
        entry_name: str,
        g4_mode: str,
        plan,
        catalog_entry,
        inspection,
        rec_set,
    ) -> None:
        if not hasattr(self, "shell"):
            return
        sel_idents = self._selected_identities()
        ident_key = sel_idents[0].key if sel_idents else identity_mod.identity_key(entry_name)
        disc_report = self._discovery_reports.get(ident_key)

        # Build separated In-Game rows and Handheld Hardware rows
        in_game_rows = []
        hardware_rows = []
        current_vals: Dict[str, str] = {}
        if inspection is not None:
            for f in getattr(inspection, "files", ()) or ():
                for k, v in (getattr(f, "current_values", {}) or {}).items():
                    current_vals[k] = str(v)

        seen_keys = set()
        if rec_set is not None:
            for rec in getattr(rec_set, "recommendations", ()) or ():
                key = getattr(rec, "canonical_setting", "") or getattr(rec, "setting_key", "") or getattr(rec, "setting", "")
                seen_keys.add(key)
                rec_val = str(getattr(rec, "recommended_value", "") or "")
                prov = str(getattr(rec, "provenance", "ESTIMATED") or "ESTIMATED")
                app = str(getattr(rec, "applicability", "manual") or "manual")
                cur = current_vals.get(key, "—")
                if key in ("tdp_watts", "vram_gb", "refresh_hz", "power_mode"):
                    hardware_rows.append((key, rec_val, "Armoury Crate / Quick Settings"))
                else:
                    in_game_rows.append((key, cur, rec_val, prov, app.upper()))

        # Merge discovered profile settings not already in rec_set
        if disc_report and disc_report.profiles:
            prof_idx = self._selected_profile_indices.get(ident_key, 0)
            if not (0 <= prof_idx < len(disc_report.profiles)):
                prof_idx = 0
            best = disc_report.profiles[prof_idx]
            for k, v in best.hardware_settings.items():
                hardware_rows.append((k, str(v), f"Device ({best.source_name})"))
            for k, v in best.in_game_settings.items():
                if k not in seen_keys:
                    seen_keys.add(k)
                    in_game_rows.append(
                        (k, current_vals.get(k, "—"), str(v), f"{best.source_name} ({best.confidence})", "IN-GAME MENU")
                    )

        # Always provide analytical mode-aware guidance when no catalog/source settings exist
        if rec_set is None and len(in_game_rows) < 3:
            policy = opt_recommender.MODE_POLICIES.get(g4_mode)
            if policy is not None:
                for k, v in policy.analytical_defaults.items():
                    if k not in seen_keys:
                        seen_keys.add(k)
                        in_game_rows.append(
                            (k, current_vals.get(k, "—"), str(v), "ESTIMATED (Analytical)", "IN-GAME MENU")
                        )

        if not hardware_rows:
            if g4_mode == "max_battery":
                hardware_rows = [
                    ("TDP Limit", "10–15W", "Armoury Crate / Quick Settings"),
                    ("Refresh Rate", "60 Hz", "Display / Quick Settings"),
                    ("FPS Cap", "30–40 FPS", "Radeon Chill / In-Game"),
                ]
            elif g4_mode == "max_performance":
                hardware_rows = [
                    ("TDP Limit", "25–30W (Turbo)", "Armoury Crate / Quick Settings"),
                    ("Refresh Rate", "120 Hz (VRR)", "Display / Quick Settings"),
                    ("VRAM Allocation", "8 GB+", "Armoury Crate GPU Settings"),
                ]
            else:
                hardware_rows = [
                    ("TDP Limit", "15–18W", "Armoury Crate / Quick Settings"),
                    ("Refresh Rate", "120 Hz (VRR)", "Display / Quick Settings"),
                    ("FPS Cap", "40–60 FPS", "Radeon Chill / In-Game"),
                ]

        applicable = plan.applicable() if plan is not None else []
        cfg_path = ""
        if applicable:
            cfg_path = applicable[0].file_path
        elif plan is not None and getattr(plan, "changes", None):
            for ch in plan.changes:
                if getattr(ch, "file_path", ""):
                    cfg_path = ch.file_path
                    break

        can_rollback = False
        try:
            can_rollback = any(
                entry_name.lower() in (b.game_name or "").lower()
                for b in opt_tx.list_backups()
            )
        except Exception:
            pass

        meta_line = f"Device: {getattr(self, 'detected_device_label', 'Unknown')} · Mode: {g4_mode.replace('_', ' ').title()}"
        self.shell.optimisation_view.render_game_optimisation(
            game_title=entry_name,
            meta_line=meta_line,
            in_game_rows=in_game_rows,
            hardware_rows=hardware_rows,
            discovery_report=disc_report,
            config_path=cfg_path,
            can_apply=bool(applicable and cfg_path),
            can_rollback=can_rollback,
        )

    def _on_shell_test_game(self, key: str) -> None:
        self._on_card_selected(key)
        self._on_test_selected()

    def _on_shell_filter_changed(self) -> None:
        self._sync_shell_views()

    def _on_shell_mode_changed(self, mode: str) -> None:
        self.mode_var.set(mode)
        self.shell.sidebar.set_mode(mode)
        self.shell.optimisation_view.set_mode(mode, notify=False)
        self._on_mode_changed()

    def _on_discover_online(self, *, use_cache: bool = False) -> None:
        sel = self._selected_identities()
        if not sel:
            messagebox.showinfo("Select a game", "Choose a game from your Library first.")
            return
        ident = sel[0]
        dev_fam = getattr(self.device_ctx, "device_id", "") if getattr(self, "device_ctx", None) else ""
        enabled = list(self.settings.enabled_sources)
        self.shell.optimisation_view.set_discovering(True)
        self._set_status(f"Discovering optimisation sources for {ident.canonical_title}…")

        def _run() -> None:
            rep = discover_optimisation_sources(
                ident,
                device_family=dev_fam,
                ral_resolver=self.resolver,
                enabled_sources=enabled,
                online=True,
                use_cache=use_cache,
            )
            self.ui_queue.put(("shell_discovery", (ident.key, rep)))

        threading.Thread(target=_run, name="travelready-source-discovery", daemon=True).start()

    def _on_preview_diff(self) -> None:
        plan = getattr(self, "current_plan", None)
        if plan is None:
            return
        lines = []
        for path in sorted({c.file_path for c in plan.applicable()}):
            run = opt_tx.dry_run(plan, path)
            lines.append(f"=== {path} ===")
            lines.append(run.diff if run.ok else "; ".join(run.errors))
        if not lines:
            lines.append("No SAFE file-level edits available; apply the recommended values in-game.")
        self._show_text_window("Preview Configuration Diff", "\n\n".join(lines))

    def _on_toggle_travel_game(self, key: str) -> None:
        all_keys = [i.key for i in self.identities]
        current = set(self.settings.travel_selected_keys or all_keys)
        if key in current:
            current.remove(key)
        else:
            current.add(key)
        self.settings.travel_selected_keys = sorted(current)
        self.settings.save()
        self._sync_shell_views()

    def _on_save_sources(self, enabled: Sequence[str]) -> None:
        self.settings.enabled_sources = list(enabled)
        self.settings.save()

    def _on_clear_discovery_cache(self) -> None:
        try:
            for p in source_cache_dir().glob("*.json"):
                p.unlink(missing_ok=True)
            self._discovery_reports.clear()
            messagebox.showinfo("Cache Cleared", "Multi-source discovery cache cleared.")
        except OSError as exc:
            messagebox.showerror("Error", str(exc))

    def _on_restore_backup_by_id(self, bid: str) -> None:
        backups = opt_tx.list_backups()
        try:
            backup = backups[int(bid)]
        except (ValueError, IndexError):
            return
        if not messagebox.askyesno(
            "Restore Backup",
            f"Restore {backup.original_path} from {backup.created_at}?",
        ):
            return
        try:
            opt_tx.restore_game_settings(backup)
            self._log(f"Restored backup: {backup.original_path}")
            self._sync_shell_home_and_settings()
            messagebox.showinfo("Restored", f"Restored:\n{backup.original_path}")
        except opt_tx.CriticalRestoreError as exc:
            messagebox.showerror("Critical", str(exc))

    def _on_shell_section_changed(self, section: str) -> None:
        if section == "settings":
            if hasattr(self, "_cached_launchers"):
                del self._cached_launchers
            self._sync_shell_home_and_settings()
        elif section == "optimisation" and self._selected_entries():
            self._sync_optimisation_for_selection()
            sel = self._selected_identities()
            if sel and sel[0].key not in self._discovery_reports:
                self._on_discover_online(use_cache=True)

    def _on_sync_all_sources(self) -> None:
        if not self.identities:
            messagebox.showinfo("No games", "Scan your library first.")
            return
        idents = list(self.identities)
        dev_fam = getattr(self.device_ctx, "device_id", "") if getattr(self, "device_ctx", None) else ""
        enabled = list(self.settings.enabled_sources)
        self._set_status(f"Syncing sources for {len(idents)} game(s)…")

        def _work() -> None:
            reports = batch_discover_sources(
                idents,
                device_family=dev_fam,
                ral_resolver=self.resolver,
                enabled_sources=enabled,
                use_cache=True,
                on_progress=lambda i, n, t: self.ui_queue.put(("status", f"Syncing ({i}/{n}): {t}")),
            )
            self.ui_queue.put(("shell_batch_discovery", reports))

        threading.Thread(target=_work, name="travelready-batch-sync", daemon=True).start()

    def _on_shell_profile_selected(self, idx: int) -> None:
        sel = self._selected_identities()
        if not sel:
            return
        self._selected_profile_indices[sel[0].key] = idx
        if self._selected_entries():
            self._sync_optimisation_for_selection()

    def _on_run_shell_benchmark(self) -> None:
        sel = self._selected_entries()
        name = sel[0].name if sel else "System"
        self._set_status(f"Collecting hardware telemetry baseline for {name}…")

        def _work() -> None:
            from .benchmark import collectors as bm_collectors

            cpu = bm_collectors.CpuUtilisationCollector().sample()
            gpu = bm_collectors.GpuUtilisationCollector().sample()
            tmp = bm_collectors.TemperaturePowerCollector().sample()
            lines = [
                f"Benchmark & Telemetry Snapshot — {name}",
                "=" * 48,
                f"CPU Utilisation: {cpu.value if cpu.available else cpu.reason}",
                f"GPU Utilisation: {gpu.value if gpu.available else gpu.reason}",
                f"Package Temp / Power: {tmp.value if tmp.available else tmp.reason}",
                "",
                "Note: Full 15s FPS/frame-time capture requires PresentMon/game active.",
            ]
            self.ui_queue.put(("shell_benchmark", (f"Benchmark Telemetry — {name}", "\n".join(lines))))

        threading.Thread(target=_work, name="travelready-benchmark", daemon=True).start()

    def _handle_gamepad_buttons(self, pressed) -> None:
        if not pressed:
            return
        if "LB" in pressed:
            self.shell.cycle_section(-1)
        elif "RB" in pressed:
            self.shell.cycle_section(1)
        if self.shell.active_section == "library":
            grid = self.shell.library_view.card_grid
            if "DPAD_LEFT" in pressed:
                grid._navigate(-1, 0)
            elif "DPAD_RIGHT" in pressed:
                grid._navigate(1, 0)
            elif "DPAD_UP" in pressed:
                grid._navigate(0, -1)
            elif "DPAD_DOWN" in pressed:
                grid._navigate(0, 1)
            elif "A" in pressed:
                grid._activate_focused()


def launch_gui() -> int:
    enable_dpi_awareness()                      # before Tk reads the display's DPI
    root = tk.Tk()
    TravelReadyGUI(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(launch_gui())
