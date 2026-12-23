"""configio.py — reading and minimally editing game configuration files.

Game configuration files belong to the user. They carry comments, deliberate
ordering, duplicate keys with meaning, unknown sections written by mods, and a
specific encoding and line ending. Parsing such a file into a dictionary and
writing it back out destroys all of that, so this module never does.

Instead the file is held as a list of lines and an edit replaces **only the
value portion of the one line that holds the key**. Everything else — every
byte of every other line, the BOM, the newline style, the trailing newline —
is preserved exactly.

If a file cannot be parsed with confidence, :class:`IniDocument` reports that
and no edit is offered. Refusing to change a file is always available; guessing
is not.
"""

from __future__ import annotations

import io
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape as _xml_escape

#: ``key = value``, keeping the exact surrounding whitespace, and any inline
#: trailing comment, so replacing a value rewrites nothing but the value. An
#: inline comment is only recognised after whitespace, which is the usual INI
#: convention and avoids truncating values that legitimately contain ``;``.
_KV = re.compile(r"^(?P<indent>\s*)(?P<key>[^=:;#\[\]\s][^=:]*?)(?P<sep>\s*[=:]\s*)"
                 r"(?P<value>.*?)(?P<comment>\s+[;#].*?)?(?P<trail>\s*)$")
_SECTION = re.compile(r"^\s*\[(?P<name>[^\]]*)\]\s*$")
_COMMENT = re.compile(r"^\s*[;#]")


class ConfigError(Exception):
    """Raised when a configuration file cannot be handled safely."""


@dataclass(frozen=True)
class Entry:
    """One ``key = value`` occurrence, located by line number."""

    section: str
    key: str
    value: str
    line_no: int

    @property
    def location(self) -> str:
        return f"[{self.section}] {self.key}" if self.section else self.key


def detect_newline(text: str) -> str:
    """The dominant newline style, so it can be reproduced exactly."""
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    if crlf >= lf and crlf >= cr and crlf:
        return "\r\n"
    if cr > lf:
        return "\r"
    return "\n"


def read_text_preserving(path: str) -> Tuple[str, str, str]:
    """Read a config file, returning ``(text, encoding, newline)``.

    Tries UTF-8 with and without BOM, then UTF-16, then latin-1 as a
    last resort that cannot fail. The encoding is returned so the same one is
    used when writing back.
    """
    with open(path, "rb") as fh:
        raw = fh.read()
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        # 'utf-8-sig' decodes files with *and* without a BOM, but encoding with
        # it always *adds* one. Report plain utf-8 unless a BOM was really
        # there, so writing back cannot introduce a byte the game never wrote.
        if encoding == "utf-8-sig" and not raw.startswith(b"\xef\xbb\xbf"):
            encoding = "utf-8"
        return text, encoding, detect_newline(text)
    raise ConfigError(f"Could not decode {path} with any supported encoding.")


