"""classification.py — is this entry a game, and why?

Discovery finds things. Not all of them are games: a scan turns up launchers,
Windows apps, redistributables, runtimes and utilities, and counting those as
games makes every number the application reports wrong.

The previous filter was a set of substring tests returning a bare boolean. That
failed on real data in both directions:

* **Ubisoft installs games into** ``C:\\Program Files (x86)\\Ubisoft\\Ubisoft
  Game Launcher\\games\\<Game>\\``. The substring ``launcher`` appears in the
  path of every legitimate Ubisoft game, so *The Crew 2*, *Assassin's Creed
  Origins*, *Assassin's Creed Odyssey*, *For Honor*, *Star Wars Outlaws* and
  *AFOP* were all classified as launcher software.
* ``Cyberpunk 2077`` launches through ``REDprelauncher.exe`` — the word
  "launcher" in an executable name does not make the entry a launcher.
* ``Assassin's Creed Origins`` contains the substring ``origin``, the EA
  launcher.

So classification is now ordered rules over path *components*, each recording
the rule that fired. A positive game signal — sitting in a launcher's ``games``
folder, or in ``steamapps\\common``, or in ``C:\\XboxGames`` — outranks the
launcher-directory rule, because that is exactly where games live.

Something no rule recognised used to count as a game. On an ordinary PC that
made Word, Task Manager, PowerShell and a shortcut that resets VLC's settings
"games" to be launched. A game now needs positive evidence: a launcher's own
library, a games folder, or game files next to its executable. Anything else
is UNKNOWN and left alone, and the user can mark it as a game
(``GameEntry.category_override``), which outranks every rule.

Every classification carries its reason, so a user can see why something was
excluded instead of wondering where their game went.
"""

from __future__ import annotations

import json
import ntpath
import os
import threading
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .apppaths import data_file
from .textnorm import as_path, fold, leaf, name_key, path_components

GAME = "GAME"
APPLICATION = "APPLICATION"
LAUNCHER = "LAUNCHER"
UTILITY = "UTILITY"
SYSTEM_COMPONENT = "SYSTEM_COMPONENT"
UNKNOWN = "UNKNOWN"

CATEGORIES = (GAME, APPLICATION, LAUNCHER, UTILITY, SYSTEM_COMPONENT, UNKNOWN)

#: Four explicit product-level classification states (Stage D).
VERIFIED_GAME = "VERIFIED_GAME"
PROBABLE_GAME = "PROBABLE_GAME"
UNCLASSIFIED = "UNCLASSIFIED"
EXCLUDED = "EXCLUDED"
CLASSIFICATION_STATES = (VERIFIED_GAME, PROBABLE_GAME, UNCLASSIFIED, EXCLUDED)

#: Authoritative game-launcher sources whose manifests identify genuine games.
AUTHORITATIVE_GAME_SOURCES = frozenset({
    "steam", "epic", "gog", "ea", "ubisoft", "battlenet", "xbox", "manual",
})

#: Everything that is not a GAME is excluded from the library's game counts.
NON_GAME = (APPLICATION, LAUNCHER, UTILITY, SYSTEM_COMPONENT)

#: Path components that positively mean "a game lives here". Checked first,
#: because they sit *inside* launcher directories.
GAME_DIR_COMPONENTS = frozenset({
    "games", "steamapps", "common", "xboxgames", "gog games", "ea games",
    "origin games", "epic games", "rockstar games", "wow_retail_", "call of duty",
})

#: Values of ``GameEntry.category_override``.
OVERRIDE_GAME = "game"
OVERRIDE_NOT_GAME = "not_game"
OVERRIDES = (OVERRIDE_GAME, OVERRIDE_NOT_GAME)

#: Launchers whose own library listed the entry. Being in Steam's, EA's or
#: Xbox's catalogue of installed games is positive evidence; a Start-menu
#: shortcut or a folder found on disk ("other") is not.
CATALOGUE_LAUNCHERS = frozenset({
    "steam", "epic", "ea", "ubisoft", "gog", "battlenet", "xbox",
})

