"""The window: one handheld screen set over the real engines."""
from __future__ import annotations

import tkinter as tk

from . import __version__

#: Pixels per inch at 100% Windows display scaling.
BASE_DPI = 96.0


def enable_dpi_awareness() -> bool:
    """Ask Windows for real pixels. Must run before ``tk.Tk()``.

    Tk reads the display's DPI when it starts. Asked afterwards, Windows still
    stopped stretching the window, but Tk had already assumed 96 DPI, so at
    150% everything was drawn at two-thirds of its intended size.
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


def build(root: tk.Tk, backend=None, *, gamepad=None):
    """Put the app in ``root`` and return it."""
    from .ui.backend import EngineBackend
    from .ui.handheld import HandheldApp
    from .ui.theme import THEME
    from .ui.widgets import px

    backend = backend or EngineBackend()
    root.title(f"TravelReady {__version__}")
    root.configure(bg=THEME.bg_root)
    width = min(px(root, 1280), root.winfo_screenwidth())
    height = min(px(root, 720), root.winfo_screenheight())
    root.geometry(f"{width}x{height}+0+0")
    app = HandheldApp(root, backend, gamepad=gamepad)
    app.pack(fill="both", expand=True)
    backend.attach(app)

    def close() -> None:
        if not backend.busy:
            root.destroy()
            return
        backend.stop()                      # releases keep-awake before we go
        app.show_progress("Stopping after this game…", 0, 0)

        def wait() -> None:
            root.destroy() if not backend.busy else root.after(200, wait)

        wait()

    root.protocol("WM_DELETE_WINDOW", close)
    return app


def launch_gui() -> int:
    from .ui.gamepad import GamepadPoller

    enable_dpi_awareness()                      # before Tk reads the display's DPI
    root = tk.Tk()
    build(root, gamepad=GamepadPoller())
    if root.tk.call("tk", "windowingsystem") == "win32":
        root.state("zoomed")                    # the handheld's whole screen
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(launch_gui())
