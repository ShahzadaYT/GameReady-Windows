"""artwork.py — Offline, exact-ID game artwork discovery and caching.

Zero external runtime dependencies (``dependencies = []``). Uses exact
launcher metadata (Steam AppID, Xbox PackageFamilyName / AppxManifest, Epic
AppName, or exact executable path) — never loose name matching — and caches
resized PNG thumbnails under ``data_dir() / "artwork"`` for native Tkinter
``PhotoImage`` rendering.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Dict, Optional, Tuple
import xml.etree.ElementTree as ET

from . import apppaths

_STEAM_URL_RE = re.compile(r"steam://rungameid/(\d+)", re.IGNORECASE)
_EPIC_URL_RE = re.compile(r"com\.epicgames\.launcher://apps/([^?&#/]+)", re.IGNORECASE)

# Target thumbnail size in logical pixels (scaled cleanly by Tkinter)
THUMB_W = 54
THUMB_H = 72


def artwork_cache_dir() -> Path:
    """Return the offline PNG artwork cache directory."""
    d = apppaths.data_dir() / "artwork"
    d.mkdir(parents=True, exist_ok=True)
    return d


def extract_exact_artwork_key(entry) -> Optional[Tuple[str, str]]:
    """Return an exact ``(kind, identifier)`` tuple for ``entry``, or ``None``.

    Never guesses from display names. Only uses authoritative launcher IDs or
    an explicit executable path.
    """
    launcher = str(getattr(entry, "launcher", "") or "").strip().lower()
    target = str(getattr(entry, "launch_target", "") or "").strip()
    install_dir = str(getattr(entry, "install_dir", "") or "").strip()
    working_dir = str(getattr(entry, "working_dir", "") or "").strip()
    exe_path = str(getattr(entry, "exe_path", "") or "").strip()

    # 1. Steam AppID from steam://rungameid/<id> or steam_appid.txt
    m = _STEAM_URL_RE.search(target)
    if m:
        return ("steam", m.group(1))
    if launcher == "steam":
        for base in (install_dir, working_dir, str(Path(exe_path).parent) if exe_path else ""):
            if base:
                appid_file = Path(base) / "steam_appid.txt"
                if appid_file.is_file():
                    try:
                        raw = appid_file.read_text(encoding="utf-8", errors="ignore").strip()
                        if raw.isdigit():
                            return ("steam", raw)
                    except OSError:
                        pass

    # 2. Xbox / Microsoft Store PackageFamilyName or AppUserModelID
    pfn = str(getattr(entry, "package_family_name", "") or "").strip()
    aumid = str(getattr(entry, "app_user_model_id", "") or "").strip()
    if not pfn and "!" in aumid:
        pfn = aumid.split("!", 1)[0].strip()
    if pfn:
        return ("xbox", pfn.lower())

    # 3. Epic Games AppName
    em = _EPIC_URL_RE.search(target)
    if em:
        return ("epic", em.group(1))

    # 4. Exact executable path (valid for GOG, EA, Ubisoft, Battle.net, Other)
    if exe_path:
        return ("exe", os.path.normcase(os.path.normpath(exe_path)))

    return None


def cache_filename_for_key(key: Tuple[str, str]) -> str:
    """Deterministic cache filename for an exact artwork key."""
    digest = hashlib.sha256(f"{key[0]}:{key[1]}".encode("utf-8")).hexdigest()[:24]
    return f"{key[0]}_{digest}.png"


def _find_steam_root(entry) -> Optional[Path]:
    """Infer Steam root directory from entry paths or common Windows locations."""
    for raw in (
        getattr(entry, "install_dir", ""),
        getattr(entry, "exe_path", ""),
        getattr(entry, "working_dir", ""),
    ):
        if not raw:
            continue
        p = Path(raw)
        for parent in [p, *p.parents]:
            if parent.name.lower() == "steamapps":
                return parent.parent
    for candidate in (
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Steam",
    ):
        if (candidate / "appcache" / "librarycache").is_dir():
            return candidate
    return None


def _find_steam_artwork(entry, appid: str) -> Optional[Path]:
    """Locate Steam's local offline library cache image for ``appid``."""
    steam_root = _find_steam_root(entry)
    if steam_root is None:
        return None
    cache = steam_root / "appcache" / "librarycache"
    if not cache.is_dir():
        return None

    # Classic flat filenames
    for suffix in (
        f"{appid}_library_600x900.jpg",
        f"{appid}_library_capsule.jpg",
        f"{appid}_header.jpg",
        f"{appid}_icon.jpg",
    ):
        p = cache / suffix
        if p.is_file():
            return p

    # Newer Steam nested folder: librarycache/<appid>/<hash>_library_600x900.jpg
    sub = cache / appid
    if sub.is_dir():
        for pattern in ("*library_600x900*.jpg", "*library_capsule*.jpg", "*header*.jpg", "*.jpg", "*.png"):
            matches = sorted(sub.glob(pattern))
            if matches:
                return matches[0]
    return None


