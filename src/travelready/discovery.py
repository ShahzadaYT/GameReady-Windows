"""discovery.py — READ-ONLY game discovery from all major launchers.

Supported sources: Steam, Epic, EA (Origin / EA App), Ubisoft Connect,
Xbox / Microsoft Store, GOG Galaxy, Battle.net, Windows Start-menu shortcuts,
common install directories and user-supplied custom folders.

SAFETY CONTRACT
---------------
This module NEVER writes to game files, launcher files, Steam data, the
registry, or anywhere outside the application's own data directory. It only
*reads* the registry, manifest files and directory listings, and launches
PowerShell only to read data.

Xbox / Microsoft Store
----------------------
Restored from the older build, whose own docstring described the design:

    "PackageFamilyName -> game executable leaf name, resolved from the package
    manifest (Get-AppxPackageManifest - read-only, no package files are
    touched). Lets Store games be tracked and auto-closed by process name
    instead of requiring manual verification."

Three read-only queries — ``Get-StartApps``, ``Get-AppxPackage`` and
``Get-AppxPackageManifest`` — plus the documented ``shell:AppsFolder\\<AppID>``
launch route. Nothing is injected, patched or bypassed.

In addition, Xbox/Game Pass PC titles install to ``C:\\XboxGames\\<Title>\\Content``,
which is ordinary readable filesystem (not ``WindowsApps``). The supplied
library shows discovery finding the *same game twice* — once launchable but
unverifiable, once verifiable but not launchable — and never joining them.
:func:`merge_entries` joins them, which is what restores automatic Xbox
verification. See docs/ENGINEERING_ASSESSMENT.md §1.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from xml.etree import ElementTree
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .library import GameEntry, identity_key, normalize_launcher
from .textnorm import as_path, leaf

IS_WINDOWS = sys.platform.startswith("win")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_WINDOWS else 0
_SUBPROCESS_TIMEOUT = 30

Progress = Optional[Callable[[str], None]]

# --------------------------------------------------------------------------
# filters
# --------------------------------------------------------------------------

_EXE_BLACKLIST = re.compile(
    r"(unins|uninstall|redist|vcredist|vc_redist|dxsetup|directx|setup|install|"
    r"crash|report|helper|updater|update|patcher|service|benchmark|server|editor|"
    r"config|tool|prereq|support|anti|eac|battleye|easyanticheat|launcher(?!.*game)|"
    r"overlay|cleanup|diag|touchup|activation|register|bootstrap|dotnet|oalinst|"
    r"physx|ue4prereq|ue5prereq|quickboot|cef|handler|vconsole2?)",
    re.IGNORECASE,
)

_NAME_BLACKLIST = re.compile(
    r"(redistributable|^battle\.net$|^ubisoft connect$|^ubisoft game launcher$|"
    r"^ea desktop$|^ea app$|^ea games$|^origin$|^electronic arts$|"
    r"^epic games launcher$|^epic online services$|^gog galaxy$|"
    r"^rockstar games launcher$|^steam$|^steamvr$|^steamwebhelper$|^xbox$|"
    r"^microsoft store$|^game bar$|^game pass$)",
    re.IGNORECASE,
)

#: Store packages that are not games. Restored and extended from the older
#: build — the current build's filter is far weaker, which is why the supplied
#: library lists Calculator, Notepad, Paint, Settings, Terminal, Weather,
#: Windows Security, Copilot, Recall, Realtek Audio Console, AMD Software,
#: MyASUS and Armoury Crate SE as "games".
_XBOX_SKIP = (
    "netnative", "vclibs", "ui.xaml", "servicesstore", "storepurchaseapp",
    "windowsstore", "desktopappinstaller", "gethelp", "getstarted", "feedback",
    "calculator", "camera", "alarms", "maps", "soundrecorder", "photos",
    "notepad", "paint", "screensketch", "stickynotes", "terminal", "sechealth",
    "edge", "office", "onedrive", "teams", "outlook", "bing", "zune", "people",
    "messaging", "communicationsapps", "yourphone", "xboxidentityprovider",
    "xboxgamecallableui", "gamingservices", "gamingapp", "ecapp",
    "winappruntime", "storeexperiencehost", "brokerplugin", "accountscontrol",
    "lockapp", "parentalcontrols", "defender", "devhome", "webexperience",
    "webmediaextensions", "startmenuexperiencehost", "shellexperiencehost",
    "searchapp", "inputapp", "immersivecontrolpanel", "extension", "clipchamp",
    "xboxspeechtotextoverlay", "xboxgamingoverlay", "xbox.tcui",
    "applicationcompatibility", "widgetsplatformruntime", "languageexperiencepack",
    "powerautomatedesktop", "startexperiencesapp", "todos", "crossdevice",
    "winget", "officehub", "copilot", "openai", "chatgpt",
    "advancedmicrodevices", "amdsoftware", "nvidia", "realtek",
    "pythonsoftwarefoundation", "python", "maxon", "cinebench", "intellij",
    "jetbrains", "codeblocks", "notepad++", "7zip", "vlc", "spotify", "discord",
    "slack", "zoom", "obsproject", "obsstudio",
    # additionally observed as false positives in the supplied library
    "client.coreai", "client.cbs", "client.aix", "quickassist", "dolbylaboratories",
    "armourycrate", "asuspcassistant", "myasus", "windowsalarms", "windowsnotepad",
    "windowscalculator", "windowsterminal", "bingweather", "zunemusic",
    "zunevideo", "windows.photos", "microsoftstickynotes", "screensketch",
    "windowsbackup", "windowsclient", "mixedreality",
    "securityhealth", "windowscamera", "windowssoundrecorder",
    "ad2f1837", "myhp", "hpprintercontrol", "hpsmart",
)

_EA_INFRA_DIRS = ("ea desktop", "electronic arts\\ea desktop", "origin",
                  "eaappinstaller", "ea app")

_COMMON_DIRS = (
    r"C:\XboxGames",
    r"C:\Program Files\EA Games",
    r"C:\Program Files (x86)\Origin Games",
    r"C:\Program Files\Epic Games",
    r"C:\Program Files (x86)\Steam\steamapps\common",
    r"C:\Program Files\WindowsApps",   # listed only; never opened for writing
    r"C:\GOG Games",
    r"C:\Games",
)

#: Directories that are launcher infrastructure, never a game.
_INFRA_DIR_TOKENS = ("ea desktop", "eaappinstaller", "origin", "epic games launcher",
                     "launcher", "__installer", "installers", "directx", "redist",
                     "_commonredist", "vcredist", "dotnet", "support")


def is_blacklisted_exe(name: str) -> bool:
    """True when an executable name looks like tooling rather than a game."""
    return bool(_EXE_BLACKLIST.search(os.path.basename(str(name or ""))))


def is_blacklisted_name(name: str) -> bool:
    """True when a title looks like a launcher or utility rather than a game."""
    return bool(_NAME_BLACKLIST.search(str(name or "").strip()))


def xbox_app_is_game(name: str, app_id: str) -> bool:
    """Heuristic filter: is this Store-registered app plausibly a game?

    Filters Windows system apps and well-known non-game utilities. Restored
    from the older build, with its matching tightened: that build compared skip
    tokens against ``name + app_id`` as one squashed string, so ``"edge"``
    rejected **DREDGE**. Here the package family is matched by substring (where
    ``Microsoft.MicrosoftEdge`` genuinely contains ``edge``) while the display
    name is matched on whole words, so a game whose title merely contains a
    token survives.
    """
    if is_blacklisted_name(name):
        return False
    family = str(app_id or "").split("!", 1)[0].lower()
    words = [w for w in re.split(r"[^a-z0-9]+", str(name or "").lower()) if w]
    squashed = "".join(words)
    for token in _XBOX_SKIP:
        if token and token in family:
            return False
        if token in words:
            return False
        # multi-word product names: "Armoury Crate SE" vs "armourycrate"
        if len(token) >= 8 and token in squashed:
            return False
    return True


def is_launcher_infrastructure(path: str) -> bool:
    """True when a path belongs to launcher plumbing, not a game.

    Prevents ``EADesktop.exe`` being catalogued as a game — which the supplied
    library shows happening (``ea | Electronic Arts | … EADesktop.exe``).
    """
    low = str(path or "").lower().replace("/", "\\")
    return any(token in low for token in _INFRA_DIR_TOKENS + _EA_INFRA_DIRS)


# --------------------------------------------------------------------------
# windows helpers (all read-only)
# --------------------------------------------------------------------------

def _run_checked(cmd: Sequence[str], timeout: int = _SUBPROCESS_TIMEOUT) -> Optional[str]:
    """The command's output, or ``None`` when it did not answer.

    ``""`` is a command that ran and printed nothing. Where the difference is
    the answer, "cannot determine" must not read as "nothing there".
    """
    try:
        proc = subprocess.run(list(cmd), capture_output=True,
                              timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""


def _run_with_status(cmd: Sequence[str], timeout: int = _SUBPROCESS_TIMEOUT) -> tuple[bool, str]:
    out = _run_checked(cmd, timeout)
    return out is not None, out or ""


def _run(cmd: Sequence[str], timeout: int = _SUBPROCESS_TIMEOUT) -> str:
    return _run_with_status(cmd, timeout)[1]


def _powershell_with_status(script: str, timeout: int = 60) -> tuple[bool, str]:
    if not IS_WINDOWS:
        return False, ""
    exe = os.environ.get("TRAVELREADY_POWERSHELL") or "powershell"
    return _run_with_status([exe, "-NoProfile", "-NonInteractive", "-Command", script], timeout)


def _powershell(script: str, timeout: int = 60) -> str:
    return _powershell_with_status(script, timeout)[1]


def _read_registry_value(root, subkey: str, name: str) -> str:
    if not IS_WINDOWS:
        return ""
    try:
        import winreg
    except ImportError:
        return ""
    try:
        with winreg.OpenKey(root, subkey) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return str(value)
    except OSError:
        return ""


def _iter_registry_subkeys(root, subkey: str) -> List[str]:
    if not IS_WINDOWS:
        return []
    try:
        import winreg
    except ImportError:
        return []
    out: List[str] = []
    try:
        with winreg.OpenKey(root, subkey) as key:
            index = 0
            while True:
                try:
                    out.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
    except OSError:
        return []
    return out


#: Subdirectories inside a game installation that hold SDK/modding/legacy tools
#: rather than the primary game binary.
_TOOL_SUBDIR_TOKENS = ("\\tools\\", "\\redmod\\", "\\modkit\\", "\\sdk\\", "\\legacy\\")


def _is_tool_subdir(path: str) -> bool:
    low = str(path or "").lower().replace("/", "\\")
    return any(tok in low for tok in _TOOL_SUBDIR_TOKENS)


def largest_game_exe(directory: str, *, lister=None) -> str:
    """The most plausible game executable in ``directory``.

    Largest non-blacklisted ``.exe``, searched a few levels deep. ``lister`` is
    injected by tests so the choice logic can be exercised without a filesystem.
    """
    candidates: List[Tuple[int, int, str]] = []
    if lister is not None:
        rows = list(lister(directory))
    else:
        rows = []
        root = Path(directory)
        if not root.is_dir():
            return ""
        try:
            for path in root.rglob("*.exe"):
                try:
                    depth = len(path.relative_to(root).parts)
                except ValueError:
                    continue
                if depth > 5:
                    continue
                try:
                    rows.append((str(path), path.stat().st_size))
                except OSError:
                    continue
        except OSError:
            return ""
    for path, size in rows:
        leaf = os.path.basename(path.replace("\\", "/"))
        if is_blacklisted_exe(leaf) or is_launcher_infrastructure(path):
            continue
        # Deprioritise tool/modkit/legacy subdirectories so e.g. REDmod scc.exe
        # or CS:GO legacy binaries never beat the real game executable.
        tier = 1 if _is_tool_subdir(path) else 0
        candidates.append((tier, -size, path))
    if not candidates:
        return ""
    candidates.sort()
    return candidates[0][2]


def infer_launcher_from_path(path: str) -> str:
    """Best-guess launcher for a path found by a filesystem or shortcut scan."""
    low = str(path or "").lower().replace("/", "\\")
    if "steamapps" in low or "\\steam\\" in low:
        return "steam"
    if "xboxgames" in low or "windowsapps" in low:
        return "xbox"
    if "ea games" in low or "origin games" in low or "electronic arts" in low:
        return "ea"
    if "epic games" in low:
        return "epic"
    if "ubisoft" in low:
        return "ubisoft"
    if "gog galaxy" in low or "gog games" in low:
        return "gog"
    if "battle.net" in low or "blizzard" in low:
        return "battlenet"
    return "other"


# --------------------------------------------------------------------------
# Xbox / Microsoft Store
# --------------------------------------------------------------------------

XBOX_MANUAL_REASON = (
    "Launched through the official shell:AppsFolder route. The game process "
    "could not be identified, so completion is verified manually."
)
XBOX_AUTO_REASON = (
    "Launched through the official shell:AppsFolder route; the game process "
    "was resolved from the package manifest, so the launch is verified "
    "automatically."
)
XBOX_DIR_REASON = (
    "Launched through the official shell:AppsFolder route; the game process "
    "was resolved from its C:\\XboxGames install folder, so the launch is "
    "verified automatically."
)


_START_APPS_CACHE: Optional[Tuple[float, List[Tuple[str, str]]]] = None
_START_APPS_CACHE_TTL: float = 15.0
_START_APPS_HEALTHY: bool = True

_STORE_FAMILIES_CACHE: Optional[Tuple[float, List[str]]] = None
_STORE_EXECUTABLES_CACHE: Dict[str, str] = {}
_STORE_PACKAGE_META_CACHE: Dict[str, Tuple[str, str]] = {}
_XBOX_DISCOVERY_CACHE: Optional[Tuple[float, List[GameEntry]]] = None


def read_exe_file_version(exe_path: str) -> str:
    """Read FileVersion (e.g. '1.2.3.4') from a Windows PE executable using version.dll.

    Returns '' when unavailable, off-Windows, or when the file has no version resource.
    """
    if not IS_WINDOWS or not exe_path:
        return ""
    path_str = str(exe_path).strip()
    if not path_str or not os.path.isfile(path_str):
        return ""
    try:
        import ctypes
        import ctypes.wintypes

        version_dll = ctypes.windll.version
        dummy = ctypes.wintypes.DWORD(0)
        size = version_dll.GetFileVersionInfoSizeW(path_str, ctypes.byref(dummy))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(path_str, 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = ctypes.wintypes.UINT(0)
        if not version_dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        if not ptr.value or length.value < 52:
            return ""

        class _VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", ctypes.wintypes.DWORD),
                ("dwStrucVersion", ctypes.wintypes.DWORD),
                ("dwFileVersionMS", ctypes.wintypes.DWORD),
                ("dwFileVersionLS", ctypes.wintypes.DWORD),
            ]

        info = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        if info.dwSignature != 0xFEEF04BD:
            return ""
        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        minor = info.dwFileVersionMS & 0xFFFF
        build = (info.dwFileVersionLS >> 16) & 0xFFFF
        rev = info.dwFileVersionLS & 0xFFFF
        return f"{major}.{minor}.{build}.{rev}"
    except Exception:
        return ""


def _populate_exe_version(entry: GameEntry) -> None:
    """Best-effort EXE FileVersion fallback when no manifest version was extracted."""
    if entry.game_version or not entry.exe_path:
        return
    ver = read_exe_file_version(entry.exe_path)
    if ver:
        entry.game_version = ver
        entry.version_source = "exe_file_version"


def is_start_apps_healthy() -> bool:
    """True if the last Get-StartApps query succeeded without timeout or error."""
    return _START_APPS_HEALTHY


def clear_start_apps_cache() -> None:
    """Invalidate all cached Get-StartApps and Xbox discovery data."""
    global _START_APPS_CACHE, _STORE_FAMILIES_CACHE, _STORE_EXECUTABLES_CACHE, _STORE_PACKAGE_META_CACHE, _XBOX_DISCOVERY_CACHE, _START_APPS_HEALTHY
    _START_APPS_CACHE = None
    _STORE_FAMILIES_CACHE = None
    _STORE_EXECUTABLES_CACHE = {}
    _STORE_PACKAGE_META_CACHE = {}
    _XBOX_DISCOVERY_CACHE = None
    _START_APPS_HEALTHY = True
    try:
        from .launchers import XboxAdapter
        XboxAdapter._installed_cache = None
    except (ImportError, AttributeError):
        pass


def clear_xbox_cache() -> None:
    """Alias for clear_start_apps_cache."""
    clear_start_apps_cache()


_START_APPS_SCRIPT = (
    "Get-StartApps | ForEach-Object { Write-Output ($_.Name + '|' + $_.AppID) }"
)


def get_start_apps(max_age: float = _START_APPS_CACHE_TTL) -> List[Tuple[str, str]]:
    """``(name, AppUserModelID)`` pairs from Windows application registration.

    These AppIDs are the OFFICIAL launch targets usable via
    ``shell:AppsFolder\\<AppID>``. Read-only.
    Cached in memory for ``max_age`` seconds to prevent redundant PowerShell
    subprocesses during library scans and assessment cycles.
    """
    global _START_APPS_CACHE, _START_APPS_HEALTHY
    import time

    now = time.monotonic()
    if _START_APPS_CACHE is not None:
        cached_time, cached_result = _START_APPS_CACHE
        if (now - cached_time) < max_age:
            return list(cached_result)

    ok, out = _powershell_with_status(
        _START_APPS_SCRIPT,
        timeout=60,
    )
    _START_APPS_HEALTHY = ok
    if not ok:
        # Failure or timeout: do not cache failure as a valid empty response
        return []
    result = parse_start_apps(out)
    if result:  # an empty answer is cheap to ask again and never worth pinning
        _START_APPS_CACHE = (now, list(result))
    return result


def start_apps_probe() -> Optional[List[Tuple[str, str]]]:
    """:func:`get_start_apps`, or ``None`` when PowerShell did not answer.

    For questions where an empty list is itself the answer, such as whether
    the Xbox app is installed: a timeout or a failed PowerShell is "cannot
    determine", never "not installed".
    """
    apps = get_start_apps()
    return apps if is_start_apps_healthy() else None


def parse_start_apps(output: str) -> List[Tuple[str, str]]:
    apps = []
    for line in (output or "").splitlines():
        if "|" not in line:
            continue
        name, app_id = line.rsplit("|", 1)
        name, app_id = name.strip(), app_id.strip()
        if name and app_id:
            apps.append((name, app_id))
    return apps


def store_package_families(max_age: float = _START_APPS_CACHE_TTL) -> List[str]:
    """PackageFamilyNames of Store-signed packages (read-only). Cached for ``max_age`` seconds."""
    global _STORE_FAMILIES_CACHE
    import time

    now = time.monotonic()
    if _STORE_FAMILIES_CACHE is not None:
        cached_time, cached_families = _STORE_FAMILIES_CACHE
        if (now - cached_time) < max_age:
            return list(cached_families)

    ok, out = _powershell_with_status(
        "Get-AppxPackage | Where-Object { $_.SignatureKind -eq 'Store' -and "
        "-not $_.IsFramework -and -not $_.IsResourcePackage } | "
        "Select-Object -ExpandProperty PackageFamilyName",
        timeout=90,
    )
    if not ok:
        return []
    families = [line.strip() for line in (out or "").splitlines() if line.strip()]
    _STORE_FAMILIES_CACHE = (now, list(families))
    return families


def store_executables(pfns: Sequence[str]) -> Dict[str, str]:
    """PackageFamilyName -> game executable leaf name, from the package manifest.

    Uses ``Get-AppxPackageManifest``, which reads the manifest the package
    already publishes. No package file is opened, modified or bypassed.
    Batches package queries into a single PowerShell invocation and caches results
    to eliminate per-game PowerShell subprocesses.
    """
    if not pfns:
        return {}

    needed = [p for p in pfns if p not in _STORE_EXECUTABLES_CACHE]
    if needed:
        pfn_literals = ", ".join(f"'{p.replace(chr(39), chr(39)*2)}'" for p in needed)
        script = (
            f"$target_pfns = @({pfn_literals}); "
            "$pfn_set = New-Object 'System.Collections.Generic.HashSet[string]' (,[string[]]$target_pfns); "
            "$all_pkgs = Get-AppxPackage | Where-Object { $pfn_set.Contains($_.PackageFamilyName) }; "
            "foreach ($pkg in $all_pkgs) { try { "
            "$m = Get-AppxPackageManifest -Package $pkg.PackageFullName; "
            "$exe = $m.Package.Applications.Application.Executable; "
            "if ($exe -is [array]) { $exe = $exe[0] }; "
            "$ver = $m.Package.Identity.Version; "
            "if (-not $ver) { $ver = $pkg.Version }; "
            "if ($exe) { Write-Output ($pkg.PackageFamilyName + '|' + $exe + '|' + $pkg.PackageFullName + '|' + $ver) } } catch { } }"
        )
        ok, out = _powershell_with_status(script, timeout=120)
        if ok and out:
            parsed = parse_store_executables(out)
            _STORE_EXECUTABLES_CACHE.update(parsed)
            _STORE_PACKAGE_META_CACHE.update(parse_store_package_metadata(out))

    return {p: _STORE_EXECUTABLES_CACHE[p] for p in pfns if p in _STORE_EXECUTABLES_CACHE}


def store_package_metadata(pfns: Sequence[str]) -> Dict[str, Tuple[str, str]]:
    """PackageFamilyName -> (PackageFullName, Version) from cached manifest queries."""
    if not pfns:
        return {}
    missing = [p for p in pfns if p not in _STORE_PACKAGE_META_CACHE and p not in _STORE_EXECUTABLES_CACHE]
    if missing:
        store_executables(missing)
    return {p: _STORE_PACKAGE_META_CACHE[p] for p in pfns if p in _STORE_PACKAGE_META_CACHE}


def parse_store_executables(output: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for line in (output or "").splitlines():
        if "|" not in line:
            continue
        parts = line.split("|")
        pfn = parts[0].strip()
        exe = parts[1].strip().replace("/", "\\").split("\\")[-1]
        if not exe.lower().endswith(".exe"):
            continue
        result[pfn] = exe
    return result


def parse_store_package_metadata(output: str) -> Dict[str, Tuple[str, str]]:
    """Parse PFN|exe|PackageFullName|Version lines into pfn -> (full_name, version)."""
    result: Dict[str, Tuple[str, str]] = {}
    for line in (output or "").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4:
            continue
        pfn, _exe, full_name, version = parts[0], parts[1], parts[2], parts[3]
        if pfn and (full_name or version):
            result[pfn] = (full_name, version)
    return result


def make_xbox_entry(name: str, app_id: str, expected_process: str = "",
                    package_family_name: str = "", install_dir: str = "",
                    reason: str = "", *, game_version: str = "",
                    version_source: str = "", package_full_name: str = "") -> GameEntry:
    """Build an Xbox entry.

    Launch is always the official ``shell:AppsFolder\\<AppID>`` route. What
    varies is *verification*: automatic when the game process is known,
    honestly manual when it is not. Launch and verification are separate
    capabilities — that separation is the Xbox fix.
    """
    from .library import VERIFY_AUTO, VERIFY_MANUAL

    target = f"shell:AppsFolder\\{app_id}"
    automatic = bool(expected_process)
    return GameEntry(
        name=name,
        launcher="xbox",
        source="xbox",
        exe_path="",
        launch_method="shell",
        launch_target=target,
        expected_process=expected_process or "",
        app_user_model_id=app_id,
        package_family_name=package_family_name,
        install_dir=install_dir,
        mode="standard" if automatic else "manual",
        verification=VERIFY_AUTO if automatic else VERIFY_MANUAL,
        origin="auto",
        notes=reason or (XBOX_AUTO_REASON if automatic else XBOX_MANUAL_REASON),
        game_version=game_version,
        version_source=version_source,
        package_full_name=package_full_name,
    )


XBOX_ROOT = r"C:\XboxGames"


def game_config_executables(folder: str) -> List[str]:
    """Program names listed in ``folder``'s ``MicrosoftGame.config``.

    This is the game itself. The package manifest often names
    ``GameLaunchHelper.exe``, Microsoft's starter, instead.
    """
    try:
        root = ElementTree.parse(Path(folder) / "MicrosoftGame.config").getroot()
    except (OSError, ElementTree.ParseError):
        return []
    names = [leaf(node.get("Name", "")) for node in root.iter("Executable")]
    return list(dict.fromkeys(n for n in names if n.lower().endswith(".exe")
                              and n.lower() != "gamelaunchhelper.exe"))


def repair_xbox_entry(entry: GameEntry, root: str = "") -> bool:
    """Give a saved Xbox entry the game's real program name. True if changed."""
    if entry.launcher != "xbox":
        return False
    helper = "gamelaunchhelper.exe"
    stale = (leaf(entry.expected_process).lower() == helper
             or any(leaf(n).lower() == helper for n in entry.alt_processes))
    if entry.expected_process and not stale:
        return False
    folder, names = "", []
    if entry.install_dir:
        for parent in (Path(entry.install_dir), *Path(entry.install_dir).parents[:4]):
            names = game_config_executables(str(parent))
            if names:
                folder = str(parent)
                break
    if not names:
        try:
            children = list(Path(root or XBOX_ROOT).iterdir())
        except OSError:
            children = []
        for child in children:
            if identity_key(child.name) == identity_key(entry.name):
                folder = str(child / "Content")
                names = game_config_executables(folder)
                break
    if not names and not stale:
        return False
    entry.expected_process = names[0] if names else ""
    entry.alt_processes = list(dict.fromkeys(
        [n for n in entry.alt_processes if leaf(n).lower() != helper] + names[1:]))
    if names:
        entry.install_dir = entry.install_dir or folder
        entry.verification, entry.mode = "auto", "standard"
    return True


