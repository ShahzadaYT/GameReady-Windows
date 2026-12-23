"""Stage E regression tests: LauncherNavBar, GameCard redesign, and offline artwork."""
from __future__ import annotations

import base64
from pathlib import Path
import tkinter as tk
import pytest

from travelready import artwork, readiness, vault_widgets
from travelready.library import GameEntry


# Minimal valid 1x1 PNG
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _root_or_skip() -> tk.Tk:
    try:
        return tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")


def test_exact_artwork_key_uses_authoritative_ids_never_names():
    steam = GameEntry(
        name="Hades", launcher="steam", source="steam",
        launch_target="steam://rungameid/1145360",
    )
    xbox = GameEntry(
        name="Forza Horizon 5", launcher="xbox", source="xbox",
        package_family_name="Microsoft.624F8B84B80_8wekyb3d8bbwe",
    )
    epic = GameEntry(
        name="Alan Wake 2", launcher="epic", source="epic",
        launch_target="com.epicgames.launcher://apps/AlanWake2?action=launch",
    )
    name_only = GameEntry(name="Cyberpunk 2077", launcher="other", source="shortcuts")

    assert artwork.extract_exact_artwork_key(steam) == ("steam", "1145360")
    assert artwork.extract_exact_artwork_key(xbox) == ("xbox", "microsoft.624f8b84b80_8wekyb3d8bbwe")
    assert artwork.extract_exact_artwork_key(epic) == ("epic", "AlanWake2")
    assert artwork.extract_exact_artwork_key(name_only) is None


def test_offline_artwork_caching_from_xbox_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELREADY_DATA_DIR", str(tmp_path / "data"))
    install_dir = tmp_path / "XboxGame"
    assets_dir = install_dir / "Assets"
    assets_dir.mkdir(parents=True)
    logo = assets_dir / "Square150x150Logo.png"
    logo.write_bytes(_TINY_PNG)
    (install_dir / "AppxManifest.xml").write_text(
        "<Package><Properties><Logo>Assets\\Square150x150Logo.png</Logo></Properties></Package>",
        encoding="utf-8",
    )
    entry = GameEntry(
        name="Sample Xbox Game", launcher="xbox", source="xbox",
        package_family_name="Sample.Game_8wekyb3d8bbwe",
        install_dir=str(install_dir),
    )

    cached = artwork.ensure_cached_artwork(entry)
    assert cached is not None
    assert cached.is_file()
    assert cached.parent == tmp_path / "data" / "artwork"


def test_badge_info_distinguishes_all_six_readiness_states():
    root = _root_or_skip()
    root.withdraw()
    try:
        grid = vault_widgets.GameCardGrid(root, on_select=lambda _k: None)

        c_untested, lbl_untested = grid._badge_info("READINESS_UNKNOWN", tested=False)
        c_ready, lbl_ready = grid._badge_info("READY", tested=True)
        c_action, lbl_action = grid._badge_info("ACTION_REQUIRED", tested=True)
        c_warn, lbl_warn = grid._badge_info("READY_WITH_WARNINGS", tested=True)
        c_blocked, lbl_blocked = grid._badge_info("NOT_READY", tested=True)
        c_unknown, lbl_unknown = grid._badge_info("READINESS_UNKNOWN", tested=True)

        assert lbl_untested == "Not tested"
        assert c_untested != vault_widgets.COLOR_BLOCKED
        assert lbl_ready == "Ready"
        assert lbl_action == "Requires action"
        assert lbl_warn == "Warning"
        assert lbl_blocked == "Blocked"
        assert c_blocked == vault_widgets.COLOR_BLOCKED
        assert lbl_unknown == "Cannot determine"
    finally:
        root.destroy()


def test_launcher_nav_bar_all_launchers_and_counts():
    root = _root_or_skip()
    root.withdraw()
    selected = []
    try:
        nav = vault_widgets.LauncherNavBar(
            root, readiness.TAB_ORDER, on_select=selected.append,
        )
        nav.set_counts({tab: idx + 1 for idx, tab in enumerate(readiness.TAB_ORDER)})
        nav.set_active("Steam")
        root.update_idletasks()
        assert len(nav._hitboxes) == len(readiness.TAB_ORDER)
        # Click the Xbox pill
        x1, y1, x2, y2, tab = nav._hitboxes[1]
        assert tab == "Xbox"
        nav._on_click(type("E", (), {"x": (x1 + x2) / 2, "y": (y1 + y2) / 2})())
        assert selected == ["Xbox"]
    finally:
        root.destroy()