class IniDocument:
    """An INI-style file held as lines, edited in place, never rewritten.

    ``parse_ok`` is False when the file does not look like INI at all; callers
    must not attempt edits in that case.
    """

    def __init__(self, text: str, encoding: str = "utf-8", newline: str = "\n",
                 path: str = "") -> None:
        self.path = path
        self.encoding = encoding
        self.newline = newline
        self.had_bom = encoding == "utf-8-sig"
        self.ends_with_newline = text.endswith(("\n", "\r"))
        # splitlines() loses the newline style, which is why it is kept above.
        self._lines: List[str] = text.splitlines()
        self._entries: List[Entry] = []
        self.parse_ok = True
        self.parse_note = ""
        self._parse()

    # -- parsing -----------------------------------------------------------

    def _parse(self) -> None:
        section = ""
        kv_lines = 0
        for index, line in enumerate(self._lines):
            if _COMMENT.match(line) or not line.strip():
                continue
            m = _SECTION.match(line)
            if m:
                section = m.group("name").strip()
                continue
            m = _KV.match(line)
            if m:
                kv_lines += 1
                self._entries.append(Entry(section, m.group("key").strip(),
                                           m.group("value"), index))
        content_lines = [l for l in self._lines
                         if l.strip() and not _COMMENT.match(l)]
        if content_lines and kv_lines == 0:
            self.parse_ok = False
            self.parse_note = "No 'key = value' lines were found; this may not be an INI file."
        elif content_lines and kv_lines / len(content_lines) < 0.5:
            self.parse_ok = False
            self.parse_note = ("Fewer than half the content lines look like INI "
                               "settings; the format is not understood well enough to edit.")

    # -- reading -----------------------------------------------------------

    @property
    def entries(self) -> List[Entry]:
        return list(self._entries)

    def sections(self) -> List[str]:
        seen, out = set(), []
        for e in self._entries:
            if e.section not in seen:
                seen.add(e.section)
                out.append(e.section)
        return out

    def find(self, key: str, section: Optional[str] = None) -> List[Entry]:
        """Every occurrence of ``key``. Duplicates are reported, never collapsed."""
        k = key.strip().lower()
        return [e for e in self._entries
                if e.key.strip().lower() == k
                and (section is None or e.section.strip().lower() == section.strip().lower())]

    def get(self, key: str, section: Optional[str] = None) -> Optional[str]:
        """The effective value of ``key`` — the last occurrence, as INI readers do."""
        hits = self.find(key, section)
        return hits[-1].value.strip() if hits else None

    # -- editing -----------------------------------------------------------

    def set_value(self, key: str, value: str, section: Optional[str] = None) -> Entry:
        """Replace the value of an existing key, touching nothing else.

        Only an existing key is edited. Creating keys or sections is not
        supported: a setting the game does not already write is one whose
        semantics and placement TravelReady cannot be sure of.

        When a key occurs more than once, the last occurrence is edited — the
        one an INI reader would use — and the others are left untouched so the
        file's duplicate-key behaviour is unchanged.
        """
        if not self.parse_ok:
            raise ConfigError(f"Refusing to edit {self.path}: {self.parse_note}")
        hits = self.find(key, section)
        if not hits:
            raise ConfigError(
                f"Key '{key}' does not exist in {self.path or 'this file'}. "
                f"TravelReady only changes settings the game already writes.")
        target = hits[-1]
        line = self._lines[target.line_no]
        m = _KV.match(line)
        if not m:                                   # cannot happen, but fail closed
            raise ConfigError(f"Line {target.line_no + 1} could not be re-parsed; no edit made.")
        rebuilt = (m.group("indent") + m.group("key") + m.group("sep")
                   + str(value) + (m.group("comment") or "") + m.group("trail"))
        self._lines[target.line_no] = rebuilt
        updated = Entry(target.section, target.key, str(value), target.line_no)
        self._entries = [updated if e is target else e for e in self._entries]
        return updated

    # -- serialising -------------------------------------------------------

    def to_text(self) -> str:
        """Reassemble the file with its original newline style and trailing newline."""
        text = self.newline.join(self._lines)
        if self.ends_with_newline:
            text += self.newline
        return text

    def to_bytes(self) -> bytes:
        encoding = self.encoding
        return self.to_text().encode(encoding)

    # -- construction ------------------------------------------------------

    @classmethod
    def load(cls, path: str) -> "IniDocument":
        text, encoding, newline = read_text_preserving(path)
        return cls(text, encoding, newline, path)


