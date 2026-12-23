"""environment.py — what this machine can actually check.

TravelReady makes claims about a user's games. Every one of those claims rests
on some capability of the machine it is running on: reading the process table
needs Windows, reading a game's config needs the game installed, fetching a
recommendation needs the network. When a capability is missing, the honest
answer is "cannot check", and that is a different answer from "no" — conflating
the two is the mistake that produced both the EA timeout and the "no profile"
label on an unsynced cache.

So every check declares what it requires, and the application knows at runtime
which requirements this environment satisfies. A check whose requirement is
unmet is reported as `UNKNOWN` with the reason, never as a failure.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

# --------------------------------------------------------------------------
# requirement vocabulary
# --------------------------------------------------------------------------

PURE_LOGIC = "PURE_LOGIC"
WINDOWS_REQUIRED = "WINDOWS_REQUIRED"
ROG_ALLY_REQUIRED = "ROG_ALLY_REQUIRED"
LIVE_NETWORK_REQUIRED = "LIVE_NETWORK_REQUIRED"
LIVE_GAME_REQUIRED = "LIVE_GAME_REQUIRED"
LAUNCHER_REQUIRED = "LAUNCHER_REQUIRED"

REQUIREMENTS = (PURE_LOGIC, WINDOWS_REQUIRED, ROG_ALLY_REQUIRED,
                LIVE_NETWORK_REQUIRED, LIVE_GAME_REQUIRED, LAUNCHER_REQUIRED)

REQUIREMENT_LABELS = {
    PURE_LOGIC: "always available",
    WINDOWS_REQUIRED: "needs Windows",
    ROG_ALLY_REQUIRED: "needs a ROG Ally",
    LIVE_NETWORK_REQUIRED: "needs internet",
    LIVE_GAME_REQUIRED: "needs the game installed",
    LAUNCHER_REQUIRED: "needs the launcher installed",
}

IS_WINDOWS = sys.platform.startswith("win")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_WINDOWS else 0


@dataclass(frozen=True)
class Capability:
    """One environment capability, and whether it is present."""

    name: str
    available: bool
    detail: str = ""

    def __bool__(self) -> bool:
        return self.available


@dataclass
class Environment:
    """What this machine can do. Probed once, cached, and injectable for tests."""

    windows: Capability
    powershell: Capability
    process_table: Capability
    shell_execute: Capability
    registry: Capability
    network: Capability
    rog_ally: Capability
    windows_version: str = ""
    device_model: str = ""
    notes: List[str] = field(default_factory=list)
    #: The full detection record (a :class:`travelready.device.DeviceSpec`),
    #: when one was probed. ``rog_ally`` above is derived from it.
    device: Optional[object] = None

    # -- requirement satisfaction -----------------------------------------

    def satisfies(self, requirement: str) -> bool:
        """Can a check with this requirement run here?"""
        if requirement == PURE_LOGIC:
            return True
        if requirement == WINDOWS_REQUIRED:
            return bool(self.windows)
        if requirement == ROG_ALLY_REQUIRED:
            return bool(self.rog_ally)
        if requirement == LIVE_NETWORK_REQUIRED:
            return bool(self.network)
        # LIVE_GAME_REQUIRED and LAUNCHER_REQUIRED are per-game, resolved by
        # the caller against that game's own state, not by the environment.
        return bool(self.windows)

    def why_not(self, requirement: str) -> str:
        """Why a requirement is unmet here, for the user-facing reason string."""
        if self.satisfies(requirement):
            return ""
        return {
            WINDOWS_REQUIRED: "this is not Windows",
            ROG_ALLY_REQUIRED: "this is not a ROG Ally",
            LIVE_NETWORK_REQUIRED: "no internet connection",
        }.get(requirement, REQUIREMENT_LABELS.get(requirement, requirement))

    def summary(self) -> Dict[str, Capability]:
        return {
            "Windows": self.windows,
            "PowerShell": self.powershell,
            "Process table": self.process_table,
            "ShellExecute": self.shell_execute,
            "Registry": self.registry,
            "Internet": self.network,
            "ROG Ally": self.rog_ally,
        }


# --------------------------------------------------------------------------
# probes
# --------------------------------------------------------------------------

def _run(cmd: Sequence[str], timeout: int = 15) -> str:
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True,
                              timeout=timeout, creationflags=_NO_WINDOW)
        return proc.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _probe_windows() -> Capability:
    if not IS_WINDOWS:
        return Capability("windows", False,
                          f"running on {sys.platform}; Windows-only features are unavailable")
    return Capability("windows", True, f"{os.name} {sys.getwindowsversion().major}"
                      if hasattr(sys, "getwindowsversion") else "windows")


def _probe_powershell() -> Capability:
    if not IS_WINDOWS:
        return Capability("powershell", False, "not Windows")
    exe = os.environ.get("TRAVELREADY_POWERSHELL") or "powershell"
    if shutil.which(exe) is None:
        return Capability("powershell", False,
                          f"'{exe}' not found on PATH; Xbox discovery and process "
                          f"paths will be unavailable")
    return Capability("powershell", True, exe)


def _probe_process_table() -> Capability:
    if not IS_WINDOWS:
        return Capability("process_table", False, "not Windows")
    from .processes import WindowsProcessTable

    rows = WindowsProcessTable().snapshot()
    if not rows:
        return Capability("process_table", False,
                          "neither Win32_Process nor tasklist returned anything; "
                          "game verification will not work")
    return Capability("process_table", True, f"{len(rows)} processes visible")


def _probe_shell_execute() -> Capability:
    if not IS_WINDOWS:
        return Capability("shell_execute", False, "not Windows")
    return Capability("shell_execute", hasattr(os, "startfile"),
                      "os.startfile available" if hasattr(os, "startfile")
                      else "os.startfile missing; URI and shell launches cannot run")


def _probe_registry() -> Capability:
    if not IS_WINDOWS:
        return Capability("registry", False, "not Windows")
    try:
        import winreg  # noqa: F401
    except ImportError:
        return Capability("registry", False, "winreg unavailable")
    return Capability("registry", True, "winreg available")


SOURCE_HOST = "rogallylife.com"


#: Windows' own connectivity test. A captive portal answers with something else.
CONNECT_TEST_URL = "http://www.msftconnecttest.com/connecttest.txt"
CONNECT_TEST_BODY = b"Microsoft Connect Test"


def internet_ok(timeout: float = 8) -> bool:
    """True only when the real internet answered, not a sign-in page."""
    from urllib.request import urlopen

    try:
        with urlopen(CONNECT_TEST_URL, timeout=timeout) as reply:
            return reply.read(64).strip() == CONNECT_TEST_BODY
    except Exception:                        # any failure means "no internet"
        return False


def network_answers(timeout: float = 5) -> bool:
    """True when anything answers at all, even a sign-in page.

    A rehearsal needs this to be False, which is stricter than "no internet".
    """
    import socket
    from urllib.error import HTTPError
    from urllib.request import urlopen

    try:
        with urlopen(CONNECT_TEST_URL, timeout=timeout):
            return True
    except HTTPError:
        return True
    except Exception:
        pass
    try:            # a second address, in case the first one alone is blocked
        socket.create_connection(("www.microsoft.com", 443), timeout).close()
        return True
    except OSError:
        return False


def windows_build() -> str:
    """"26100.1234": build and update revision, or "" off Windows."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
            return (f"{winreg.QueryValueEx(key, 'CurrentBuild')[0]}."
                    f"{winreg.QueryValueEx(key, 'UBR')[0]}")
    except (ImportError, OSError):
        return ""