def scan_xbox_games_folder(root: str = "", *, lister=None) -> Dict[str, dict]:
    """Map identity key -> ``{name, install_dir, exe_path}`` for ``C:\\XboxGames``.

    This folder is ordinary readable filesystem, not the protected
    ``WindowsApps`` store. Supplying the executable from here is what lets an
    Xbox game be launched via ``shell:AppsFolder`` *and* verified by process.
    """
    root = root or XBOX_ROOT
    found: Dict[str, dict] = {}
    if lister is not None:
        rows = list(lister(root))
    else:
        base = Path(root)
        if not base.is_dir():
            return {}
        rows = []
        try:
            for child in base.iterdir():
                if child.is_dir():
                    rows.append((child.name, str(child)))
        except OSError:
            return {}
    for title, path in rows:
        content = str(as_path(path) / "Content")
        exe = largest_game_exe(content) or largest_game_exe(path)
        names = game_config_executables(content)
        if not exe and not names:
            continue
        found[identity_key(title)] = {
            "name": title,
            "install_dir": str(as_path(exe).parent) if exe else content,
            "exe_path": exe,
            "expected_process": names[0] if names else os.path.basename(exe.replace("\\", "/")),
            "from_config": bool(names),
        }
    return found


def discover_xbox(cancel_event=None, progress: Progress = None,
                  max_age: float = _START_APPS_CACHE_TTL) -> List[GameEntry]:
    """Discover Store / Xbox / Game Pass games.

    Cross-references Windows application registration (``Get-StartApps``) with
    Store-signed packages, resolves the real game executable from each package
    manifest, and falls back to the ``C:\\XboxGames`` install folder. Read-only;
    nothing is bypassed.
    Reuses discovery results within ``max_age`` seconds during repeated scans.
    """
    global _XBOX_DISCOVERY_CACHE
    import time

    if not IS_WINDOWS:
        return []

    now = time.monotonic()
    if _XBOX_DISCOVERY_CACHE is not None:
        cached_time, cached_entries = _XBOX_DISCOVERY_CACHE
        if (now - cached_time) < max_age:
            return list(cached_entries)

    apps = get_start_apps()
    if not apps:
        return []
    families = set(store_package_families())
    wanted = {}
    for name, app_id in apps:
        if cancel_event is not None and cancel_event.is_set():
            return []
        if "!" not in app_id or not xbox_app_is_game(name, app_id):
            continue
        pfn = app_id.split("!", 1)[0]
        if families and pfn not in families:
            continue
        wanted[app_id] = (name, pfn)
    manifest_exes = store_executables(sorted({pfn for _, pfn in wanted.values()}))
    manifest_meta = store_package_metadata(sorted({pfn for _, pfn in wanted.values()}))
    folder = scan_xbox_games_folder()

    entries: List[GameEntry] = []
    for app_id, (name, pfn) in sorted(wanted.items()):
        exe_name = manifest_exes.get(pfn, "")
        full_name, pkg_ver = manifest_meta.get(pfn, ("", ""))
        install_dir = ""
        reason = XBOX_AUTO_REASON if exe_name else ""
        hit = folder.get(identity_key(name))
        exe_ver = ""
        if exe_name.lower() == "gamelaunchhelper.exe":
            exe_name, reason = "", ""
        if hit:
            install_dir = hit["install_dir"]
            if not exe_name or hit.get("from_config"):
                exe_name = hit["expected_process"]
                reason = XBOX_DIR_REASON
            if not pkg_ver and hit.get("exe_path"):
                exe_ver = read_exe_file_version(hit["exe_path"])
        game_ver = pkg_ver or exe_ver
        ver_src = "appx_manifest" if pkg_ver else ("exe_file_version" if exe_ver else "")
        entries.append(make_xbox_entry(
            name, app_id, exe_name, pfn, install_dir, reason,
            game_version=game_ver,
            version_source=ver_src,
            package_full_name=full_name,
        ))
        if progress:
            progress(f"Xbox: {name}")

    _XBOX_DISCOVERY_CACHE = (now, list(entries))
    return entries