class JsonDocument:
    """A JSON config edited with the same minimal-change discipline.

    Only an existing scalar at an existing path is replaced, and the file is
    re-serialised with its original indentation where that can be detected.
    """

    def __init__(self, text: str, encoding: str = "utf-8", newline: str = "\n",
                 path: str = "") -> None:
        self.path = path
        self.encoding = encoding
        self.newline = newline
        self.ends_with_newline = text.endswith(("\n", "\r"))
        self.parse_ok = True
        self.parse_note = ""
        self.indent = 2
        m = re.search(r"\{\s*\r?\n(\s+)\S", text)
        if m:
            self.indent = len(m.group(1).expandtabs(4))
        try:
            self.data = json.loads(text)
        except ValueError as exc:
            self.data = None
            self.parse_ok = False
            self.parse_note = f"File is not valid JSON ({exc})."

    def get(self, dotted_key: str, section: Optional[str] = None):
        full_key = f"{section}.{dotted_key}" if section and "." not in str(dotted_key) else str(dotted_key)
        node = self.data
        for part in full_key.split("."):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def set_value(self, dotted_key: str, value, section: Optional[str] = None) -> None:
        if not self.parse_ok:
            raise ConfigError(f"Refusing to edit {self.path}: {self.parse_note}")
        full_key = f"{section}.{dotted_key}" if section and "." not in str(dotted_key) else str(dotted_key)
        parts = full_key.split(".")
        node = self.data
        for part in parts[:-1]:
            if not isinstance(node, dict) or part not in node:
                raise ConfigError(f"Key path '{full_key}' does not exist in {self.path}.")
            node = node[part]
        if not isinstance(node, dict) or parts[-1] not in node:
            raise ConfigError(f"Key '{full_key}' does not exist in {self.path}. "
                              f"TravelReady only changes settings the game already writes.")
        existing = node[parts[-1]]
        if isinstance(existing, (dict, list)):
            raise ConfigError(f"'{full_key}' is a structure, not a single value; not edited.")
        node[parts[-1]] = _coerce_like(existing, value)

    def to_text(self) -> str:
        text = json.dumps(self.data, indent=self.indent, ensure_ascii=False)
        if self.newline != "\n":
            text = text.replace("\n", self.newline)
        return text + (self.newline if self.ends_with_newline else "")

    def to_bytes(self) -> bytes:
        return self.to_text().encode(self.encoding)

    @classmethod
    def load(cls, path: str) -> "JsonDocument":
        text, encoding, newline = read_text_preserving(path)
        return cls(text, encoding, newline, path)


def _coerce_like(existing, value):
    """Keep the JSON type the game already used for this key."""
    if isinstance(existing, bool):
        return str(value).strip().lower() in ("1", "true", "yes", "on")
    if isinstance(existing, int) and not isinstance(existing, bool):
        try:
            return int(str(value).strip())
        except ValueError:
            return existing
    if isinstance(existing, float):
        try:
            return float(str(value).strip())
        except ValueError:
            return existing
    return str(value)


# --------------------------------------------------------------------------
# XML Document (secure validation + byte/span-preserving replacement)
# --------------------------------------------------------------------------

_XML_FORBIDDEN_DECL = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XML_TOKEN = re.compile(
    r"(?P<comment><!--.*?-->)"
    r"|(?P<cdata><!\[CDATA\[.*?\]\]>)"
    r"|(?P<pi><\?.*?\?>)"
    r"|(?P<tag></?(?P<name>[A-Za-z_][\w:.-]*)(?P<attrs>(?:\s+[A-Za-z_][\w:.-]*\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*(?P<selfclose>/?)>)",
    re.DOTALL,
)
_XML_ATTR = re.compile(r"([A-Za-z_][\w:.-]*)\s*=\s*(\"([^\"]*)\"|'([^']*)')")


@dataclass(frozen=True)
class _XmlMatch:
    path: str
    value: str
    span: Tuple[int, int]  # exact [start, end) in raw text to replace