def _probe_internet() -> Capability:
    if internet_ok():
        return Capability("network", True, "the internet answered")
    return Capability("network", False, "no internet, or a sign-in page")


def keep_awake(on: bool) -> None:
    """Stop Windows sleeping while ``on``. Applies to the calling thread only."""
    if not sys.platform.startswith("win"):
        return
    import ctypes

    continuous, system, display = 0x80000000, 0x00000001, 0x00000002
    ctypes.windll.kernel32.SetThreadExecutionState(
        continuous | (system | display if on else 0))


def on_charger() -> Optional[bool]:
    """``None`` when Windows does not say."""
    if not sys.platform.startswith("win"):
        return None
    import ctypes

    status = (ctypes.c_ubyte * 12)()         # SYSTEM_POWER_STATUS
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
        return None
    return {0: False, 1: True}.get(status[0])


def restart_waiting() -> bool:
    """True when Windows Update or servicing has a restart pending."""
    try:
        import winreg
    except ImportError:
        return False
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion"
    for key in (base + r"\WindowsUpdate\Auto Update\RebootRequired",
                base + r"\Component Based Servicing\RebootPending"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key):
                return True
        except OSError:
            continue
    return False


def probe_network(host: str = SOURCE_HOST, *, opener=None,
                  timeout: int = 8, permitted: Optional[bool] = None) -> Capability:
    """Is the recommendation source reachable?

    Deliberately probes the host TravelReady actually needs rather than a
    generic connectivity check: a captive portal or a policy that allows
    everything except this host both matter, and only this tells us.

    While ROG Ally Life sync is off (see :mod:`travelready.preferences`),
    GameReady does not contact the site at all, so the answer is "not checked"
    rather than a request made on the user's behalf.
    """
    if opener is None and host == SOURCE_HOST:
        if permitted is None:
            from .preferences import rogallylife_sync_allowed

            permitted = rogallylife_sync_allowed()
        if not permitted:
            return Capability("network", False,
                              f"not checked: GameReady does not contact {host} while "
                              f"ROG Ally Life sync is off")
    url = f"https://{host}/robots.txt"
    try:
        if opener is None:
            from urllib.request import Request, urlopen

            request = Request(url, headers={"User-Agent": "TravelReady/0.4"})
            opener = lambda: urlopen(request, timeout=timeout)  # noqa: E731
            with opener():
                return Capability("network", True, f"{host} reachable")
        with opener(url, timeout=timeout):
            return Capability("network", True, f"{host} reachable")
    except Exception as exc:                 # any failure means "cannot check"
        return Capability("network", False, f"{host} unreachable: {exc}")


