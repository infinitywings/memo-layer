"""Whether the memory is working, and telling the user when it is not.

A hook never breaks the agent and the miner runs in the background, so a
failure of either is invisible. Both leave a trace here, `doctor` prints it,
and the next session start says it in one line, once a day for each cause. So
it does when a rule the user stated is not in force or their check cannot run.

Neither may show what a session or a model said: the agent may run `doctor`.
A cause is therefore a phrase from this file, an exception's type or the
operating system's own words, never a message that could quote its input.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rka_memory.config import Config
from rka_memory.domain import DELIVERABLE, OUTCOME_CHECK, Event, Kind
from rka_memory.kernel import views
from rka_memory.ledger.checks import cannot_run
from rka_memory.miner.dedup import in_users_words
from rka_memory.world import World

if TYPE_CHECKING:
    from rka_memory.miner.miner import MineResult
    from rka_memory.service import Memory

HOOK_ERRORS = "hook-errors.log"  # bin/rka-memory writes to it too, when uv fails
MINER_LAST = "miner-last.json"
TOLD = "told.json"

_ERROR_HEAD = re.compile(r"^--- (\S+) (\S+)$")
_EXCEPTION = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Warning|Exit|Interrupt))\b")


def hook_errors(log: Path) -> tuple[int, str | None, str | None, str | None]:
    """Count, and the time, hook event and exception type of the latest error."""
    count, when, event, kind = 0, None, None, None
    try:
        with open(log, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                head = _ERROR_HEAD.match(line)
                if head:
                    count, when, event, kind = count + 1, head.group(1), head.group(2), None
                    continue
                found = _EXCEPTION.match(line)
                if found and count:
                    kind = found.group(1)
    except OSError:
        pass
    return count, when, event, kind


def named(err: Exception) -> str:
    """What went wrong, without the exception's message."""
    if isinstance(err, OSError) and err.errno:
        return os.strerror(err.errno)
    return type(err).__name__


# What a failed model call said, in words of our own. The call's message can
# hold what the model or the endpoint answered.
_MINER_SAID: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"CLI not found on PATH"), "its command was not found"),
    (re.compile(r"timed out after"), "it timed out"),
    (re.compile(r"/login|log ?in\b|logged out|authenticat|oauth|token (?:has )?expired|unauthorized|api key|HTTP 40[13]", re.IGNORECASE), "it says to log in"),
    (re.compile(r"rate.?limit|usage limit|quota|HTTP 429", re.IGNORECASE), "it reached a usage limit"),
    (re.compile(r"unreachable"), "its endpoint could not be reached"),
    (re.compile(r"no output"), "it answered nothing"),
)


def miner_said(detail: str) -> str:
    return next((words for pattern, words in _MINER_SAID if pattern.search(detail)), "the model call failed")


