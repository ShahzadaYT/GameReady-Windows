"""Game identity & edition resolution for multi-source discovery.

Prevents cross-title contamination (e.g. Battlefield 6 vs Battlefield 2042)
by extracting canonical base titles, Steam AppIDs, edition tags, and strict
sequel/installment tokens.
"""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

_STEAM_URL_RE = re.compile(r"steam://rungameid/(\d+)", re.IGNORECASE)
_TRADEMARK_RE = re.compile(r"[™®©]")
_EDITION_RE = re.compile(
    r"\b(game of the year|goty|ultimate|complete|definitive|deluxe|gold|"
    r"director'?s cut|remastered|enhanced|anniversary|special|standard|"
    r"edition|hd|collection)\b",
    re.IGNORECASE,
)
_ROMAN_NUMERALS = {
    "i": "1",
    "ii": "2",
    "iii": "3",
    "iv": "4",
    "v": "5",
    "vi": "6",
    "vii": "7",
    "viii": "8",
    "ix": "9",
    "x": "10",
}
_SUBTITLE_SPLIT_RE = re.compile(r"\s*[:\-–—]\s*")


@dataclass(frozen=True)
class ResolvedGameIdentity:
    """Canonical identity used to query external optimisation sources."""

    raw_title: str
    canonical_title: str
    base_title: str
    edition: str = ""
    steam_appid: str = ""
    launcher: str = ""
    launcher_ids: Dict[str, str] = field(default_factory=dict)
    aliases: Tuple[str, ...] = ()
    sequel_tokens: Tuple[str, ...] = ()