def _query_system_model_registry() -> Optional[str]:
    r"""Query HKLM\HARDWARE\DESCRIPTION\System\BIOS\SystemProductName via winreg."""
    try:
        import winreg
        key_path = r"HARDWARE\DESCRIPTION\System\BIOS"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "SystemProductName")
            if val and isinstance(val, str) and val.strip():
                return val.strip()
    except Exception:
        pass
    return None


def _query_processor_name() -> Optional[str]:
    """Query CPU description string via winreg with environment fallback."""
    if not IS_WINDOWS:
        return None
    try:
        import winreg
        key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            if val and isinstance(val, str) and val.strip():
                return val.strip()
    except Exception:
        pass
    return os.environ.get("PROCESSOR_IDENTIFIER")


def detect_device_model(env: Optional[Environment] = None) -> Tuple[str, str]:
    """``(device class, label)`` for ``env``, as :mod:`travelready.device` judges it."""
    from .device import DeviceSpec, classify

    if env is None:
        env = current(check_network=False)
    if env.rog_ally.available:
        found = classify(DeviceSpec(model=env.rog_ally.detail or "",
                                    cpu=_query_processor_name() or ""))
        if found.known:
            return (found.device_class, found.name)
    return ("unknown", "Windows PC (Generic)")


def probe_device_context():
    """Return the full G1 :class:`~travelready.hardware.DeviceContext` for this host."""
    from .hardware import detect_device_context

    return detect_device_context()


def _probe_rog_ally(spec=None) -> Capability:
    """Is this a ROG Ally, and which one? Derived from the device probe.

    One probe (:mod:`travelready.device`) reads the model, CPU and GPU; this
    only summarises it. Which class decisions use is
    :func:`travelready.device.resolve_device`, which also honours the user's
    choice.
    """
    from .device import DeviceSpec, classify

    if spec is None:
        if not IS_WINDOWS:
            return Capability("rog_ally", False, "not Windows")
        model = _query_system_model_registry() or _run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-CimInstance Win32_ComputerSystem).Model"]).strip()
        spec = DeviceSpec(model=model, cpu=_query_processor_name() or "")
    if not (spec.model or spec.baseboard):
        return Capability("rog_ally", False, "could not read the system model")
    found = classify(spec)
    if found.known:
        return Capability("rog_ally", True, f"{found.name} ({spec.model or spec.baseboard})")
    if "RC71L" in f"{spec.model} {spec.baseboard}".upper():
        # Certainly an Ally; only which of the two processors is unreadable.
        return Capability("rog_ally", True, found.reason)
    return Capability("rog_ally", False,
                      f"{found.reason} Recommendations are shown for reference "
                      f"unless you choose the device in Settings.")


def detect(*, check_network: bool = True) -> Environment:
    """Probe this machine. Cheap except for the optional network check."""
    windows = _probe_windows()
    spec = None
    if windows:
        from .device import current_spec

        spec = current_spec()
    env = Environment(
        windows=windows,
        powershell=_probe_powershell(),
        process_table=_probe_process_table(),
        shell_execute=_probe_shell_execute(),
        registry=_probe_registry(),
        network=(_probe_internet() if check_network
                 else Capability("network", False, "not checked")),
        rog_ally=(_probe_rog_ally(spec) if spec is not None
                  else Capability("rog_ally", False, "not Windows")),
        device_model=(spec.model if spec is not None else ""),
        device=spec,
    )
    if not windows:
        env.notes.append(
            "Running off Windows: discovery, launching and verification are "
            "unavailable. Pure-logic features (matching, profiles, planning, "
            "reporting) work normally.")
    return env


_CACHED: Optional[Environment] = None


def current(*, refresh: bool = False, **kwargs) -> Environment:
    """The probed environment, cached for the process lifetime."""
    global _CACHED
    if _CACHED is None or refresh:
        _CACHED = detect(**kwargs)
    return _CACHED


def offline_environment() -> Environment:
    """An environment with nothing available — the fixture for pure-logic tests."""
    unavailable = lambda name: Capability(name, False, "test environment")  # noqa: E731
    return Environment(
        windows=unavailable("windows"), powershell=unavailable("powershell"),
        process_table=unavailable("process_table"),
        shell_execute=unavailable("shell_execute"),
        registry=unavailable("registry"), network=unavailable("network"),
        rog_ally=unavailable("rog_ally"),
    )
