"""textnorm.py — the shared text and path primitives.

Parts of TravelReady compare strings for a living: joining two installs
of one game, and deciding
whether a path is inside a protected directory. Each had its own spelling of
"fold this down to something comparable", and they could drift apart — a pair
that merged under one rule might fail to match under another.

The primitives live here. The *policies* stay where they belong, because they
carry different risk:

* :func:`travelready.library.identity_key` is deliberately conservative — it
  joins two installations of the same game and must never join two games.
"""

from __future__ import annotations

import errno
import os
import re
import time
import unicodedata
import json
import shutil
import threading
from pathlib import PurePath, PurePosixPath, PureWindowsPath

#: Trademark and quotation noise. Removed *before* NFKD, because NFKD
#: decomposes U+2122 into the letters "TM" — which is how
#: ``STAR WARS Jedi: Fallen Order™`` once folded to ``…fallen ordertm``.
NOISE_CHARS = dict.fromkeys(map(ord, "\u2122\u00ae\u00a9'\u2019\u02bc`\u201c\u201d"), None)

#: Separators the launchers disagree about. Xbox install folders cannot contain
#: ``:``, so the same game is ``Clair Obscur- Expedition 33`` on disk and
#: ``Clair Obscur: Expedition 33`` everywhere else.
SEPARATORS = re.compile(r"[\u2013\u2014\-:\u2012\u2015_/|,]+")

#: A run of three or more single letters, as a dotted acronym produces:
#: ``S.T.A.L.K.E.R.`` folds to ``s t a l k e r``, which must become ``stalker``.
LETTER_RUN = re.compile(r"\b(?:[a-z] ){2,}[a-z]\b")

_WINDOWS_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


def strip_noise(text: str) -> str:
    """Remove trademark marks and apostrophes, then fold accents."""
    cleaned = str(text or "").translate(NOISE_CHARS)
    decomposed = unicodedata.normalize("NFKD", cleaned)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def name_key(name: str) -> tuple:
    """Sorts names ignoring case and accents, with numbers as numbers: 2 before 10."""
    parts = re.split(r"(\d+)", strip_noise(name).casefold())
    return tuple((len(p.lstrip("0")), p.lstrip("0")) if i % 2 else p
                 for i, p in enumerate(parts))


def fold(text: str, *, separators: bool = True, letter_runs: bool = True) -> str:
    """Lower-case alphanumerics and single spaces. Digits are always kept."""
    working = strip_noise(text)
    if separators:
        working = SEPARATORS.sub(" ", working)
    working = re.sub(r"[^a-z0-9 ]+", " ", working.lower())
    working = re.sub(r"\s+", " ", working).strip()
    if letter_runs:
        working = LETTER_RUN.sub(lambda m: m.group(0).replace(" ", ""), working)
    return re.sub(r"\s+", " ", working).strip()


def squash(text: str) -> str:
    """Fold, then remove the spaces too — a key, not a phrase."""
    return fold(text).replace(" ", "")


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------

def as_path(value: str) -> PurePath:
    """Parse ``value`` the way Windows would, whatever the host OS is.

    TravelReady runs on Windows but is developed and tested on Linux, where
    ``pathlib.Path`` reads ``C:\\Games\\x.exe`` as one long filename. Every
    path decision goes through here so the tests exercise the logic the device
    will run.
    """
    text = str(value or "")
    if _WINDOWS_PATH.match(text) or "\\" in text:
        return PureWindowsPath(text)
    return PurePosixPath(text)


def norm_dir(path: str) -> str:
    """A directory normalised for prefix comparison: lower-case, one trailing sep."""
    text = str(path or "").strip().replace("/", "\\")
    if not text:
        return ""
    return text.rstrip("\\").lower() + "\\"


def path_components(path: str) -> list:
    """Lower-cased path segments, separator-agnostic."""
    return [p.strip().lower().rstrip("\\")
            for p in str(path or "").replace("/", "\\").split("\\") if p.strip()]


def leaf(path: str) -> str:
    """The final component of a path, separator-agnostic."""
    return os.path.basename(str(path or "").replace("\\", "/"))


# --------------------------------------------------------------------------
# durable writes
# --------------------------------------------------------------------------

def _replace(tmp, target) -> None:
    """``os.replace``, waiting out a virus scanner or a reader that holds the file."""
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            time.sleep(wait)
    os.replace(tmp, target)


