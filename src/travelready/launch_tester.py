"""launch_tester.py — core launch + process-monitoring engine.

Launches a game and verifies that it genuinely starts: the process must
actually appear AND survive the configured validation period. CreateProcess
succeeding alone is never reported as PASS.

What changed and why
--------------------
The previous engine had exactly two detection signals — an exact
``expected_process`` image name, or the PID it started (``exe`` launches only).
Every EA entry in the supplied library is a ``link2ea://`` URI with an empty
``exe_path`` and an empty ``expected_process``, so neither signal could ever
fire and the loop always ran to timeout. Raising the timeouts to 45 s / 90 s
made each guaranteed failure slower, not likelier to succeed. See
``docs/ENGINEERING_ASSESSMENT.md`` §2.

Detection is now multi-signal, in confidence order:

1. ``expected_process`` / ``alt_processes`` image names (new PIDs only);
2. descendants of the PID we started;
3. any new process running from the game's **install directory**
   (restores ``find_pids_by_path_prefix`` from the older build, which existed
   precisely to "catch game helper processes whose names differ from the
   expected process name");
4. the PID we started, for direct ``exe`` launches.

Launch and verification are also separated. A game can be launched
automatically while being honestly reported as manually-verified — the model
Xbox needs, and the one the older build already used.

SAFETY CONTRACT
---------------
* Never bypasses DRM or anti-cheat. It starts a game the way the launcher
  would and watches for its process.
* Cleanup only ever touches the tree it started or positively identified, and
  :mod:`travelready.processes` refuses protected processes outright.
* Anything that cannot be verified safely is reported MANUAL / UNKNOWN — never
  optimistically passed.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Callable, List, Optional, Sequence

from . import anticheat, environment
from .library import (
    GameEntry, as_path, effective_launch_method, effective_launch_target,
    is_pseudo_path,
)
from .apppaths import data_file
from .processes import (
    IS_WINDOWS, LAUNCHER_PROCESSES, ProcInfo, ProcessTable, default_table,
    is_protected_name,
)
from .textnorm import leaf

# --------------------------------------------------------------------------
# constants (values preserved from the shipped build unless noted)
# --------------------------------------------------------------------------

DEFAULT_LAUNCH_TIMEOUT = 60
DEFAULT_VALIDATION_TIME = 15
QUICK_VALIDATION_TIME = 5
#: How long a game's window must stay up and responding. A first launch shows
#: licence, sign-in and shader steps, so it gets longer. Tune on the device.
FIRST_LAUNCH_SETTLE = 90
SMOKE_DEFAULT_DURATION = 30
SMOKE_PRESETS = [30, 60, 90, 120]
MAX_RESPAWNS = 5

EA_LAUNCHER_PHASE_TIMEOUT = 45
EA_GAME_PHASE_TIMEOUT = 90
URI_LAUNCH_TIMEOUT = 90
XBOX_LAUNCH_TIMEOUT = 90

POLL_INTERVAL = 1
#: How long a game gets to close after being asked, and how often it is asked.
GRACEFUL_WAIT = 60
CLOSE_REPEAT = 10
FORCE_WAIT = 5
#: Everything must stay gone this long before the game counts as closed.
CONFIRM_QUIET = 5
#: While one will not close: how often it is named on screen and asked again.
STILL_OPEN_REPEAT = 30
#: Internet lost mid-run: how long to wait for it, and how often to look.
INTERNET_WAIT = 15 * 60
INTERNET_RETRY = 30

#: Extra window after the launch timeout in which a late-starting game is still
#: recognised — reported distinctly instead of as a plain timeout.
LATE_START_GRACE = 15

#: How long to wait for a replacement process after the tracked one exits.
#: Real games re-exec routinely (32-bit stub handing off to the 64-bit binary,
#: a launcher shim, an anti-cheat bootstrap starting the real executable), and
#: there is always a gap. Treating the first disappearance as "the game
#: exited" is what makes a healthy launch look like an immediate crash.
RESPAWN_GRACE = 5

_EA_LAUNCHER_PROCS = frozenset({
    "ealink.exe", "origin.exe", "eadesktop.exe",
    "easteamproxy.exe", "eabackgroundservice.exe",
})

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_TIMEOUT = "TIMEOUT"
STATUS_UNKNOWN = "UNKNOWN"
STATUS_MANUAL = "MANUAL"
STATUS_MANUAL_REQUIRED = "MANUAL_REQUIRED"
STATUS_ACCESS_DENIED = "ACCESS_DENIED"
STATUS_NOT_FOUND = "NOT_FOUND"
STATUS_STOPPED = "STOPPED"
STATUS_NEEDS_YOU = "NEEDS_YOU"
ALL_STATUSES = [
    STATUS_PASS, STATUS_FAIL, STATUS_TIMEOUT, STATUS_UNKNOWN, STATUS_MANUAL,
    STATUS_MANUAL_REQUIRED, STATUS_ACCESS_DENIED, STATUS_NOT_FOUND, STATUS_STOPPED,
    STATUS_NEEDS_YOU,
]

STAGE_LAUNCHER_STARTED = "LAUNCHER_STARTED"
STAGE_GAME_PROCESS_STARTED = "GAME_PROCESS_STARTED"
STAGE_GAME_SURVIVED = "GAME_SURVIVED_10_SECONDS"
STAGE_GAME_FAILED = "GAME_FAILED_TO_START"
STAGE_TIMEOUT = "STAGE_TIMEOUT"
STAGE_MANUAL_REQUIRED = "STAGE_MANUAL_REQUIRED"

MODE_QUICK = "quick"
MODE_STANDARD = "standard"
MODE_MANUAL = "manual"
MODE_SMOKE = "smoke"
ALL_MODES = [MODE_QUICK, MODE_STANDARD, MODE_MANUAL, MODE_SMOKE]

METHOD_EXE = "exe"
METHOD_URI = "uri"
METHOD_SHELL = "shell"
METHOD_SHORTCUT = "shortcut"

VALID_EXE_SUFFIXES = (".exe", ".bat", ".cmd", ".ps1", ".com", ".lnk")

# How the game process was identified, recorded on every result so the UI can
# be honest about confidence instead of implying verification it did not do.
VERIFIED_BY_PACKAGE = "package_family"
VERIFIED_BY_NAME = "expected_process"
VERIFIED_BY_CHILD = "child_process"
VERIFIED_BY_INSTALL_DIR = "install_dir"
VERIFIED_BY_LAUNCHED_PID = "launched_pid"
VERIFIED_MANUAL = "manual_confirmation"
VERIFIED_NONE = ""

#: Distinguishable outcomes. The brief requires these EA failure states to be
#: told apart rather than collapsed into a single TIMEOUT.
OUTCOME_OK = "GAME_VERIFIED"
OUTCOME_LAUNCHER_NOT_STARTED = "LAUNCHER_NOT_STARTED"
OUTCOME_LAUNCHER_ONLY = "LAUNCHER_STARTED_GAME_DID_NOT"
OUTCOME_NO_DETECTION_SIGNAL = "NO_DETECTION_SIGNAL_AVAILABLE"
OUTCOME_WRONG_PROCESS_NAME = "EXPECTED_PROCESS_NOT_SEEN_BUT_INSTALL_DIR_ACTIVE"
OUTCOME_LATE_START = "GAME_STARTED_AFTER_DETECTION_WINDOW"
OUTCOME_CONCURRENT_SESSION = "CONCURRENT_SESSION"
OUTCOME_INCOMPLETE_ENUM = "INCOMPLETE_PROCESS_TABLE"
OUTCOME_AMBIGUOUS_OWNERSHIP = "AMBIGUOUS_OWNERSHIP"

#: Default exit confirmation timeout after cleanup (seconds).
EXIT_CONFIRM_TIMEOUT = 15.0

#: A check reads the clock every second or so. A longer gap means the PC slept.
SLEPT_AFTER = 60.0
#: How long a launch or a progress line may block and still not count as sleep: a
#: Windows prompt waiting for an answer, or a console the user is selecting in.
BLOCKED_AT_MOST = 600.0

_ACTIVE_SESSION_LOCK = threading.Lock()
_ACTIVE_SESSION_ID: Optional[str] = None


def active_session_id() -> Optional[str]:
    """Return the active TravelReady-owned test session ID, or None."""
    return _ACTIVE_SESSION_ID
OUTCOME_IMMEDIATE_EXIT = "GAME_EXITED_IMMEDIATELY"
OUTCOME_RESPAWNED = "GAME_RESPAWNED"
OUTCOME_MANUAL = "MANUAL_VERIFICATION"
OUTCOME_STOPPED = "STOPPED_BY_USER"
OUTCOME_LAUNCH_ERROR = "LAUNCH_ERROR"
OUTCOME_NO_WINDOW = "NO_RESPONDING_GAME_WINDOW"

#: What the morning summary groups by, for outcomes without a better reason.
_CAUSES = {
    OUTCOME_LAUNCH_ERROR: "Could not be started",
    OUTCOME_IMMEDIATE_EXIT: "The game closed by itself",
    OUTCOME_NO_DETECTION_SIGNAL: "TravelReady cannot tell which program is the game",
    OUTCOME_NO_WINDOW: "No working game window appeared",
    OUTCOME_MANUAL: "Check this one yourself",
}

_GENERIC_DIRS = {
    "program files", "program files (x86)", "desktop", "windows",
    "pictures", "documents", "downloads", "users", "public", "temp",
    "programdata", "appdata", "local", "roaming", "system32", "xboxgames",
    "steamapps", "common", "games", "c:", "",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class TestResult:
    """The outcome of launching and verifying one game."""

    name: str = ""
    launcher: str = ""
    exe_path: str = ""
    launch_method: str = ""
    launch_target: str = ""
    status: str = STATUS_UNKNOWN
    outcome: str = ""
    launch_stage: str = ""
    verified_by: str = VERIFIED_NONE
    verification_possible: bool = True
    corrected_process: str = ""
    launcher_started: bool = False
    game_process_detected: bool = False
    game_survived: bool = False
    process_created: bool = False
    pid: Optional[int] = None
    launcher_pid: Optional[int] = None
    child_pids: List[int] = field(default_factory=list)
    respawns: int = 0
    time_to_launch: float = 0.0
    validation_duration: float = 0.0
    error_message: str = ""
    failure_hint: str = ""
    cleanup_performed: bool = False
    cleanup_ok: bool = True
    survivors: List[int] = field(default_factory=list)
    session_id: str = ""
    halt_queue: bool = False
    halt_reason: str = ""
    notes: List[str] = field(default_factory=list)
    #: Why it needs the user, in words the summary can group by.
    cause: str = ""
    window_seen: bool = False
    #: "asked", "forced", "still open" or "" when there was nothing to close.
    close_method: str = ""
    #: "online" or "offline" once the run loop saw that hold throughout, else "".
    network: str = ""
    #: The PC slept during the check, so nothing it saw counts.
    slept: bool = False
    started_at: str = field(default_factory=_now_iso)
    finished_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------
# helpers preserved / restored from the older build
# --------------------------------------------------------------------------

def is_valid_executable(file_path: str) -> bool:
    """True when the file exists and looks launchable on Windows.

    On a non-Windows host a Windows-style path cannot be checked for
    existence, so only the suffix is validated. Launching is refused on
    non-Windows anyway (see :func:`_start_process`), so this cannot turn into
    an unchecked launch on a real device.
    """
    if not file_path or is_pseudo_path(file_path):
        return False
    wp = as_path(file_path)
    if not IS_WINDOWS and isinstance(wp, PureWindowsPath):
        return wp.suffix.lower() in VALID_EXE_SUFFIXES
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        return False
    if p.suffix.lower() in VALID_EXE_SUFFIXES:
        return True
    try:
        with open(p, "rb") as fh:
            return fh.read(2) == b"MZ"
    except OSError:
        return False


def safe_install_dir(entry_or_path) -> str:
    """The game's install directory, or ``''`` when it is not a safe scope.

    Restored from the older build. A directory that is too generic
    (``C:\\Program Files``, a drive root, ``C:\\XboxGames``) is rejected, so
    install-directory process matching can never sweep in unrelated software.
    """
    if isinstance(entry_or_path, GameEntry):
        candidate = entry_or_path.install_dir or entry_or_path.working_dir
        if not candidate and entry_or_path.exe_path and not is_pseudo_path(entry_or_path.exe_path):
            candidate = str(as_path(entry_or_path.exe_path).parent)
    else:
        candidate = str(entry_or_path or "")
        if candidate and not is_pseudo_path(candidate) and as_path(candidate).suffix:
            candidate = str(as_path(candidate).parent)
    if not candidate or is_pseudo_path(candidate):
        return ""
    p = as_path(candidate)
    if p.name.lower() in _GENERIC_DIRS or p == p.parent:
        return ""
    # Reject a shared root such as C:\, C:\Program Files or C:\XboxGames:
    # a game must sit at least one level inside one, or install-directory
    # matching could sweep in unrelated software.
    parts = [x for x in p.parts if x not in ("\\", "/")]
    if len(parts) <= 2:
        return ""
    return str(p)


def package_family(entry: GameEntry) -> str:
    """The stored family name, else the one in a ``shell:AppsFolder`` target."""
    if entry.package_family_name:
        return entry.package_family_name
    match = re.match(r"shell:AppsFolder\\([^!\\]+_[^!\\]+)!", entry.launch_target or "", re.I)
    return match.group(1) if match else ""


def can_auto_close(entry: GameEntry) -> tuple[bool, str]:
    """Can a test reliably close what this entry launches?

    Preserved from the older build: *"Prepare-for-travel must NEVER launch what
    it cannot close, otherwise games pile up and stay running."* Closable means
    we create the process ourselves, know its process name, or can track new
    processes inside its install directory.
    """
    if package_family(entry):
        return True, "known app package"
    if entry.process_names():
        return True, "known process name"
    if safe_install_dir(entry):
        return True, "trackable install directory"
    # Last: it asks the disk, and a game's drive may not be answering.
    if effective_launch_method(entry) == METHOD_EXE and is_valid_executable(entry.exe_path):
        return True, "launched directly"
    return False, "no way to identify or close the launched game"


def _map_creation_error(exc: BaseException) -> tuple[str, str]:
    """Translate a failed CreateProcess into a clear status (restored)."""
    winerror = getattr(exc, "winerror", None)
    if isinstance(exc, FileNotFoundError) or winerror == 2:
        return STATUS_NOT_FOUND, f"executable not found at launch time ({exc})"
    if isinstance(exc, PermissionError) or winerror == 5:
        return STATUS_ACCESS_DENIED, f"access denied starting process ({exc})"
    if winerror == 740:
        return STATUS_ACCESS_DENIED, "operation requires elevation (run as administrator)"
    if winerror == 193:
        return STATUS_FAIL, "not a valid Win32 application"
    return STATUS_UNKNOWN, f"process creation failed: {type(exc).__name__}: {exc}"


def build_command(entry: GameEntry):
    """Build the command/target for launching. Raises ValueError if invalid."""
    method = effective_launch_method(entry)
    target = effective_launch_target(entry)
    if method == METHOD_EXE:
        if not is_valid_executable(entry.exe_path):
            raise ValueError(f"Executable not found: {entry.exe_path}")
        return [entry.exe_path]
    if method == METHOD_SHORTCUT:
        if not target:
            raise ValueError("No shortcut path provided")
        return [target]
    if method in (METHOD_URI, METHOD_SHELL):
        if not target:
            raise ValueError("No launch target/URI provided")
        return [target]
    raise ValueError(f"Unknown or empty launch method for '{entry.name}'")


# --------------------------------------------------------------------------
# launch
# --------------------------------------------------------------------------

#: Control characters and NUL. These never occur in a real URI, shell: route or
#: shortcut path, and they are the characters that could confuse whatever ends
#: up handling the string.
#:
#: Shell metacharacters (``&``, ``|``, ``>``) are deliberately NOT rejected:
#: they are only dangerous to a command-line parser, and ``_start_process`` no
#: longer uses one. Epic's own launch URI is
#: ``com.epicgames.launcher://apps/<id>?action=launch&silent=true``, so
#: filtering ``&`` would break Epic while adding nothing once ``cmd.exe`` is
#: out of the path.
_UNSAFE_TARGET_CHARS = re.compile(r"[\x00-\x1f\x7f]")

#: A URI target must be a real scheme, not an arbitrary string.
_URI_TARGET = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.\-]*)://[^\s]", re.IGNORECASE)

#: Schemes that must never be handed to ShellExecuteW. ``file:`` is the one
#: that matters most here: an imported library could carry
#: ``file:///C:/Users/Public/payload.exe``, which otherwise satisfies the
#: "looks like a URI" rule and would be executed. The rest are the schemes
#: routinely abused to run code or exfiltrate through a URL handler.
#:
#: Unknown launcher schemes are deliberately still allowed — a new storefront
#: should not need a TravelReady release — because ShellExecuteW only activates
#: a handler the user already has registered.
_FORBIDDEN_URI_SCHEMES = frozenset({
    "file", "data", "javascript", "jscript", "vbscript", "about", "blob",
    "jar", "view-source", "chrome", "res", "mhtml", "ms-msdt", "search-ms",
    "ms-officecmd", "ms-appinstaller", "ms-cxh", "ms-cxh-full", "shell",
    "ldap", "gopher", "telnet", "ssh", "smb", "ftp", "http", "https",
})
_SHELL_TARGET = re.compile(r"^shell:[A-Za-z]", re.IGNORECASE)


def validate_launch_target(method: str, target: str) -> str:
    """Return an error describing why ``target`` must not be launched, or ``''``.

    Launch targets are not always machine-derived: ``library.import_games``
    accepts a JSON or CSV library from anywhere, and copies ``launch_target``
    verbatim. A target is a *thing to open*, so anything that only makes sense
    as shell syntax is rejected before it reaches the OS.
    """
    text = str(target or "")
    if not text.strip():
        return "empty launch target"
    hit = _UNSAFE_TARGET_CHARS.search(text)
    if hit:
        return (f"launch target contains the unsafe character "
                f"{hit.group(0)!r} and will not be opened")
    if method == METHOD_URI:
        match = _URI_TARGET.match(text)
        if not match:
            return "launch target is not a valid URI"
        scheme = match.group("scheme").lower()
        if scheme in _FORBIDDEN_URI_SCHEMES:
            return (f"'{scheme}:' is not a game-launcher scheme and will not be "
                    f"opened")
    if method == METHOD_SHELL and not _SHELL_TARGET.match(text):
        return "launch target is not a valid shell: route"
    if method == METHOD_SHORTCUT and not text.lower().endswith(".lnk"):
        return "shortcut target is not a .lnk file"
    return ""


def _start_process(entry: GameEntry, command) -> tuple[Optional[object], Optional[int], str, str]:
    """Start the launch command.

    Returns ``(popen_or_None, launcher_pid, status_or_empty, error_text)``.

    URI, ``shell:`` and ``.lnk`` targets are opened with :func:`os.startfile`,
    which calls ``ShellExecuteW`` directly. They must **not** be routed through
    ``cmd /c start``: passing a list to :class:`subprocess.Popen` avoids
    ``shell=True`` but not ``cmd.exe``'s own parsing, and ``list2cmdline`` only
    quotes arguments containing whitespace — so a target such as
    ``steam://x&payload.exe`` would reach ``cmd`` unquoted and run a second
    command. ``ShellExecuteW`` has no command-line parser at all, so the target
    is handled as one opaque string; :func:`validate_launch_target` additionally
    requires it to be structurally a URI, a ``shell:`` route or a ``.lnk``.

    For ``shell:AppsFolder\\…`` this is the supported Microsoft Store launch
    route: it asks the shell to activate the registered application. Nothing
    about the package is read, modified or bypassed.

    ``os.startfile`` returns no handle, so these launches report no PID. That
    costs nothing: the PID of a shell activation is the launcher's, never the
    game's, which is why ``DetectionPlan.track_launched_pid`` is False for them.
    """
    method = effective_launch_method(entry)
    cwd = entry.working_dir if entry.working_dir and os.path.isdir(entry.working_dir) else None
    if not IS_WINDOWS:
        return None, None, STATUS_UNKNOWN, "Launching is only supported on Windows."
    if method in (METHOD_URI, METHOD_SHELL, METHOD_SHORTCUT):
        problem = validate_launch_target(method, command[0])
        if problem:
            return None, None, STATUS_FAIL, f"Refusing to launch: {problem}."
    try:
        if method in (METHOD_URI, METHOD_SHELL, METHOD_SHORTCUT):
            os.startfile(command[0])          # ShellExecuteW; no shell, no PID
            return None, None, "", ""
        proc = subprocess.Popen(command, cwd=cwd)
        return proc, proc.pid, "", ""
    except (PermissionError, FileNotFoundError, OSError) as exc:
        status, text = _map_creation_error(exc)
        return None, None, status, text


def start_for_player(entry: GameEntry) -> str:
    """The Play button: the same launch route as a check, and nothing else.

    Nothing is watched, closed or recorded, so it can never count as prepared or
    proven. Returns why the game could not be started, in words, or ``''``.
    """
    if active_session_id() is not None:
        return "A game check is running. Try again when it has finished."
    try:
        command = build_command(entry)
    except ValueError:
        return ("TravelReady does not know how to start this game, or its program is no "
                "longer there. Scan for games again, or start it from its store.")
    _proc, _pid, status, error = _start_process(entry, command)
    if not status and not error:
        return ""
    if status == STATUS_NOT_FOUND:
        return "The game's program was not found. Scan for games again."
    if status == STATUS_ACCESS_DENIED:
        return ("Windows did not allow it. If the game has to run as administrator, "
                "start it from its store or its own shortcut.")
    if error.startswith(("Refusing", "Launching is only")):
        return error
    return "Windows could not start it. Start it from its store instead."


def _launch_timeout_for(entry: GameEntry, override: Optional[float] = None) -> float:
    """Resolve the launch timeout, applying launcher-specific extensions."""
    if override:
        return float(override)
    base = float(entry.launch_timeout or DEFAULT_LAUNCH_TIMEOUT)
    method = effective_launch_method(entry)
    if entry.launcher == "ea":
        return max(base, float(EA_GAME_PHASE_TIMEOUT))
    if entry.launcher == "xbox":
        return max(base, float(XBOX_LAUNCH_TIMEOUT))
    if method in (METHOD_URI, METHOD_SHELL):
        return max(base, float(URI_LAUNCH_TIMEOUT))
    return base


def _validation_time_for(entry: GameEntry, mode: str, smoke_duration: Optional[float],
                         override: Optional[float] = None) -> float:
    if override:
        return float(override)
    if mode == MODE_QUICK:
        return float(QUICK_VALIDATION_TIME)
    asked = (smoke_duration if mode == MODE_SMOKE else entry.validation_time) or 0
    floor = SMOKE_DEFAULT_DURATION if entry.last_ready else FIRST_LAUNCH_SETTLE
    return float(max(asked, floor))


def _build_failure_hint(entry: GameEntry, result: TestResult) -> str:
    """Plain-English next step, chosen from the specific outcome."""
    if result.status == STATUS_ACCESS_DENIED:
        return "Access denied — running TravelReady as administrator may be required."
    if result.status == STATUS_NOT_FOUND:
        return "Executable not found at launch time. Re-scan or fix the path."
    if result.outcome == OUTCOME_NO_DETECTION_SIGNAL:
        if entry.launcher == "ea":
            return ("This EA entry has no known game executable, so the game process "
                    "cannot be identified. Re-scan so TravelReady can resolve the "
                    "install folder from EA, or set the game's process name in Edit Game.")
        return ("No expected process, install folder or launched PID is available for "
                "this entry, so nothing can be verified. Re-scan or set a process name.")
    if result.outcome == OUTCOME_LAUNCHER_NOT_STARTED and entry.launcher == "ea":
        return ("EA App did not start. Open EA App manually once and sign in, then retry.")
    if result.outcome == OUTCOME_LAUNCHER_ONLY:
        if entry.launcher == "ea":
            return ("EA App started but the game process never appeared. Check EA App for "
                    "a sign-in prompt, an update, or a EULA dialog waiting for input.")
        return ("The launcher started but the game did not — check for a login prompt, "
                "update or EULA in the launcher window.")
    if result.outcome == OUTCOME_WRONG_PROCESS_NAME:
        return ("A process started from the game's install folder, but not under the "
                "expected process name. The stored expected_process is probably wrong; "
                "TravelReady has recorded the name it actually saw.")
    if result.outcome == OUTCOME_LATE_START:
        return ("The game started, but only after the detection window closed. Increase "
                "the launch timeout for this game.")
    if result.outcome == OUTCOME_IMMEDIATE_EXIT:
        return ("The game process appeared but exited immediately. It may need an update, "
                "a sign-in, or a missing redistributable.")
    if result.status == STATUS_TIMEOUT:
        return "Timed out waiting for the game to start. Try increasing the launch timeout."
    if result.status == STATUS_MANUAL:
        return "Manual verification required."
    return ""


# --------------------------------------------------------------------------
# detection
# --------------------------------------------------------------------------

@dataclass
class DetectionPlan:
    """Everything the detector may watch for, resolved once before launch."""

    process_names: List[str] = field(default_factory=list)
    install_dir: str = ""
    track_launched_pid: bool = False
    is_ea: bool = False
    package_family: str = ""

    @property
    def has_any_signal(self) -> bool:
        return bool(self.process_names or self.install_dir or self.track_launched_pid
                    or self.package_family)


def build_detection_plan(entry: GameEntry) -> DetectionPlan:
    """Resolve which detection signals are available for this entry.

    Deliberately computed before launching so a "nothing can be detected" entry
    is reported immediately and distinctly, instead of sleeping for 90 s and
    reporting a misleading TIMEOUT.
    """
    return DetectionPlan(
        process_names=entry.process_names(),
        install_dir=safe_install_dir(entry),
        # Only a direct exe launch yields a PID that is actually the game.
        # A URI, shell: or .lnk activation is handled by the shell, so any PID
        # it produces belongs to the launcher, never to the game.
        track_launched_pid=effective_launch_method(entry) == METHOD_EXE,
        is_ea=(entry.launcher == "ea"),
        package_family=package_family(entry),
    )


def _candidate_pids(table: ProcessTable, plan: DetectionPlan, pre_existing: set,
                    launcher: Optional[ProcInfo]) -> tuple[List[int], str]:
    """New PIDs from the most trusted signal that matched, and which it was."""
    for method, pids in _signals(table, plan, pre_existing, launcher):
        if pids:
            return sorted(pids), method
    return [], VERIFIED_NONE


def _signals(table: ProcessTable, plan: DetectionPlan, pre_existing: set,
             launcher: Optional[ProcInfo]) -> list:
    """New PIDs that plausibly are the game, per signal, most trusted first.

    ``launcher`` is the process this test started. Its children, or the
    process itself, count only while it is still that process: once its PID
    is reused, the new owner's children are not the game.
    """
    launcher_pid = launcher.pid if launcher is not None else None
    launcher_alive = table.same_process(launcher)

    def _clean(pids):
        return [p for p in pids
                if p not in pre_existing
                and p != launcher_pid
                and not table.is_launcher_infra(p)
                and not table.is_protected(p)]

    signals = []
    if plan.package_family:
        signals.append((VERIFIED_BY_PACKAGE, _clean(table.pids_in_package(plan.package_family))))
    if plan.process_names:
        signals.append((VERIFIED_BY_NAME, _clean(table.pids_by_names(plan.process_names))))
    if launcher_alive:
        signals.append((VERIFIED_BY_CHILD,
                        _clean(table.children(launcher_pid, skip=LAUNCHER_PROCESSES))))
    if plan.install_dir:
        signals.append((VERIFIED_BY_INSTALL_DIR, _clean(table.pids_under(plan.install_dir))))
    if (plan.track_launched_pid and launcher_alive
            and not table.is_launcher_infra(launcher_pid)
            and not table.is_protected(launcher_pid)):
        signals.append((VERIFIED_BY_LAUNCHED_PID, [launcher_pid]))
    return signals


# --------------------------------------------------------------------------
# the test
# --------------------------------------------------------------------------

def run_test(
    entry: GameEntry,
    mode: str = MODE_STANDARD,
    stop_event=None,
    on_progress: Optional[Callable[[str], None]] = None,
    on_pid: Optional[Callable[[int], None]] = None,
    on_phase: Optional[Callable[[str], None]] = None,
    manual_confirm: Optional[Callable[[GameEntry], bool]] = None,
    cleanup: bool = False,
    smoke_duration: Optional[float] = None,
    launch_timeout: Optional[float] = None,
    validation_time: Optional[float] = None,
    exit_timeout: float = EXIT_CONFIRM_TIMEOUT,
    table: Optional[ProcessTable] = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    starter: Optional[Callable] = None,
) -> TestResult:
    """Launch a game, monitor its process, and return a :class:`TestResult`.

    Enforces a single active TravelReady-owned test session at a time via
    ``_ACTIVE_SESSION_LOCK``. ``table``, ``clock``, ``sleep`` and ``starter``
    are injected so the whole state machine is unit-testable off Windows.
    """
    global _ACTIVE_SESSION_ID
    if not _ACTIVE_SESSION_LOCK.acquire(blocking=False):
        return TestResult(
            name=entry.name,
            launcher=entry.launcher,
            exe_path=entry.exe_path,
            launch_method=effective_launch_method(entry),
            launch_target=effective_launch_target(entry),
            status=STATUS_FAIL,
            outcome=OUTCOME_CONCURRENT_SESSION,
            error_message="Another TravelReady game test session is already active.",
            halt_queue=True,
            halt_reason="Concurrent game test session blocked.",
            finished_at=_now_iso(),
        )

    session_id = uuid.uuid4().hex[:12]
    _ACTIVE_SESSION_ID = session_id
    table = table or default_table()
    # The last time read, whether time jumped, and the process queries' total so far.
    ticks = [clock(), False, table.query_seconds]

    def watched() -> float:
        now, queries = clock(), table.query_seconds
        # A slow process query is the PC working, not sleeping.
        ticks[1] = ticks[1] or now - ticks[0] - (queries - ticks[2]) > SLEPT_AFTER
        ticks[0], ticks[2] = now, queries
        return now

    def blocking(call):
        """``call``, with the time it took left out of the next gap."""
        def run(*args):
            before = clock()
            try:
                return call(*args)
            finally:
                ticks[0] += min(clock() - before, BLOCKED_AT_MOST)
        return run

    try:
        result = _run_test_locked(
            entry=entry, session_id=session_id, mode=mode, stop_event=stop_event,
            on_progress=blocking(on_progress) if on_progress else None,
            on_pid=on_pid, on_phase=on_phase,
            manual_confirm=manual_confirm, cleanup=cleanup,
            smoke_duration=smoke_duration, launch_timeout=launch_timeout,
            validation_time=validation_time, exit_timeout=exit_timeout,
            table=table, clock=watched, sleep=sleep,
            starter=blocking(starter or _start_process),
        )
        result.slept = ticks[1]
        return result
    finally:
        _ACTIVE_SESSION_ID = None
        _ACTIVE_SESSION_LOCK.release()


def _run_test_locked(
    entry: GameEntry,
    session_id: str,
    mode: str = MODE_STANDARD,
    stop_event=None,
    on_progress: Optional[Callable[[str], None]] = None,
    on_pid: Optional[Callable[[int], None]] = None,
    on_phase: Optional[Callable[[str], None]] = None,
    manual_confirm: Optional[Callable[[GameEntry], bool]] = None,
    cleanup: bool = False,
    smoke_duration: Optional[float] = None,
    launch_timeout: Optional[float] = None,
    validation_time: Optional[float] = None,
    exit_timeout: float = EXIT_CONFIRM_TIMEOUT,
    table: Optional[ProcessTable] = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    starter: Optional[Callable] = None,
) -> TestResult:
    table = table or default_table()
    starter = starter or _start_process
    mode = (mode or entry.mode or MODE_STANDARD).lower()
    if mode not in ALL_MODES:
        mode = MODE_STANDARD

    result = TestResult(
        name=entry.name, launcher=entry.launcher, exe_path=entry.exe_path,
        launch_method=effective_launch_method(entry),
        launch_target=effective_launch_target(entry),
        session_id=session_id,
    )
    notes = result.notes

    def emit_phase(phase: str) -> None:
        if on_phase:
            on_phase(phase)

    def log(msg: str) -> None:
        msg = redact(msg)
        notes.append(msg)
        if on_progress:
            on_progress(msg)

    def stopped() -> bool:
        return bool(stop_event is not None and stop_event.is_set())

    def finish(status: str, outcome: str, stage: str = "") -> TestResult:
        result.status = status
        result.outcome = outcome
        if stage:
            result.launch_stage = stage
        if status not in (STATUS_PASS, STATUS_STOPPED) and not result.cause:
            result.cause = _CAUSES.get(outcome, "The game did not start")
        result.failure_hint = _build_failure_hint(entry, result)
        result.finished_at = _now_iso()
        return result

    if getattr(table, "is_incomplete", False):
        result.halt_queue = True
        result.halt_reason = (
            "Process enumeration is incomplete; cannot safely verify ownership."
        )
        log(result.halt_reason)
        return finish(STATUS_UNKNOWN, OUTCOME_INCOMPLETE_ENUM)

    plan = build_detection_plan(entry)
    lt = _launch_timeout_for(entry, launch_timeout)
    vt = _validation_time_for(entry, mode, smoke_duration, validation_time)
    result.validation_duration = vt

    log(f"Testing '{entry.name}' [{entry.launcher}] session={session_id} mode={mode} "
        f"method={result.launch_method} launch_timeout={lt:.0f}s validate={vt:.0f}s")

    # -- explicit manual mode -------------------------------------------
    if mode == MODE_MANUAL:
        result.launch_stage = STAGE_MANUAL_REQUIRED
        try:
            command = build_command(entry)
        except ValueError as exc:
            result.error_message = str(exc)
            return finish(STATUS_FAIL, OUTCOME_LAUNCH_ERROR, STAGE_GAME_FAILED)
        proc, pid, status, err = starter(entry, command)
        if status:
            result.error_message = err
            return finish(status, OUTCOME_LAUNCH_ERROR, STAGE_GAME_FAILED)
        result.process_created = True
        result.launcher_pid = pid
        result.launcher_started = True
        log(f"Opened '{entry.name}' (pid {pid}) for manual check.")
        result.verified_by = VERIFIED_MANUAL
        if manual_confirm is not None:
            confirmed = bool(manual_confirm(entry))
            result.game_process_detected = confirmed
            result.game_survived = confirmed
            return finish(STATUS_PASS if confirmed else STATUS_FAIL,
                          OUTCOME_MANUAL if confirmed else OUTCOME_LAUNCHER_ONLY)
        return finish(STATUS_MANUAL, OUTCOME_MANUAL)

    # -- no detection signal: say so now, do not burn the timeout --------
    if not plan.has_any_signal:
        log(f"No detection signal available for '{entry.name}': no expected process, "
            f"no install folder and the launch method does not yield a trackable PID.")
        result.verification_possible = False
        return finish(STATUS_MANUAL_REQUIRED, OUTCOME_NO_DETECTION_SIGNAL, STAGE_MANUAL_REQUIRED)

    if plan.process_names:
        log(f"Watching for game process: {', '.join(plan.process_names)}")
    if plan.install_dir:
        log(f"Watching install folder: {plan.install_dir}")

    # -- pre-existing snapshot ------------------------------------------
    if hasattr(table, "invalidate"):
        table.invalidate()
    pre_existing: set = set()
    if plan.process_names:
        pre_existing |= set(table.pids_by_names(plan.process_names))
    if plan.install_dir:
        pre_existing |= set(table.pids_under(plan.install_dir))
    if plan.package_family:
        pre_existing |= set(table.pids_in_package(plan.package_family))
    if pre_existing:
        log(f"Ignoring {len(pre_existing)} pre-existing process(es) so an already-running "
            f"copy is never mistaken for this launch.")

    # -- launch ----------------------------------------------------------
    try:
        command = build_command(entry)
    except ValueError as exc:
        result.error_message = str(exc)
        status = STATUS_NOT_FOUND if "not found" in str(exc).lower() else STATUS_FAIL
        return finish(status, OUTCOME_LAUNCH_ERROR, STAGE_GAME_FAILED)

    t_start = clock()
    emit_phase("launching")
    proc, launcher_pid, status, err = starter(entry, command)
    if status:
        result.error_message = err
        return finish(status, OUTCOME_LAUNCH_ERROR, STAGE_GAME_FAILED)
    result.process_created = True
    result.launcher_pid = launcher_pid
    result.launch_stage = STAGE_LAUNCHER_STARTED
    log(f"LAUNCHER_STARTED (pid {launcher_pid})." if launcher_pid is not None
        else "LAUNCHER_STARTED (handed to the shell; no trackable pid).")
    if effective_launch_method(entry) == METHOD_EXE:
        result.launcher_started = True
    # What this test started, by identity rather than by PID alone: Windows
    # reuses PIDs, so the number alone could later name an unrelated program.
    table.invalidate()
    launcher_ref = _reference(table, launcher_pid, leaf(entry.exe_path)
                              if effective_launch_method(entry) == METHOD_EXE else "")

    # -- detection loop ---------------------------------------------------
    deadline = t_start + lt
    ea_infra_seen = False
    ea_warned = False
    game_pid: Optional[int] = None
    game_ref: Optional[ProcInfo] = None
    verified_by = VERIFIED_NONE

    while clock() < deadline:
        launcher_ref = _completed(table, launcher_ref)
        if stopped():
            emit_phase("closing")
            _cleanup(entry, result, table, game_ref, launcher_ref, cleanup, log, sleep,
                     plan=plan, pre_existing=pre_existing, clock=clock,
                     exit_timeout=exit_timeout)
            emit_phase("stopped")
            return finish(STATUS_STOPPED, OUTCOME_STOPPED)

        if plan.is_ea and not ea_infra_seen:
            for lp in sorted(_EA_LAUNCHER_PROCS):
                pids = table.pids_by_name(lp)
                if pids:
                    ea_infra_seen = True
                    result.launcher_started = True
                    log(f"EA App process detected ({lp}, PID {pids[0]}) — "
                        f"waiting for the game process to spawn.")
                    break
            if not ea_infra_seen and not ea_warned and (clock() - t_start) >= EA_LAUNCHER_PHASE_TIMEOUT:
                ea_warned = True
                log(f"EA App infrastructure not detected within "
                    f"{EA_LAUNCHER_PHASE_TIMEOUT:.0f}s — it may still be starting.")

        pids, how = _candidate_pids(table, plan, pre_existing, launcher_ref)
        if pids:
            game_pid, verified_by = pids[0], how
            game_ref = table.info(game_pid)
            break
        sleep(POLL_INTERVAL)

    # -- late start grace --------------------------------------------------
    if game_pid is None:
        late_deadline = clock() + LATE_START_GRACE
        while clock() < late_deadline:
            launcher_ref = _completed(table, launcher_ref)
            if stopped():
                emit_phase("closing")
                _cleanup(entry, result, table, None, launcher_ref, cleanup, log, sleep,
                         plan=plan, pre_existing=pre_existing, clock=clock,
                         exit_timeout=exit_timeout)
                emit_phase("stopped")
                return finish(STATUS_STOPPED, OUTCOME_STOPPED)
            pids, how = _candidate_pids(table, plan, pre_existing, launcher_ref)
            if pids:
                game_pid, verified_by = pids[0], how
                game_ref = table.info(game_pid)
                log(f"Game process appeared after the detection window closed.")
                result.game_process_detected = True
                result.pid = game_pid
                result.verified_by = how
                result.time_to_launch = round(clock() - t_start, 2)
                emit_phase("closing")
                _cleanup(entry, result, table, game_ref, launcher_ref, cleanup, log, sleep,
                         plan=plan, pre_existing=pre_existing, clock=clock,
                         exit_timeout=exit_timeout)
                return finish(STATUS_TIMEOUT, OUTCOME_LATE_START, STAGE_TIMEOUT)
            sleep(POLL_INTERVAL)

    # -- nothing detected --------------------------------------------------
    if game_pid is None:
        result.game_process_detected = False
        from . import checks        # it imports this module's neighbours

        adapter = _store_waiting(entry, table)
        if adapter and checks.steam_state(entry) in ("update", "incomplete"):
            # Not a sign-in: the store's other games must still be tried.
            result.cause = "Steam has an update or download waiting"
            log("Steam has an update or download waiting for this game.")
        elif adapter:
            result.cause = f"Sign in to {adapter}"
            log(f"The {adapter} window is open and no game appeared: it may want a "
                f"sign-in, an update or an agreement.")
        if plan.is_ea and not ea_infra_seen:
            outcome = OUTCOME_LAUNCHER_NOT_STARTED
            log("EA App never appeared — the launch request did not reach EA App.")
        elif result.launcher_started:
            outcome = OUTCOME_LAUNCHER_ONLY
            log("Launcher started but no game process was detected.")
        else:
            outcome = OUTCOME_LAUNCHER_ONLY
            log(f"STAGE_TIMEOUT — game process "
                f"'{', '.join(plan.process_names) or '?'}' never appeared within {lt:.0f}s.")
        emit_phase("closing")
        _cleanup(entry, result, table, None, launcher_ref, cleanup, log, sleep,
                 plan=plan, pre_existing=pre_existing, clock=clock,
                 exit_timeout=exit_timeout)
        return finish(STATUS_TIMEOUT, outcome, STAGE_TIMEOUT)

    # -- game detected -----------------------------------------------------
    emit_phase("verifying")
    result.game_process_detected = True
    result.pid = game_pid
    result.verified_by = verified_by
    result.time_to_launch = round(clock() - t_start, 2)
    result.launch_stage = STAGE_GAME_PROCESS_STARTED
    actual_name = table.image_name_of(game_pid)
    log(f"GAME_PROCESS_STARTED — '{actual_name or '?'}' pid {game_pid} "
        f"(after {result.time_to_launch:.1f}s, identified by {verified_by}).")
    if on_pid:
        on_pid(game_pid)

    wrong_name = False
    if verified_by == VERIFIED_BY_INSTALL_DIR and plan.process_names and actual_name:
        if actual_name.lower() not in {n.lower() for n in plan.process_names}:
            wrong_name = True
            log(f"NOTE: expected {plan.process_names} but the game is running as "
                f"'{actual_name}'. The stored expected_process is wrong.")
            result.corrected_process = actual_name

    # -- settle: a window that stays up and responds ------------------------
    window_deadline = clock() + lt
    hard_deadline = window_deadline + 3 * vt
    stable_since: Optional[float] = None
    respawns = 0
    settled = False
    log(f"DETECTED game='{entry.name}' process='{actual_name or '?'}' "
        f"path='{table.exe_path_of(game_pid) or 'not readable'}' "
        f"package='{(game_ref.package if game_ref else '') or 'none'}' matched_by={verified_by}")
    while True:
        if stopped():
            _cleanup(entry, result, table, game_ref, launcher_ref, cleanup, log, sleep,
                     plan=plan, pre_existing=pre_existing, clock=clock,
                     exit_timeout=exit_timeout)
            return finish(STATUS_STOPPED, OUTCOME_STOPPED)
        if not table.same_process(game_ref):
            replacement = None
            if respawns < MAX_RESPAWNS:
                # Give the game a moment to come back before calling it dead.
                grace_until = clock() + RESPAWN_GRACE
                while clock() <= grace_until:
                    pids, how = _candidate_pids(table, plan, pre_existing, launcher_ref)
                    live = [p for p in pids if p != game_pid]
                    if live:
                        replacement = (live[0], how)
                        break
                    if stopped():
                        break
                    sleep(POLL_INTERVAL)
            if replacement is None:
                break
            respawns += 1
            game_pid, verified_by = replacement
            game_ref = table.info(game_pid)
            result.pid = game_pid
            result.respawns = respawns
            result.verified_by = verified_by
            actual_name = table.image_name_of(game_pid)
            log(f"Respawn detected (#{respawns}) — following new pid {game_pid} "
                f"('{actual_name or '?'}').")
            stable_since = None
            continue
        # The window may belong to any process of the game, not only the first.
        pids = [p for _, found in _signals(table, plan, pre_existing, launcher_ref)
                for p in found]
        shown = table.windows()
        if any(shown.get(p) is False for p in [game_pid, *pids]):
            if not result.window_seen:
                log("WINDOW appeared and is responding.")
            result.window_seen = True
            if stable_since is None:
                stable_since = clock()
            if clock() - stable_since >= vt:
                settled = True
                break
        else:
            stable_since = None
            if clock() >= window_deadline:
                break
        if clock() >= hard_deadline:
            break
        sleep(POLL_INTERVAL)

    game_running = table.same_process(game_ref)
    result.child_pids = table.children(game_pid) if game_running else []

    if game_running and settled:
        result.game_survived = True
        log(f"STARTED — '{actual_name or game_pid}' kept a responding window for {vt:.0f}s. PASS.")
        status, stage = STATUS_PASS, STAGE_GAME_SURVIVED
        outcome = OUTCOME_RESPAWNED if respawns else (
            OUTCOME_WRONG_PROCESS_NAME if wrong_name else OUTCOME_OK)
    elif game_running:
        log("WINDOW " + ("did not stay up and responding." if result.window_seen
                         else "never appeared."))
        status, outcome, stage = STATUS_NEEDS_YOU, OUTCOME_NO_WINDOW, STAGE_GAME_FAILED
    else:
        log("Game process exited before it had settled. FAIL.")
        status, outcome, stage = STATUS_FAIL, OUTCOME_IMMEDIATE_EXIT, STAGE_GAME_FAILED
    emit_phase("closing")
    _cleanup(entry, result, table, game_ref if game_running else None, launcher_ref,
             cleanup, log, sleep, plan=plan, pre_existing=pre_existing, clock=clock,
             exit_timeout=exit_timeout)
    return finish(status, outcome, stage)


def _store_waiting(entry: GameEntry, table: ProcessTable) -> str:
    """The store's name when one of its windows is on screen, else ''."""
    from .launchers import adapter_for

    adapter = adapter_for(entry.launcher)
    shown = table.windows()
    for name in adapter.launcher_processes:
        if any(pid in shown for pid in table.pids_by_name(name)):
            return adapter.display_name
    return ""