def _read(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write(path: Path, obj: dict[str, Any]) -> None:
    """Best effort: this file reports trouble and must not add to it."""
    with contextlib.suppress(OSError):
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(obj, fh)
            os.replace(tmp, path)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


def _miner_ran(cfg: Config, failure: str | None) -> None:
    _write(cfg.ledger_dir / MINER_LAST, {"ts": datetime.now(UTC).isoformat(), "failure": failure})


def mine(memory: Memory, session_id: str, force: bool = False) -> MineResult:
    """Mine a session and keep whether the model gave a usable answer. A run
    that called no model says nothing about it and leaves the last one standing."""
    from rka_memory.miner import miner

    cfg = memory.cfg
    try:
        result = miner.mine_session(memory, session_id, force=force)
    except Exception as err:
        _miner_ran(cfg, f"it stopped with {named(err)}")
        raise
    if cfg.miner_backend == "none":
        return result  # off by the user's choice
    if result.status is miner.MineStatus.NO_OUTPUT and miner_name(cfg) == NO_CLI:
        _miner_ran(cfg, "neither the claude nor the codex command was found")
    elif result.status in (miner.MineStatus.BACKEND_ERROR, miner.MineStatus.NO_OUTPUT):
        _miner_ran(cfg, miner_said(result.detail))
    elif result.status is miner.MineStatus.PARSE_ERROR:
        _miner_ran(cfg, "its answer could not be read")
    elif result.status is miner.MineStatus.MINED:
        _miner_ran(cfg, None)
    return result


NO_CLI = "auto -> none"


def miner_name(cfg: Config) -> str:
    """The configured backend, and what `auto` finds here."""
    if cfg.miner_backend != "auto":
        return cfg.miner_backend
    for cli in ("claude", "codex"):
        if shutil.which(cli):
            return f"auto -> {cli}_cli"
    return NO_CLI


def miner_last(cfg: Config) -> tuple[str | None, str | None]:
    """(when the miner last asked its model, why that failed); (None, None) before the first time."""
    last = _read(cfg.ledger_dir / MINER_LAST)
    when, failure = last.get("ts"), last.get("failure")
    return (when, failure if isinstance(failure, str) else None) if isinstance(when, str) else (None, None)


def _did_not_run(world: World, last: Event | None) -> bool:
    """The project's last check failed with an error of its own and printed
    nothing: an interpreter that is gone, a sandbox the system refuses."""
    if last is None or last.payload.get("passed") is not False or not last.payload.get("error"):
        return False
    return not any(e.kind is Kind.TOOL_RESULT and e.payload.get("tool") == OUTCOME_CHECK and world.before(last.id, e.id)
                   for e in world.session(last.session_id).events)


def in_log(memory: Memory, world: World, project: str | None, now: datetime | None = None) -> dict[str, str]:
    """What the log says is not working for the user, by cause and in counts:
    rules they stated that are not in force, said once after each change, and
    a check of theirs that cannot run in `project`. A session start passes the
    `now` its other labels have, so that they serve here too."""
    cfg, out = memory.cfg, {}
    held = not cfg.mistakes and any(r.rung not in DELIVERABLE and in_users_words(r, world) for r in world.records.values())
    rules = views.unsettled(world, memory.labels(world, now), cfg) if held else []
    moved = max((m.ts for rid in rules for m in world.records[rid].history[-1:]), default="")
    if moved > str(_read(cfg.ledger_dir / TOLD).get("rules") or ""):
        s, are, them = ("", "is", "it") if len(rules) == 1 else ("s", "are", "them")
        out["rules"] = f"{len(rules)} rule{s} you stated {are} not in force; `rka-memory status` lists {them}"
    pin = world.pins.get(project or "")
    if project and (cfg.outcome.command or pin and pin.payload.get("tests")):
        if cannot_run(cfg, Path(project)) or _did_not_run(world, views.last_check(world, project)):
            out["check"] = "your check could not run, so sessions are not being tested; `rka-memory tests status` says why"
    return out


def _troubles(log_dir: Path, cfg: Config | None, failed: str | None, told: dict[str, Any], found: dict[str, str]) -> dict[str, str]:
    """What is wrong now, by cause. `found`: what the log says of it (`in_log`)."""
    out = {}
    if cfg is not None and cfg.mistakes:
        more = f", and {len(cfg.mistakes) - 1} more" if len(cfg.mistakes) > 1 else ""
        out["config"] = f"the config file has a mistake ({cfg.mistakes[0]}{more}), so no notes are given and nothing is learned until it is fixed"
    if failed is not None:
        out["hooks"] = f"the hook of this session's start failed ({failed})"
    else:
        _, when, event, kind = hook_errors(log_dir / HOOK_ERRORS)
        if when is not None and when > str(told.get("hooks") or ""):
            out["hooks"] = f"a {event} hook failed on {when[:10]} ({kind or 'unknown error'}), so part of a session was not recorded"
    if cfg is not None and cfg.miner_backend != "none":
        failure = miner_last(cfg)[1]
        if failure:
            out["miner"] = f"the miner failed ({failure}), so nothing is learned from past sessions"
    return out | found


def notice(
    log_dir: Path, cfg: Config | None, failed: str | None = None, now: datetime | None = None, found: dict[str, str] | None = None
) -> str | None:
    """The line a session start shows the user: what stopped working since it
    last said so, at most once a day for each cause, but for the user's rules,
    which `in_log` names only when one changed. `failed` is what stopped
    the session start's own hook. When the disk is full it cannot remember
    what it said, and says it again."""
    now = now or datetime.now(UTC)
    try:
        told = _read(log_dir / TOLD)
        fresh = {
            cause: words for cause, words in _troubles(log_dir, cfg, failed, told, found or {}).items()
            if cause == "rules" or str(told.get(cause) or "")[:10] != now.isoformat()[:10]
        }
        if not fresh:
            return None
        _write(log_dir / TOLD, {**told, **dict.fromkeys(fresh, now.isoformat())})
    except Exception:  # the last resort must not fail the hook
        return f"rka-memory: the hook of this session's start failed ({failed}). Run `rka-memory doctor`." if failed else None
    return f"rka-memory: {'; '.join(fresh.values())}. Run `rka-memory doctor`."