def normalize_game_title(title: str) -> str:
    """Lowercase, strip trademarks and punctuation, collapse whitespace."""
    cleaned = _TRADEMARK_RE.sub("", str(title or ""))
    cleaned = re.sub(r"['’`]", "", cleaned)
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def strip_edition_suffix(title: str) -> Tuple[str, str]:
    """Return ``(base_title, edition_label)`` without losing sequel numbers."""
    raw = _TRADEMARK_RE.sub("", str(title or "")).strip()
    found_editions: List[str] = []

    def _collect(match: re.Match) -> str:
        found_editions.append(match.group(0).strip())
        return " "

    stripped = _EDITION_RE.sub(_collect, raw)
    stripped = re.sub(r"[:\-–—\s]+$", "", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    edition = " ".join(found_editions).strip()
    return (stripped or raw), edition


def extract_sequel_tokens(title: str) -> Tuple[str, ...]:
    """Extract numeric and Roman-numeral installment tokens (e.g. '6', '2042', '2077')."""
    norm = normalize_game_title(title)
    tokens: List[str] = []
    for word in norm.split():
        if word.isdigit():
            tokens.append(word)
        elif word in _ROMAN_NUMERALS and len(word) <= 4:
            # Avoid treating standalone 'i' at start of title unless it's a sequel
            if word != "i":
                tokens.append(_ROMAN_NUMERALS[word])
    return tuple(tokens)


def titles_match_strict(
    query_title: str,
    candidate_title: str,
    *,
    query_appid: str = "",
    candidate_appid: str = "",
) -> bool:
    """Strict title + sequel/AppID guard to prevent mixing different games.

    Examples:
        - "Battlefield 6" vs "Battlefield 2042" -> False
        - "Battlefield 6" vs "Battlefield V" -> False
        - "Cyberpunk 2077" vs "Cyberpunk 2077: Ultimate Edition" -> True
    """
    q_id = str(query_appid or "").strip()
    c_id = str(candidate_appid or "").strip()
    if q_id and c_id:
        return q_id == c_id

    q_base, _ = strip_edition_suffix(query_title)
    c_base, _ = strip_edition_suffix(candidate_title)

    q_seq = extract_sequel_tokens(q_base)
    c_seq = extract_sequel_tokens(c_base)
    if q_seq != c_seq:
        return False

    q_norm = normalize_game_title(q_base)
    c_norm = normalize_game_title(c_base)
    if not q_norm or not c_norm:
        return False
    if q_norm == c_norm:
        return True

    q_words = set(q_norm.split())
    c_words = set(c_norm.split())
    if not q_words or not c_words:
        return False

    # If one is a subtitle expansion (e.g. "Witcher 3" vs "Witcher 3 Wild Hunt"),
    # require all words of the shorter title to appear in the longer title AND
    # overlap ratio >= 0.6.
    shorter, longer = (q_words, c_words) if len(q_words) <= len(c_words) else (c_words, q_words)
    if shorter.issubset(longer) and (len(shorter) / len(longer)) >= 0.6:
        return True
    return False


def _extract_steam_appid(obj) -> str:
    """Extract Steam AppID from an entry, identity, or local manifest."""
    if obj is None:
        return ""
    for attr in ("steam_appid", "appid"):
        val = str(getattr(obj, attr, "") or "").strip()
        if val.isdigit():
            return val

    entries = list(getattr(obj, "installations", None) or [obj])
    for entry in entries:
        target = str(getattr(entry, "launch_target", "") or "")
        m = _STEAM_URL_RE.search(target)
        if m:
            return m.group(1)
        for base_attr in ("install_dir", "working_dir", "exe_path"):
            base = str(getattr(entry, base_attr, "") or "").strip()
            if not base:
                continue
            p = Path(base)
            if base_attr == "exe_path":
                p = p.parent
            appid_file = p / "steam_appid.txt"
            try:
                if appid_file.is_file():
                    raw = appid_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if raw.isdigit():
                        return raw
            except OSError:
                pass
    return ""


def _lookup_steam_appid_online(
    title: str,
    fetcher: Optional[Callable[[str, float], Optional[dict]]] = None,
    timeout: float = 4.0,
    exact: bool = False,
) -> Tuple[str, str]:
    """Query Steam Store Search for an exact AppID when none is known locally.

    ``exact`` accepts only the same title, ignoring case, punctuation and trademarks.
    """
    if not title:
        return "", ""
    encoded = urllib.parse.quote_plus(title)
    url = f"https://store.steampowered.com/api/storesearch/?term={encoded}&l=english&cc=US"
    try:
        if fetcher is not None:
            data = fetcher(url, timeout)
        else:
            req = urllib.request.Request(url, headers={"User-Agent": "TravelReady/0.6"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return "", ""

    if not isinstance(data, dict):
        return "", ""
    for item in data.get("items") or []:
        cand_name = str(item.get("name") or "")
        cand_id = str(item.get("id") or "")
        same = (normalize_game_title(title).replace(" ", "")
                == normalize_game_title(cand_name).replace(" ", ""))
        if cand_id.isdigit() and (same if exact else titles_match_strict(title, cand_name)):
            return cand_id, cand_name
    return "", ""


def resolve_game_identity(
    game_obj,
    *,
    online_steam_lookup: bool = False,
    fetcher: Optional[Callable[[str, float], Optional[dict]]] = None,
) -> ResolvedGameIdentity:
    """Resolve a ``GameIdentity`` or ``GameEntry`` into a canonical search identity."""
    if isinstance(game_obj, str):
        raw_title = game_obj.strip()
        launcher = ""
    else:
        raw_title = str(
            getattr(game_obj, "name", "")
            or getattr(game_obj, "title", "")
            or ""
        ).strip()
        launcher = str(getattr(game_obj, "launcher", "") or "").strip().lower()

    steam_appid = _extract_steam_appid(None if isinstance(game_obj, str) else game_obj)
    base_title, edition = strip_edition_suffix(raw_title)

    canonical_title = base_title or raw_title
    if not steam_appid and online_steam_lookup and canonical_title:
        found_id, found_name = _lookup_steam_appid_online(canonical_title, fetcher=fetcher)
        if found_id:
            steam_appid = found_id
            if found_name:
                canonical_title = found_name

    aliases: List[str] = []
    for candidate in (raw_title, base_title, canonical_title):
        if candidate and candidate not in aliases:
            aliases.append(candidate)
    if ":" in base_title:
        head = _SUBTITLE_SPLIT_RE.split(base_title, maxsplit=1)[0].strip()
        if head and len(head) >= 4 and head not in aliases:
            aliases.append(head)

    launcher_ids: Dict[str, str] = {}
    if steam_appid:
        launcher_ids["steam"] = steam_appid

    return ResolvedGameIdentity(
        raw_title=raw_title,
        canonical_title=canonical_title,
        base_title=base_title,
        edition=edition,
        steam_appid=steam_appid,
        launcher=launcher,
        launcher_ids=launcher_ids,
        aliases=tuple(aliases),
        sequel_tokens=extract_sequel_tokens(base_title),
    )