class XmlDocument:
    """XML config validated with ElementTree and edited by surgical span replacement.

    Never uses ``ElementTree.tostring()`` for output: comments, XML
    declarations, whitespace, BOM, encoding, and newlines are preserved byte-for-byte.
    Rejects ``<!DOCTYPE`` and ``<!ENTITY`` declarations and ambiguous selectors.
    """

    def __init__(self, text: str, encoding: str = "utf-8", newline: str = "\n",
                 path: str = "") -> None:
        self.path = path
        self.encoding = encoding
        self.newline = newline
        self.had_bom = encoding == "utf-8-sig"
        self.ends_with_newline = text.endswith(("\n", "\r"))
        self._text = text
        self.parse_ok = True
        self.parse_note = ""
        self._matches: List[_XmlMatch] = []
        self._parse()

    def _parse(self) -> None:
        if _XML_FORBIDDEN_DECL.search(self._text):
            self.parse_ok = False
            self.parse_note = "DOCTYPE and ENTITY declarations are rejected for XML safety."
            return
        try:
            ET.fromstring(self._text.lstrip("\ufeff"))
        except ET.ParseError as exc:
            self.parse_ok = False
            self.parse_note = f"File is not valid XML ({exc})."
            return

        # Index element text and attribute spans while skipping comments/CDATA/PIs
        stack: List[Tuple[str, Optional[int]]] = []  # (tag_name, open_tag_end_pos)
        matches: List[_XmlMatch] = []
        for m in _XML_TOKEN.finditer(self._text):
            if m.group("comment") or m.group("cdata") or m.group("pi"):
                continue
            raw_tag = m.group("tag")
            name = m.group("name")
            if raw_tag.startswith("</"):
                if stack and stack[-1][0] == name:
                    _, content_start = stack.pop()
                    if content_start is not None:
                        inner = self._text[content_start:m.start()]
                        if "<" not in inner:
                            cur_path = "/".join(t for t, _ in stack + [(name, None)])
                            matches.append(_XmlMatch(cur_path, inner.strip(), (content_start, m.start())))
                continue

            cur_path = "/".join([t for t, _ in stack] + [name])
            attrs_str = m.group("attrs") or ""
            attrs_base = m.start("attrs")
            for am in _XML_ATTR.finditer(attrs_str):
                attr_name = am.group(1)
                val_group = 3 if am.group(3) is not None else 4
                val_str = am.group(val_group)
                val_start = attrs_base + am.start(val_group)
                val_end = attrs_base + am.end(val_group)
                matches.append(_XmlMatch(f"{cur_path}/@{attr_name}", val_str, (val_start, val_end)))

            if not m.group("selfclose"):
                stack.append((name, m.end()))

        self._matches = matches

    def _find_matches(self, selector: str, section: Optional[str] = None) -> List[_XmlMatch]:
        full = f"{section}/{selector}" if section and not selector.startswith(f"{section}/") else selector
        full_norm = full.strip().lstrip("/")
        # Exact path match first, or suffix match after root tag (e.g. "video/VSync/@value" in <Settings><video><VSync value="1"/></video></Settings>)
        exact = [m for m in self._matches if m.path.lower() == full_norm.lower()]
        if exact:
            return exact
        return [m for m in self._matches if m.path.lower().endswith(f"/{full_norm.lower()}")]

    def get(self, key: str, section: Optional[str] = None) -> Optional[str]:
        if not self.parse_ok:
            return None
        hits = self._find_matches(key, section)
        if len(hits) != 1:
            return None
        return hits[0].value

    def set_value(self, key: str, value: str, section: Optional[str] = None) -> None:
        if not self.parse_ok:
            raise ConfigError(f"Refusing to edit {self.path}: {self.parse_note}")
        hits = self._find_matches(key, section)
        if not hits:
            raise ConfigError(f"XML selector '{key}' does not exist in {self.path or 'this file'}.")
        if len(hits) > 1:
            raise ConfigError(f"XML selector '{key}' is ambiguous ({len(hits)} matches) in {self.path or 'this file'}.")
        target = hits[0]
        escaped = _xml_escape(str(value), {'"': "&quot;"}) if "/@" in target.path else _xml_escape(str(value))
        start, end = target.span
        self._text = self._text[:start] + escaped + self._text[end:]
        self._parse()

    def to_text(self) -> str:
        return self._text

    def to_bytes(self) -> bytes:
        return self._text.encode(self.encoding)

    @classmethod
    def load(cls, path: str) -> "XmlDocument":
        text, encoding, newline = read_text_preserving(path)
        return cls(text, encoding, newline, path)