def atomic_write(path, text: str, *, encoding: str = "utf-8") -> None:
    """Write ``text`` to ``path`` without ever leaving a truncated file.

    The single implementation. Everything that persists state — the library,
    the history, the source cache, the transaction log — writes through here,
    so the durability guarantee is made in one place and tested once.
    """
    from pathlib import Path

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix == ".json":
        keep_damaged(target)
    # One temporary file per writer: two at once must not share it.
    tmp = target.with_name(f"{target.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding=encoding)
        _replace(tmp, target)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)     # a full disk must not keep the half
        except OSError:
            pass
        raise


def keep_damaged(target) -> None:
    """Before a JSON file is written over: keep a copy if it cannot be read.

    A damaged file reads as empty, so the write would otherwise lose it for good.
    """
    try:
        json.loads(target.read_bytes().decode("utf-8-sig"))
    except OSError:
        pass                    # missing, or another writer has it this instant
    except (ValueError, RecursionError):
        try:
            shutil.copyfile(target, target.with_name(target.name + ".damaged"))
        except OSError:
            pass


def atomic_write_bytes(path, payload: bytes) -> None:
    """Byte-level counterpart of :func:`atomic_write`."""
    from pathlib import Path

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(payload)
    _replace(tmp, target)


# --------------------------------------------------------------------------
# sharing diagnostics
# --------------------------------------------------------------------------

#: Matches a Windows user profile directory, capturing the account name.
# A drive or a network share: \\server\Users\name identifies a person too.
_USER_HOME = re.compile(r"((?:[A-Za-z]:|\\\\[^\\/\r\n]+)\\Users\\)([^\\/:*?\"<>|\r\n]+)",
                        re.IGNORECASE)
_POSIX_HOME = re.compile(r"(/home/)([^/\s:]+)")


def redact_paths(text: str) -> str:
    """Abbreviate home directories so a shared log does not name the account.

    TravelReady holds no credentials, API keys or tokens: it reads a public
    site anonymously and never authenticates, so there is no secret in its log
    to remove. What a log does carry is file paths, and on Windows those
    contain the account name — ``C:\\Users\\name\\...`` identifies a person as
    surely as a name would. Diagnostics are written to be pasted into a bug
    report, so the account name is replaced before the text leaves the
    application.

    The path stays readable and still says where the file was:
    ``C:\\Users\\%USERNAME%\\AppData\\Local\\TravelReady``.
    """
    s = str(text or "")
    if not s:
        return ""

    accounts = set()
    for match in _USER_HOME.finditer(s):
        acc = match.group(2).strip()
        if acc and acc != "%USERNAME%":
            accounts.add(acc)
    for match in _POSIX_HOME.finditer(s):
        acc = match.group(2).strip()
        if acc and acc != "$USER":
            accounts.add(acc)

    for env_var in ("USERNAME", "USER"):
        cur = os.environ.get(env_var, "").strip()
        if cur:
            accounts.add(cur)

    out = _USER_HOME.sub(r"\1%USERNAME%", s)
    out = _POSIX_HOME.sub(r"\1$USER", out)

    for acc in sorted(accounts, key=len, reverse=True):
        if len(acc) >= 2:
            pat = re.compile(rf"(?<=[\\/_\-\.\s'\"]){re.escape(acc)}(?=[\\/_\-\.:\r\n\s'\"]|$)", re.IGNORECASE)
            out = pat.sub("%USERNAME%", out)

    return out


_PATH = re.compile(r"""(?:\b[A-Za-z]:[\\/]|\\\\)[^'"<>|*?:\n]*""")


def plain_error(exc: BaseException) -> str:
    """An error in words for the screen: never a full path, only a file's name."""
    if isinstance(exc, PermissionError):
        return "Windows did not allow that file to be opened or changed."
    if isinstance(exc, FileNotFoundError):
        return "A file or folder that was needed was not found."
    if isinstance(exc, OSError) and (exc.errno == errno.ENOSPC
                                     or getattr(exc, "winerror", None) in (39, 112)):
        return "The disk is full. Free some space and try again."
    if isinstance(exc, OSError) and exc.strerror:
        return _PATH.sub(_file_name, exc.strerror)
    return _PATH.sub(_file_name, str(exc))


def _file_name(match: "re.Match") -> str:
    return PureWindowsPath(match[0]).name or "that folder"