#: Store packages and Steam apps that are known not to be games, by exact ID.
NOT_GAME_PACKAGES = frozenset({
    "4df9e0f8.netflix_mcm4njqhnhss8",
    "microsoftcorporationii.windowshdrcalibration_8wekyb3d8bbwe",
})
NOT_GAME_STEAM_APPS = frozenset({
    "228980",       # Steamworks Common Redistributables
    "431960",       # Wallpaper Engine
    "993090",       # Lossless Scaling
})
_STEAM_APP = re.compile(r"(?:rungameid/|-applaunch\s+)(\d+)")
_PACKAGES_KEY = (r"Software\Classes\Local Settings\Software\Microsoft\Windows"
                 r"\CurrentVersion\AppModel\Repository\Packages")


#: Files that games ship with and other software almost never does: engine
#: runtimes, store SDKs and game middleware. Lower-case file names.
GAME_FILES = {
    "unityplayer.dll": "Unity engine files",
    "gameassembly.dll": "Unity engine files",
    "steam_api.dll": "the Steam game API",
    "steam_api64.dll": "the Steam game API",
    "eossdk-win64-shipping.dll": "the Epic Online Services game SDK",
    "eossdk-win32-shipping.dll": "the Epic Online Services game SDK",
    "galaxy.dll": "the GOG Galaxy game SDK",
    "galaxy64.dll": "the GOG Galaxy game SDK",
    "bink2w64.dll": "Bink game video",
    "bink2w32.dll": "Bink game video",
    "binkw64.dll": "Bink game video",
    "binkw32.dll": "Bink game video",
    "nvngx_dlss.dll": "NVIDIA DLSS",
    "fmod.dll": "FMOD game audio",
    "fmod64.dll": "FMOD game audio",
    "fmodstudio.dll": "FMOD game audio",
}

#: Game data archive formats, by suffix. Deliberately not ``.pak``: Chrome and
#: every Electron app ship ``resources.pak``.
GAME_ARCHIVES = {
    ".rpf": "Rockstar", ".rpkg": "Glacier engine", ".forge": "Ubisoft Anvil",
    ".vpk": "Source engine", ".ba2": "Bethesda", ".bsa": "Bethesda",
    ".bdt": "FromSoftware", ".ucas": "Unreal Engine", ".utoc": "Unreal Engine",
}

#: Shared folders that are never searched for game files themselves: every
#: program sits somewhere under them.
_SHARED_ROOTS = frozenset({
    "program files", "program files (x86)", "programdata", "users", "appdata",
    "local", "roaming", "programs", "windows", "desktop",
})

#: Values of ``GameEntry.category_override``.
OVERRIDE_GAME = "game"
OVERRIDE_NOT_GAME = "not_game"
OVERRIDES = (OVERRIDE_GAME, OVERRIDE_NOT_GAME)

#: Directory components belonging to a launcher's own program files.
LAUNCHER_DIR_COMPONENTS = frozenset({
    "ea desktop", "eaappinstaller", "ea app", "origin", "epic games launcher",
    "ubisoft game launcher", "gog galaxy", "battle.net", "steam",
    "rockstar games launcher", "electronic arts",
})

#: Names that are the launcher itself.
LAUNCHER_NAMES = re.compile(
    r"^(steam|steamvr|epic games launcher|epic online services|ea|ea app|"
    r"ea desktop|ea games|origin|electronic arts|ubisoft connect|"
    r"ubisoft game launcher|uplay|gog galaxy|battle\.net|blizzard|"
    r"rockstar games launcher|xbox|game bar|game pass|microsoft store)$",
    re.IGNORECASE)

