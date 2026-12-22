"""Anchors: the files, commands and tools of a project that events touch.

Code derives them from event payloads, never a model, so the same file always
gets the same anchor and no call is spent (docs/GRAPH.md, decision 2). An
anchor is a string key: `file:<project-relative path>`, `command:<program>`
or `command:<program> <subcommand>`, and `tool:<agent tool name>`.

A user message does not touch anything, but it can name anchors: a path-like
token, or a file or command the project has already touched.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any

from rka_memory.domain import Event, Kind

FILE_TOOLS = frozenset({"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "read", "edit", "write"})
SHELL_TOOLS = frozenset({"Bash", "bash", "pwsh", "PowerShell"})
# Programs whose first argument picks what they do; the anchor keeps both.
SUBCOMMANDED = frozenset(
    {"git", "uv", "npm", "pnpm", "yarn", "pip", "pip3", "cargo", "go", "docker", "make", "poetry", "gh", "kubectl"}
)
# Prefixes that only run the command after them.
WRAPPERS = frozenset({"sudo", "env", "time", "nohup", "exec", "command"})
SHELL_BUILTINS = frozenset(
    {"cd", "echo", "printf", "true", "false", "export", "set", "test", "[", ":", "source", ".", "exit", "return",
     "for", "do", "done", "while", "until", "if", "then", "else", "elif", "fi", "case", "esac", "{", "}", "(", ")"}
)
SEPARATORS = re.compile(r"&&|\|\||[;|\n]")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
PATH_TOKEN = re.compile(
    r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.(?:py|pyi|js|jsx|ts|tsx|go|rs|java|kt|rb|c|h|cc|cpp|hpp|cs|swift|sql|sh"
    r"|md|rst|txt|toml|yaml|yml|json|ini|cfg|html|css|lock))(?![\w/-])"
)


# One log names the same few files and programs thousands of times, and
# pathlib takes them apart in Python.
_name = lru_cache(maxsize=4096)(lambda path: PurePosixPath(path).name)


@lru_cache(maxsize=4096)
def file_anchor(path: str, project: str | None) -> str | None:
    """`file:<path relative to the project>`, or None for a path outside it."""
    if not path:
        return None
    p = PurePosixPath(path)
    if p.is_absolute():
        if not project:
            return None
        try:
            p = p.relative_to(project)
        except ValueError:
            return None
    parts = [part for part in p.parts if part not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "file:" + "/".join(parts)


# A word of a shell line: plain characters, an escaped one, and quotations, in a run.
_SHELL_WORD = re.compile(r"""(?:[^ \t\r\n'"\\]++|\\.|'[^']*+'|"[^"\\]*+(?:\\.[^"\\]*+)*+")++""", re.DOTALL)
_QUOTING = re.compile(r"""\\(.)|'([^']*)'|"([^"\\]*(?:\\.[^"\\]*)*)\"""", re.DOTALL)


def _unquoted(m: re.Match[str]) -> str:
    if m[3] is not None:
        return re.sub(r'\\(["\\])', r"\1", m[3])
    return m[1] if m[1] is not None else m[2]


def _words(segment: str) -> list[str]:
    """What `shlex.split` makes of `segment`, or its words when a quotation in
    it does not end. shlex reads one character at a time in Python, and the
    log is read again by every hook that needs it."""
    words = _SHELL_WORD.findall(segment)
    if "'" not in segment and '"' not in segment and "\\" not in segment:
        return words
    if _SHELL_WORD.sub("", segment).strip(" \t\r\n"):
        return segment.split()
    return [_QUOTING.sub(_unquoted, w) for w in words]


def _program(words: list[str]) -> str | None:
    while words and (ASSIGNMENT.match(words[0]) or words[0] in WRAPPERS):
        words = words[1:]
    if not words:
        return None
    program = _name(words[0])
    first = next((w for w in words[1:] if not w.startswith("-")), None)
    if program in ("python", "python3") and words[1:3] and words[1] == "-m" and len(words) > 2:
        return _program(words[2:])
    if program == "uv" and first == "run":
        return _program(words[words.index("run") + 1 :])
    if program in SHELL_BUILTINS:
        return None
    if program in SUBCOMMANDED and first is not None:
        return f"{program} {first}"
    return program


@lru_cache(maxsize=1024)  # one command is in the log as a call, an exit code and a test result
def command_anchors(command: str) -> frozenset[str]:
    """One `command:` anchor per program a shell command line runs."""
    programs = (_program(_words(segment.strip())) for segment in SEPARATORS.split(command or ""))
    return frozenset(f"command:{program}" for program in programs if program)


# The kinds of event that touch something.
TOUCHING = frozenset({Kind.FILE_WRITE, Kind.USER_EDIT, Kind.USER_UNDO, Kind.EXIT_CODE, Kind.TEST_RESULT, Kind.TOOL_CALL})


def file_touched(ev: Event, project: str | None) -> str | None:
    """The file an event wrote, or a file tool was given."""
    p: Mapping[str, Any] = ev.payload
    if ev.kind in (Kind.FILE_WRITE, Kind.USER_EDIT, Kind.USER_UNDO):
        return file_anchor(str(p.get("path") or ""), project)
    if ev.kind is Kind.TOOL_CALL and str(p.get("tool") or "") in FILE_TOOLS and isinstance(p.get("input"), str):
        return file_anchor(p["input"], project)
    return None


def touched(ev: Event, project: str | None) -> set[str]:
    """The anchors an event touches."""
    p: Mapping[str, Any] = ev.payload
    out: set[str] = set()
    if ev.kind in (Kind.EXIT_CODE, Kind.TEST_RESULT):
        out |= command_anchors(str(p.get("command") or ""))
    elif ev.kind is Kind.TOOL_CALL and (tool := str(p.get("tool") or "")):
        out.add(f"tool:{tool}")
        if tool in SHELL_TOOLS and isinstance(p.get("input"), str):
            out |= command_anchors(p["input"])
    file = file_touched(ev, project)
    return out | {file} if file else out


class Known(set[str]):
    """The anchors a project's events have touched. They are also kept by the
    words of a message that name each, a file's path or name and a command's
    program, so that a message is not held against every file of the project."""

    def __init__(self, found: Iterable[str] = ()) -> None:
        super().__init__()
        self._by_word: dict[str, list[str]] = {}
        self.touch(found)

    def touch(self, found: Iterable[str]) -> None:
        for anchor in found:
            if anchor in self:
                continue
            self.add(anchor)
            kind, _, value = anchor.partition(":")
            words = {value, _name(value)} if kind == "file" else {value.split(" ")[0]} if kind == "command" else ()
            for word in words:
                self._by_word.setdefault(word, []).append(anchor)

    def named(self, text: str) -> set[str]:
        return {a for word in set(re.findall(r"[\w./-]+", text)) for a in self._by_word.get(word, ())}


def named(text: str, project: str | None, known: Known | Iterable[str]) -> set[str]:
    """The anchors a user's text names: path-like tokens inside the project,
    and already-touched files or commands mentioned by path, file name or
    program name."""
    known = known if isinstance(known, Known) else Known(known)
    return {a for a in (file_anchor(m, project) for m in PATH_TOKEN.findall(text or "")) if a} | known.named(text or "")
