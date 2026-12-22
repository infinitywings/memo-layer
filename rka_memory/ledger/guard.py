"""Keep the agent's tools away from the memory's own state.

The gate shows the agent only what evidence it did not write supports, and
a verdict counts only if the user gave it. Both hold only while the agent
cannot reach around them:

- The ledger directory holds every record, validated or not, the user's
  verdicts, and the config. Reading it shows the agent what the gate holds
  back; writing it forges events or turns this guard off.
- The rka-memory CLI prints unvalidated records (`status`, `review`,
  `explain`). The agent's channel is the MCP server, which labels what it
  returns and only asks the user for verdicts. `doctor` prints health and
  no content, so the agent may run it; any other use of the CLI is denied.
  The CLI's verdicts (`confirm`, `reject`, `rkm`) also refuse to run
  without a terminal, which agents' shell tools do not have.

Naming the memory is not using it. The words of a commit message, a grep
pattern and the two `codex mcp` lines of INSTALL.md are read as what they are
(`_mentions`); everything else that names the CLI is denied.

This is a tripwire, not a boundary: a command can reach the directory in a
way no pattern catches. The boundary is the OS sandbox of the hardened
install (`install-hooks --harden`). The tripwire stops the plain cases, an
agent that follows an instruction it read, or misreads one.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from rka_memory import config as config_mod
from rka_memory.config import Config

# The default directory's name, protected wherever the ledger is configured to be.
DEFAULT_NAME = ".rka-memory"
ALLOWED = frozenset({"doctor", "-h", "--help", "--version"})
# Tools whose command `_mentions` can read; another shell quotes in other ways.
POSIX_SHELLS = frozenset({"Bash", "Monitor"})
# A command word: at the start, after a shell separator or opening quote, or as the last part of a path.
_INVOCATION = re.compile(r"(?:^|[\s;&|(`'\"=])(?:[^\s;&|(`'\"=]*/)?rka-memory(?=\s|$|[;&|)`'\"])")
_MODULE = re.compile(r"\brka_memory\b")
_ENV = re.compile(r"\bRKA_MEMORY_(?:DIR|CONFIG)\b")

LEDGER = (
    "rka-memory: the agent's tools may not read or change the memory's directory or config ({dir}). "
    "Use the rka-memory MCP tools (memory_packet, memory_explain), and ask the user for any verdict."
)
CLI = (
    "rka-memory: the agent may run only `rka-memory doctor`; other commands print records the gate has not "
    "validated or act as the user. Use the rka-memory MCP tools; the user runs the CLI in their own terminal."
)


def _spellings(path: Path) -> set[str]:
    out = {str(path), str(path.resolve())}
    home = Path(os.path.expanduser("~"))
    for d in (path, path.resolve()):
        try:
            rel = d.relative_to(home)
        except ValueError:
            continue
        out |= {f"~/{rel}", f"$HOME/{rel}", f"${{HOME}}/{rel}"}
    return {s.rstrip("/") for s in out}


def protected_forms(cfg: Config) -> list[str]:
    """The ways a command or a tool input can spell the ledger directory or the config file.
    The directory's own name counts too, so a relative path or a glob that names it is caught."""
    forms = _spellings(cfg.ledger_dir) | _spellings(config_mod.user_config_path()) | {DEFAULT_NAME}
    if cfg.ledger_dir.name.startswith("."):
        forms.add(cfg.ledger_dir.name)
    return sorted(forms, key=len, reverse=True)


def _names(text: str, form: str) -> bool:
    """`form` appears as itself, not as a prefix of a longer name."""
    at = text.find(form)
    while at >= 0:
        end = at + len(form)
        if end == len(text) or not (text[end].isalnum() or text[end] in "-_"):
            return True
        at = text.find(form, at + 1)
    return False


class _Word(NamedTuple):
    start: int
    end: int
    text: str


class _Unclear(ValueError):
    """The scanner does not follow this line, so nothing in it is excused."""


# The message form agents use: a quoted heredoc printed by cat, which runs nothing.
_HEREDOC = re.compile(r"\$\(cat <<(-?)(['\"]?)(\w+)\2[ \t]*\n")
# A `case` pattern closes a parenthesis nobody opened; the others can make `git` mean something else.
_REDEFINES = frozenset({"alias", "case", "function"})
_OPERATOR = re.compile(r"\|\||&&|\|&|[;&|\n]")


def _heredoc(line: str, i: int) -> tuple[str, int] | None:
    """The text of `$(cat <<'X' ... X)` at `i` and where it ends."""
    opened = _HEREDOC.match(line, i)
    if opened is None:
        return None
    at = opened.end()
    while at < len(line):
        end = line.find("\n", at)
        end = len(line) if end < 0 else end
        row = line[at:end]
        if (row.lstrip("\t") if opened[1] else row) == opened[3]:
            closed = re.compile(r"\s*\)").match(line, end)
            text = line[opened.end():at]
            if closed is None or (not opened[2] and ("`" in text or "$(" in text)):
                raise _Unclear
            return text.rstrip("\n"), closed.end()
        at = end + 1
    raise _Unclear