#: Windows and vendor software that is never a game.
SYSTEM_NAMES = re.compile(
    r"^(calculator|notepad|paint|photos|settings|terminal|weather|clock|"
    r"media player|movies & tv|windows security|windows backup|windows back up|"
    r"snipping tool|sticky notes|quick assist|get started|copilot|recall.*|"
    r"click to do|cortana|maps|camera|voice recorder|sound recorder|"
    r"phone link|your phone|people|mail|calendar|to do|onedrive|edge|"
    r"microsoft edge|office|outlook|teams|xbox game bar|command prompt|"
    r"computer management|character map|common files)$",
    re.IGNORECASE)

VENDOR_NAMES = re.compile(
    r"^(amd software.*|amd radeon.*|nvidia.*|geforce.*|realtek.*|intel.*|"
    r"armoury crate.*|myasus|asus.*|dolby.*|dts.*|logitech.*|razer.*|"
    r"corsair.*|steelseries.*|dotnet|\.net.*|microsoft visual c\+\+.*|"
    r"microsoft access.*|directx.*|vulkan.*|java.*|python.*|node.*)$",
    re.IGNORECASE)

UTILITY_NAMES = re.compile(
    r"^(7-?zip|winrar|vlc|discord|spotify|obs studio|bitwarden|notepad\+\+|"
    r"git|visual studio.*|vscode|chrome|firefox|brave|opera|zoom|slack|"
    r"3dmark|cinebench|furmark|unigine.*|blackmagic.*)$",
    re.IGNORECASE)

#: Path components belonging to productivity, creative, or OS admin suites.
NON_GAME_PATH_COMPONENTS = frozenset({
    "windows", "system32", "syswow64", "common files", "microsoft office",
    "blackmagic design", "windowsapps", "accessories", "administrative tools",
    "system tools",
})

#: Executable names that are tooling rather than a game binary.
TOOLING_EXE = re.compile(
    r"(unins|uninstall|redist|vcredist|vc_redist|dxsetup|directx|dotnet|"
    r"oalinst|physx|ue[45]prereq|prereq|setup|install(er)?|crashreport|"
    r"crashhandler|updater|patcher|benchmark|dxwebsetup|touchup|"
    r"activation|cleanup|diag)",
    re.IGNORECASE)

#: Path components that are support directories, not the game itself.
SUPPORT_DIR_COMPONENTS = frozenset({
    "redist", "_commonredist", "redistributables", "directx", "vcredist",
    "__installer", "installers", "support", "prereq", "prerequisites",
    "dotnet", "_redist",
})


@dataclass(frozen=True)
class Classification:
    """What something is, and the rule that decided it."""

    category: str
    reason: str
    rule: str = ""
    #: Set when the entry is a game but something about it is wrong — most
    #: often that discovery stored the wrong executable. A bad executable
    #: makes a game unverifiable; it does not stop it being a game.
    warning: str = ""
    state: str = UNCLASSIFIED

    @property
    def is_game(self) -> bool:
        return self.state in (VERIFIED_GAME, PROBABLE_GAME)

    def describe(self, name: str = "") -> str:
        head = f"{name}\n" if name else ""
        return f"{head}Classification: {self.category}\nReason:\n{self.reason}"


def _has_component(components: Sequence[str], wanted) -> Optional[str]:
    for component in components:
        if component in wanted:
            return component
    return None