# --------------------------------------------------------------------------
# Valve KeyValues Document (strict grammar, token-aware directive check)
# --------------------------------------------------------------------------

_KV_DIRECTIVES = frozenset({
    "bind", "bind_osx", "unbind", "unbindall", "alias", "exec", "execifexists",
    "con_logfile", "sv_cheats", "wait", "cmd",
})


@dataclass(frozen=True)
class _KVToken:
    kind: str  # "STRING" | "IDENT" | "LBRACE" | "RBRACE" | "CONDITIONAL"
    value: str
    start: int
    end: int
    inner_start: int = 0
    inner_end: int = 0


@dataclass(frozen=True)
class _KVEntry:
    path: str
    key: str
    value: str
    value_span: Tuple[int, int]  # inner span inside quotes (or full ident span)
    conditional: str = ""


def _tokenize_keyvalues(text: str) -> Tuple[List[_KVToken], Optional[str]]:
    tokens: List[_KVToken] = []
    n = len(text)
    i = 0
    if text.startswith("\ufeff"):
        i = 1
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "{":
            tokens.append(_KVToken("LBRACE", "{", i, i + 1))
            i += 1
            continue
        if ch == "}":
            tokens.append(_KVToken("RBRACE", "}", i, i + 1))
            i += 1
            continue
        if ch == "[":
            end_br = text.find("]", i + 1)
            if end_br == -1:
                return [], "Unterminated conditional '[...]' in KeyValues file."
            tokens.append(_KVToken("CONDITIONAL", text[i:end_br + 1], i, end_br + 1))
            i = end_br + 1
            continue
        if ch == '"':
            start = i
            i += 1
            chars: List[str] = []
            inner_start = i
            closed = False
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n and text[i + 1] in ('"', "\\", "n", "t"):
                    esc = text[i + 1]
                    chars.append('"' if esc == '"' else "\\" if esc == "\\" else "\n" if esc == "n" else "\t")
                    i += 2
                    continue
                if c == '"':
                    inner_end = i
                    i += 1
                    closed = True
                    tokens.append(_KVToken("STRING", "".join(chars), start, i, inner_start, inner_end))
                    break
                chars.append(c)
                i += 1
            if not closed:
                return [], "Unterminated quoted string in KeyValues file."
            continue
        if ch.isalnum() or ch in "._-+":
            start = i
            while i < n and (text[i].isalnum() or text[i] in "._-+"):
                i += 1
            word = text[start:i]
            tokens.append(_KVToken("IDENT", word, start, i, start, i))
            continue
        return [], f"Unexpected character '{ch}' at offset {i} in KeyValues file."
    return tokens, None