def redact(text: str) -> str:
    """``text`` without the Windows account name, for logs that get sent on."""
    return re.sub(r"(?i)([a-z]:[\\/]{1,2}users[\\/]{1,2})[^\\/'\"\r\n]+", r"\1<user>", text)


def _reference(table: ProcessTable, pid: Optional[int],
               fallback_name: str = "") -> Optional[ProcInfo]:
    """The identity of the process ``pid`` names now.

    When it is already gone, or not yet in the table, only a known image name
    can stand in. A reference with no name never matches anything, so nothing
    it points at is followed or closed.
    """
    if pid is None:
        return None
    return table.info(pid) or ProcInfo(pid=pid, name=fallback_name)


def _completed(table: ProcessTable, ref: Optional[ProcInfo]) -> Optional[ProcInfo]:
    """``ref`` with its start time, once the process shows up in the table.

    A process just started may not be listed yet, so its reference begins with
    a name only. Without a start time a later process given the same PID and
    name would match it; the first sighting fixes the identity.
    """
    if ref is None or ref.started:
        return ref
    current = table.info(ref.pid)
    if current is not None and current.key == ref.key and current.started:
        return current
    return ref


def _cleanup(entry: GameEntry, result: TestResult, table: ProcessTable, game: Optional[ProcInfo],
             launcher: Optional[ProcInfo], cleanup: bool,
             log: Callable[[str], None], sleep,
             plan: Optional[DetectionPlan] = None,
             pre_existing: Optional[set] = None,
             clock: Callable[[], float] = time.monotonic,
             exit_timeout: float = EXIT_CONFIRM_TIMEOUT) -> None:
    """Close what this test started — and only that — then confirm exit.

    Terminates the detected game tree and the process we created, each only
    while it is provably still that process: a PID that now belongs to another
    program is reported and left alone. Protected processes are refused inside
    :mod:`travelready.processes`; survivors are reported rather than escalated
    against. A game that is not known to be free of anti-cheat is only asked
    to close, never forced. Survivors or an incomplete process table also set
    ``result.halt_queue`` so the sequential queue halts safely.
    """
    if not cleanup:
        return
    result.cleanup_performed = True
    verdict = anticheat.assess(entry)
    log(f"Anti-cheat check ({verdict.status}): {verdict.reason}")
    ok_all = True
    forced = False
    survivors: List[int] = []
    def part_of_game(ref: Optional[ProcInfo]) -> bool:
        # Store apps and anti-cheat helpers: not asked, counted or waited for.
        return (ref is not None and ref.key not in LAUNCHER_PROCESSES
                and not is_protected_name(ref.key))

    for ref in (game, launcher):
        if not part_of_game(ref):
            continue
        if not table.same_process(ref):
            now = table.info(ref.pid)
            if now is not None:
                log(f"PID {ref.pid} now belongs to another program ('{now.name}'), "
                    f"not the one this test started; left alone.")
            continue
        ok, lines = table.terminate_tree(ref.pid, GRACEFUL_WAIT, FORCE_WAIT,
                                         sleep=sleep, expected=ref,
                                         assessment=verdict, clock=clock,
                                         repeat=CLOSE_REPEAT)
        forced |= any("force-terminated" in line for line in lines)
        for line in lines:
            log(line)
        if not ok:
            ok_all = False
            survivors.append(ref.pid)

    # Confirm all owned/matching newly spawned processes have exited before returning.
    # Held by identity: a reused PID is neither waited on nor closed.
    owned = {r.pid: r for r in (game, launcher) if part_of_game(r)}
    attempted_pids = set(owned)
    pre = pre_existing or set()
    deadline = clock() + max(0.0, exit_timeout)
    quiet_since: Optional[float] = None
    while True:
        if getattr(table, "is_incomplete", False):
            ok_all = False
            result.halt_queue = True
            result.halt_reason = (
                "Process enumeration became incomplete during exit verification."
            )
            log(result.halt_reason)
            break
        still_alive = [p for p, r in owned.items() if table.same_process(r)]
        if plan is not None:
            extra, _ = _candidate_pids(table, plan, pre, None)
            for p in extra:
                if p not in attempted_pids:
                    attempted_pids.add(p)
                    owned[p] = table.info(p)
                    log(f"Closing newly spawned matching process {p} ({table.image_name_of(p)})")
                    ok, lines = table.terminate_tree(p, GRACEFUL_WAIT, FORCE_WAIT,
                                                     sleep=sleep, expected=owned[p],
                                                     assessment=verdict, clock=clock,
                                                     repeat=CLOSE_REPEAT)
                    forced |= any("force-terminated" in line for line in lines)
                    for line in lines:
                        log(line)
                    if not ok:
                        ok_all = False
                        if p not in survivors:
                            survivors.append(p)
                if table.same_process(owned.get(p)) and p not in still_alive:
                    still_alive.append(p)
        if not still_alive:
            # Late-starting processes get a moment to show up.
            if quiet_since is None:
                quiet_since = clock()
            if clock() - quiet_since >= CONFIRM_QUIET:
                break
        else:
            quiet_since = None
        if still_alive and clock() >= deadline:
            ok_all = False
            for p in still_alive:
                if p not in survivors:
                    survivors.append(p)
            break
        sleep(POLL_INTERVAL)

    if not ok_all and survivors and not result.halt_reason:
        result.halt_reason = (f"'{result.name}' is still open. Close it yourself; "
                              f"nothing else is started until it is gone.")
    result.cleanup_ok = ok_all
    result.survivors = survivors
    # Judged by the process table, not by what was asked for.
    if survivors or any(table.same_process(r) for r in owned.values()):
        result.close_method = "still open"
        log(f"CLOSE: still open {sorted(survivors)}")
    elif owned:
        result.close_method = "forced" if forced else "asked"
        log(f"CLOSE: closed ({'forced' if forced else 'no force needed'})")
    # What the run loop keeps an eye on before and after later games.
    result.watch = (result.name, plan, pre, list(owned.values()))