# --------------------------------------------------------------------------
# merging complementary entries
# --------------------------------------------------------------------------

#: Fields a launchable entry may adopt from a verifiable duplicate.
_MERGE_FIELDS = ("expected_process", "install_dir", "exe_path", "working_dir",
                 "package_family_name", "app_user_model_id",
                 "game_version", "version_source", "package_full_name")


def _launch_quality(entry: GameEntry) -> int:
    """How good is this entry's launch route? Higher wins."""
    if entry.launcher == "xbox":
        return 3 if entry.launch_target.lower().startswith("shell:appsfolder") else 1
    if entry.launch_method == "uri":
        return 3
    if entry.launch_method == "exe":
        return 2
    return 1


def merge_entries(entries: Sequence[GameEntry]) -> List[GameEntry]:
    """Join entries that are the same game discovered twice.

    The supplied library contains, for several games, one entry that can be
    launched but not verified and another that can be verified but not
    launched — for example ``Clair Obscur: Expedition 33``
    (``shell:AppsFolder\\…``, no process name) alongside
    ``Clair Obscur- Expedition 33`` (``C:\\XboxGames\\…\\SandFall-WinGDK-Shipping.exe``).
    Merging keeps the better launch route and adopts the missing verification
    data. Entries are only merged when they share a launcher *and* a
    conservative identity key, so distinct games are never combined.
    """
    from .library import VERIFY_AUTO

    buckets: Dict[Tuple[str, str], List[GameEntry]] = {}
    order: List[Tuple[str, str]] = []
    for entry in entries:
        key = (entry.launcher, entry.identity)
        if not entry.identity:
            key = (entry.launcher, f"\x00{id(entry)}")
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(entry)

    merged: List[GameEntry] = []
    for key in order:
        group = buckets[key]
        if len(group) == 1:
            merged.append(group[0])
            continue
        group = sorted(group, key=lambda e: (-_launch_quality(e), e.name))
        primary = group[0]
        donors = group[1:]
        adopted: List[str] = []
        for donor in donors:
            for fieldname in _MERGE_FIELDS:
                if getattr(primary, fieldname, ""):
                    continue
                value = getattr(donor, fieldname, "")
                if value:
                    setattr(primary, fieldname, value)
                    adopted.append(fieldname)
            for alt in donor.process_names():
                known = {n.lower() for n in primary.process_names()}
                if alt.lower() not in known:
                    primary.alt_processes.append(alt)
        if primary.expected_process and primary.launcher == "xbox":
            primary.verification = VERIFY_AUTO
            if primary.mode == "manual":
                primary.mode = "standard"
            primary.notes = XBOX_DIR_REASON
        if adopted:
            primary.notes = (primary.notes + " ").strip() + (
                f" Merged with a duplicate entry to recover: "
                f"{', '.join(sorted(set(adopted)))}."
            )
        merged.append(primary)
    return merged