def _scan(line: str, i: int = 0, closing: str = "") -> tuple[list[list[_Word]], list[str], list[tuple[int, int]], int]:
    """A shell line as its simple commands, each a list of words without their
    quotes; the operator after each; where substitutions are; and where the
    scan stopped (at `closing`). Raises _Unclear on what it does not follow,
    such as backticks, subshells and other heredocs."""
    commands: list[list[_Word]] = [[]]
    operators: list[str] = []
    inner: list[tuple[int, int]] = []
    start: int | None = None
    text = quote = ""
    while i < len(line):
        c, following = line[i], line[i + 1 : i + 2]
        if quote == "'" and c != "'":
            text += c
        elif quote and c == quote:
            quote = ""
        elif c == "\\":
            if not following:
                raise _Unclear
            if following != "\n":  # a line continued is nothing at all
                start = i if start is None else start
                text += following if not quote or following in '$`"\\' else c + following
            i += 1
        elif c == "`" or (c == "$" and following == "'" and not quote) or line.startswith("$((", i):
            raise _Unclear
        elif c == "$" and following == "(":
            start = i if start is None else start
            literal = _heredoc(line, i) if quote else None  # unquoted, the shell splits it into words
            if literal is not None:
                text, i = text + literal[0], literal[1]
            else:
                end = _scan(line, i + 2, ")")[3]
                inner.append((i, end))
                i = end
            continue
        elif quote:
            text += c
        elif c in "'\"":
            start, quote = i if start is None else start, c
        elif c == closing or c in " \t" or _OPERATOR.match(line, i):
            if start is not None:
                commands[-1].append(_Word(start, i, text))
                if text in _REDEFINES:
                    raise _Unclear
                start, text = None, ""
            if c == closing:
                return commands, [*operators, ""], inner, i + 1
            if c not in " \t":
                operator = _OPERATOR.match(line, i)[0]
                operators.append(operator)
                commands.append([])
                i += len(operator)
                continue
        elif c == "#" and start is None:
            i = line.find("\n", i) if "\n" in line[i:] else len(line)
            continue
        elif c in "()" or (c in "<>" and (following == "(" or line.startswith("<<", i))):
            raise _Unclear
        else:
            start = i if start is None else start
            text += c
        i += 1
    if quote or closing:
        raise _Unclear
    if start is not None:
        commands[-1].append(_Word(start, i, text))
    return commands, [*operators, ""], inner, i


def _message_words(words: list[_Word]) -> list[_Word]:
    """The message texts of a `git commit`, and no other argument: `-F` reads a file."""
    out = []
    for flag, value in zip(words, [*words[1:], None]):
        if re.fullmatch(r"-[aeinopqsvz]*m|--message", flag.text):
            out += [value] if value else []
        elif re.match(r"--message=|-a?m.", flag.text, re.DOTALL):
            out.append(flag)
    return out


# What may read the output of a commit or a grep and not run it.
_READERS = frozenset({"cat", "grep", "head", "tail", "wc"})


def _mentions(command: str) -> tuple[list[_Word], list[_Word]]:
    """Words of a shell line that name the memory and do nothing with it:
    (commit messages, words that are fine to hold the CLI's name)."""
    try:
        commands, operators, inner, _ = _scan(command)
    except (_Unclear, RecursionError):
        return [], []
    messages: list[_Word] = []
    names: list[_Word] = []
    for at, words in enumerate(commands):
        argv = [w.text for w in words]
        end = at
        while operators[end] in ("|", "|&") and commands[end + 1] and commands[end + 1][0].text in _READERS:
            end += 1
        read_only = operators[end] not in ("|", "|&")
        verb = 1
        while argv[:1] == ["git"] and argv[verb : verb + 1] in (["-C"], ["-c"]):
            verb += 2
        if argv[:1] == ["git"] and argv[verb : verb + 1] == ["commit"] and read_only:
            messages += _message_words(words[verb + 1 :])
        elif argv[:1] in (["grep"], ["egrep"], ["fgrep"]) and read_only:
            names += words[1:]
        elif argv == ["codex", "mcp", "remove", "rka-memory"]:
            names.append(words[3])
        elif argv[:5] == ["codex", "mcp", "add", "rka-memory", "--"] and argv[6:] == ["mcp"] and _is_cli(argv[5]):
            names += [words[3], words[5]]
        elif argv and _is_cli(argv[0]) and argv[1:2] and argv[1] in ALLOWED:
            names.append(words[0])
    return tuple([w for w in found if not any(a < w.end and w.start < b for a, b in inner)] for found in (messages, names))


def _is_cli(word: str) -> bool:
    return "=" not in word and word.rsplit("/", 1)[-1] == "rka-memory"


def _without(command: str, words: list[_Word]) -> str:
    for w in words:
        command = command[: w.start] + "x" * (w.end - w.start) + command[w.end :]
    return command


def _next_word(rest: str) -> str | None:
    """The first argument after `rka-memory`, unquoted; None for no argument."""
    try:
        words = shlex.split(rest, comments=False)
    except ValueError:
        return rest.split()[0] if rest.split() else None
    return words[0] if words else None


def _cli_use(command: str) -> bool:
    """The command names the rka-memory CLI anywhere other than directly
    before `doctor` or a help flag. A bare name is denied too: it can be
    captured (`B=$(command -v rka-memory)`) and run later as `$B confirm`."""
    for match in _INVOCATION.finditer(command):
        rest = re.split(r"[;&|)`\n]", command[match.end():], maxsplit=1)[0]
        if _next_word(rest) not in ALLOWED:
            return True
    return bool(_MODULE.search(command) or _ENV.search(command))


def blocked(tool: str, tool_input: Mapping[str, Any], cfg: Config) -> str | None:
    """Why the agent's call is denied, or None."""
    if not cfg.hooks_guard:
        return None
    # Whatever the tool: Monitor, PowerShell and MCP terminals take a command too.
    command = tool_input.get("command")
    command = command if isinstance(command, str) else None
    names: list[_Word] = []
    if command is not None and tool in POSIX_SHELLS:
        messages, names = _mentions(command)
        command = _without(command, messages)
        tool_input = {**tool_input, "command": command}
    text = json.dumps(tool_input, ensure_ascii=False).replace("\\/", "/")
    for form in protected_forms(cfg):
        if _names(text, form):
            return LEDGER.format(dir=form)
    if command is not None and _cli_use(_without(command, names)):
        return CLI
    return None