@dataclass
class SequentialQueueState:
    """Observable state of a sequential game verification queue."""

    total: int
    current_index: int = 0
    current_name: str = ""
    phase: str = "idle"  # launching | verifying | closing | stopped | completed | halted
    pending: List[str] = field(default_factory=list)
    completed: List[tuple[GameEntry, TestResult]] = field(default_factory=list)
    halted_reason: str = ""
    stopped: bool = False


def safest_first(entries: Sequence[GameEntry]) -> List[GameEntry]:
    """Games known to close cleanly, then other clear ones, then the rest.

    A game that will not close then holds up only the few after it. The first
    clear game of each store goes in front, so that a sign-in or update window
    shows while the user is still there.
    """
    def rank(entry):
        if anticheat.assess(entry).protected:
            return 2
        return 0 if entry.last_close == "asked" else 1

    ranked = sorted(((rank(e), i, e) for i, e in enumerate(entries)), key=lambda x: x[:2])
    stores, first, rest = set(), [], []
    for level, _, entry in ranked:
        if level < 2 and entry.launcher not in stores:
            stores.add(entry.launcher)
            first.append(entry)
        else:
            rest.append(entry)
    return first + rest


def one_per_store(entries: Sequence[GameEntry]) -> List[GameEntry]:
    """One game from each store, a clear one where the store has one."""
    chosen: dict = {}
    for entry in safest_first(entries):
        chosen.setdefault(entry.launcher, entry)
    return safest_first(list(chosen.values()))


