"""main.py — application entry point."""
from __future__ import annotations

import os
import sys


def _attach_console_for_cli() -> None:
    """Attach parent console for windowed CLI invocations on Windows.

    In PyInstaller windowed builds (console=False), standard streams are
    detached unless redirected. When invoked with CLI arguments, we attach
    to the parent console while preserving any existing redirection to files
    or pipes.
    """
    if sys.platform != "win32":
        return

    import ctypes

    kernel32 = ctypes.windll.kernel32
    ATTACH_PARENT_PROCESS = 0xFFFFFFFF
    STD_OUTPUT_HANDLE = -11
    STD_ERROR_HANDLE = -12
    FILE_TYPE_DISK = 0x0001
    FILE_TYPE_PIPE = 0x0003

    h_out = kernel32.GetStdHandle(STD_OUTPUT_HANDLE)
    h_err = kernel32.GetStdHandle(STD_ERROR_HANDLE)
    out_redirected = kernel32.GetFileType(h_out) in (FILE_TYPE_DISK, FILE_TYPE_PIPE)
    err_redirected = kernel32.GetFileType(h_err) in (FILE_TYPE_DISK, FILE_TYPE_PIPE)

    attached = False
    try:
        if kernel32.AttachConsole(ATTACH_PARENT_PROCESS):
            attached = True
    except Exception:
        pass

    if sys.stdout is None:
        if out_redirected:
            try:
                import msvcrt
                fd = msvcrt.open_osfhandle(h_out, os.O_WRONLY)
                sys.stdout = open(fd, "w", encoding="utf-8", errors="replace", closefd=False)
            except Exception:
                pass
        elif attached:
            try:
                sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
            except OSError:
                pass
        if sys.stdout is None:
            try:
                sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
            except Exception:
                pass
    elif hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
        except Exception:
            pass

    if sys.stderr is None:
        if err_redirected:
            try:
                import msvcrt
                fd = msvcrt.open_osfhandle(h_err, os.O_WRONLY)
                sys.stderr = open(fd, "w", encoding="utf-8", errors="replace", closefd=False)
            except Exception:
                pass
        elif attached:
            try:
                sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
            except OSError:
                pass
        if sys.stderr is None:
            try:
                sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
            except Exception:
                pass
    elif hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(errors="replace")
        except Exception:
            pass


def main(argv=None) -> int:
    """Start the GUI, or the CLI when arguments are given."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv:
        _attach_console_for_cli()
        from .cli import main as cli_main
        return cli_main(argv)
    try:
        from .gui_app import launch_gui
    except ImportError as exc:                 # tkinter missing
        print(f"Graphical interface unavailable ({exc}).", file=sys.stderr)
        print("Run 'travelready --help' for the command line.", file=sys.stderr)
        return 1
    return launch_gui()


if __name__ == "__main__":
    raise SystemExit(main())