# --------------------------------------------------------------------------
# Steam
# --------------------------------------------------------------------------

def _steam_install_path() -> str:
    if not IS_WINDOWS:
        return ""
    try:
        import winreg
    except ImportError:
        return ""
    for root, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
        value = _read_registry_value(root, key, "SteamPath") or \
                _read_registry_value(root, key, "InstallPath")
        if value:
            return value.replace("/", "\\")
    return ""


def parse_vdf_paths(text: str) -> List[str]:
    """Library folders from ``libraryfolders.vdf`` (read-only parse)."""
    return [m.replace("\\\\", "\\") for m in
            re.findall(r'"path"\s+"([^"]+)"', text or "")]


def parse_acf(text: str) -> dict:
    """The fields TravelReady needs from a Steam ``appmanifest_*.acf``."""
    out = {}
    for key in ("appid", "name", "installdir", "buildid"):
        m = re.search(r'"%s"\s+"([^"]*)"' % key, text or "", re.IGNORECASE)
        if m:
            out[key] = m.group(1)
    return out


def discover_steam(cancel_event=None, progress: Progress = None) -> List[GameEntry]:
    root = _steam_install_path()
    if not root:
        return []
    libraries = [str(as_path(root) / "steamapps")]
    vdf = as_path(root) / "steamapps" / "libraryfolders.vdf"
    try:
        if Path(str(vdf)).exists():
            for p in parse_vdf_paths(Path(str(vdf)).read_text(encoding="utf-8", errors="ignore")):
                libraries.append(str(as_path(p) / "steamapps"))
    except OSError:
        pass

    entries: List[GameEntry] = []
    seen = set()
    for lib in libraries:
        lib_path = Path(lib)
        if not lib_path.is_dir():
            continue
        try:
            manifests = sorted(lib_path.glob("appmanifest_*.acf"))
        except OSError:
            continue
        for manifest in manifests:
            if cancel_event is not None and cancel_event.is_set():
                return entries
            try:
                data = parse_acf(manifest.read_text(encoding="utf-8", errors="ignore"))
            except OSError:
                continue
            appid, name, installdir = data.get("appid"), data.get("name"), data.get("installdir")
            if not appid or not name or appid in seen or is_blacklisted_name(name):
                continue
            seen.add(appid)
            game_dir = str(as_path(lib) / "common" / (installdir or name))
            exe = largest_game_exe(game_dir)
            buildid = str(data.get("buildid") or "").strip()
            exe_ver = read_exe_file_version(exe) if (not buildid and exe) else ""
            game_ver = buildid or exe_ver
            ver_src = "steam_buildid" if buildid else ("exe_file_version" if exe_ver else "")
            entries.append(GameEntry(
                name=name, launcher="steam", source="steam",
                exe_path=exe, working_dir=game_dir, install_dir=game_dir,
                launch_method="uri", launch_target=f"steam://rungameid/{appid}",
                expected_process=os.path.basename(exe.replace("\\", "/")) if exe else "",
                notes=f"Steam AppID {appid}", origin="auto",
                game_version=game_ver, version_source=ver_src,
            ))
            if progress:
                progress(f"Steam: {name}")
    return entries