def _resolve_scaled_asset(base_dir: Path, rel_path: str) -> Optional[Path]:
    """Resolve an AppxManifest relative image path, including .scale-* variants."""
    if not rel_path:
        return None
    direct = base_dir / rel_path.replace("\\", "/")
    if direct.is_file():
        return direct
    stem = direct.stem
    suffix = direct.suffix or ".png"
    parent = direct.parent
    if parent.is_dir():
        candidates = sorted(parent.glob(f"{stem}.scale-*{suffix}"))
        if candidates:
            return candidates[-1]
        candidates = sorted(parent.glob(f"{stem}*{suffix}"))
        if candidates:
            return candidates[0]
    return None


def _find_xbox_artwork(entry) -> Optional[Path]:
    """Locate an Xbox / MS Store package's declared logo inside its install_dir."""
    install_dir = str(getattr(entry, "install_dir", "") or "").strip()
    if not install_dir:
        return None
    base = Path(install_dir)
    if not base.is_dir():
        return None

    # 1. MicrosoftGame.Config (GDK games)
    mgc = base / "MicrosoftGame.Config"
    if mgc.is_file():
        try:
            root = ET.parse(mgc).getroot()
            for tag in root.iter():
                if tag.tag.endswith("ShellVisuals"):
                    for attr in ("Square150x150Logo", "Square480x480Logo", "StoreLogo", "SplashScreenImage"):
                        val = tag.attrib.get(attr)
                        if val:
                            found = _resolve_scaled_asset(base, val)
                            if found:
                                return found
        except (ET.ParseError, OSError):
            pass

    # 2. AppxManifest.xml
    manifest = base / "AppxManifest.xml"
    if manifest.is_file():
        try:
            root = ET.parse(manifest).getroot()
            for tag_name in ("Square150x150Logo", "Square310x310Logo", "Logo", "Square44x44Logo"):
                for el in root.iter():
                    if el.tag.endswith(tag_name):
                        text_val = (el.text or "").strip()
                        if text_val:
                            found = _resolve_scaled_asset(base, text_val)
                            if found:
                                return found
                        for attr in ("Square150x150Logo", "Square44x44Logo", "Logo"):
                            aval = el.attrib.get(attr, "").strip()
                            if aval:
                                found = _resolve_scaled_asset(base, aval)
                                if found:
                                    return found
        except (ET.ParseError, OSError):
            pass
    return None


