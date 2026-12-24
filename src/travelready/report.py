"""The problem report: one zip of redacted text the user can read before saving.

Nothing is sent. The library, the preferences, backups and games' settings
files are not included.
"""
from __future__ import annotations

import ctypes
import os
import platform
import re
import textwrap
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Sequence

from . import __version__, doctor, environment, prepare_run
from .apppaths import data_file

#: The end of each log is what a report is about.
LOG_LINES = 1000

_EMAIL = re.compile(r"[^\s'\"<>()\[\]=:,;\\/]+@[\w-]+(?:\.[\w-]+)+")
_IDS = (
    (re.compile(r"\bS-1-(?:\d+-){1,14}\d+\b"), "<account id>"),            # Windows SID
    (re.compile(r"\[U:1:\d+\]|\bSTEAM_\d:\d:\d+\b"), "<account id>"),
    (re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b"), "<id>"),
    (re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"), "<hardware address>"),
    (re.compile(r"\d{12,}"), "<number>"),                    # SteamID64 and the like
)
# "label: value", "label=value", Steam's own '"label"<tab>"value"' and JSON.
# Names and serial numbers can hold spaces: the whole value goes, to a comma or line end.
_WHOLE = (r"serial(?:[ _-]?(?:number|no))?|account(?:[ _-]?(?:name|id))?|persona(?:[ _-]?name)?"
          r"|gamertag|computer(?:[ _-]?name)?|user[ _-]?name|auto[ _-]?login[ _-]?user")
_WORD = r"user(?:[ _-]?id)?|owner|login"
_QUOTED = r"\"[^\"\r\n]*\"|'[^'\r\n]*'"
_LABELLED = tuple(re.compile(
    rf"(?i)\b((?:{labels})(?:[\"']?[ \t]*[:=][ \t]*|[\"']?[ \t]+(?=[\"'])))"
    rf"(?![\"']?<)(?:{_QUOTED}|{rest})") for labels, rest in
    ((_WHOLE, r"[^\r\n,;]+"), (_WORD, r"[^\s,;]+")))
# A drive or network path. It runs to the end of the line or a quote: names have spaces.
_PATH = re.compile(r"(?:(?<![A-Za-z])[A-Za-z]:[\\/]+|\\\\(?=[\w?.]))[^'\"<>|*?:\r\n]*")
_FILE = re.compile(r"(?i)^(.*?\.(?:exe|dll|ini|json|log|txt|xml|cfg|lnk|py|pyc|acf|vdf))\b(.*)$")
_NOT_NAMES = {"", "users", "public", "default", "workgroup", "user", "all users"}


def _display_name() -> str:
    """The account's full name, as Windows shows it at sign-in."""
    try:
        size = ctypes.c_ulong(256)
        buffer = ctypes.create_unicode_buffer(size.value)
        if ctypes.windll.secur32.GetUserNameExW(3, buffer, ctypes.byref(size)):
            return buffer.value
    except (AttributeError, OSError):
        pass
    return ""


def _steam_login() -> str:
    """The account Steam signs in by itself. Read only to remove it from a report."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return str(winreg.QueryValueEx(key, "AutoLoginUser")[0])
    except (ImportError, OSError):
        return ""


def identifiers() -> List[str]:
    """This PC's names for itself and its user, longest first."""
    found = [os.environ.get(key, "") for key in
             ("USERNAME", "USER", "COMPUTERNAME", "USERDOMAIN", "USERDNSDOMAIN")]
    for key in ("USERPROFILE", "OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        leaf = re.split(r"[\\/]", os.environ.get(key, "").rstrip("\\/"))[-1]
        if key == "USERPROFILE":
            found.append(leaf)
        elif " - " in leaf:                 # "OneDrive - Company"
            found.append(leaf.split(" - ", 1)[1])
    full = _display_name()
    found += [platform.node(), _steam_login(), full, *full.split()]
    return sorted({n.strip() for n in found
                   if len(n.strip()) >= 2 and n.strip().lower() not in _NOT_NAMES},
                  key=len, reverse=True)


def _short_path(match: "re.Match") -> str:
    """A file keeps its name, which says what broke; folders are dropped."""
    parts = [p for p in re.split(r"[\\/]+", match[0]) if p]
    file = _FILE.match(parts[-1]) if parts else None
    return f"<path>\\{file[1]}{file[2]}" if file else "<path>"


def redact(text: str, names: Sequence[str] = ()) -> str:
    """``text`` without anything that says who or which PC it came from."""
    names = list(names) or identifiers()
    # Accounts named by a path are removed everywhere else they are written too.
    names += [n for n in re.findall(r"(?i)\\+Users\\+([^\\/'\"\r\n:]+)", text)
              if len(n) >= 2 and n.lower() not in _NOT_NAMES and not n.startswith("<")]
    text = _EMAIL.sub("<e-mail>", text)
    for pattern, with_ in _IDS:
        text = pattern.sub(with_, text)
    for pattern in _LABELLED:
        text = pattern.sub(r"\1<removed>", text)
    text = _PATH.sub(_short_path, text)
    for name in sorted(set(names), key=len, reverse=True):
        pattern = re.escape(name)
        if name.isascii():                  # whole words: "Al" must not eat "Also"
            pattern = rf"(?<![A-Za-z0-9]){pattern}(?![A-Za-z0-9])"
        text = re.sub(pattern, "<name>", text, flags=re.IGNORECASE)
    return text


def _log(name: str) -> str:
    try:
        with open(data_file(name), "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 400_000))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-LOG_LINES:])


def _last_run(identities) -> str:
    run = prepare_run.load_run()
    if run is None:
        return "No run has been recorded."
    names = {i.key: i.canonical_title for i in identities}
    lines = [f"Started at {run.started_at}. Status: {run.status}.",
             prepare_run.render_run_report(run, identities)]
    if run.skipped:
        lines += ["", "Skipped:"]
        lines += [f"  {names.get(k, k)}: {why}" for k, why in run.skipped.items()]
    return "\n".join(lines)


def build(device: str, identities) -> Dict[str, str]:
    """``file name -> text``: exactly what :func:`save` puts in the zip."""
    parts = {
        "about.txt": "\n".join((
            f"TravelReady {__version__}",
            f"Made {datetime.now():%Y-%m-%d %H:%M}",
            f"Windows {environment.windows_build() or platform.release()}",
            f"Device: {device}")),
    }
    for name, make in (("diagnostics.txt", lambda: doctor.run_doctor().describe()),
                       ("last-run.txt", lambda: _last_run(identities))):
        try:
            parts[name] = make()
        except Exception as exc:        # the report is for when something is broken
            parts[name] = f"This could not be collected: {type(exc).__name__}: {exc}"
    for name in ("launch.log", "error.log"):
        text = _log(name)
        if text:
            parts[name] = text
    names = identifiers()
    return {name: redact(text, names) for name, text in parts.items()}


def lines_of(text: str, width: int = 90) -> List[str]:
    """``text`` cut to lines a list can show whole."""
    return [piece for line in text.splitlines()
            for piece in (textwrap.wrap(line, width, replace_whitespace=False,
                                        drop_whitespace=False) or [""])]


def save(files: Dict[str, str], folder: str) -> Path:
    """Write the zip into ``folder``; an earlier report is never replaced."""
    stamp = datetime.now().strftime("%Y-%m-%d %H%M")
    path = Path(folder) / f"TravelReady problem report {stamp}.zip"
    number = 2
    while path.exists():
        path = Path(folder) / f"TravelReady problem report {stamp} ({number}).zip"
        number += 1
    partial = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, text in files.items():
                archive.writestr(name, text.encode("utf-8", "replace"))
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    return path
