"""processes.py — read-only process inspection and safe termination.

Why this module exists
----------------------
The previous build detected a running game by **two** signals: an exact
``expected_process`` image name, or the PID it started (``exe`` launches only).
Both are unavailable for an EA URI launch with no known executable, which is
exactly the shape of every EA entry in the supplied library — so detection
could never succeed. See ``docs/ENGINEERING_ASSESSMENT.md`` §2.

Pulling process access behind :class:`ProcessTable` does three things:

1. restores install-directory detection, deleted from the current build
   (``find_pids_by_path_prefix``);
2. lets the detection state machine be unit-tested off Windows against
   :class:`FakeProcessTable`, so the regressions cannot silently return;
3. keeps every Windows-specific command in one auditable place.

SAFETY CONTRACT
---------------
* Everything here is **read-only** except :meth:`ProcessTable.terminate`.
* Nothing injects code, opens process memory, reads or writes another
  process's address space, hooks, or attaches a debugger.
* ``tasklist`` and ``Get-CimInstance Win32_Process`` are ordinary read-only
  queries — the same information Task Manager shows.
* :meth:`terminate` refuses to act on any PID in :data:`PROTECTED_PROCESSES`,
  which covers anti-cheat, DRM, launcher authentication and OS components, and
  is enforced regardless of caller. There is no override.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional, Sequence

IS_WINDOWS = sys.platform.startswith("win")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_WINDOWS else 0
_TIMEOUT = 30
#: The most one query counts as work; past this the PC slept in the middle of it.
_QUERY_AT_MOST = 3 * _TIMEOUT

#: Image names TravelReady will never terminate, under any circumstance.
#: Anti-cheat, anti-tamper, DRM and launcher authentication components.
ANTICHEAT_PROCESSES = frozenset({
    "easyanticheat.exe", "easyanticheat_eos.exe", "eac_launcher.exe",
    "beservice.exe", "bedaisy.sys", "battleye.exe", "be_service.exe",
    "vgc.exe", "vgtray.exe", "vgk.sys", "vanguard.exe",
    "ricochet.exe", "xigncode.exe", "xhunter1.sys", "gameguard.des",
    "nprotect.exe", "ahnhids.exe", "mhyprot.exe", "sgguard.exe",
    "faceit.exe", "esea.exe", "punkbuster.exe", "pnkbstra.exe", "pnkbstrb.exe",
})

PROTECTED_PROCESSES = ANTICHEAT_PROCESSES | frozenset({
    # DRM / anti-tamper / licensing
    "denuvo.exe", "denuvoservice.exe", "steamservice.exe",
    "uplayinstallhelper.exe", "eabackgroundservice.exe",
    "gameoverlayui.exe", "securomgr.exe",
    # OS / security
    "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
    "smss.exe", "system", "svchost.exe", "msmpeng.exe", "securityhealthservice.exe",
    "gamingservices.exe", "gamingservicesnet.exe",
})

#: Launcher infrastructure that must never be adopted as "the game".
LAUNCHER_PROCESSES = frozenset({
    "ealink.exe", "origin.exe", "eadesktop.exe", "easteamproxy.exe",
    "eabackgroundservice.exe", "eacrashreporter.exe", "originwebhelperservice.exe",
    "upc.exe", "uplay.exe", "ubisoftconnect.exe", "ubisoftgamelauncher.exe",
    "upcgamelauncher.exe", "uplaywebcore.exe",
    "steam.exe", "steamwebhelper.exe", "steamerrorreporter.exe",
    "epicgameslauncher.exe", "epicwebhelper.exe", "eoshelper.exe",
    "galaxyclient.exe", "galaxyclienthelper.exe", "galaxycommunication.exe",
    "battle.net.exe", "blizzard.exe", "battle.net helper.exe", "agent.exe",
    "gamebar.exe", "gamebarftserver.exe", "xboxpcapp.exe", "xbox.exe",
    "gamelaunchhelper.exe",
    "explorer.exe", "cmd.exe", "conhost.exe", "powershell.exe", "rundll32.exe",
    "wmiprvse.exe", "backgroundtaskhost.exe", "applicationframehost.exe",
})


@dataclass(frozen=True)
class ProcInfo:
    """One row of the process table."""

    pid: int
    name: str = ""            # image name, e.g. "bf3.exe"
    exe_path: str = ""        # full path, may be "" when not readable
    ppid: int = 0
    #: When the process started, as an opaque sortable integer string
    #: (UTC FILETIME, to the microsecond), or "" when not known. Windows reuses
    #: PIDs; the PID and the start time together identify one process.
    started: str = ""
    #: Package family name of a Store or Xbox app, "" for anything else.
    package: str = ""

    @property
    def key(self) -> str:
        return self.name.lower()


def is_protected_name(name: str) -> bool:
    """Anti-cheat, DRM or OS program: never asked to close, never forced."""
    low = str(name or "").lower()
    if low in PROTECTED_PROCESSES:
        return True
    from .anticheat import is_anticheat_name     # anticheat imports this module

    return is_anticheat_name(low, running=True)


def _started_before(a: str, b: str) -> bool:
    """True only when both start times are known and ``a`` is earlier."""
    try:
        return bool(a) and bool(b) and int(a) < int(b)
    except ValueError:
        return False


def parse_cim_rows(output: str) -> List[ProcInfo]:
    """Rows of ``pid|name|ppid|started|exe_path`` from :meth:`WindowsProcessTable._snapshot_cim`."""
    rows: List[ProcInfo] = []
    for line in (output or "").splitlines():
        parts = line.strip().split("|", 4)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        started = parts[3].strip() if len(parts) > 3 else ""
        rows.append(ProcInfo(
            pid=int(parts[0]),
            name=parts[1].strip(),
            ppid=int(parts[2]) if parts[2].strip().isdigit() else 0,
            started=started if started.isdigit() else "",
            exe_path=(parts[4].strip() if len(parts) > 4 else ""),
        ))
    return rows


from .textnorm import leaf as _leaf, norm_dir as _norm_dir  # noqa: E402


class ProcessTable:
    """Read-only view of running processes, plus guarded termination.

    Subclasses provide :meth:`snapshot`; everything else is derived, so the
    Windows implementation and the test double share identical semantics.
    """

    is_incomplete: bool = False
    #: Seconds spent so far waiting for Windows to answer.
    query_seconds: float = 0.0

    # -- to implement ------------------------------------------------------

    def snapshot(self) -> List[ProcInfo]:
        raise NotImplementedError

    def _kill(self, pid: int, force: bool) -> bool:
        raise NotImplementedError

    def invalidate(self) -> None:
        """Drop any cached snapshot. Tables without a cache need do nothing."""

    def windows(self) -> Dict[int, bool]:
        """PIDs that own a visible window: ``True`` when Windows says it hangs."""
        return {}

    def pids_in_package(self, family: str) -> List[int]:
        low = str(family or "").strip().lower()
        if not low:
            return []
        return sorted(p.pid for p in self.snapshot() if p.package.lower() == low)

    # -- identity ------------------------------------------------------------

    def info(self, pid: Optional[int]) -> Optional[ProcInfo]:
        """The current row for ``pid``: a reference to *this* process."""
        if pid is None:
            return None
        for p in self.snapshot():
            if p.pid == pid:
                return p
        return None

    def same_process(self, ref: Optional[ProcInfo]) -> bool:
        """Is the process ``ref`` was taken from still running?

        A live PID is not enough: Windows reuses PIDs, so after a process
        exits an unrelated one can take its number. The image name must match,
        and so must the start time when both are known.
        """
        if ref is None or not ref.name:
            return False
        current = self.info(ref.pid)
        if current is None or current.key != ref.key:
            return False
        if ref.started and current.started and current.started != ref.started:
            return False
        return True

    # -- derived, read-only ------------------------------------------------

    def pids_by_name(self, name: str) -> List[int]:
        """PIDs whose image name matches ``name`` (case-insensitive)."""
        leaf = _leaf(name).lower()
        if not leaf:
            return []
        if not leaf.endswith(".exe"):
            leaf += ".exe"
        return sorted(p.pid for p in self.snapshot() if p.key == leaf)

    def pids_by_names(self, names: Iterable[str]) -> List[int]:
        out: set[int] = set()
        for n in names:
            out.update(self.pids_by_name(n))
        return sorted(out)

    def pids_under(self, directory: str) -> List[int]:
        """PIDs whose executable lives under ``directory``.

        Catches game helper processes and shipping binaries whose image name
        differs from the launch executable — the capability the current build
        lost. Callers must pass a directory vetted by
        :func:`travelready.launch_tester.safe_install_dir`.
        """
        root = _norm_dir(directory)
        if not root:
            return []
        out = []
        for p in self.snapshot():
            if not p.exe_path:
                continue
            if p.exe_path.replace("/", "\\").lower().startswith(root):
                out.append(p.pid)
        return sorted(out)

    def image_name_of(self, pid: int) -> str:
        for p in self.snapshot():
            if p.pid == pid:
                return p.key
        return ""

    def exe_path_of(self, pid: int) -> str:
        for p in self.snapshot():
            if p.pid == pid:
                return p.exe_path
        return ""

    def alive(self, pid: int) -> bool:
        return any(p.pid == pid for p in self.snapshot())

    def children(self, pid: int, _depth: int = 0, *,
                 skip: frozenset = frozenset()) -> List[int]:
        """Direct and descendant PIDs of ``pid`` (best effort, cycle-safe).

        Windows keeps a dead parent's PID on its children, so once that PID is
        reused they look like children of an unrelated process. A child cannot
        have started before its parent; such rows are not counted. A program
        named in ``skip`` is left out together with everything below it.
        """
        if _depth > 6:
            return []
        rows = self.snapshot()
        parent = next((p for p in rows if p.pid == pid), None)
        parent_started = parent.started if parent else ""
        direct = [p.pid for p in rows if p.ppid == pid and p.pid != pid
                  and p.key not in skip
                  and not _started_before(p.started, parent_started)]
        out = list(direct)
        for child in direct:
            out.extend(self.children(child, _depth + 1, skip=skip))
        # stable, de-duplicated
        seen, uniq = set(), []
        for p in out:
            if p not in seen:
                seen.add(p)
                uniq.append(p)
        return uniq

    def is_launcher_infra(self, pid: int) -> bool:
        """True if the PID is launcher infrastructure, never the game itself."""
        return self.image_name_of(pid) in LAUNCHER_PROCESSES

    def is_protected(self, pid: int) -> bool:
        """True if the PID is anti-cheat, DRM or an OS/security component."""
        return is_protected_name(self.image_name_of(pid))

    # -- the one mutating operation ---------------------------------------

    def terminate(self, pid: int, force: bool = False) -> tuple[bool, str]:
        """Terminate ``pid``, refusing protected processes.

        The refusal is enforced here rather than at the call site so that no
        caller — present or future — can talk its way past it. There is no
        force-anyway parameter.
        """
        name = self.image_name_of(pid)
        if not name:
            return True, f"PID {pid} already gone"
        if is_protected_name(name):
            return False, (
                f"REFUSED: PID {pid} ({name}) is a protected anti-cheat, DRM or "
                f"system process. TravelReady never terminates these."
            )
        ok = self._kill(pid, force)
        done = "force-terminated" if force else "asked to close"
        if ok:
            return ok, f"PID {pid} ({name}) {done}"
        # Not gone yet is not the same as refused: a game takes time to exit.
        return ok, (f"PID {pid} ({name}) could not be force-terminated" if force
                    else f"PID {pid} ({name}) asked to close; still running")

    def terminate_tree(self, pid: int, graceful_wait: float = 3.0,
                       force_wait: float = 3.0, sleep=time.sleep, *,
                       expected: Optional[ProcInfo] = None,
                       assessment=None, clock=time.time,
                       repeat: float = 10.0) -> tuple[bool, List[str]]:
        """Close ``pid`` and its descendants: ask first, then force if allowed.

        Force is used only when ``assessment`` (an
        :class:`travelready.anticheat.Assessment`) says the game is clear and
        the tree holds no protected process. Without it, processes are only
        asked to close.

        Only ever touches the tree it was given — a PID TravelReady started or
        positively identified as the game — never arbitrary processes. With
        ``expected``, ``pid`` must still be that process. Every target's
        identity is recorded up front and checked again immediately before it
        is terminated, so a PID that changes hands meanwhile is left alone.
        """
        log: List[str] = []
        if expected is not None and not self.same_process(expected):
            now = self.info(pid)
            if now is None:
                return True, [f"PID {pid} was not running"]
            return True, [f"PID {pid} now belongs to another program "
                          f"('{now.name}'), not the one TravelReady started; left alone"]
        if not self.alive(pid):
            return True, [f"PID {pid} was not running"]
        # A store app the game started is not the game, nor is anything under it.
        targets = [p for p in [pid] + self.children(pid, skip=LAUNCHER_PROCESSES)
                   if not self.is_launcher_infra(p)]
        protected = [p for p in targets if self.is_protected(p)]
        for p in protected:
            log.append(f"REFUSED to touch protected process {p} ({self.image_name_of(p)})")
        targets = [p for p in targets if p not in set(protected)]
        refs = {p: self.info(p) for p in targets}

        def ours(p: int) -> bool:
            return self.same_process(refs.get(p))

        def close(p: int, force: bool) -> None:
            if not ours(p):
                if self.alive(p):
                    log.append(f"PID {p} changed hands before it was closed; left alone")
                return
            ok, msg = self.terminate(p, force=force)
            log.append(msg)

        for p in reversed(targets):                      # children first
            close(p, force=False)
        deadline = clock() + graceful_wait
        again = clock() + repeat
        while clock() < deadline and any(ours(p) for p in targets):
            sleep(0.25)
            if clock() >= again:          # a game may miss or delay the first one
                again = clock() + repeat
                for p in reversed(targets):
                    if ours(p):
                        close(p, force=False)

        may_force = (assessment is not None and not assessment.protected
                     and not protected)
        survivors = [p for p in targets if ours(p)]
        if survivors and not may_force:
            log.append(f"Not forcing {sorted(survivors)}: the game may use "
                       f"anti-cheat. Close it yourself.")
        elif survivors:
            for p in reversed(survivors):
                close(p, force=True)
            deadline = clock() + force_wait
            while clock() < deadline and any(ours(p) for p in survivors):
                sleep(0.25)

        remaining = [p for p in targets if ours(p)]
        if remaining:
            log.append(f"Still running after cleanup: {sorted(remaining)}")
        return (not remaining), log


class WindowsProcessTable(ProcessTable):
    """Real process table, read via ``tasklist`` and ``Win32_Process``.

    The snapshot is cached briefly: detection polls once a second and a CIM
    query is not free, but a stale view would break respawn detection, so the
    TTL is deliberately shorter than the poll interval.
    """

    def __init__(self, cache_ttl: float = 0.75) -> None:
        self._cache_ttl = cache_ttl
        self._cache: List[ProcInfo] = []
        self._cache_at = 0.0

    # -- command helpers ---------------------------------------------------

    @staticmethod
    def _run_with_status(cmd: Sequence[str], timeout: int = _TIMEOUT) -> tuple[bool, str]:
        try:
            proc = subprocess.run(
                list(cmd), capture_output=True,
                timeout=timeout, creationflags=_NO_WINDOW,
            )
            stdout_text = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
            return (proc.returncode == 0), stdout_text
        except (OSError, subprocess.SubprocessError):
            return False, ""

    @staticmethod
    def _run(cmd: Sequence[str], timeout: int = _TIMEOUT) -> str:
        return WindowsProcessTable._run_with_status(cmd, timeout)[1]

    @classmethod
    def _powershell_with_status(cls, script: str, timeout: int = _TIMEOUT) -> tuple[bool, str]:
        exe = os.environ.get("TRAVELREADY_POWERSHELL") or "powershell"
        return cls._run_with_status([exe, "-NoProfile", "-NonInteractive", "-Command", script], timeout)

    @classmethod
    def _powershell(cls, script: str, timeout: int = _TIMEOUT) -> str:
        return cls._powershell_with_status(script, timeout)[1]

    # -- snapshot ----------------------------------------------------------

    def invalidate(self) -> None:
        self._cache_at = 0.0

    def snapshot(self) -> List[ProcInfo]:
        now = time.time()
        if self._cache and (now - self._cache_at) < self._cache_ttl:
            return self._cache
        began = time.monotonic()
        if "_snapshot_cim" in self.__dict__:
            rows, win32_ok = [], False
        else:
            rows, win32_ok = self._snapshot_win32()
        if not win32_ok or not rows:
            rows, cim_ok = self._snapshot_cim()
            if not cim_ok or not rows:
                # Fallback to tasklist if Win32 & CIM queries failed
                tasklist_rows, tasklist_ok = self._snapshot_tasklist()
                if tasklist_rows:
                    rows = tasklist_rows
                    # Tasklist provides names and PIDs only (no exe_path, no ppid).
                    # A non-empty fallback is NOT complete.
                    self.is_incomplete = True
                else:
                    self.is_incomplete = bool(IS_WINDOWS)
            else:
                self.is_incomplete = False
        else:
            self.is_incomplete = False
        self._waited(began)
        self._cache, self._cache_at = rows, now
        return rows

    def _waited(self, began: float) -> None:
        self.query_seconds += min(time.monotonic() - began, _QUERY_AT_MOST)

    def _snapshot_win32(self) -> tuple[List[ProcInfo], bool]:
        """Fast read-only Win32 Toolhelp32 snapshot (pid, ppid, name, exe_path)."""
        if not IS_WINDOWS:
            return [], True
        try:
            import ctypes
            from ctypes import wintypes

            TH32CS_SNAPPROCESS = 0x00000002
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            k32 = ctypes.windll.kernel32
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            k32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            ]
            k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            k32.GetPackageFamilyName.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint32), wintypes.LPWSTR]
            k32.GetPackageFamilyName.restype = ctypes.c_long
            family = ctypes.create_unicode_buffer(256)

            snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if snap == INVALID_HANDLE_VALUE or not snap:
                return [], False

            rows: List[ProcInfo] = []
            try:
                pe = PROCESSENTRY32W()
                pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                ok = k32.Process32FirstW(snap, ctypes.byref(pe))
                buf = ctypes.create_unicode_buffer(1024)
                while ok:
                    pid = int(pe.th32ProcessID)
                    ppid = int(pe.th32ParentProcessID)
                    name = str(pe.szExeFile or "").strip()
                    exe_path = ""
                    started = ""
                    package = ""
                    if pid > 0:
                        hproc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                        if hproc:
                            try:
                                size = wintypes.DWORD(1024)
                                if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                                    exe_path = buf.value
                                times = [wintypes.FILETIME() for _ in range(4)]
                                if k32.GetProcessTimes(hproc, *map(ctypes.byref, times)):
                                    ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
                                    # Whole microseconds, which is all CIM reports.
                                    started = str(ticks // 10 * 10)
                                length = ctypes.c_uint32(len(family))
                                # Non-zero means "not a packaged app".
                                if not k32.GetPackageFamilyName(hproc, ctypes.byref(length), family):
                                    package = family.value
                            finally:
                                k32.CloseHandle(hproc)
                    rows.append(ProcInfo(pid=pid, name=name, ppid=ppid, exe_path=exe_path,
                                         started=started, package=package))
                    ok = k32.Process32NextW(snap, ctypes.byref(pe))
            finally:
                k32.CloseHandle(snap)
            return rows, bool(rows)
        except Exception:
            return [], False

    def _snapshot_cim(self) -> tuple[List[ProcInfo], bool]:
        """Full table including executable paths, parent PIDs and start times
        (read-only). The start time is what tells a reused PID apart."""
        if not IS_WINDOWS:
            return [], True
        ok, out = self._powershell_with_status(
            "Get-CimInstance Win32_Process | ForEach-Object { "
            "\"$($_.ProcessId)|$($_.Name)|$($_.ParentProcessId)|"
            "$(if($_.CreationDate){$_.CreationDate.ToFileTimeUtc()})|$($_.ExecutablePath)\" }"
        )
        if not ok or not out.strip():
            return [], False
        rows = parse_cim_rows(out)
        return rows, bool(rows)

    def _snapshot_tasklist(self) -> tuple[List[ProcInfo], bool]:
        """Fallback when CIM is unavailable: names and PIDs only."""
        if not IS_WINDOWS:
            return [], True
        ok, out = self._run_with_status(["tasklist", "/FO", "CSV", "/NH"])
        if not ok or not out.strip():
            return [], False
        rows: List[ProcInfo] = []
        for line in out.splitlines():
            line = line.strip()
            if not line.startswith('"'):
                continue
            cols = [c.strip('"') for c in line.split('","')]
            if len(cols) < 2 or not cols[1].strip().isdigit():
                continue
            rows.append(ProcInfo(pid=int(cols[1].strip()), name=cols[0].strip()))
        return rows, bool(rows)

    def windows(self) -> Dict[int, bool]:
        """Read-only: ``EnumWindows``, ``IsWindowVisible``, ``IsHungAppWindow``."""
        if not IS_WINDOWS:
            return {}
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user32.EnumChildWindows.argtypes = [wintypes.HWND, callback_type, wintypes.LPARAM]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsHungAppWindow.argtypes = [wintypes.HWND]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                    ctypes.POINTER(wintypes.DWORD)]
        found: Dict[int, bool] = {}

        def record(hwnd, hung):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            found[pid.value] = found.get(pid.value, True) and hung

        @callback_type
        def top(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                hung = bool(user32.IsHungAppWindow(hwnd))
                record(hwnd, hung)

                # A Store (UWP) app's window sits inside one owned by Windows.
                @callback_type
                def child(inner, _):
                    record(inner, hung)
                    return True

                user32.EnumChildWindows(hwnd, child, 0)
            return True

        user32.EnumWindows(top, 0)
        return found

    def _kill(self, pid: int, force: bool) -> bool:
        if not IS_WINDOWS:
            return False
        # One process only, never /T: Windows would also close protected children.
        # terminate_tree walks the children and checks each one.
        cmd = ["taskkill", "/PID", str(pid)]
        if force:
            cmd.insert(1, "/F")
        began = time.monotonic()
        self._run(cmd, timeout=15)
        self._waited(began)
        self.invalidate()
        return not self.alive(pid)


class FakeProcessTable(ProcessTable):
    """Scriptable process table for tests.

    Supports scheduled appearances and exits so the detection state machine can
    be driven deterministically: EA hand-off, late spawn, respawn, immediate
    exit, wrong-process adoption and cleanup all become ordinary unit tests.
    """

    def __init__(self, rows: Optional[Sequence[ProcInfo]] = None) -> None:
        self._rows: Dict[int, ProcInfo] = {p.pid: p for p in (rows or [])}
        self.clock = 0.0
        self._schedule: List[tuple[float, str, ProcInfo]] = []
        self.killed: List[tuple[int, bool]] = []
        self.refused: List[int] = []
        #: Every process has a responding window unless a test says otherwise.
        self.no_window: set[int] = set()
        self.hung: set[int] = set()

    def windows(self) -> Dict[int, bool]:
        return {pid: pid in self.hung for pid in self._rows if pid not in self.no_window}

    # -- scripting ---------------------------------------------------------

    def add_at(self, when: float, proc: ProcInfo) -> "FakeProcessTable":
        self._schedule.append((when, "add", proc))
        return self

    def remove_at(self, when: float, pid: int) -> "FakeProcessTable":
        self._schedule.append((when, "del", ProcInfo(pid=pid)))
        return self

    def advance(self, seconds: float) -> None:
        self.clock += seconds
        self._apply()

    def _apply(self) -> None:
        for when, action, proc in sorted(self._schedule, key=lambda x: x[0]):
            if when > self.clock:
                continue
            if action == "add":
                if not proc.started:          # like Windows: a start time per process
                    proc = replace(proc, started=str(int(when * 1000)))
                self._rows.setdefault(proc.pid, proc)
            elif proc.pid in self._rows:
                del self._rows[proc.pid]
        self._schedule = [s for s in self._schedule if s[0] > self.clock]

    # -- ProcessTable ------------------------------------------------------

    def snapshot(self) -> List[ProcInfo]:
        return list(self._rows.values())

    def _kill(self, pid: int, force: bool) -> bool:
        self.killed.append((pid, force))
        self._rows.pop(pid, None)
        return True

    def terminate(self, pid: int, force: bool = False):
        if self.is_protected(pid):
            self.refused.append(pid)
        return super().terminate(pid, force)


def default_table() -> ProcessTable:
    """The process table for this platform."""
    return WindowsProcessTable()
