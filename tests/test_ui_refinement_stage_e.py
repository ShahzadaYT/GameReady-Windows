"""Stage E regression tests: LauncherNavBar, GameCard redesign, and offline artwork."""
from __future__ import annotations

import base64
from pathlib import Path
import tkinter as tk
import pytest

from travelready import artwork, readiness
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
