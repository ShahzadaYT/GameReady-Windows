"""Cover art from Steam's own cache, decoded by Windows (GDI+).

Read-only: nothing is downloaded, copied or bundled. Finding and decoding run on
one worker thread; only the finished pixels become a ``PhotoImage`` on the Tk
thread. Every failure means "no picture", never an error.
"""
from __future__ import annotations

import ctypes
import os
import queue
import threading
import tkinter as tk
from collections import OrderedDict
from typing import Callable, Optional, Tuple

#: File names to try, best first.
NAMES = {
    "tile": ("library_600x900.jpg", "header.jpg", "library_header.jpg"),
    "wide": ("header.jpg", "library_header.jpg", "library_600x900.jpg"),   # a short tile
    "hero": ("library_hero.jpg", "header.jpg", "library_header.jpg"),
}
MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 24_000_000             # Steam's largest (a 3840x1240 hero) is under 5 million
CACHE_BYTES = 24 * 1024 * 1024      # pictures kept, as Tk holds them: several screens of tiles
_QUEUED = 60                        # older requests have scrolled away


def find_art(steam: str, appid: str, kind: str) -> str:
    """The picture's path, directly in the game's folder or one folder down, or ``''``."""
    if not steam or not (appid.isascii() and appid.isdigit()):
        return ""
    folder = os.path.join(steam, "appcache", "librarycache", appid)
    try:
        with os.scandir(folder) as entries:
            below = sorted(e.path for e in entries if e.is_dir())
    except OSError:
        return ""
    for name in NAMES[kind]:
        for place in (folder, *below):
            path = os.path.join(place, name)
            if os.path.isfile(path):
                return path
    return ""