# --------------------------------------------------------------------------
# EA
# --------------------------------------------------------------------------

EA_REGISTRY_ROOTS = (
    r"SOFTWARE\WOW6432Node\Electronic Arts\EA Games",
    r"SOFTWARE\Electronic Arts\EA Games",
    r"SOFTWARE\WOW6432Node\Origin Games",
    r"SOFTWARE\Origin Games",
)


def ea_install_dirs() -> Dict[str, str]:
    """``title -> install directory`` from the EA / Origin registry (read-only).

    The supplied library shows every EA entry with an empty ``exe_path``, which
    is why the detector had nothing to watch for. Resolving the install folder
    here is what gives those entries a detection signal.
    """
    if not IS_WINDOWS:
        return {}
    try:
        import winreg
    except ImportError:
        return {}
    out: Dict[str, str] = {}
    for base in EA_REGISTRY_ROOTS:
        for sub in _iter_registry_subkeys(winreg.HKEY_LOCAL_MACHINE, base):
            key = base + "\\" + sub
            location = (_read_registry_value(winreg.HKEY_LOCAL_MACHINE, key, "Install Dir")
                        or _read_registry_value(winreg.HKEY_LOCAL_MACHINE, key, "InstallLocation")
                        or _read_registry_value(winreg.HKEY_LOCAL_MACHINE, key, "InstallDir"))
            title = _read_registry_value(winreg.HKEY_LOCAL_MACHINE, key, "DisplayName") or sub
            if location and not is_launcher_infrastructure(location):
                out[title] = location.rstrip("\\")
    return out