def classify(name: str, *, exe_path: str = "", install_dir: str = "",
             launcher: str = "", app_id: str = "", evidence: str = "",
             override: str = "", target: str = "",
             package_is_game: Optional[bool] = None,
             source: str = "", manual_state: str = "") -> Classification:
    """Classify one discovered entry. Ordered rules; first match wins.

    ``evidence`` names game files found next to the executable (see
    :func:`game_files_evidence`); ``override`` and ``manual_state`` are the
    user's own decisions.
    """
    if manual_state in CLASSIFICATION_STATES:
        if manual_state == VERIFIED_GAME:
            return Classification(GAME, "Manually marked as a game by user.",
                                  "manual-override", state=VERIFIED_GAME)
        if manual_state == PROBABLE_GAME:
            return Classification(GAME, "Manually marked as a probable game.",
                                  "manual-override", state=PROBABLE_GAME)
        if manual_state == EXCLUDED:
            return Classification(APPLICATION, "Manually excluded from library.",
                                  "manual-override", state=EXCLUDED)
        return Classification(UNKNOWN, "Manually marked unclassified.",
                              "manual-override", state=UNCLASSIFIED)

    title = str(name or "").strip()
    path = exe_path or install_dir or ""
    components = path_components(path)
    exe_leaf = leaf(exe_path)
    src = str(source or "").strip().lower()
    lnch = str(launcher or "").strip().lower()

    # 0. The user's decision outranks every rule.
    if override == OVERRIDE_GAME:
        return Classification(GAME, "you marked it as a game.", "user-override",
                              state=VERIFIED_GAME)
    if override == OVERRIDE_NOT_GAME:
        return Classification(APPLICATION, "you marked it as not a game.",
                              "user-override", state=EXCLUDED)

    steam = _STEAM_APP.search(target or "")
    if (str(app_id).split("!", 1)[0].lower() in NOT_GAME_PACKAGES
            or (steam and lnch == "steam" and steam.group(1) in NOT_GAME_STEAM_APPS)):
        return Classification(APPLICATION, f"'{title}' is a known program that is not a game.",
                              "known-program", state=EXCLUDED)

    # 0b. Nothing in the Windows folder is a game: Command Prompt, PowerShell,
    #     Task Manager and RecoveryDrive were all being offered for testing.
    if _in_windows_folder(components):
        return Classification(SYSTEM_COMPONENT,
                              "it is part of Windows (it lives in the Windows folder).",
                              "windows-folder", state=EXCLUDED)

    # 1. The name says it outright.
    if LAUNCHER_NAMES.match(title):
        return Classification(LAUNCHER, f"'{title}' is a game launcher, not a game.",
                              "launcher-name", state=EXCLUDED)
    if SYSTEM_NAMES.match(title):
        return Classification(SYSTEM_COMPONENT,
                              f"'{title}' is a Windows system application.",
                              "system-name", state=EXCLUDED)
    if VENDOR_NAMES.match(title):
        return Classification(APPLICATION,
                              f"'{title}' is known system or vendor software.",
                              "vendor-name", state=EXCLUDED)
    if UTILITY_NAMES.match(title):
        return Classification(UTILITY, f"'{title}' is a desktop utility or benchmark.",
                              "utility-name", state=EXCLUDED)

    # 2. A positive game signal outranks everything about the directory it is
    #    inside — Ubisoft games live under 'Ubisoft Game Launcher\games\'.
    game_component = _has_component(components, GAME_DIR_COMPONENTS)

    # 3. A support subdirectory. Where it sits relative to the game folder is
    #    what distinguishes a redistributable from a game whose stored
    #    executable happens to point into its own redist folder.
    support = _has_component(components, SUPPORT_DIR_COMPONENTS)
    inside_game = (game_component is not None
                   and support is not None
                   and components.index(game_component) < components.index(support))
    if support and not inside_game:
        return Classification(
            UTILITY,
            f"the executable sits in a '{support}' support folder, so it is a "
            f"redistributable or installer rather than a game.",
            "support-directory", state=EXCLUDED)

    tooling = bool(exe_leaf) and bool(TOOLING_EXE.search(exe_leaf)) \
        and not _is_prelauncher(exe_leaf)

    authoritative_launcher = (
        src in AUTHORITATIVE_GAME_SOURCES
        or (lnch in AUTHORITATIVE_GAME_SOURCES and src != "shortcut")
    )

    if game_component:
        warning = ""
        if inside_game or tooling:
            warning = (f"the recorded executable '{exe_leaf}' looks like a "
                       f"redistributable or installer, not the game. Re-scan so "
                       f"TravelReady can find the real one.")
        state = VERIFIED_GAME if authoritative_launcher else PROBABLE_GAME
        return Classification(
            GAME,
            f"installed under a '{game_component}' folder, where games live.",
            "game-directory", warning, state=state)

    if tooling:
        return Classification(
            UTILITY,
            f"'{exe_leaf}' is an installer, updater or redistributable.",
            "tooling-executable", state=EXCLUDED)

    # 4. Only now does a launcher's own directory mean launcher software.
    launcher_component = _has_component(components, LAUNCHER_DIR_COMPONENTS)
    if launcher_component:
        return Classification(
            LAUNCHER,
            f"sits directly in the '{launcher_component}' program folder rather "
            f"than in its games folder.",
            "launcher-directory", state=EXCLUDED)

    # 5. Store apps are filtered by their package identity.
    if app_id:
        from .discovery import xbox_app_is_game

        if not xbox_app_is_game(title, app_id):
            return Classification(
                SYSTEM_COMPONENT,
                f"the Store package '{app_id.split('!')[0]}' is a system or "
                f"utility app, not a game.",
                "store-package", state=EXCLUDED)
        if package_is_game is False:
            return Classification(
                APPLICATION,
                "its Store package has no MicrosoftGame.config and no game files.",
                "no-game-config", state=EXCLUDED)
        return Classification(
            GAME,
            f"verified Store/Xbox game package '{app_id.split('!')[0]}'.",
            "store-game-package", state=VERIFIED_GAME)

    # 6. A launcher's own library (Steam ACF, Epic manifest, GOG, EA,
    #    Ubisoft, Battle.net, Xbox) listing the entry identifies it.
    launcher_key = str(launcher or "").strip().lower()
    if launcher_key in CATALOGUE_LAUNCHERS or (authoritative_launcher and lnch != "other"):
        return Classification(GAME, f"listed in the {launcher_key or src} library of "
                                    f"installed games.", "launcher-library",
                              state=VERIFIED_GAME)

    # 7. Known non-game Windows / productivity / creative suite directories.
    non_game_dir = _has_component(components, NON_GAME_PATH_COMPONENTS)
    if non_game_dir:
        return Classification(
            APPLICATION,
            f"installed under '{non_game_dir}', which hosts system or productivity software.",
            "non-game-directory", state=EXCLUDED)

    if not title:
        return Classification(UNKNOWN, "no name was recorded.", "no-name", state=UNCLASSIFIED)

    # 8. Positive evidence only from here: anything unrecognised is left
    #    unclassified, never called a game.
    if evidence:
        return Classification(GAME, f"its folder contains {evidence}, which "
                                    f"games ship with.", "game-files", state=PROBABLE_GAME)
    return Classification(UNKNOWN,
                          "no sign it is a game: no game files, no games folder.",
                          "unidentified", state=UNCLASSIFIED)