class KeyValueDocument:
    """Line/span-preserving Valve KeyValues / Source video config editor."""

    def __init__(self, text: str, encoding: str = "utf-8", newline: str = "\n",
                 path: str = "") -> None:
        self.path = path
        self.encoding = encoding
        self.newline = newline
        self.had_bom = encoding == "utf-8-sig"
        self.ends_with_newline = text.endswith(("\n", "\r"))
        self._text = text
        self.parse_ok = True
        self.parse_note = ""
        self.has_executable_directives = False
        self._entries: List[_KVEntry] = []
        self._parse()

    def _parse(self) -> None:
        tokens, err = _tokenize_keyvalues(self._text)
        if err:
            self.parse_ok = False
            self.parse_note = err
            return

        # Token-aware directive check: only unquoted IDENT tokens outside comments/strings
        for tok in tokens:
            if tok.kind == "IDENT" and tok.value.lower() in _KV_DIRECTIVES:
                self.parse_ok = False
                self.has_executable_directives = True
                self.parse_note = f"Executable directive '{tok.value}' is not permitted in editable config files."
                return

        if not tokens:
            self.parse_ok = False
            self.parse_note = "Empty KeyValues file."
            return

        entries: List[_KVEntry] = []
        stack: List[str] = []
        i = 0
        n = len(tokens)
        while i < n:
            tok = tokens[i]
            if tok.kind == "RBRACE":
                if not stack:
                    self.parse_ok = False
                    self.parse_note = "Unmatched '}' in KeyValues file."
                    return
                stack.pop()
                i += 1
                continue
            if tok.kind not in ("STRING", "IDENT"):
                self.parse_ok = False
                self.parse_note = f"Unexpected token '{tok.value}' in KeyValues file."
                return
            if i + 1 >= n:
                self.parse_ok = False
                self.parse_note = f"Dangling key '{tok.value}' at end of KeyValues file."
                return
            nxt = tokens[i + 1]
            if nxt.kind == "CONDITIONAL":
                if i + 2 >= n:
                    self.parse_ok = False
                    self.parse_note = "Dangling conditional in KeyValues file."
                    return
                cond = nxt.value
                val_tok = tokens[i + 2]
                step = 3
            else:
                cond = ""
                val_tok = nxt
                step = 2

            if val_tok.kind == "LBRACE":
                stack.append(tok.value)
                i += step
                continue
            if val_tok.kind in ("STRING", "IDENT"):
                # Optional trailing conditional after value
                if i + step < n and tokens[i + step].kind == "CONDITIONAL":
                    cond = tokens[i + step].value
                    step += 1
                full_path = ".".join(stack + [tok.value]) if stack else tok.value
                entries.append(_KVEntry(
                    path=full_path,
                    key=tok.value,
                    value=val_tok.value,
                    value_span=(val_tok.inner_start, val_tok.inner_end),
                    conditional=cond,
                ))
                i += step
                continue
            self.parse_ok = False
            self.parse_note = f"Unexpected value token '{val_tok.value}' after key '{tok.value}'."
            return

        if stack:
            self.parse_ok = False
            self.parse_note = "Unclosed '{' block in KeyValues file."
            return
        if not entries:
            self.parse_ok = False
            self.parse_note = "No KeyValues entries found."
            return
        self._entries = entries

    def _find(self, key: str, section: Optional[str] = None) -> List[_KVEntry]:
        target_path = f"{section}.{key}" if section and not key.startswith(f"{section}.") else key
        t_low = target_path.strip().lower()
        k_low = key.strip().lower()
        exact = [e for e in self._entries if e.path.lower() == t_low]
        if exact:
            return exact
        if not section:
            return [e for e in self._entries if e.key.lower() == k_low]
        return []

    def get(self, key: str, section: Optional[str] = None) -> Optional[str]:
        if not self.parse_ok:
            return None
        hits = self._find(key, section)
        if len(hits) != 1 or hits[0].conditional:
            return None
        return hits[0].value

    def set_value(self, key: str, value: str, section: Optional[str] = None) -> None:
        if not self.parse_ok:
            raise ConfigError(f"Refusing to edit {self.path}: {self.parse_note}")
        hits = self._find(key, section)
        if not hits:
            raise ConfigError(f"Key '{key}' does not exist in {self.path or 'this file'}.")
        if len(hits) > 1:
            raise ConfigError(f"Key '{key}' is duplicated/ambiguous ({len(hits)} occurrences) in {self.path or 'this file'}.")
        target = hits[0]
        if target.conditional:
            raise ConfigError(f"Key '{key}' has conditional '{target.conditional}' and cannot be edited safely.")
        escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
        start, end = target.value_span
        self._text = self._text[:start] + escaped + self._text[end:]
        self._parse()

    def to_text(self) -> str:
        return self._text

    def to_bytes(self) -> bytes:
        return self._text.encode(self.encoding)

    @classmethod
    def load(cls, path: str) -> "KeyValueDocument":
        text, encoding, newline = read_text_preserving(path)
        return cls(text, encoding, newline, path)


# --------------------------------------------------------------------------
# Content-aware format detection & loading
# --------------------------------------------------------------------------