def discover_ea(cancel_event=None, progress: Progress = None) -> List[GameEntry]:
    """Discover EA games, resolving each title's install folder and executable.

    EA infrastructure (``EADesktop.exe``, ``EABackgroundService.exe`` and the
    EA Desktop / Origin folders) is excluded, so the EA App can never be
    catalogued as a game — which the supplied library shows happening.
    """
    entries: List[GameEntry] = []
    icons = display_icons()
    for title, install_dir in sorted(ea_install_dirs().items()):
        if cancel_event is not None and cancel_event.is_set():
            return entries
        if is_blacklisted_name(title) or is_launcher_infrastructure(install_dir):
            continue
        exe = game_exe(install_dir, icons.get(install_dir.lower(), ""))
        entries.append(GameEntry(
            name=title, launcher="ea", source="ea",
            exe_path=exe, install_dir=install_dir, working_dir=install_dir,
            expected_process=os.path.basename(exe.replace("\\", "/")) if exe else "",
            launch_method="exe" if exe else "",
            notes="EA / Origin registry entry.", origin="auto",
        ))
        if progress:
            progress(f"EA: {title}")
    return entries


# --------------------------------------------------------------------------
# Epic / GOG / Ubisoft / Battle.net
# --------------------------------------------------------------------------

def discover_epic(cancel_event=None, progress: Progress = None) -> List[GameEntry]:
    manifest_dir = Path(r"C:\ProgramData\Epic\EpicGamesLauncher\Data\Manifests")
    if not manifest_dir.is_dir():
        return []
    import json as _json
    entries: List[GameEntry] = []
    try:
        files = sorted(manifest_dir.glob("*.item"))
    except OSError:
        return []
    for item in files:
        if cancel_event is not None and cancel_event.is_set():
            return entries
        try:
            data = _json.loads(item.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        name = data.get("DisplayName") or ""
        install_dir = (data.get("InstallLocation") or "").rstrip("\\")
        app_name = data.get("AppName") or ""
        exe = data.get("LaunchExecutable") or ""
        if not name or is_blacklisted_name(name) or not app_name:
            continue
        full_exe = str(as_path(install_dir) / exe) if install_dir and exe else ""
        app_ver = str(data.get("AppVersionString") or "").strip()
        exe_ver = read_exe_file_version(full_exe) if (not app_ver and full_exe) else ""
        game_ver = app_ver or exe_ver
        ver_src = "epic_manifest" if app_ver else ("exe_file_version" if exe_ver else "")
        entries.append(GameEntry(
            name=name, launcher="epic", source="epic",
            exe_path=full_exe, install_dir=install_dir, working_dir=install_dir,
            expected_process=os.path.basename(exe.replace("/", "\\")) if exe else "",
            launch_method="uri",
            launch_target=f"com.epicgames.launcher://apps/{app_name}?action=launch&silent=true",
            # The namespace is how the bundled anti-cheat list identifies Epic games.
            notes=f"Epic Games Launcher manifest. Epic namespace {data.get('CatalogNamespace') or 'unknown'}",
            origin="auto",
            game_version=game_ver, version_source=ver_src,
        ))
        if progress:
            progress(f"Epic: {name}")
    return entries


def _uninstall_entries(match: Callable[[str, str], bool]) -> List[Tuple[str, str]]:
    """``(name, install_location)`` from the Windows uninstall registry."""
    if not IS_WINDOWS:
        return []
    try:
        import winreg
    except ImportError:
        return []
    out = []
    roots = ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
             (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"))
    for root, base in roots:
        for sub in _iter_registry_subkeys(root, base):
            key = base + "\\" + sub
            name = _read_registry_value(root, key, "DisplayName")
            location = _read_registry_value(root, key, "InstallLocation")
            publisher = _read_registry_value(root, key, "Publisher")
            if not name or not location:
                continue
            if match(f"{sub} {publisher} {location}".lower(), name):
                out.append((name, location.rstrip("\\")))
    return out


def game_exe(install_dir: str, display_icon: str = "") -> str:
    """The program to start when the store offers no link.

    The uninstall entry's ``DisplayIcon`` usually names the game itself; the
    largest ``.exe`` is only the fallback.
    """
    icon = str(display_icon or "").strip().strip('"').split(",")[0].strip().strip('"')
    if (icon.lower().endswith(".exe") and os.path.isfile(icon)
            and not is_blacklisted_exe(leaf(icon))
            and os.path.normcase(icon).startswith(os.path.normcase(install_dir).rstrip("\\/") + os.sep)):
        return icon
    return largest_game_exe(install_dir)


def display_icons() -> Dict[str, str]:
    """``install directory (lower case) -> DisplayIcon`` from the uninstall keys."""
    if not IS_WINDOWS:
        return {}
    import winreg
    out: Dict[str, str] = {}
    for base in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                 r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
        for sub in _iter_registry_subkeys(winreg.HKEY_LOCAL_MACHINE, base):
            key = base + "\\" + sub
            icon = _read_registry_value(winreg.HKEY_LOCAL_MACHINE, key, "DisplayIcon")
            location = _read_registry_value(winreg.HKEY_LOCAL_MACHINE, key, "InstallLocation")
            if icon and location:
                out[location.rstrip("\\").lower()] = icon
    return out


def _registry_launcher_discoverer(launcher: str, token: str, note: str):
    def _discover(cancel_event=None, progress: Progress = None) -> List[GameEntry]:
        entries: List[GameEntry] = []
        icons = display_icons()
        for name, install_dir in _uninstall_entries(lambda hay, n: token in hay):
            if cancel_event is not None and cancel_event.is_set():
                return entries
            if is_blacklisted_name(name) or is_launcher_infrastructure(install_dir):
                continue
            exe = game_exe(install_dir, icons.get(install_dir.lower(), ""))
            entries.append(GameEntry(
                name=name, launcher=launcher, source=launcher,
                exe_path=exe, install_dir=install_dir, working_dir=install_dir,
                expected_process=os.path.basename(exe.replace("\\", "/")) if exe else "",
                launch_method="exe" if exe else "",
                notes=note, origin="auto",
            ))
            if progress:
                progress(f"{launcher}: {name}")
        return entries
    return _discover


def _gog_manifest_exe_and_version(install_dir: str, title: str) -> Tuple[Optional[str], str, str]:
    """Read authoritative ``goggame-*.info`` metadata in ``install_dir``.

    Returns ``(exe_path_or_None, build_id, version_source)`` where ``exe_path``
    is ``None`` only when no matching ``goggame-*.info`` manifest exists (so the
    caller may fall back to ``largest_game_exe``). When a matching manifest
    exists with empty ``playTasks`` (e.g. a DLC or mod tool such as REDmod),
    returns ``("", build_id, version_source)`` to fail closed.
    """
    root = Path(install_dir)
    if not root.is_dir():
        return None, "", ""
    try:
        info_files = sorted(root.glob("goggame-*.info"))
    except OSError:
        return None, "", ""
    if not info_files:
        return None, "", ""

    parsed: List[dict] = []
    for f in info_files:
        try:
            data = json.loads(f.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                parsed.append(data)
        except (OSError, ValueError):
            continue
    if not parsed:
        return None, "", ""

    title_low = str(title or "").strip().lower()
    chosen = next(
        (d for d in parsed if str(d.get("name") or "").strip().lower() == title_low),
        None,
    )
    if chosen is None:
        chosen = next(
            (d for d in parsed if d.get("gameId") and d.get("gameId") == d.get("rootGameId")),
            parsed[0],
        )

    build_id = str(chosen.get("buildId") or "").strip()
    ver_src = "gog_buildid" if build_id else ""
    tasks = chosen.get("playTasks")
    if not isinstance(tasks, list) or not tasks:
        # DLC/add-on manifest with no standalone game launch task: fail closed.
        return "", build_id, ver_src

    game_tasks = [t for t in tasks if isinstance(t, dict) and t.get("type") == "FileTask" and t.get("category") == "game"]
    primary_tasks = [t for t in tasks if isinstance(t, dict) and t.get("type") == "FileTask" and t.get("isPrimary") and t.get("category") != "launcher"]
    for task in game_tasks + primary_tasks:
        rel = str(task.get("path") or "").strip()
        if not rel:
            continue
        candidate = root / rel.replace("\\", "/")
        if candidate.is_file():
            return str(candidate), build_id, ver_src
    return "", build_id, ver_src


def discover_gog(cancel_event=None, progress: Progress = None) -> List[GameEntry]:
    entries: List[GameEntry] = []
    for name, install_dir in _uninstall_entries(lambda hay, n: "gog" in hay):
        if cancel_event is not None and cancel_event.is_set():
            return entries
        if is_blacklisted_name(name) or is_launcher_infrastructure(install_dir):
            continue
        manifest_exe, build_id, ver_src = _gog_manifest_exe_and_version(install_dir, name)
        exe = largest_game_exe(install_dir) if manifest_exe is None else manifest_exe
        exe_ver = read_exe_file_version(exe) if (not build_id and exe) else ""
        game_ver = build_id or exe_ver
        final_ver_src = ver_src or ("exe_file_version" if exe_ver else "")
        entries.append(GameEntry(
            name=name, launcher="gog", source="gog",
            exe_path=exe, install_dir=install_dir, working_dir=install_dir,
            expected_process=os.path.basename(exe.replace("\\", "/")) if exe else "",
            launch_method="exe" if exe else "",
            notes="GOG Galaxy entry.", origin="auto",
            game_version=game_ver, version_source=final_ver_src,
        ))
        if progress:
            progress(f"gog: {name}")
    return entries


discover_ubisoft = _registry_launcher_discoverer("ubisoft", "ubisoft", "Ubisoft Connect entry.")
discover_battlenet = _registry_launcher_discoverer("battlenet", "battle.net", "Battle.net entry.")


# --------------------------------------------------------------------------
# filesystem / shortcuts
# --------------------------------------------------------------------------

def resolve_shortcut(path: str) -> str:
    """Target of a ``.lnk``, read via the Shell COM API (read-only)."""
    if not IS_WINDOWS:
        return ""
    out = _powershell(
        "$s = New-Object -ComObject WScript.Shell; "
        f"$l = $s.CreateShortcut('{str(path).replace(chr(39), chr(39) * 2)}'); "
        "Write-Output $l.TargetPath", timeout=20)
    return (out or "").strip().splitlines()[0].strip() if (out or "").strip() else ""


_SKIP_SHORTCUT_DIRS = frozenset({
    "administrative tools",
    "windows administrative tools",
    "system tools",
    "windows system",
    "windows powershell",
    "windows accessories",
    "accessibility",
    "windows ease of access",
    "startup",
    "maintenance",
})


def discover_shortcuts(cancel_event=None, progress: Progress = None,
                       roots: Optional[Sequence[Path]] = None) -> List[GameEntry]:
    if roots is None:
        roots = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path.home() / "Desktop",
        ]
    windir = os.environ.get("WINDIR", r"C:\Windows").lower()
    entries: List[GameEntry] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            links = sorted(root.rglob("*.lnk"))
        except OSError:
            continue
        for link in links:
            if cancel_event is not None and cancel_event.is_set():
                return entries
            try:
                rel_parts = [p.lower() for p in link.relative_to(root).parts[:-1]]
                if any(part in _SKIP_SHORTCUT_DIRS for part in rel_parts):
                    continue
            except ValueError:
                pass
            name = link.stem
            if is_blacklisted_name(name) or is_blacklisted_exe(name):
                continue
            target = resolve_shortcut(str(link))
            if not target or is_launcher_infrastructure(target) or is_blacklisted_exe(target):
                continue
            if target.lower().startswith(windir):
                continue
            install_dir = str(as_path(target).parent)
            entry = GameEntry(
                name=name, launcher=infer_launcher_from_path(target),
                source="shortcut", exe_path=target,
                install_dir=install_dir, working_dir=install_dir,
                expected_process=os.path.basename(target.replace("\\", "/")),
                launch_method="shortcut", launch_target=str(link),
                notes="Start menu / desktop shortcut.", origin="auto",
            )
            from .classification import classify_entry
            if not classify_entry(entry).is_game:
                continue
            entries.append(entry)
            if progress:
                progress(f"Shortcut: {name}")
    return entries


def scan_folder(folder: str, cancel_event=None, progress: Progress = None) -> List[GameEntry]:
    """Treat each immediate subdirectory of ``folder`` as a candidate game."""
    base = Path(folder)
    if not base.is_dir():
        return []
    entries: List[GameEntry] = []
    try:
        children = sorted(p for p in base.iterdir() if p.is_dir())
    except OSError:
        return []
    for child in children:
        if cancel_event is not None and cancel_event.is_set():
            return entries
        if is_blacklisted_name(child.name) or is_launcher_infrastructure(str(child)):
            continue
        content = child / "Content"
        exe = largest_game_exe(str(content)) if content.is_dir() else ""
        exe = exe or largest_game_exe(str(child))
        if not exe:
            continue
        install_dir = str(as_path(exe).parent)
        entries.append(GameEntry(
            name=child.name, launcher=infer_launcher_from_path(str(child)),
            source="folder", exe_path=exe,
            install_dir=install_dir, working_dir=install_dir,
            expected_process=os.path.basename(exe.replace("\\", "/")),
            launch_method="exe", notes=f"Found by folder scan of {folder}.",
            origin="auto",
        ))
        if progress:
            progress(f"Folder: {child.name}")
    return entries


def discover_common_dirs(cancel_event=None, progress: Progress = None) -> List[GameEntry]:
    entries: List[GameEntry] = []
    for folder in _COMMON_DIRS:
        if "windowsapps" in folder.lower():
            continue     # never enumerated: protected store location
        entries.extend(scan_folder(folder, cancel_event, progress))
    return entries


def discover_custom_folders(folders: Sequence[str], cancel_event=None,
                            progress: Progress = None) -> List[GameEntry]:
    entries: List[GameEntry] = []
    for folder in folders or []:
        entries.extend(scan_folder(folder, cancel_event, progress))
    return entries


# --------------------------------------------------------------------------
# orchestration
# --------------------------------------------------------------------------

DISCOVERERS: Dict[str, Callable] = {
    "steam": discover_steam,
    "epic": discover_epic,
    "ea": discover_ea,
    "ubisoft": discover_ubisoft,
    "xbox": discover_xbox,
    "gog": discover_gog,
    "battlenet": discover_battlenet,
    "shortcuts": discover_shortcuts,
    "common": discover_common_dirs,
}

AUTO_SCAN_SOURCES = tuple(DISCOVERERS)


def discover(source: str, cancel_event=None, progress: Progress = None) -> List[GameEntry]:
    fn = DISCOVERERS.get(source)
    return fn(cancel_event, progress) if fn else []


def auto_scan(sources: Optional[Sequence[str]] = None, cancel_event=None,
              progress: Progress = None,
              custom_folders: Sequence[str] = ()) -> List[GameEntry]:
    """Run every discoverer, then merge complementary duplicates.

    Merging is the step that gives Xbox entries a verifiable process and EA URI
    entries an install folder — see :func:`merge_entries`.
    """
    found: List[GameEntry] = []
    for source in (sources or AUTO_SCAN_SOURCES):
        if cancel_event is not None and cancel_event.is_set():
            break
        if progress:
            progress(f"Scanning {source}…")
        found.extend(discover(source, cancel_event, progress))
    if custom_folders:
        found.extend(discover_custom_folders(custom_folders, cancel_event, progress))
    merged = merge_entries(found)
    for entry in merged:
        _populate_exe_version(entry)
    return merged