def _is_prelauncher(exe_leaf: str) -> bool:
    """A game whose own start-up binary is called a launcher is still a game.

    ``REDprelauncher.exe`` is how Cyberpunk 2077 starts.
    """
    return bool(re.search(r"(prelaunch|launcher)", exe_leaf, re.IGNORECASE)) and \
        not re.search(r"(unins|setup|install|updater|patch)", exe_leaf, re.IGNORECASE)


class ManualClassificationStore:
    """Persistent user overrides for game/non-game classification."""

    def __init__(self, overrides: Optional[Dict[str, str]] = None,
                 path: Optional[Path] = None) -> None:
        self.overrides: Dict[str, str] = dict(overrides or {})
        self.path = path

    @staticmethod
    def key_for(entry) -> str:
        name = fold(getattr(entry, "name", "") or "")
        launcher = str(getattr(entry, "launcher", "") or "").strip().lower()
        return f"{launcher}::{name}"

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "ManualClassificationStore":
        target = path or data_file("classifications.json")
        if not target.is_file():
            return cls({}, target)
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                clean = {
                    str(k): str(v)
                    for k, v in raw.items()
                    if str(v) in CLASSIFICATION_STATES
                }
                return cls(clean, target)
        except Exception:
            pass
        return cls({}, target)

    def save(self, path: Optional[Path] = None) -> Path:
        target = path or self.path or data_file("classifications.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.overrides, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, target)
        return target

    def get_state(self, entry) -> str:
        return self.overrides.get(self.key_for(entry), "")

    def set_state(self, entry, state: str) -> None:
        if state not in CLASSIFICATION_STATES:
            raise ValueError(f"Invalid classification state: {state}")
        self.overrides[self.key_for(entry)] = state
        self.save()

    def clear_state(self, entry) -> None:
        k = self.key_for(entry)
        if k in self.overrides:
            del self.overrides[k]
            self.save()


def _in_windows_folder(components: Sequence[str]) -> bool:
    """``C:\\Windows\\...`` and the like: a drive, then ``windows``."""
    return (len(components) >= 2 and components[0].endswith(":")
            and len(components[0]) == 2 and components[1] == "windows")


def game_files_evidence(exe_path: str) -> str:
    """Game files next to ``exe_path``, described, or ``""`` if there are none.

    Looks in the executable's folder and up to two folders above it (a game
    is often started from ``bin`` or ``Binaries\\Win64``), never in a shared
    root such as ``Program Files``. Reads directory listings only.
    """
    if not exe_path or "://" in exe_path or exe_path.lower().startswith("shell:"):
        return ""
    drive = ntpath.splitdrive(exe_path)[0]
    if _is_network(drive) and not _answers(drive):
        return ""
    folder = as_path(exe_path).parent
    for _ in range(3):
        parts = path_components(str(folder))
        if len(parts) < 2 or parts[-1] in _SHARED_ROOTS:
            break
        found = _folder_evidence(str(folder))
        if found:
            return found
        folder = folder.parent
    return ""


def _is_network(drive: str) -> bool:
    if drive.startswith(("\\\\", "//")):
        return True
    if os.name != "nt" or not drive:
        return False
    import ctypes

    return ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4     # DRIVE_REMOTE


@lru_cache(maxsize=64)
def _answers(drive: str, seconds: float = 0.3) -> bool:
    """Whether a network drive answers at once. An offline share can hold a
    listing for half a minute, and classification runs on the screens' thread."""
    found = []

    def ask() -> None:
        try:
            os.stat(drive + "\\")
            found.append(True)
        except OSError:
            pass

    worker = threading.Thread(target=ask, daemon=True)
    worker.start()
    worker.join(seconds)
    return bool(found)


@lru_cache(maxsize=2048)
def _folder_evidence(folder: str) -> str:
    """The first game marker in one folder's listing. Cached: folders of
    installed programs do not change while TravelReady runs; a scan clears it."""
    try:
        with os.scandir(folder) as listing:
            for count, item in enumerate(listing):
                if count > 2000:
                    break
                name = item.name.lower()
                if name in GAME_FILES:
                    return f"{GAME_FILES[name]} ({item.name})"
                suffix = os.path.splitext(name)[1]
                if suffix in GAME_ARCHIVES:
                    return f"{GAME_ARCHIVES[suffix]} game data ({item.name})"
                if name == "engine" and item.is_dir() and \
                        os.path.isdir(os.path.join(item.path, "Binaries")):
                    return "Unreal Engine files (Engine\\Binaries)"
    except OSError:
        return ""
    return ""


@lru_cache(maxsize=512)
def package_folder(family: str) -> str:
    """Where an installed Store package lives, from the registry; "" if unknown."""
    name, _, publisher = family.lower().rpartition("_")
    if not name:
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PACKAGES_KEY) as packages:
            for index in range(winreg.QueryInfoKey(packages)[0]):
                full = winreg.EnumKey(packages, index)
                low = full.lower()
                # Name_Version_Arch_Resource_Publisher; resource packs have no program.
                if low.startswith(name + "_") and low.endswith("__" + publisher):
                    with winreg.OpenKey(packages, full) as key:
                        return winreg.QueryValueEx(key, "PackageRootFolder")[0]
    except (ImportError, OSError):
        return ""
    return ""