def record(entry: GameEntry, result: TestResult) -> None:
    """Keep what a launch check learned on the library entry."""
    if result.corrected_process and not entry.expected_process:
        entry.expected_process = result.corrected_process
    if result.close_method in ("asked", "forced", "still open"):
        entry.last_close = result.close_method
    passed = result.status == STATUS_PASS
    if result.network == "offline" and not passed:
        # A rehearsal that fails says nothing against the online launch.
        if result.status in (STATUS_FAIL, STATUS_TIMEOUT, STATUS_NEEDS_YOU):
            entry.offline_failed_at = result.finished_at
            entry.offline_verified_at = ""
        return
    entry.last_result = result.status
    if not passed:
        return
    entry.last_ready = result.finished_at
    if result.network == "online":
        entry.online_launch_at = result.finished_at
        entry.windows_build = environment.windows_build()
    elif result.network == "offline":
        entry.offline_verified_at = result.finished_at
        entry.offline_verified_build = environment.windows_build()
        entry.offline_failed_at = ""


def _append_log(lines: Sequence[str]) -> None:
    try:
        with open(data_file("launch.log"), "a", encoding="utf-8", errors="replace") as fh:
            fh.writelines(f"{_now_iso()} {line}\n" for line in lines)
    except OSError:
        pass                                  # a full disk must not end the run