def detect_content_format(text: str, *, suffix: str = "") -> Tuple[List[str], str]:
    """Structurally detect which config formats parse ``text`` cleanly.

    Returns ``(matching_formats, diagnostic_note)``. Never guesses from the
    first character alone (JSON and KeyValues can both begin with ``{``).
    """
    matches: List[str] = []
    notes: List[str] = []

    stripped = text.lstrip("\ufeff \t\r\n")
    # 1. JSON structural check
    try:
        parsed_json = json.loads(text)
        if isinstance(parsed_json, (dict, list)):
            matches.append("json")
    except ValueError:
        pass

    # 2. XML structural check
    if stripped.startswith("<"):
        if _XML_FORBIDDEN_DECL.search(text):
            notes.append("XML rejected: DOCTYPE/ENTITY declarations are forbidden.")
        else:
            try:
                ET.fromstring(text.lstrip("\ufeff"))
                matches.append("xml")
            except ET.ParseError:
                pass

    # 3. KeyValues structural check (only if not JSON, or separately tested for ambiguity)
    kv_doc = KeyValueDocument(text)
    if kv_doc.parse_ok:
        matches.append("keyvalues")
    elif kv_doc.has_executable_directives:
        notes.append(kv_doc.parse_note)

    # 4. INI structural check (requires explicit '=' or ':' KV syntax, not XML/JSON)
    if "json" not in matches and "xml" not in matches:
        ini_doc = IniDocument(text)
        if ini_doc.parse_ok and ini_doc.entries:
            matches.append("ini")

    return matches, "; ".join(notes)


_SUFFIX_TO_FORMATS = {
    ".ini": ("ini",),
    ".conf": ("ini",),
    ".json": ("json",),
    ".xml": ("xml",),
    ".vdf": ("keyvalues",),
    ".txt": ("keyvalues", "ini"),
    ".cfg": ("ini", "keyvalues"),
}


def load_document(path: str, *, expected_format: Optional[str] = None):
    """Load ``path`` using structural content verification, or raise :class:`ConfigError`."""
    from ..library import as_path

    suffix = as_path(path).suffix.lower()
    if suffix not in (".ini", ".cfg", ".conf", ".json", ".xml", ".txt", ".vdf"):
        raise ConfigError(f"No safe editor for '{suffix}' files.")

    text, encoding, newline = read_text_preserving(path)
    matches, diag = detect_content_format(text, suffix=suffix)

    if diag and not matches:
        raise ConfigError(diag)
    if not matches:
        raise ConfigError(f"Could not structurally parse '{path}' as any supported config format.")
    if len(matches) > 1:
        if expected_format and expected_format in matches:
            chosen = expected_format
        else:
            raise ConfigError(
                f"Ambiguous config format for '{path}': matches {matches}; refusing to guess."
            )
    else:
        chosen = matches[0]

    if expected_format and chosen != expected_format:
        raise ConfigError(
            f"Format mismatch for '{path}': expected '{expected_format}' but content parsed as '{chosen}'."
        )
    allowed_for_suffix = _SUFFIX_TO_FORMATS.get(suffix, ())
    if expected_format is None and allowed_for_suffix and chosen not in allowed_for_suffix:
        raise ConfigError(
            f"Extension/content mismatch for '{path}': suffix '{suffix}' does not match detected format '{chosen}'."
        )

    if chosen == "ini":
        return IniDocument(text, encoding, newline, path)
    if chosen == "json":
        return JsonDocument(text, encoding, newline, path)
    if chosen == "xml":
        return XmlDocument(text, encoding, newline, path)
    if chosen == "keyvalues":
        return KeyValueDocument(text, encoding, newline, path)
    raise ConfigError(f"Unsupported format '{chosen}'.")


def unified_diff(before: str, after: str, path: str = "") -> str:
    """A minimal diff of exactly what a write would change."""
    import difflib

    lines = list(difflib.unified_diff(
        before.splitlines(), after.splitlines(),
        fromfile=f"{path} (current)", tofile=f"{path} (proposed)", lineterm="", n=2))
    return "\n".join(lines)