def package_is_game(app_id: str) -> Optional[bool]:
    """Whether a Store package's own folder says game. ``None``: cannot tell."""
    folder = package_folder(app_id.split("!", 1)[0])
    if not folder:
        return None
    try:
        with os.scandir(folder) as listing:
            names = {item.name.lower() for item in listing}
    except OSError:
        return None
    if not names:
        return None
    return "microsoftgame.config" in names or bool(_folder_evidence(folder))


def clear_evidence_cache() -> None:
    """Forget cached folder listings, so the next classification looks again."""
    _folder_evidence.cache_clear()
    _answers.cache_clear()
    getattr(package_folder, "cache_clear", lambda: None)()


def set_override(entry, value: str,
                 store: Optional[ManualClassificationStore] = None) -> None:
    """Record the user's mark (``""`` lets classification decide again).

    ``category_override`` is the one place a mark is written; anything the
    older store still holds for this entry is dropped so it cannot outrank it.
    """
    entry.category_override = value
    (store or ManualClassificationStore.load()).clear_state(entry)


def classify_entry(entry, manual_store: Optional[ManualClassificationStore] = None) -> Classification:
    """Classify a :class:`~travelready.library.GameEntry`."""
    app_id = ""
    target = getattr(entry, "launch_target", "") or ""
    if target.lower().startswith("shell:appsfolder\\"):
        app_id = target.split("\\", 1)[1]
    launcher = getattr(entry, "launcher", "") or ""
    exe_path = getattr(entry, "exe_path", "") or ""
    override = getattr(entry, "category_override", "") or ""
    manual_state = getattr(entry, "manual_classification", "") or ""
    if not manual_state and manual_store is not None:
        manual_state = manual_store.get_state(entry)
    elif not manual_state and manual_store is None:
        manual_state = ManualClassificationStore.load().get_state(entry)
    evidence = ""
    if not override and launcher.lower() not in CATALOGUE_LAUNCHERS:
        evidence = game_files_evidence(exe_path)
    app_id = app_id or getattr(entry, "app_user_model_id", "") or ""
    packaged = package_is_game(app_id) if app_id and not override else None
    return classify(
        getattr(entry, "name", ""),
        target=target,
        package_is_game=packaged,
        exe_path=exe_path,
        install_dir=getattr(entry, "install_dir", "") or "",
        launcher=launcher,
        app_id=app_id,
        source=getattr(entry, "source", "") or "",
        manual_state=manual_state,
        evidence=evidence,
        override=override,
    )