def run_sequential_queue(
    entries: Sequence[GameEntry],
    *,
    mode: str = MODE_STANDARD,
    cleanup: bool = True,
    stop_event=None,
    smoke_duration: Optional[float] = None,
    launch_timeout: Optional[float] = None,
    validation_time: Optional[float] = None,
    exit_timeout: float = EXIT_CONFIRM_TIMEOUT,
    table: Optional[ProcessTable] = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    starter: Optional[Callable] = None,
    manual_confirm: Optional[Callable[[GameEntry], bool]] = None,
    on_progress: Optional[Callable[[str], None]] = None,
    on_queue_update: Optional[Callable[[SequentialQueueState], None]] = None,
    on_result: Optional[Callable[[GameEntry, TestResult], None]] = None,
    on_start: Optional[Callable[[GameEntry], None]] = None,
    on_skip: Optional[Callable[[GameEntry, str], None]] = None,
    runner: Optional[Callable[[GameEntry], Optional[TestResult]]] = None,
    wait_for: Sequence[GameEntry] = (),
    offline: bool = False,
) -> SequentialQueueState:
    """Run ``entries`` one at a time, safest first. Every launch check uses this.

    The next game is never started while an earlier one is running: a game
    that will not close is named and asked again until it is gone. ``wait_for``
    are games a crashed run may have left open; they are only waited for.
    ``offline`` is the rehearsal: the network must be off throughout.

    Halts if ``stop_event`` is set, the process table is incomplete, another
    session is active, or there is no internet for :data:`INTERNET_WAIT`.
    """
    queue = safest_first(entries) if len(entries) > 1 else list(entries)
    # Several games in a row cannot work if they are left open.
    cleanup = cleanup or len(queue) > 1
    table = table or default_table()
    state = SequentialQueueState(total=len(queue), pending=[e.name for e in queue])
    watches = [(e.name, build_detection_plan(e), set(), [], False) for e in wait_for]
    sign_in: dict = {}                        # launcher -> stops in a row
    blocked: dict = {}                        # launcher -> why the rest are skipped

    def notify() -> None:
        if on_queue_update:
            on_queue_update(state)

    def say(message: str) -> None:
        if on_progress:
            on_progress(message)

    def stopped() -> bool:
        return bool(stop_event is not None and stop_event.is_set())

    def halt(reason: str) -> None:
        state.phase = "halted"
        state.halted_reason = reason
        _append_log([reason])

    def left_open() -> list:
        found = []
        for name, plan, pre, refs, ask in watches:
            live = {r.pid: r for r in refs if table.same_process(r)}
            if plan is not None:
                for pid in _candidate_pids(table, plan, pre, None)[0]:
                    live.setdefault(pid, table.info(pid))
            found += [(name, ref, ask) for ref in live.values()]
        return found

    def wait_until_closed() -> bool:
        next_message = clock()
        while watches:
            table.invalidate()
            still = left_open()
            if not still:
                return True
            if stopped() or table.is_incomplete:
                return False
            if clock() >= next_message:
                next_message = clock() + STILL_OPEN_REPEAT
                for name in dict.fromkeys(n for n, _, _ in still):
                    message = (f"'{name}' is still open. Close it yourself; the run "
                               f"carries on by itself.")
                    say(message)
                    _append_log([message])
                state.phase = "closing"
                state.current_name = still[0][0]
                notify()
                for _, ref, ask in still:     # ask only; never force here
                    if ask and table.same_process(ref):
                        table.terminate(ref.pid)
            sleep(POLL_INTERVAL)
        return True

    def online() -> bool:
        if environment.internet_ok():
            return True
        if len(queue) == 1:
            return False                  # one game: the user is here; say so now
        say("No internet. Waiting up to 15 minutes for it to come back.")
        deadline = clock() + INTERNET_WAIT
        while clock() < deadline and not stopped():
            sleep(INTERNET_RETRY)
            if environment.internet_ok():
                return True
        return False

    def run_one(entry: GameEntry) -> Optional[TestResult]:
        try:
            return start(entry)
        except Exception as exc:        # one game must not end the run
            say(f"    error: {exc}")
            _append_log([redact(f"'{entry.name}' raised an error: {exc}")])
            # It may have been started: nothing else starts while it runs.
            watches.append((entry.name, build_detection_plan(entry), set(), [], False))
            return None

    def start(entry: GameEntry) -> Optional[TestResult]:
        if runner is not None:
            return runner(entry)

        def phase(p: str) -> None:
            state.phase = p
            notify()

        return run_test(
            entry, mode=mode, stop_event=stop_event, on_progress=on_progress,
            on_phase=phase, manual_confirm=manual_confirm, cleanup=cleanup,
            smoke_duration=smoke_duration, launch_timeout=launch_timeout,
            validation_time=validation_time, exit_timeout=exit_timeout,
            table=table, clock=clock, sleep=sleep, starter=starter,
        )

    def run_all() -> None:
        started_at, index, drops, naps = clock(), 0, 0, 0
        while index < len(queue):
            entry = queue[index]
            if stopped():
                return
            if table.is_incomplete:
                halt("Process enumeration is incomplete; cannot safely start next game.")
                return
            if active_session_id() is not None:
                halt(f"Previous test session ({active_session_id()}) is still active.")
                return
            if not wait_until_closed():
                if not stopped():
                    halt("Process enumeration is incomplete; cannot safely start next game.")
                return
            if entry.launcher in blocked:
                if on_skip:
                    on_skip(entry, blocked[entry.launcher])
                say(f"Skipping '{entry.name}': {blocked[entry.launcher]}.")
                index += 1
                continue

            state.current_index, state.current_name = index + 1, entry.name
            state.pending = [e.name for e in queue[index + 1:]]
            state.phase = "launching"
            notify()
            if offline:
                if environment.network_answers():
                    halt("This device is still connected. Turn on airplane mode, "
                         "then start the rehearsal again.")
                    return
            elif not online():
                if not stopped():
                    halt("There is no internet connection, so nothing was started."
                         if len(queue) == 1 else
                         "No internet for 15 minutes, so the run stopped. "
                         "Nothing was recorded as started without it.")
                return
            if on_start:
                on_start(entry)
            result = run_one(entry)
            watch = getattr(result, "watch", None)
            if watch:
                watches.append((*watch, True))
            _append_log(getattr(result, "notes", None) or [])
            # Sleep makes every wait in a check meaningless: run it again.
            slept = getattr(result, "slept", False) and not stopped()
            if slept:
                naps += 1
                if naps <= 2:
                    say(f"The device slept while '{entry.name}' was starting. Checking it again.")
                    wait_until_closed()
                    continue
                result.status, result.cause = STATUS_NEEDS_YOU, "The device slept while it started"
            # A launch that lost the internet proves nothing: run it again.
            if slept:
                pass                    # no network is noted, so a rehearsal records nothing
            elif offline and result is not None and not stopped():
                if environment.network_answers():
                    halt(f"The network came back while '{entry.name}' was "
                         f"starting, so it was not recorded.")
                    return
                result.network = "offline"
            elif result is not None and not stopped() and not environment.internet_ok():
                drops += 1
                if drops <= 3:
                    say(f"The internet dropped while '{entry.name}' was starting.")
                    if online():
                        continue
                    if not stopped():
                        halt(("The internet was lost" if len(queue) == 1 else
                              "The internet was lost and did not come back in 15 minutes")
                             + f". '{entry.name}' was not recorded.")
                    return
                result.status, result.cause = STATUS_NEEDS_YOU, "The internet kept dropping"
            elif result is not None and not stopped():
                result.network = "online"
            drops = naps = 0
            state.completed.append((entry, result))
            if on_result:
                on_result(entry, result)
            index += 1

            if result is not None:
                waiting = result.cause.startswith("Sign in to")
                sign_in[entry.launcher] = sign_in.get(entry.launcher, 0) + 1 if waiting else 0
                if sign_in[entry.launcher] >= 2:
                    blocked[entry.launcher] = result.cause
                if stopped():
                    return
                # Without a watch there is nothing to wait on: stop instead.
                if result.halt_queue or (watch is None and
                                         (result.survivors or not result.cleanup_ok)):
                    halt(result.halt_reason
                         or f"'{entry.name}' did not clean up safely; halting queue.")
                    return
            wait_until_closed()
            if index < len(queue):
                minutes = (clock() - started_at) / index * (len(queue) - index) / 60
                say(f"About {max(1, round(minutes))} min left.")

    environment.keep_awake(True)
    try:
        run_all()
    finally:
        environment.keep_awake(False)
    if stopped() and state.phase != "halted":
        state.phase, state.stopped = "stopped", True
        state.halted_reason = "Stopped by user."
    elif state.phase != "halted":
        state.phase, state.current_name, state.pending = "completed", "", []
    notify()
    return state


def summarize(results: Sequence[TestResult]) -> dict:
    """Counts by status, for the dashboard and the trip report."""
    out = {s: 0 for s in ALL_STATUSES}
    for r in results:
        out[r.status] = out.get(r.status, 0) + 1
    out["total"] = len(results)
    return out