def read_art(path: str) -> bytes:
    """The file's bytes, or ``b''`` when it is missing or too large."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError:
        return b""
    return data if len(data) <= MAX_BYTES else b""


# -- GDI+ --------------------------------------------------------------------

_P = ctypes.c_void_p
_I = ctypes.c_int
_gdi = None
_gdi_lock = threading.Lock()


class _Startup(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("callback", _P),
                ("no_thread", _I), ("no_codecs", _I)]


class _Locked(ctypes.Structure):
    _fields_ = [("width", ctypes.c_uint), ("height", ctypes.c_uint), ("stride", _I),
                ("format", _I), ("scan0", _P), ("reserved", _P)]


class _Rect(ctypes.Structure):
    _fields_ = [("x", _I), ("y", _I), ("w", _I), ("h", _I)]


def _load():
    """``(gdiplus, shlwapi)``, started once; ``None`` where there is no Windows."""
    global _gdi
    with _gdi_lock:
        if _gdi is None:
            try:
                plus = ctypes.WinDLL("gdiplus")
                shell = ctypes.WinDLL("shlwapi")
                out = ctypes.POINTER(_P)
                uint = ctypes.POINTER(ctypes.c_uint)
                for name, types in (
                    ("GdiplusStartup", [ctypes.POINTER(ctypes.c_size_t),
                                        ctypes.POINTER(_Startup), _P]),
                    ("GdipCreateBitmapFromStream", [_P, out]),
                    ("GdipGetImageWidth", [_P, uint]),
                    ("GdipGetImageHeight", [_P, uint]),
                    ("GdipCreateBitmapFromScan0", [_I, _I, _I, _I, _P, out]),
                    ("GdipGetImageGraphicsContext", [_P, out]),
                    ("GdipGraphicsClear", [_P, ctypes.c_uint32]),
                    ("GdipSetInterpolationMode", [_P, _I]),
                    ("GdipSetPixelOffsetMode", [_P, _I]),
                    ("GdipDrawImageRectRectI", [_P, _P] + [_I] * 9 + [_P, _P, _P]),
                    ("GdipBitmapLockBits", [_P, ctypes.POINTER(_Rect), ctypes.c_uint, _I,
                                            ctypes.POINTER(_Locked)]),
                    ("GdipBitmapUnlockBits", [_P, ctypes.POINTER(_Locked)]),
                    ("GdipDeleteGraphics", [_P]),
                    ("GdipDisposeImage", [_P]),
                ):
                    function = getattr(plus, name)
                    function.argtypes, function.restype = types, _I
                shell.SHCreateMemStream.argtypes = [ctypes.c_char_p, ctypes.c_uint]
                shell.SHCreateMemStream.restype = _P
                token = ctypes.c_size_t()
                if plus.GdiplusStartup(ctypes.byref(token), ctypes.byref(_Startup(1)), None):
                    raise OSError("GDI+ did not start")
                _gdi = (plus, shell)
            except (AttributeError, OSError):
                _gdi = False
        return _gdi or None


def _release(stream) -> None:
    table = ctypes.cast(stream, ctypes.POINTER(ctypes.POINTER(_P))).contents
    ctypes.WINFUNCTYPE(ctypes.c_ulong, _P)(table[2])(stream)


def decode(data: bytes, width: int, height: int, fill: str, *, crop: bool = False
           ) -> Optional[bytes]:
    """``data`` scaled to ``width`` x ``height`` as a PPM picture, or ``None``.

    A picture of roughly that shape is cropped to fill it; a very different one
    is shown whole on ``fill``, unless ``crop``.
    """
    libraries = _load()
    if not libraries or not data or width < 1 or height < 1:
        return None
    plus, shell = libraries
    stream = shell.SHCreateMemStream(data, len(data))
    if not stream:
        return None
    source, target, graphics = _P(), _P(), _P()
    try:
        if plus.GdipCreateBitmapFromStream(stream, ctypes.byref(source)):
            return None
        w0, h0 = ctypes.c_uint(), ctypes.c_uint()
        if (plus.GdipGetImageWidth(source, ctypes.byref(w0))
                or plus.GdipGetImageHeight(source, ctypes.byref(h0))
                or not 0 < w0.value * h0.value <= MAX_PIXELS):
            return None
        sw, sh, sx, sy = w0.value, h0.value, 0, 0
        dw, dh, dx, dy = width, height, 0, 0
        shape = (sw / sh) / (width / height)
        if crop or 0.75 <= shape <= 1.34:
            if shape > 1:
                sw = max(1, round(sh * width / height))
                sx = (w0.value - sw) // 2
            else:
                sh = max(1, round(sw * height / width))
                sy = (h0.value - sh) // 2
        elif shape > 1:
            dh = max(1, round(width * sh / sw))
            dy = (height - dh) // 2
        else:
            dw = max(1, round(height * sw / sh))
            dx = (width - dw) // 2
        rgb32 = 0x22009
        if (plus.GdipCreateBitmapFromScan0(width, height, 0, rgb32, None, ctypes.byref(target))
                or plus.GdipGetImageGraphicsContext(target, ctypes.byref(graphics))):
            return None
        plus.GdipGraphicsClear(graphics, 0xFF000000 | int(fill.lstrip("#"), 16))
        plus.GdipSetInterpolationMode(graphics, 7)          # high quality bicubic
        plus.GdipSetPixelOffsetMode(graphics, 2)
        if plus.GdipDrawImageRectRectI(graphics, source, dx, dy, dw, dh, sx, sy, sw, sh,
                                       2, None, None, None):
            return None                                     # a damaged picture ends here
        locked, whole = _Locked(), _Rect(0, 0, width, height)
        if plus.GdipBitmapLockBits(target, ctypes.byref(whole), 1, rgb32, ctypes.byref(locked)):
            return None
        try:
            pixels = ctypes.string_at(locked.scan0, width * height * 4)
        finally:
            plus.GdipBitmapUnlockBits(target, ctypes.byref(locked))
        rgb = bytearray(width * height * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = pixels[2::4], pixels[1::4], pixels[0::4]
        return b"P6\n%d %d\n255\n" % (width, height) + bytes(rgb)
    finally:
        if graphics:
            plus.GdipDeleteGraphics(graphics)
        for image in (target, source):
            if image:
                plus.GdipDisposeImage(image)
        _release(stream)


# -- cache -------------------------------------------------------------------

Key = Tuple[str, str, int, int, str]        # appid, kind, width, height, fill


def _work(asked: "queue.LifoQueue", done: "queue.Queue", steam_root: Callable[[], str]) -> None:
    """The worker. It holds no Tk object, so it can never be the one to collect one."""
    steam = None
    while True:
        key = asked.get()
        if key is None:
            return
        appid, kind, width, height, fill = key
        try:
            if steam is None:
                steam = steam_root() or ""
            path = find_art(steam, appid, kind)
            picture = decode(read_art(path), width, height, fill,
                             crop=kind != "tile") if path else None
        except Exception:               # no picture is always an acceptable answer
            picture = None
        done.put((key, picture))


class ArtCache:
    """Pictures for the widgets of one window. Used on the Tk thread only."""

    def __init__(self, master: tk.Misc, steam_root: Callable[[], str]) -> None:
        self.master = master
        self._asked: "queue.LifoQueue" = queue.LifoQueue()      # newest first: it is on screen
        self._done: "queue.Queue" = queue.Queue()
        self._ready: "OrderedDict[Key, Optional[tk.PhotoImage]]" = OrderedDict()
        self._waiting: dict = {}        # key -> what to call when it arrives
        self.size = 0
        self._thread = threading.Thread(target=_work, args=(self._asked, self._done, steam_root),
                                        daemon=True)
        self._thread.start()
        self._polling = False

    def get(self, key: Key, ready: Callable[[], None]) -> Optional[tk.PhotoImage]:
        """The picture if it is decoded; otherwise ask, and call ``ready`` later."""
        if key in self._ready:
            self._ready.move_to_end(key)
            return self._ready[key]
        if key not in self._waiting:
            while self._asked.qsize() >= _QUEUED:       # forget what scrolled away
                try:
                    oldest = self._asked.queue.pop(0)
                except IndexError:
                    break
                self._waiting.pop(oldest, None)
            self._asked.put(key)
        self._waiting[key] = ready
        if not self._polling:
            self._polling = True
            self.master.after(20, self._poll)
        return None

    @property
    def busy(self) -> bool:
        return bool(self._waiting)

    def _poll(self) -> None:
        arrived = set()
        for _ in range(8):              # a few per turn keeps the window answering
            try:
                key, picture = self._done.get_nowait()
            except queue.Empty:
                break
            ready = self._waiting.pop(key, None)
            image = None
            if picture:
                try:                    # "put", not data=: that would keep a second copy
                    image = tk.PhotoImage(master=self.master)
                    image.tk.call(image.name, "put", picture, "-format", "ppm")
                except (tk.TclError, MemoryError):
                    image = None
            self._keep(key, image)
            if ready:
                arrived.add(ready)
        for ready in arrived:
            try:
                ready()
            except tk.TclError:         # the widget that asked is gone
                pass
        self._polling = bool(self._waiting)
        if self._polling:
            self.master.after(20, self._poll)

    def _keep(self, key: Key, image: Optional[tk.PhotoImage]) -> None:
        self._ready[key] = image
        self.size += key[2] * key[3] * 4 if image else 0
        while self.size > CACHE_BYTES or len(self._ready) > 1000:
            old, gone = self._ready.popitem(last=False)
            self.size -= old[2] * old[3] * 4 if gone else 0
