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
    kind: str = "word"  # or "to", where a redirection points, or "heredoc", the lines it feeds the command


class _Unclear(ValueError):
    """The scanner does not follow this line, so nothing in it is excused."""


_OPERATOR = re.compile(r"\|\||&&|\|&|[;&|\n]")
_REDIRECT = re.compile(r"&>>?|<>|<&|>>|>&|>\||[<>]")
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:(['\"])([\w.-]+)\2|(\\?)(\w+))(?=[\s;&|)]|$)")
# A variable; in quotes, perhaps with a plain default. Not `$_`, the last word of the command before, whatever that did with it.
_VARIABLE = re.compile(r"\$(?!_(?!\w)|\{_\W)(?:\w|\{\w+\})")
_WITH_DEFAULT = re.compile(r"\$\{(?!_\W)\w+:?[-+=?%#/](?:[^{}'\"`\\()$]|\$(?!_(?!\w)))*\}")
_RUNS_LATER = re.compile(r"`|\$\(|\$\{?_(?!\w)|\\\n")
PIPES = frozenset({"|", "|&"})
# What may stand before a command.
_OPENERS = frozenset({"!", "do", "elif", "else", "if", "then", "time", "until", "while", "{"})
_ASSIGNED = re.compile(r"\w+\+?=")
# These run their words later, give a name another meaning, or close a parenthesis nobody opened.
_REFUSED = frozenset({"alias", "case", "eval", "function", "trap"})
_SHELLS = frozenset({"sh", "bash", "dash", "ksh", "zsh"})
# What may read a pipe: it does not run what it reads.
_READERS = frozenset({"cat", "cut", "grep", "head", "jq", "sort", "tail", "tee", "tr", "uniq", "wc"})


def _heredoc_end(line: str, i: int, mark: re.Match[str]) -> int:
    """Where the lines a heredoc feeds its command end; its last line is the word in `mark`."""
    at = i
    while at < len(line):
        end = line.find("\n", at)
        end = len(line) if end < 0 else end
        row = line[at:end]
        row, word = row.lstrip("\t") if mark[1] else row, mark[3] or mark[5]
        if row != word and row.startswith(word) and ")" in row:
            raise _Unclear  # inside `$(`, bash takes this for the end and zsh does not
        if row == word:
            if not (mark[2] or mark[4]) and _RUNS_LATER.search(line, i, at):
                raise _Unclear  # the shell reads into an unquoted one
            return at
        at = end + 1
    raise _Unclear


def _printed(commands: list[list[_Word]]) -> str | None:
    """The text of `cat <<'X'`, the way agents write a long message, which runs nothing."""
    said = [words for words in commands if words]
    if len(said) == 1 and [(w.kind, w.text) for w in said[0][:1]] == [("word", "cat")] and [w.kind for w in said[0][1:]] == ["heredoc"]:
        return said[0][1].text.rstrip("\n")
    return None


def _command(words: list[_Word], assigned: re.Pattern[str] = _ASSIGNED) -> list[_Word]:
    """The program and its arguments, without redirections and what may stand
    before a command, such as `if` or a variable that matches `assigned`."""
    out = [w for w in words if w.kind == "word"]
    while out and (out[0].text in _OPENERS or assigned.match(out[0].text)):
        out = out[1:]
    return out


def _scan(line: str, i: int = 0, closing: str = "") -> tuple[list[list[_Word]], list[str], list[tuple[int, int]], int]:
    """A shell line as its simple commands, each a list of words without their
    quotes; the operator after each; where substitutions are; and where the
    scan stopped (at `closing`). Raises _Unclear on what it does not follow,
    such as backticks, arithmetic and process substitution."""
    commands: list[list[_Word]] = [[]]
    operators: list[str] = []
    inner: list[tuple[int, int]] = []
    fed: list[tuple[list[_Word], re.Match[str]]] = []  # heredocs whose lines come after this one
    start: int | None = None
    text, quote, kind = "", "", "word"

    def finish() -> None:
        nonlocal start, text, kind
        if start is not None:
            commands[-1].append(_Word(start, i, text, kind))
            start, text, kind = None, "", "word"
            first = _command(commands[-1])
            if len(first) == 1 and first[0].text in _REFUSED:
                raise _Unclear
        elif kind == "to":
            raise _Unclear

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
        elif c == "`" or line.startswith("$((", i):
            raise _Unclear
        elif c == "$" and following == "(":
            start = i if start is None else start
            said, _, _, end = _scan(line, i + 2, ")")
            if fed and "\n" in line[i:end]:
                raise _Unclear
            literal = _printed(said) if quote else None  # unquoted, the shell splits it into words
            if literal is None:
                inner.append((i, end))
            text, i = text + (literal or ""), end
            continue
        elif c == "$" and (following in ("_", "{", "\\") or (following == "'" and not quote)):
            found = _VARIABLE.match(line, i) or (_WITH_DEFAULT.match(line, i) if quote else None)
            if found is None:
                raise _Unclear
            start = i if start is None else start
            text, i = text + found[0], found.end()
            continue
        elif quote:
            text += c
        elif c in "'\"":
            start, quote = i if start is None else start, c
        elif c in "<>" or line.startswith("&>", i):
            if following == "(" or line.startswith("<<<", i):
                raise _Unclear
            if start is not None and line[start:i].isdigit():
                start, text = None, ""  # which of the command's streams goes there
            finish()
            heredoc = _HEREDOC.match(line, i)
            if heredoc is not None:
                fed.append((commands[-1], heredoc))
                i = heredoc.end()
                continue
            if line.startswith("<<", i):
                raise _Unclear
            i, kind = _REDIRECT.match(line, i).end(), "to"
            continue
        elif c in " \t" and start is None:
            pass
        elif c == closing or c in " \t" or _OPERATOR.match(line, i):
            finish()
            if c == closing:
                if fed:
                    raise _Unclear
                return commands, [*operators, ""], inner, i + 1
            if c not in " \t":
                operator = _OPERATOR.match(line, i)[0]
                operators.append(operator)
                commands.append([])
                i += len(operator)
                for words, mark in fed if c == "\n" else ():
                    end = _heredoc_end(line, i, mark)
                    words.append(_Word(i, end, line[i:end], "heredoc"))
                    after = line.find("\n", end)
                    i = len(line) if after < 0 else after + 1
                fed = [] if c == "\n" else fed
                continue
        elif c == "#" and start is None:
            i = line.find("\n", i) if "\n" in line[i:] else len(line)
            continue
        elif c == "(" and following != "(" and start is None and kind == "word" and not _command(commands[-1]):
            if operators and operators[-1] in PIPES or any(w.kind != "word" for w in commands[-1]) or fed:
                raise _Unclear
            grouped, between, substituted, end = _scan(line, i + 1, ")")
            commands[-1:] = [commands[-1] + grouped[0], *grouped[1:], [_Word(end - 1, end, ")")]]
            operators += [*between[:-1], ";"]
            inner += substituted
            i = end
            continue
        elif c in "()":
            raise _Unclear
        else:
            start = i if start is None else start
            text += c
        if quote and line[i] == "\n" and fed:
            raise _Unclear
        i += 1
    if quote or closing or fed:
        raise _Unclear
    finish()
    return commands, [*operators, ""], inner, i


_GIT = re.compile(r"(?:(?:/usr(?:/local)?|/opt/homebrew)?/bin/)?git")
_FOR_GIT = re.compile(r"(?:GIT_(?:AUTHOR|COMMITTER)_(?:NAME|EMAIL|DATE)|HUSKY|SKIP)=")
_TAKES_MESSAGE = frozenset({"commit", "merge", "notes", "stash", "tag"})


def _messages(line: str, words: list[_Word]) -> list[_Word]:
    """The message texts of a git command, and no other argument: `-F` reads a
    file, unless it is `-`. A message must be quoted, or the shell may still
    make something else of it."""
    said = _command(words, _FOR_GIT)
    if not said or not _GIT.fullmatch(said[0].text):
        return []
    at = 1
    while at < len(said) and said[at].text in ("-C", "-c", "--no-pager"):
        at += 1 if said[at].text == "--no-pager" else 2
    if at >= len(said) or said[at].text not in _TAKES_MESSAGE:
        return []
    out = []
    for flag, value in zip(said[at + 1 :], [*said[at + 2 :], None]):
        if re.fullmatch(r"-[aeinopqsvz]*m|--message", flag.text):
            out += [value] if value and line[value.start] in "'\"" else []
        elif re.match(r"(?:--message=|-[aeinopqsvz]*m)['\"]", line[flag.start : flag.end]):
            out.append(flag)
        elif re.fullmatch(r"-[aeinopqsvz]*F-|--file=-", flag.text) or (
            re.fullmatch(r"-[aeinopqsvz]*F|--file", flag.text) and value and value.text == "-"
        ):
            out += [w for w in words if w.kind == "heredoc"]
    return out


def _mentions(command: str) -> tuple[list[_Word], list[_Word]]:
    """Words of a shell line that name the memory and do nothing with it:
    (commit messages, words that are fine to hold the CLI's name). None when
    some command of the line runs what another printed or a variable holds,
    because that can be the message or the match."""
    try:
        commands, operators, inner, _ = _scan(command)
    except (_Unclear, RecursionError):
        return [], []

    def substituted(w: _Word) -> bool:
        return any(a < w.end and w.start < b for a, b in inner)

    messages: list[_Word] = []
    names: list[_Word] = []
    for before, words in zip(["", *operators], commands):
        said = _command(words)
        argv = [w.text for w in said]
        raw = [command[w.start : w.end] for w in words]
        if (
            (before in PIPES and not (words and words[0].text in _READERS))
            or (said and (substituted(said[0]) or re.fullmatch(r"\"?\$\{?\w+\}?\"?", command[said[0].start : said[0].end])))
            or (any(name.rsplit("/", 1)[-1] in _SHELLS for name in argv) and any(w.kind == "heredoc" or "$" in r for w, r in zip(words, raw)))
        ):
            return [], []
        messages += _messages(command, words)
        if argv[:1] in (["grep"], ["egrep"], ["fgrep"]):
            names += said[1:]
        elif argv == ["codex", "mcp", "remove", "rka-memory"]:
            names.append(said[3])
        elif argv[:5] == ["codex", "mcp", "add", "rka-memory", "--"] and argv[6:] == ["mcp"] and _is_cli(argv[5]):
            names += [said[3], said[5]]
        elif argv and _is_cli(argv[0]) and argv[1:2] and argv[1] in ALLOWED:
            names.append(said[0])
    return [w for w in messages if not substituted(w)], [w for w in names if not substituted(w)]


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


def _denied(tool_input: Mapping[str, Any], command: str, cfg: Config) -> str | None:
    text = json.dumps(tool_input, ensure_ascii=False).replace("\\/", "/")
    for form in protected_forms(cfg):
        if _names(text, form):
            return LEDGER.format(dir=form)
    return CLI if _cli_use(command) else None


def blocked(tool: str, tool_input: Mapping[str, Any], cfg: Config) -> str | None:
    """Why the agent's call is denied, or None."""
    if not cfg.hooks_guard:
        return None
    # Whatever the tool: Monitor, PowerShell and MCP terminals take a command too.
    command = tool_input.get("command")
    command = command if isinstance(command, str) else ""
    reason = _denied(tool_input, command, cfg)
    if reason is None or tool not in POSIX_SHELLS:
        return reason
    messages, names = _mentions(command)
    command = _without(command, messages)
    return _denied({**tool_input, "command": command}, _without(command, names), cfg)