def split_games(entries: Sequence) -> Tuple[List, List]:
    """``(games, non_games)``, classified."""
    games, others = [], []
    for entry in entries:
        (games if classify_entry(entry).is_game else others).append(entry)
    return games, others


def classification_report(entries: Sequence) -> str:
    """Per-category counts plus every non-game with its reason."""
    rows = [(e, classify_entry(e)) for e in entries]
    counts: dict = {}
    for _, result in rows:
        counts[result.category] = counts.get(result.category, 0) + 1
    lines = ["Scan classification", "=" * 58, ""]
    for category in CATEGORIES:
        if counts.get(category):
            lines.append(f"  {category:<20}{counts[category]:>4}")
    lines += ["", "Excluded from the game count:", "-" * 58]
    for entry, result in sorted(rows, key=lambda r: (r[1].category, name_key(r[0].name))):
        if result.is_game:
            continue
        lines.append(f"  {entry.name[:40]:<42}{result.category}")
        lines.append(f"      {result.reason}")
    if any(not r.is_game for _, r in rows):
        lines += ["", "A game TravelReady did not recognise? Mark it, and it is "
                      "counted from then on:",
                  '  travelready mark "<name>" --as game']
    flagged = [(e, r) for e, r in rows if r.is_game and r.warning]
    if flagged:
        lines += ["", "Games with a problem recorded:", "-" * 58]
        for entry, result in sorted(flagged, key=lambda r: name_key(r[0].name)):
            lines.append(f"  {entry.name[:40]:<42}")
            lines.append(f"      {result.warning}")
    return "\n".join(lines)