def _find_epic_artwork(app_name: str) -> Optional[Path]:
    """Locate Epic Games offline manifest/catalog image if cached locally."""
    prog_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    manifests_dir = prog_data / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests"
    if not manifests_dir.is_dir():
        return None
    for item_file in manifests_dir.glob("*.item"):
        try:
            data = json.loads(item_file.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        if str(data.get("AppName", "")).strip().lower() == app_name.lower():
            install_loc = str(data.get("InstallLocation", "") or "").strip()
            launch_exe = str(data.get("LaunchExecutable", "") or "").strip()
            if install_loc and launch_exe:
                exe = Path(install_loc) / launch_exe
                if exe.is_file():
                    return exe
    return None


def find_local_artwork_source(entry) -> Tuple[Optional[str], Optional[Path]]:
    """Return ``(source_type, path)`` for ``entry`` without any network access.

    ``source_type`` is ``"image"`` for raster image files or ``"exe"`` for
    Windows executable icon extraction.
    """
    key = extract_exact_artwork_key(entry)
    if key is None:
        return None, None

    kind, ident = key
    if kind == "steam":
        img = _find_steam_artwork(entry, ident)
        if img:
            return "image", img
    elif kind == "xbox":
        img = _find_xbox_artwork(entry)
        if img:
            return "image", img
    elif kind == "epic":
        epic_path = _find_epic_artwork(ident)
        if epic_path and epic_path.suffix.lower() == ".exe":
            return "exe", epic_path
    elif kind == "exe":
        exe = Path(ident)
        if exe.is_file():
            return "exe", exe

    # Fallback to exact exe_path if launcher cache had no image
    exe_str = str(getattr(entry, "exe_path", "") or "").strip()
    if exe_str:
        exe = Path(exe_str)
        if exe.is_file():
            return "exe", exe

    return None, None


# ---------------------------------------------------------------------------
# Zero-dependency Windows GDI+ PNG conversion & caching
# ---------------------------------------------------------------------------

_PNG_CLSID = (ctypes.c_ubyte * 16)(
    0x06, 0xF4, 0x7C, 0x55, 0x04, 0x1A, 0xD3, 0x11,
    0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E,
)


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", wintypes.UINT),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", wintypes.BOOL),
        ("SuppressExternalCodecs", wintypes.BOOL),
    ]


def _gdiplus_resize_to_png(src_path: Path, dst_path: Path, width: int, height: int) -> bool:
    """Convert and resize ``src_path`` to PNG at ``dst_path`` via Windows GDI+."""
    if sys.platform != "win32":
        return False
    try:
        gdiplus = ctypes.windll.gdiplus
    except OSError:
        return False

    token = ctypes.c_ulonglong(0)
    si = _GdiplusStartupInput(1, None, False, False)
    if gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(si), None) != 0:
        return False

    src_bmp = ctypes.c_void_p()
    dst_bmp = ctypes.c_void_p()
    graphics = ctypes.c_void_p()
    try:
        if gdiplus.GdipCreateBitmapFromFile(str(src_path), ctypes.byref(src_bmp)) != 0 or not src_bmp:
            return False
        # 0x26200A = PixelFormat32bppARGB
        if gdiplus.GdipCreateBitmapFromScan0(width, height, 0, 0x26200A, None, ctypes.byref(dst_bmp)) != 0:
            return False
        if gdiplus.GdipGetImageGraphicsContext(dst_bmp, ctypes.byref(graphics)) != 0:
            return False
        # InterpolationModeHighQualityBicubic = 7
        gdiplus.GdipSetInterpolationMode(graphics, 7)
        gdiplus.GdipDrawImageRectI(graphics, src_bmp, 0, 0, width, height)
        clsid = (ctypes.c_ubyte * 16)(*_PNG_CLSID)
        status = gdiplus.GdipSaveImageToFile(dst_bmp, str(dst_path), clsid, None)
        return status == 0 and dst_path.is_file()
    except Exception:
        return False
    finally:
        if graphics:
            gdiplus.GdipDeleteGraphics(graphics)
        if dst_bmp:
            gdiplus.GdipDisposeImage(dst_bmp)
        if src_bmp:
            gdiplus.GdipDisposeImage(src_bmp)
        gdiplus.GdiplusShutdown(token)


