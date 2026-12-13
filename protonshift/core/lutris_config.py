"""Lutris's settings for one game, read the way Lutris reads them.

Lutris keeps a game's settings in three YAML files (``config.py`` in Lutris
0.5.22): ``system.yml``, ``runners/<runner>.yml`` and ``games/<configpath>.yml``
under its config folder. It reads each with PyYAML's ``safe_load`` and writes
them with ``safe_dump(default_flow_style=False)``, so what is on disk is block
style YAML.

PyYAML is not a dependency of ProtonShift, so ``parse_yaml`` reads the subset
Lutris writes: nested mappings by indentation, block lists, plain, single and
double quoted scalars (including the ones PyYAML folds over several lines),
booleans, numbers, nulls and the empty ``{}`` and ``[]``. It is honest about
the rest: anchors and aliases, tags, block scalars (``|`` and ``>``), other flow
collections, tabs where indentation goes, or anything it cannot place make it
return None, never a guess. A caller then says it could not check.

``merged_config`` merges the three levels as Lutris does (system, then runner,
then game; ``system: env`` key by key) and keeps what decides a launch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .lutris import LutrisGame

__all__ = ["LutrisConfig", "merge_levels", "merged_config", "parse_yaml", "read_yaml_file"]


class _Unsupported(Exception):
    """The text is outside the subset this reader can read with certainty."""


# --- scalars ------------------------------------------------------------------

# PyYAML's YAML 1.1 implicit types (yaml/resolver.py). A plain scalar matching
# one of them is not a string; the simple forms are converted, the rest
# (octal, hex, sexagesimal, timestamps, merge keys) are outside the subset.
_NULL = frozenset({"", "~", "null", "Null", "NULL"})
_TRUE = frozenset({"yes", "Yes", "YES", "true", "True", "TRUE", "on", "On", "ON"})
_FALSE = frozenset({"no", "No", "NO", "false", "False", "FALSE", "off", "Off", "OFF"})
_SIMPLE_INT = re.compile(r"[-+]?(?:0|[1-9][0-9]*)\Z")
_SIMPLE_FLOAT = re.compile(r"[-+]?[0-9]+\.[0-9]*(?:[eE][-+][0-9]+)?\Z")
_INF = re.compile(r"[-+]?\.(?:inf|Inf|INF)\Z")
_NAN = re.compile(r"\.(?:nan|NaN|NAN)\Z")
_YAML_INT = re.compile(
    r"(?:[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)|[-+]?0x[0-9a-fA-F_]+"
    r"|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+)\Z"
)
_YAML_FLOAT = re.compile(
    r"(?:[-+]?(?:[0-9][0-9_]*)\.[0-9_]*(?:[eE][-+][0-9]+)?|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?"
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))\Z"
)
_YAML_TIMESTAMP = re.compile(
    r"(?:[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"
    r"|[0-9][0-9][0-9][0-9]-[0-9][0-9]?-[0-9][0-9]?(?:[Tt]|[ \t]+)[0-9][0-9]?:[0-9][0-9]:[0-9][0-9]"
    r"(?:\.[0-9]*)?(?:[ \t]*(?:Z|[-+][0-9][0-9]?(?::[0-9][0-9])?))?)\Z"
)


def _resolve_plain(text: str) -> Any:
    if text in _NULL:
        return None
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    if _SIMPLE_INT.match(text):
        return int(text)
    if _SIMPLE_FLOAT.match(text):
        return float(text)
    if _INF.match(text):
        return float("-inf") if text.startswith("-") else float("inf")
    if _NAN.match(text):
        return float("nan")
    if text in ("<<", "=") or _YAML_INT.match(text) or _YAML_FLOAT.match(text) or _YAML_TIMESTAMP.match(text):
        raise _Unsupported(text)
    return text


_ESCAPES = {
    "0": "\0", "a": "\x07", "b": "\x08", "t": "\t", "\t": "\t", "n": "\n", "v": "\x0b", "f": "\x0c",
    "r": "\r", "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0",
    "L": "\u2028", "P": "\u2029",
}
_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}

# Characters PyYAML refuses in a stream, plus line breaks it knows and we do not.
_BAD_CHARS = frozenset(map(chr, (
    *range(0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F, 0x85, 0x2028, 0x2029,
)))
# A plain scalar may not start with these (PyYAML scanner.check_plain).
_NOT_PLAIN_START = frozenset("[]{},#&*!|>%@`")


def _is_entry(content: str) -> bool:
    """A block list entry: '-' alone or followed by a space."""
    return content == "-" or content.startswith("- ")


def _is_marker(line: str) -> bool:
    """A document marker: ``---`` or ``...`` at the start of a line, then a space, a tab or the end."""
    return line[:3] in ("---", "...") and line[3:4] in ("", " ", "\t")


def _tail_is_empty(rest: str) -> bool:
    stripped = rest.strip(" ")
    return stripped == "" or stripped.startswith("#")


class _Reader:
    def __init__(self, text: str) -> None:
        text = text.removeprefix("\ufeff")
        if not _BAD_CHARS.isdisjoint(text):
            raise _Unsupported("control character")
        self.lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self.i = 0

    # --- lines ---

    def _indent(self, line: str) -> int:
        n = len(line) - len(line.lstrip(" "))
        if line[n:n + 1] == "\t":
            raise _Unsupported("tab in indentation")
        return n

    def _significant(self, *, markers: bool = False) -> int | None:
        """Index of the next line holding content (not blank, not a comment).

        A document marker (``---`` or ``...`` at the start of a line) ends the
        content: ``document`` then accepts a closing ``...`` and refuses the rest.
        """
        j = self.i
        while j < len(self.lines):
            line = self.lines[j]
            n = self._indent(line)
            if n == len(line) or line[n] == "#":
                j += 1
                continue
            if not markers and _is_marker(line):
                return None
            return j
        return None

    # --- document ---

    def document(self) -> dict:
        j = self._significant(markers=True)
        if j is None:
            return {}
        first = self.lines[j]
        if first.startswith("%"):
            raise _Unsupported("directive")
        if first.startswith("---") and _is_marker(first):
            if not _tail_is_empty(first[3:]):
                raise _Unsupported("content after ---")
            self.i = j + 1
            j = self._significant(markers=True)
            if j is None:
                return {}
        if _is_marker(self.lines[j]):
            raise _Unsupported("document marker where content belongs")
        node = self._node(parent_indent=-1)
        j = self._significant(markers=True)
        end = self.lines[j] if j is not None else ""
        if end.startswith("...") and _is_marker(end) and _tail_is_empty(end[3:]):
            self.i = j + 1
            j = self._significant(markers=True)
        if j is not None:
            raise _Unsupported("more than one document or a line it cannot place")
        if node is None:
            return {}
        if not isinstance(node, dict):
            raise _Unsupported("the document is not a mapping")
        return node

    def _node(self, parent_indent: int) -> Any:
        j = self._significant()
        assert j is not None
        line = self.lines[j]
        ind = self._indent(line)
        if ind <= parent_indent:
            raise _Unsupported("bad indentation")
        content = line[ind:]
        self.i = j
        if _is_entry(content):
            return self._sequence(ind)
        if self._looks_like_key(content):
            return self._mapping(ind)
        return self._scalar(content, j, parent_indent)

    # --- collections ---

    def _mapping(self, ind: int) -> dict:
        result: dict = {}
        while True:
            j = self._significant()
            if j is None:
                break
            line = self.lines[j]
            li = self._indent(line)
            if li < ind:
                break
            if li > ind:
                raise _Unsupported("bad indentation")
            content = line[li:]
            if _is_entry(content):
                raise _Unsupported("list entry where a key belongs")
            key, rest = self._split_key(content)
            self.i = j + 1
            result[key] = self._value(rest, j, ind)
        return result

    def _sequence(self, ind: int) -> list:
        result: list = []
        while True:
            j = self._significant()
            if j is None:
                break
            line = self.lines[j]
            li = self._indent(line)
            if li < ind:
                break
            if li > ind:
                raise _Unsupported("bad indentation")
            content = line[li:]
            if not _is_entry(content):
                break  # back to the parent mapping (a list written at its key's indent)
            after = content[1:]
            if after.lstrip(" ").startswith("\t"):
                raise _Unsupported("tab after -")
            if _tail_is_empty(after):
                self.i = j + 1
                k = self._significant()
                if k is not None and self._indent(self.lines[k]) > ind:
                    result.append(self._node(parent_indent=ind))
                else:
                    result.append(None)
                continue
            # "- a: 1" or "- x": blank out the dash and read what follows as a node at its own indent.
            self.lines[j] = line[:li] + " " + after
            self.i = j
            result.append(self._node(parent_indent=ind))
        return result

    def _value(self, rest: str, j: int, ind: int) -> Any:
        """The value after 'key:' on line ``j`` of a mapping at indent ``ind``; ``rest`` follows the colon."""
        if rest.lstrip(" ").startswith("\t"):
            raise _Unsupported("tab after :")
        if _tail_is_empty(rest):
            k = self._significant()
            if k is None:
                return None
            line = self.lines[k]
            li = self._indent(line)
            if li > ind:
                return self._node(parent_indent=ind)
            if li == ind and _is_entry(line[li:]):
                return self._sequence(ind)
            return None
        return self._scalar(rest.lstrip(" "), j, ind)

    # --- keys ---

    def _looks_like_key(self, content: str) -> bool:
        if content[0] in "'\"":
            try:
                _, after = self._quoted_one_line(content)
            except _Unsupported:
                return False
            return re.match(r" *:(?: |$)", after) is not None
        return re.search(r":(?: |$)", content) is not None

    def _split_key(self, content: str) -> tuple[Any, str]:
        """(key, text after the colon) for a 'key: value' line."""
        if content[0] in "'\"":
            key, after = self._quoted_one_line(content)
            m = re.match(r" *:(?= |$)", after)
            if not m:
                raise _Unsupported("quoted key without a colon")
            return key, after[m.end():]
        if content[0] in _NOT_PLAIN_START or content[0] == "?" or (
            content[0] in "-:" and (len(content) == 1 or content[1] == " ")
        ):
            raise _Unsupported("key that is not a plain or quoted scalar")
        m = re.search(r":(?: |$)", content)
        if not m:
            raise _Unsupported("not a key")
        text = content[: m.start()]
        if "\t" in text or " #" in text:
            raise _Unsupported("tab or comment in a key")
        return _resolve_plain(text.rstrip(" ")), content[m.start() + 1:]

    def _quoted_one_line(self, content: str) -> tuple[str, str]:
        """A quoted scalar that must close on this line: (value, rest of the line)."""
        quote = content[0]
        i = 1
        out: list[str] = []
        while i < len(content):
            ch = content[i]
            if quote == "'" and ch == "'":
                if content[i + 1:i + 2] == "'":
                    out.append("'")
                    i += 2
                    continue
                return "".join(out), content[i + 1:]
            if quote == '"' and ch == '"':
                return "".join(out), content[i + 1:]
            if quote == '"' and ch == "\\":
                if i + 1 >= len(content):
                    raise _Unsupported("key spans lines")
                text, i = self._escape(content, i)
                out.append(text)
                continue
            out.append(ch)
            i += 1
        raise _Unsupported("key spans lines")

    # --- scalars ---

    def _scalar(self, text: str, j: int, parent_indent: int) -> Any:
        """A scalar starting with ``text`` on line ``j``; consumes the lines it spans."""
        for empty, value in (("{}", {}), ("[]", [])):
            if text.startswith(empty):
                if not _tail_is_empty(text[2:]):
                    raise _Unsupported("flow collection")
                self.i = j + 1
                return value
        first = text[0]
        if first in "'\"":
            return self._quoted(text, j)
        if first in _NOT_PLAIN_START:
            raise _Unsupported(f"scalar starting with {first!r}")
        if first in "-?:" and (len(text) == 1 or text[1] == " "):
            raise _Unsupported(f"scalar starting with {first!r}")
        return self._plain(text, j, parent_indent)

    @staticmethod
    def _plain_piece(text: str) -> tuple[str, bool]:
        """One line of a plain scalar: (its text, whether a comment ended it)."""
        if "\t" in text:
            raise _Unsupported("tab in a plain scalar")
        ended = False
        cut = text.find(" #")
        if cut != -1:
            text, ended = text[:cut], True
        text = text.rstrip(" ")
        if ": " in text or text.endswith(":"):
            raise _Unsupported("': ' inside a plain scalar")
        return text, ended

    def _plain(self, text: str, j: int, parent_indent: int) -> Any:
        piece, ended = self._plain_piece(text)
        parts = [piece]
        self.i = j + 1
        k = j + 1
        blanks = 0
        while not ended and k < len(self.lines):
            line = self.lines[k]
            li = self._indent(line)
            if li == len(line):
                blanks += 1
                k += 1
                continue
            if li <= parent_indent or line[li] == "#":
                break
            piece, ended = self._plain_piece(line[li:])
            parts.append("\n" * blanks if blanks else " ")
            parts.append(piece)
            blanks = 0
            k += 1
            self.i = k
        return _resolve_plain("".join(parts))

    def _escape(self, text: str, i: int) -> tuple[str, int]:
        """The escape at ``text[i] == '\\'``: (its text, index after it)."""
        code = text[i + 1]
        if code in _ESCAPES:
            return _ESCAPES[code], i + 2
        if code in _HEX_ESCAPES:
            n = _HEX_ESCAPES[code]
            digits = text[i + 2:i + 2 + n]
            if len(digits) != n or not re.fullmatch(r"[0-9A-Fa-f]+", digits):
                raise _Unsupported("bad escape")
            return chr(int(digits, 16)), i + 2 + n
        raise _Unsupported(f"unknown escape \\{code}")

    def _quoted(self, text: str, j: int) -> str:
        """A single or double quoted scalar, folded over lines as YAML does."""
        quote = text[0]
        out: list[str] = []
        s = text[1:]
        k = j
        protected = 0  # out[:protected] must survive the strip before a line break
        while True:
            line_start = len(out)
            i = 0
            escaped_break = False
            while i < len(s):
                ch = s[i]
                if ch == quote:
                    if quote == "'" and s[i + 1:i + 2] == "'":
                        out.append("'")
                        i += 2
                        protected = len(out)
                        continue
                    if not _tail_is_empty(s[i + 1:]):
                        raise _Unsupported("text after a closing quote")
                    self.i = k + 1
                    return "".join(out)
                if quote == '"' and ch == "\\":
                    if i + 1 == len(s):
                        escaped_break = True
                        break
                    piece, i = self._escape(s, i)
                    out.append(piece)
                    protected = len(out)
                    continue
                out.append(ch)
                i += 1
            # The line ended inside the scalar.
            if not escaped_break:
                floor = max(line_start, protected)
                while len(out) > floor and out[-1] in " \t":
                    out.pop()
            k += 1
            blanks = 0
            while k < len(self.lines) and self.lines[k].strip(" \t") == "":
                blanks += 1
                k += 1
            if k >= len(self.lines):
                raise _Unsupported("unterminated quoted scalar")
            nxt = self.lines[k]
            if _is_marker(nxt):
                raise _Unsupported("document marker inside a quoted scalar")
            if escaped_break:
                out.append("\n" * blanks)
            else:
                out.append("\n" * blanks if blanks else " ")
            protected = len(out)
            s = nxt.lstrip(" \t")


def parse_yaml(text: str) -> dict | None:
    """The mapping in ``text``, or None when it is outside the subset Lutris writes.

    An empty document is ``{}``, as Lutris treats it (``safe_load(...) or {}``).
    """
    try:
        return _Reader(text).document()
    except (_Unsupported, RecursionError):
        return None


def read_yaml_file(path: Path) -> dict | None:
    """``{}`` for a file that is not there (Lutris reads it as empty), None when unreadable."""
    try:
        if not path.exists():
            return {}
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return parse_yaml(text)


# --- the merged settings ------------------------------------------------------

GE_PROTON_LATEST = "ge-proton"  # Lutris's name for its default build (util/wine/wine.py)


@dataclass(frozen=True)
class LutrisConfig:
    """What decides a launch, after Lutris's merge of the three levels.

    Strings are as written (no ``~`` expansion); empty means not set.
    ``wine_version`` follows ``wine.read_version_from_config``: empty means
    Lutris's default (also when the file says ``ge-proton``).
    """

    runner: str
    game_file_found: bool = True
    exe: str = ""
    working_dir: str = ""
    prefix: str = ""
    arch: str = ""
    wine_version: str = ""
    custom_wine_path: str = ""
    prefix_command: str = ""
    env: dict[str, str] = field(default_factory=dict)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _section(doc: dict, name: str) -> dict:
    """A level's section; None (written as an empty key) is empty, anything else is unreadable."""
    value = doc.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _Unsupported(f"section {name} is not a mapping")
    return value