def _gdiplus_extract_exe_icon_png(exe_path: Path, dst_path: Path, size: int = 48) -> bool:
    """Extract the primary icon from ``exe_path`` and save as PNG via GDI+."""
    if sys.platform != "win32":
        return False
    try:
        shell32 = ctypes.windll.shell32
        user32 = ctypes.windll.user32
        gdiplus = ctypes.windll.gdiplus
    except OSError:
        return False

    large = (wintypes.HICON * 1)()
    count = shell32.ExtractIconExW(str(exe_path), 0, large, None, 1)
    if count <= 0 or not large[0]:
        return False

    hicon = large[0]
    token = ctypes.c_ulonglong(0)
    si = _GdiplusStartupInput(1, None, False, False)
    if gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(si), None) != 0:
        user32.DestroyIcon(hicon)
        return False

    icon_bmp = ctypes.c_void_p()
    dst_bmp = ctypes.c_void_p()
    graphics = ctypes.c_void_p()
    try:
        if gdiplus.GdipCreateBitmapFromHICON(hicon, ctypes.byref(icon_bmp)) != 0 or not icon_bmp:
            return False
        if gdiplus.GdipCreateBitmapFromScan0(size, size, 0, 0x26200A, None, ctypes.byref(dst_bmp)) != 0:
            return False
        if gdiplus.GdipGetImageGraphicsContext(dst_bmp, ctypes.byref(graphics)) != 0:
            return False
        gdiplus.GdipSetInterpolationMode(graphics, 7)
        gdiplus.GdipDrawImageRectI(graphics, icon_bmp, 0, 0, size, size)
        clsid = (ctypes.c_ubyte * 16)(*_PNG_CLSID)
        status = gdiplus.GdipSaveImageToFile(dst_bmp, str(dst_path), clsid, None)
        return status == 0 and dst_path.is_file()
    except Exception:
        return False
    finally:
        if graphics:
            gdiplus.GdipDeleteGraphics(graphics)
        if dst_bmp:
            gdiplus.GdipDisposeImage(dst_bmp)
        if icon_bmp:
            gdiplus.GdipDisposeImage(icon_bmp)
        gdiplus.GdiplusShutdown(token)
        user32.DestroyIcon(hicon)


def ensure_cached_artwork(entry) -> Optional[Path]:
    """Return path to cached PNG thumbnail for ``entry``, or ``None``."""
    key = extract_exact_artwork_key(entry)
    if key is None:
        return None
    cached = artwork_cache_dir() / cache_filename_for_key(key)
    if cached.is_file():
        return cached

    src_type, src_path = find_local_artwork_source(entry)
    if src_path is None:
        return None

    if src_type == "image":
        if _gdiplus_resize_to_png(src_path, cached, THUMB_W, THUMB_H):
            return cached
        if src_path.suffix.lower() == ".png":
            try:
                shutil.copy2(src_path, cached)
                return cached
            except OSError:
                return None
    elif src_type == "exe":
        if _gdiplus_extract_exe_icon_png(src_path, cached, size=48):
            return cached

    return None


class ArtworkManager:
    """In-memory Tkinter ``PhotoImage`` cache backed by offline PNGs."""

    def __init__(self, master=None) -> None:
        self.master = master
        self._images: Dict[str, object] = {}
        self._misses: set[str] = set()

    def get_photo(self, entry) -> Optional[object]:
        """Return a cached ``tk.PhotoImage`` for ``entry``, or ``None``."""
        key = extract_exact_artwork_key(entry)
        if key is None:
            return None
        cache_id = f"{key[0]}:{key[1]}"
        if cache_id in self._images:
            return self._images[cache_id]
        if cache_id in self._misses:
            return None

        png_path = ensure_cached_artwork(entry)
        if png_path is None:
            self._misses.add(cache_id)
            return None

        try:
            import tkinter as tk
            img = tk.PhotoImage(file=str(png_path), master=self.master)
            self._images[cache_id] = img
            return img
        except Exception:
            self._misses.add(cache_id)
            return None