def _merge_system(system: dict, config: dict) -> None:
    """Lutris's ``merge_to_system_config``: a plain update, except ``env`` merges key by key."""
    if not config:
        return
    env = config.get("env")
    if "env" in config and env is not None and not isinstance(env, dict):
        raise _Unsupported("env is not a mapping")
    existing = system.get("env") if system.get("env") and "env" in config else None
    if existing is not None and env is None:
        raise _Unsupported("env: with no value over an existing env")  # Lutris raises here
    system.update(config)
    if existing:
        merged = dict(existing)
        merged.update(env or {})
        system["env"] = merged


def merge_levels(runner: str, system_doc: dict, runner_doc: dict, game_doc: dict,
                 *, game_file_found: bool = True) -> LutrisConfig | None:
    """Merge the three parsed levels as ``LutrisConfig.update_cascaded_config`` does."""
    try:
        system: dict = dict(_section(system_doc, "system"))
        _merge_system(system, _section(runner_doc, "system") if runner else {})
        _merge_system(system, _section(game_doc, "system") if runner else {})
        runner_config: dict = {}
        if runner:
            runner_config.update(_section(runner_doc, runner))
            runner_config.update(_section(game_doc, runner))
        game = _section(game_doc, "game")
        version = ""
        if runner == "wine":
            # wine.read_version_from_config: the game level, then the runner level,
            # skipping an empty value and ge-proton.
            for level in (game_doc, runner_doc):
                found = _text(_section(level, "wine").get("version"))
                if found and found != GE_PROTON_LATEST:
                    version = found
                    break
        env_raw = system.get("env") or {}
        if not isinstance(env_raw, dict):
            raise _Unsupported("env is not a mapping")
    except _Unsupported:
        return None
    env = {_text(k): _text(v) for k, v in env_raw.items() if k}
    return LutrisConfig(
        runner=runner,
        game_file_found=game_file_found,
        exe=_text(game.get("exe")),
        working_dir=_text(game.get("working_dir")),
        prefix=_text(game.get("prefix")),
        arch=_text(game.get("arch")),
        wine_version=version,
        custom_wine_path=_text(runner_config.get("custom_wine_path")),
        prefix_command=_text(system.get("prefix_command")),
        env=env,
    )


def merged_config(game: LutrisGame) -> LutrisConfig | None:
    """The game's merged settings, or None when a level file that exists can't be read with certainty.

    None too when the game's own file can't be located (no ``configpath`` and
    no single match for the slug). A ``configpath`` whose file is gone gives a
    config with ``game_file_found=False``: Lutris reads that as empty.
    """
    install = game.install
    if install is None or game.config_path is None:
        return None
    docs = []
    for path in (install.config_dir / "system.yml",
                 install.config_dir / "runners" / f"{game.runner}.yml" if game.runner else None,
                 game.config_path):
        if path is None:
            docs.append({})
            continue
        doc = read_yaml_file(path)
        if doc is None:
            return None
        docs.append(doc)
    return merge_levels(game.runner, docs[0], docs[1], docs[2], game_file_found=game.config_path.exists())
