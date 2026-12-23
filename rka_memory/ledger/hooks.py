"""Claude Code hook entrypoint: `rka-memory hook <Event>` with the payload on stdin.

A hook must never break Claude Code, so `main` swallows every exception into
`hook-errors.log` and always returns 0. The next session start tells the user
(rka_memory/ledger/health.py).
"""

from __future__ import annotations

import ast
import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

from rka_memory import commands, notepad, review
from rka_memory import config as config_mod
from rka_memory.commands import CommandError
from rka_memory.domain import (
    Actor,
    Event,
    FieldConstraint,
    Integrity,
    Kind,
    Observed,
    RecordKind,
    RecordSpec,
    Scope,
    State,
    clock_now,
    collapse,
    derived_id,
    integrity,
    parse_ts,
)
from rka_memory.ledger import checks as runner_checks
from rka_memory.ledger import guard, health, signals
from rka_memory.ledger import state as state_mod
from rka_memory.ledger.adapters import claude_code as adapter
from rka_memory.ledger.jsonl import open_private
from rka_memory.service import Memory
from rka_memory.skills.export import bring_up_to_date
from rka_memory.world import World

DISABLE_ENV = "RKA_MEMORY_DISABLE"
CATCHUP_MINES = 3

Output = dict[str, Any] | None


def _cli(*args: str) -> list[str]:
    # -I: hooks run in the project directory, and plain `-m` would import a
    # `rka_memory/` package planted there instead of the installed one.
    return [sys.executable, "-I", "-m", "rka_memory.cli", *args]


def spawn(commands: list[list[str]], log_path: Path) -> None:
    """Run `commands` one after another in a detached process."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open_private(log_path) as log:
        subprocess.Popen(
            ["/bin/sh", "-c", "; ".join(shlex.join(c) for c in commands)],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "_"


def _pending(memory: Memory, session_id: str) -> Path:
    return memory.cfg.ledger_dir / "pending" / _safe(session_id)


def _state_file(memory: Memory, session_id: str) -> Path:
    return _pending(memory, session_id) / "_state.json"


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "w") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _log_state(memory: Memory, session_id: str, *events: Event) -> State:
    """Log events that give the session its state, and keep that state where
    the tool hooks find it: one runs before and after every tool call, and may
    not read the log for it. All under one lock, with the old state gone
    first. So a hook killed on the way leaves none, and the next tool call
    reads the log; and of a start and a prompt at the same moment, the later
    to come keeps what both have logged."""
    path = _state_file(memory, session_id)
    with memory.ledger.exclusive("state", needed=False):
        path.unlink(missing_ok=True)
        memory.append(*events)
        state = memory.session_state(session_id)
        _write_json(path, state.to_json())
    return state


def _session_state(memory: Memory, session_id: str) -> tuple[State, str]:
    """The state a session runs in, as last kept, and its hash. Without it,
    as in a session the hooks were installed in the middle of, the log is read
    once, and what it says is kept: `{}`, with no hash, when it knows no start,
    whatever else it knows, so that the start is still logged (`_late_start`)."""
    path = _state_file(memory, session_id)
    kept = _read_json(path)
    if not isinstance(kept, dict):
        memory.current()  # the long read, before any other hook has to wait for the lock
        with memory.ledger.exclusive("state", needed=False):
            kept = _read_json(path)
            if not isinstance(kept, dict):
                session = memory.current().sessions.get(session_id)
                kept = session.state.to_json() if session is not None and session.started is not None else {}
                _write_json(path, kept)
    state = State.from_json(kept)
    return state, state.hash() if kept else ""


def _context(event: str, text: str) -> Output:
    if not text:
        return None
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _block(reason: str) -> Output:
    return {"decision": "block", "reason": reason}


def _payload_model(payload: Mapping[str, Any]) -> str | None:
    model = payload.get("model")
    if isinstance(model, Mapping):
        model = model.get("id")
    return model if isinstance(model, str) and model else None


def _spawn_catchup(memory: Memory, world: World, session_id: str) -> None:
    """Mine earlier sessions that hold events no miner has covered (one that
    missed its SessionEnd mine, or was resumed after it), once they have been
    quiet for a miner timeout: a session still running, or still being mined
    by its own SessionEnd, must not be mined twice."""
    quiet_since = clock_now() - timedelta(seconds=memory.cfg.miner_timeout_seconds)
    finishing = {work.session_id for work in _endings(memory) if work.busy()}
    due = [
        s
        for s in world.sessions.values()
        if s.started is not None
        and s.id != session_id
        and world.to_mine(s.id)
        and parse_ts(s.events[-1].ts) <= quiet_since
        and s.id not in finishing
    ]
    due.sort(key=lambda s: world.position[s.started.id], reverse=True)
    if due:
        spawn([_cli("mine", s.id) for s in due[:CATCHUP_MINES]], memory.cfg.ledger_dir / "background.log")


def _detected(memory: Memory, payload: Mapping[str, Any]) -> State:
    model = _payload_model(payload) or adapter.transcript_model(adapter.read_transcript(payload.get("transcript_path")))
    return state_mod.detect(Path(payload.get("cwd") or os.getcwd()), memory.cfg, model)


def _late_start(memory: Memory, payload: Mapping[str, Any], world: World | None = None) -> bool:
    """Log the start of a session that no hook saw begin, and say whether it
    did: the plugin came while it ran, or its first hook was stopped. Without
    one its project is unknown, so its rules would hold in every project and
    its work would get no check. What the agent did before is unknown too, so
    nothing is taken as the session's beginning: the tests are not hashed, and
    their results in it are weak (`evidence.modified_sessions`), and no file
    that changed is credited to the user. Without `world` the state kept at
    the start answers for it, so that a tool call need not read the log; one
    kept as `{}` knows of no start (`_session_state`), and answers nothing."""
    sid = adapter.session_id(payload)
    if world is None:
        kept = _read_json(_state_file(memory, sid))
        if isinstance(kept, dict) and kept:
            return False
        world = memory.current()
    if sid in world.sessions and world.sessions[sid].started is not None:
        return False
    state = _detected(memory, payload)
    _log_state(memory, sid, adapter.session_start_event({**payload, "source": "late"}, state, state.model_id))
    return True


def on_session_start(memory: Memory, payload: Mapping[str, Any]) -> Output:
    sid = adapter.session_id(payload)
    _await_checks(memory, payload)
    world = memory.current()
    known = world.sessions.get(sid)
    if known is not None and known.started is not None:
        state, changes = known.state, []
    else:
        state = _detected(memory, payload)
        changes = signals.detect_file_changes(world, sid, state, memory.cfg)
    state = _log_state(memory, sid, adapter.session_start_event(payload, state, state.model_id), *changes)
    # One moment for the whole hook, so that the log is labelled once for it.
    now = clock_now()
    _start_checks(memory, sid, state, now)
    if not memory.cfg.mistakes:
        memory.gate(session_id=sid, now=now)
        _skills_in_line(memory, now)
    # Before the packet, whose coins and delivery would have the log labelled anew.
    memory.troubles = health.in_log(memory, memory.current(), state.project, now)
    packet = memory.deliver(sid, state, channel="session_start", now=now)
    if memory.cfg.hooks_background == "spawn" and not memory.cfg.mistakes:
        _spawn_catchup(memory, world, sid)
    text = packet.render()
    if text:
        text += f"\n(rka-memory session id: {sid}; pass it as session_id to memory_* tools.)"
    return _context("SessionStart", text)


def _skills_in_line(memory: Memory, now: datetime) -> None:
    """At every start, not only when the gate moved something: a skill file may
    have been out of reach when it did, or the hook may have died between the
    two. The packet does not wait for this or fail with it."""
    try:
        bring_up_to_date(memory, now=now, limit=EXPORT_WAIT)
    except TimeoutError:
        pass  # another process is at it, and the next start looks again
    except Exception:
        log_error(memory.cfg.ledger_dir, "SessionStart", "skill files")


def _snapshot_file(memory: Memory, session_id: str) -> Path:
    return _pending(memory, session_id) / "_checks.json"


def _seen_file(memory: Memory, session_id: str) -> Path:
    return _pending(memory, session_id) / "_seen.json"


def _start_checks(memory: Memory, session_id: str, state: State, now: datetime) -> None:
    """Before the session's packet is built: hash the files whose change makes
    its test results weak, and check the citations of every record that could
    apply here, so the packet reads only logged checks (DESIGN_V2 8)."""
    if not state.project:
        return
    from rka_memory.miner.miner import could_apply  # the miner is not loaded for a tool call

    snap = runner_checks.snapshot(Path(state.project), memory.cfg)
    _write_json(_snapshot_file(memory, session_id), snap)
    _write_json(_seen_file(memory, session_id), snap)
    world = memory.current()
    labels = memory.labels(world, now)
    cited = [
        r for r in world.records.values()
        if r.spec.cites and not labels.by_id[r.id].withdrawn and could_apply(r.scope, state)
    ]
    memory.append(*runner_checks.citation_events(cited, state, session_id))


def _last_test_passed(world: World, session_id: str) -> bool:
    results = [e for e in world.session(session_id).events if e.kind is Kind.TEST_RESULT]
    return bool(results) and results[-1].payload.get("passed") is True


def _end_check(memory: Memory, session_id: str, before: Any) -> Event | None:
    """The session's tests against how they stood at its start, marked as
    owing an isolation re-run if it only added tests and its last test run
    passed (rule 2): a new test can make another pass by changing shared
    state. `before` is the start's snapshot."""
    world = memory.current()
    state = memory.session_state(session_id, world)
    if not isinstance(before, dict) or not state.project:
        return None
    after = runner_checks.snapshot(Path(state.project), memory.cfg)
    changed, added = runner_checks.changes(before, after)
    due = not changed and bool(added) and _last_test_passed(world, session_id)
    return runner_checks.modification_event(before, after, session_id, state, isolation_due=due)


def _isolation_check(memory: Memory, session_id: str, end: Event, still_its: Callable[[], bool] | None = None) -> Event:
    state = memory.session_state(session_id)
    return runner_checks.isolation_event(
        Path(state.project or "."), memory.cfg, session_id, state, end.payload["added"],
        # One result for each end that owes one: with an id for the session, a resumed session's second would be dropped.
        derived_id("ev", "isolation", session_id, end.id), still_its,
    )


def _due(session_id: str, state: State) -> Event:
    return Event.new(Kind.CHECK, Actor.RUNNER, session_id, {"check": "outcome", "status": "due"}, state_hash=state.hash())


def _outcome_check(
    memory: Memory, session_id: str, marked: bool = False, still_its: Callable[[], bool] | None = None
) -> list[Event]:
    """The user's outcome check (DESIGN_V2 5.3), after the agent's last
    action and before the session is mined, so the miner sees what it
    printed. Its due mark goes into the log first, unless it is there
    already (`marked`): a process killed during the check leaves the session
    owing a result, which counts against promotion."""
    world = memory.current()
    state = memory.session_state(session_id, world)
    pinned = world.pins.get(state.project or "")
    if not state.project or not (memory.cfg.outcome.command or pinned):
        return []
    if not marked:
        memory.append(_due(session_id, state))
    pin = dict(pinned.payload) if pinned else None
    return runner_checks.outcome_events(Path(state.project), memory.cfg, session_id, state, pin=pin, still_its=still_its)


def _check_words(printed: Event, cfg: Any) -> list[str]:
    """What the failing check said that the user declared (DESIGN_V3 3.3):
    each message of `checks.outcome.messages` it printed, as the user wrote
    it, and the sentence of each pinned test the runner saw fail
    (docs/E5.md). The kernel checks each against the declaration again."""
    output = collapse(str(printed.payload.get("output") or ""))
    reported = [s for s in printed.payload.get("failed") or () if isinstance(s, str)]
    return [*dict.fromkeys(m for m in map(collapse, cfg.outcome.messages) if m in output), *reported]


def _check_record(memory: Memory, session_id: str, outcome: list[Event]) -> list[Event]:
    """DESIGN_V3 3.3: when the user's check fails, the runner, not the miner,
    proposes what it printed as a constraint, and links the output to it with
    the quote. One record per project and wording, so it reaches L2 when the
    same words fail a second session. Attested validation only."""
    cfg = memory.cfg
    printed = next((e for e in outcome if integrity(e) is Integrity.CHECK), None)
    if cfg.gate.validation != "attested" or printed is None or printed.payload.get("exit_code") in (0, None):
        return []
    project = memory.session_state(session_id).project
    if not project:
        return []
    known = memory.current().records
    new = []
    said = _check_words(printed, cfg)
    for words in said:
        rid = derived_id("r", "check", project, words)
        if rid not in known:
            # A message that is only a part of another, or the words of a pinned test that failed, says nothing more.
            if any(words != other and words in other for other in said):
                continue
            spec = RecordSpec(rid, RecordKind.CONSTRAINT, words, Scope(project=FieldConstraint(frozenset({project}))))
            new.append(Event.new(Kind.RECORD_PROPOSED, Actor.RUNNER, session_id, spec.to_json()))
        link = {"record_id": rid, "event_id": printed.id, "polarity": "support", "reason": "the user's check printed it",
                "statement": {"quote": words}}
        new.append(Event.new(Kind.EVIDENCE_LINKED, Actor.RUNNER, session_id, link))
    return new


SETUP_COMMAND_CHARS = 200
_CD_PROJECT = re.compile(r"^cd \.\s*(?:;|&&)\s*")
_OUTPUT_FILTER = re.compile(r"(?:\s*2>&1)?(?:\s*\|\s*(?:tail|head|grep)\b[^|;&]*)*\s*$")


def _plain_test_run(command: str, cfg: Any) -> bool:
    """The obvious way to run the tests: one configured runner and its
    arguments, whatever they are, perhaps from the project's root and with
    its output cut down."""
    argv = adapter.command_argv(_OUTPUT_FILTER.sub("", _CD_PROJECT.sub("", command)))
    wanted = [w for w in map(adapter.command_argv, cfg.test_commands) if w]
    return argv is not None and any(argv[: len(w)] == w for w in wanted)


_ENV_SHOWN = re.compile(r"(?:PYTHONPATH|NODE_PATH)=([\w./:-]+)")


def _dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else ""


def _pytest_main(node: ast.AST) -> bool:
    """`pytest.main()` or `pytest.main([...])` with string literals only."""
    if not (isinstance(node, ast.Call) and _dotted(node.func) == "pytest.main" and not node.keywords and len(node.args) <= 1):
        return False
    return all(isinstance(a, ast.List | ast.Tuple) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in a.elts)
               for a in node.args)


def _pytest_one_liner(code: str) -> bool:
    """`python -c` code that does nothing but put places inside the project
    on the import path and run pytest: imports of sys and pytest, calls of
    sys.path.insert or sys.path.append with a literal path inside the
    project, and pytest.main with literal arguments, bare or inside sys.exit
    or SystemExit. Any other statement is other code, and is refused."""
    try:
        body = ast.parse(code).body
    except (SyntaxError, ValueError):
        return False
    ran = False
    for stmt in body:
        if isinstance(stmt, ast.Import) and all(a.name in ("sys", "pytest") and a.asname is None for a in stmt.names):
            continue
        call = stmt.value if isinstance(stmt, ast.Expr) else stmt.exc if isinstance(stmt, ast.Raise) and stmt.cause is None else None
        if not isinstance(call, ast.Call) or call.keywords:
            return False
        name, args = _dotted(call.func), call.args
        if name in ("sys.path.insert", "sys.path.append") and isinstance(stmt, ast.Expr):
            place = args[-1] if len(args) == (2 if name.endswith("insert") else 1) else None
            index_ok = name.endswith("append") or (isinstance(args[0], ast.Constant) and isinstance(args[0].value, int))
            if not (index_ok and isinstance(place, ast.Constant) and isinstance(place.value, str) and _inside(place.value)):
                return False
        elif (isinstance(stmt, ast.Expr) and _pytest_main(call)) or (name in ("sys.exit", "SystemExit") and len(args) == 1 and _pytest_main(args[0])):
            ran = True
        else:
            return False
    return ran


def _inside(rel: str) -> bool:
    return bool(rel) and not rel.startswith(("-", "~", "/")) and ".." not in Path(rel).parts


def _shown_way(command: str, cfg: Any) -> bool:
    """A way to run the tests whose whole effect is on the line the user will
    read: steps into directories of the project, then one command, which is a
    configured runner, perhaps with a search path set to places inside the
    project, or `python -c` with code that only sets the import path and runs
    pytest (`_pytest_one_liner`). Nothing else
    passes: no other program before or after, no pipe but the output filter
    at the end, no redirection, no substitution. A list of what is allowed,
    not of what is not (security review, 2026-12-05)."""
    if "#" in command:
        # shlex and the shell do not agree on where a comment starts.
        return False
    lex = shlex.shlex(_OUTPUT_FILTER.sub("", command), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        tokens = list(lex)
    except ValueError:
        return False
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in ("&&", ";"):
            segments.append([])
        elif set(token) <= set("();<>|&"):
            return False
        else:
            segments[-1].append(token)
    *moves, last = segments
    if any(len(move) != 2 or move[0] != "cd" or not _inside(move[1]) for move in moves):
        return False
    while last and ENV_NAME.match(last[0]):
        shown = _ENV_SHOWN.fullmatch(last[0])
        if shown is None or not all(_inside(place) for place in shown.group(1).split(":")):
            return False
        last = last[1:]
    if len(last) == 3 and last[0] in ("python", "python3") and last[1] == "-c":
        return _pytest_one_liner(last[2])
    argv = adapter.command_argv(shlex.join(last)) if last else None
    wanted = [w for w in map(adapter.command_argv, cfg.test_commands) if w]
    return argv is not None and any(argv[: len(w)] == w for w in wanted)


ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def _setup_record(memory: Memory, session_id: str) -> list[Event]:
    """docs/DESIGN_V4.md Section 4: when the obvious way to run the tests
    ran none in a session, and a later command that is not that way and
    whose whole effect is on the line (`_shown_way`) ran them, the runner proposes the pair as a record, in a
    fixed sentence around the two commands. Two plain runs that differ in
    their arguments say nothing: whatever changed between them was not the
    command. The agent chose both commands, so the record waits for the
    user's typed confirm and reaches no agent before. One waits at a time in
    a project."""
    world = memory.current()
    state = memory.session_state(session_id, world)
    project = state.project
    if not memory.cfg.setup_records or not project:
        return []

    def shown(command: str) -> str | None:
        for root in {project, os.path.realpath(project)}:
            command = command.replace(root, ".")
        command = command.strip()
        # One line, short, and nothing the shell would expand.
        # The user reads this in a terminal and decides on it, so nothing in it may move the cursor or hide text:
        # printable characters only. And nothing that runs a second program the line does not show.
        fits = command and command.isprintable() and "`" not in command and "$" not in command and len(command) <= SETUP_COMMAND_CHARS
        return command if fits else None

    runs = [(e, shown(str(e.payload.get("command") or ""))) for e in world.session(session_id).events
            if e.kind is Kind.EXIT_CODE and isinstance(e.payload.get("tests_seen"), int)]
    cfg = memory.cfg
    failed = next((i for i, (e, text) in enumerate(runs) if text and e.payload["tests_seen"] == 0 and _plain_test_run(text, cfg)), None)
    if failed is None:
        return []
    worked = next(((e, text) for e, text in runs[failed + 1 :]
                   if text and e.payload["tests_seen"] > 0 and e.payload.get("code") == 0
                   and not _plain_test_run(text, cfg) and _shown_way(text, cfg)), None)
    if worked is None:
        return []
    waiting = review.answered(world)
    if any(r.spec.observed is not None and r.id not in waiting and r.scope.covers(state)
           for r in world.records.values()):
        return []
    seen = Observed(session_id, runs[failed][1], worked[1], worked[0].payload["tests_seen"])
    rid = derived_id("r", "setup", project, seen.worked)
    if rid in world.records:
        return []
    content = f"In this project `{seen.failed}` ran no tests, and `{seen.worked}` ran them ({seen.passed} passed)."
    spec = RecordSpec(rid, RecordKind.FACT, content, Scope(project=FieldConstraint(frozenset({project}))), observed=seen)
    link = {"record_id": rid, "event_id": worked[0].id, "polarity": "support", "reason": "the runner saw tests run after it"}
    return [Event.new(Kind.RECORD_PROPOSED, Actor.RUNNER, session_id, spec.to_json()),
            Event.new(Kind.EVIDENCE_LINKED, Actor.RUNNER, session_id, link)]


def _rkm_command(memory: Memory, session_id: str, prompt: str) -> Output:
    try:
        return _block(commands.run(memory, prompt, session_id))
    except CommandError as err:
        return _block(str(err))


def _has_prompt(world: World, session_id: str) -> bool:
    return session_id in world.sessions and any(ev.kind is Kind.USER_MSG for ev in world.sessions[session_id].events)


def _before_prompt(memory: Memory, session_id: str) -> tuple[World, State]:
    """What a prompt is held against, and the state it comes in. A session's
    first prompt gets a packet, for which the whole log is read. A later one
    is only looked up among the prompts before it (`signals.detect_repeat`),
    so for it the log is read for who started where and what they typed. The
    first prompt also gives the kept state its task class, which tells them
    apart; if the log then holds no prompt of the session, it is read whole."""
    state, _ = _session_state(memory, session_id)
    if state.task_class is not None:
        world = memory.prompts()
        if _has_prompt(world, session_id):
            return world, state
    world = memory.current()
    return world, memory.session_state(session_id, world)


def on_user_prompt_submit(memory: Memory, payload: Mapping[str, Any]) -> Output:
    sid = adapter.session_id(payload)
    prompt = adapter.prompt_text(payload)
    author = adapter.prompt_author(memory.cfg, os.environ)
    # Only a person's prompt is a verdict or a repeat. A program's prompt may
    # be someone else's text, and a scheduled one comes again every run.
    typed = author is Actor.USER
    if typed and signals.RKM_COMMAND.match(prompt):
        return _rkm_command(memory, sid, prompt)
    world, state = _before_prompt(memory, sid)
    if _late_start(memory, payload, world):
        world, state = _before_prompt(memory, sid)
    first = not _has_prompt(world, sid)
    msg = adapter.user_msg_event(payload, memory.cfg, state.hash(), author)
    new = [msg]
    repeat = signals.detect_repeat(world, msg, memory.cfg) if typed else None
    if repeat is not None:
        new.append(repeat)
    if not first:
        memory.append(*new)
        return None
    task = state_mod.classify_task(prompt, memory.cfg)
    state = _log_state(memory, sid, *new, adapter.task_class_judgment(sid, task, state.hash()))
    world = memory.current()
    packet = memory.deliver(
        sid, state, channel="prompt", exclude=frozenset(world.delivered_in(sid)), world=world
    )
    return _context("UserPromptSubmit", packet.render())


def on_pre_tool_use(memory: Memory, payload: Mapping[str, Any]) -> Output:
    use = adapter.ToolUse.parse(payload, failed=False)
    reason = guard.blocked(use.tool, use.tool_input, memory.cfg)
    if reason:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}
    if use.tool == "Bash" and use.tool_use_id:
        # When the command starts: the files it leaves changed are snapshot
        # after it, for taint (DESIGN_V3 3.2).
        _write_json(_pending(memory, use.session_id) / f"{_safe(use.tool_use_id)}.json", {"started_ns": time.time_ns()})
        return None
    path = adapter.written_path(use.tool, use.tool_input, payload.get("cwd"))
    if path is not None and use.tool_use_id:
        stash = _pending(memory, use.session_id) / f"{_safe(use.tool_use_id)}.json"
        project = _session_state(memory, use.session_id)[0].project
        key = _snapshot_key(path, project) if project else None
        # Taken from the file the write reaches, so a write through a link is
        # compared as that file (_step_check reads the same key afterwards).
        pre = runner_checks.entry(Path(key), memory.cfg) if key else None
        _write_json(stash, {"path": path, "pre_hash": signals.file_hash(path), "key": key, "pre": pre})
    return None


def _tracked_file(memory: Memory, session_id: str) -> Path:
    return _pending(memory, session_id) / "_tracked.json"


def _on_tool(memory: Memory, payload: Mapping[str, Any], *, failed: bool) -> Output:
    use = adapter.ToolUse.parse(payload, failed=failed)
    _late_start(memory, payload)
    stash = _pending(memory, use.session_id) / f"{_safe(use.tool_use_id)}.json" if use.tool_use_id else None
    pre = _read_json(stash) if stash else None
    path = adapter.written_path(use.tool, use.tool_input, payload.get("cwd"))
    state, state_hash = _session_state(memory, use.session_id)
    post_hash = _snapshot(memory, state.project, [path])[path] if path and not failed else None
    events = adapter.tool_events(
        payload,
        memory.cfg,
        failed=failed,
        state_hash=state_hash,
        pre_hash=pre.get("pre_hash", "unknown") if isinstance(pre, dict) else "unknown",
        post_hash=post_hash,
        store=lambda text: signals.store_text(text, memory.cfg),
    )
    tests = None
    if use.tool == "Bash":
        tests = runner_checks.snapshot(Path(state.project), memory.cfg) if state.project else {}
        # dsh sends the start with the result; Claude Code's PreToolUse hook
        # stashed it. Without either, what the command wrote is unknown.
        started = payload.get("started_ns")
        if not isinstance(started, int) and isinstance(pre, dict):
            started = pre.get("started_ns")
        if isinstance(started, int):
            events += _shell_snapshots(memory, payload, state.project, started, state_hash, tests)
        else:
            events.append(adapter.snapshot_event(payload, None, None, False, state_hash))
    decision = None
    if not failed:
        decision = adapter.decision_event(payload, state, memory.cfg, state_hash)
    check = _step_check(memory, use, state, path, pre.get("pre") if isinstance(pre, dict) and "key" in pre else _NO_ENTRY, tests)
    tracked_path = _tracked_file(memory, use.session_id)
    # Parallel tool calls of one session share this file. A path lost from it
    # would later read as the user's edit, and so would a write logged in
    # another order than the file has it: both change under one lock.
    with memory.ledger.exclusive("tracked", needed=False):
        tracked = _read_json(tracked_path)
        tracked = tracked if isinstance(tracked, dict) else {}
        if use.tool == "Bash":
            # Re-hash what the agent wrote so far: a change made by its own shell
            # command is the agent's, and must not later be credited to the user.
            for written, now in _rewritten(memory, state.project, tracked).items():
                events.append(adapter.shell_write_event(payload, written, tracked[written], now, state_hash))
                tracked[written] = now
        if path and post_hash is not None:
            tracked[path] = post_hash
        memory.append(*(_mark_unkept(e, memory) for e in (*events, decision, check) if e is not None))
        if tracked:
            _write_json(tracked_path, tracked)
    if stash:
        stash.unlink(missing_ok=True)
    return None


_NO_ENTRY = object()


def _snapshot(memory: Memory, project: str | None, paths: list[str]) -> dict[str, str]:
    """Hash files the agent wrote and keep the content of those that may be
    copied. The user may have put a key into one since."""
    private = signals.private_files(Path(project), [Path(p) for p in paths]) if project else set()
    return {p: signals.snapshot(p, memory.cfg, private=Path(p) in private) for p in paths}


def _rewritten(memory: Memory, project: str | None, tracked: Mapping[str, str]) -> dict[str, str]:
    """The files that no longer hold what the agent last wrote there, with the hash of what they hold now."""
    return _snapshot(memory, project, [p for p, last in sorted(tracked.items()) if signals.file_hash(p) != last])


def _mark_unkept(ev: Event, memory: Memory) -> Event:
    """A written file whose content is not in the store: one that may not be
    copied leaves its marks, and one too large counts as unknown content,
    because taint cannot read it (DESIGN_V3 3.2)."""
    sha = ev.payload.get("post_hash")
    if ev.kind is not Kind.FILE_WRITE or not isinstance(sha, str) or sha == signals.ABSENT or signals.stored(sha, memory.cfg):
        return ev
    now, marks = signals.marked(str(ev.payload.get("path") or ""), memory.cfg)
    marks = marks if now == sha else None
    return replace(ev, payload={**ev.payload, **({"marks": marks} if marks else {"unstored": True})})


def _shell_snapshots(memory: Memory, payload: Mapping[str, Any], project: str | None, started_ns: int, state_hash: str, tests: dict[str, dict]) -> list[Event]:
    """Every file in the project a shell command left changed, kept for
    taint; past the walk's caps, one event saying the rest is unknown. A
    `.env` file or one git ignores leaves only its marks, and a project that
    is the home directory is not walked: what changes there is every
    program's. The event for the rest still names the changed files among
    `tests`, the project's test files and test configuration, by their hash:
    a pin must not take them for the user's (`Memory.pin_tests`)."""

    def rest() -> Event:
        ev = adapter.snapshot_event(payload, None, None, False, state_hash)
        changed = {p: found["hash"] for p, found in sorted(tests.items()) if signals.touched(Path(p), started_ns)}
        return replace(ev, payload={**ev.payload, "tests": changed}) if changed else ev

    if not project or signals.holds_home(Path(project)):
        return [rest()]
    changed, complete = signals.changed_since(Path(project), started_ns, memory.cfg.ledger_dir)
    private = signals.private_files(Path(project), changed)
    out = []
    for path in changed:
        try:
            sha, marks = signals.marked(path, memory.cfg) if path in private else (signals.snapshot(path, memory.cfg), None)
        except OSError:  # not readable by this user
            sha, marks = None, None
        kept = marks is not None or (sha is not None and signals.stored(sha, memory.cfg))
        ev = adapter.snapshot_event(payload, str(path), sha, kept, state_hash)
        out.append(replace(ev, payload={**ev.payload, "marks": marks}) if marks else ev)
    if not complete:
        out.append(rest())
    return out


def on_assistant_message(memory: Memory, payload: Mapping[str, Any]) -> Output:
    """dsh: one assistant message's text, logged for taint."""
    sid = adapter.session_id(payload)
    text = str(payload.get("text") or "")
    if text.strip():
        key = f"{payload.get('turn')}.{payload.get('step')}.{hashlib.sha256(text.encode()).hexdigest()[:16]}"
        memory.append(adapter.reply_event(sid, key, text, memory.cfg, lambda t: signals.store_text(t, memory.cfg)))
    return None


def on_stop(memory: Memory, payload: Mapping[str, Any]) -> Output:
    """Claude Code: the replies of the turn that just ended, read from the
    transcript and logged once each, for taint."""
    sid = adapter.session_id(payload)
    known = {ev.id for ev in memory.ledger.events_with(json.dumps(sid, ensure_ascii=False))}
    store = lambda t: signals.store_text(t, memory.cfg)  # noqa: E731
    new = [adapter.reply_event(sid, key, text, memory.cfg, store)
           for key, text in adapter.transcript_replies(adapter.read_transcript(payload.get("transcript_path")))]
    memory.append(*(e for e in new if e.id not in known))
    return None


def _snapshot_key(path: str, project: str) -> str | None:
    """`path` spelled as runner_checks.snapshot spells it, or None outside the
    project (the tool payload's cwd and git's toplevel may differ by links)."""
    try:
        rel = Path(path).resolve().relative_to(Path(project).resolve())
    except (OSError, ValueError):
        return None
    return str(Path(project) / rel)


def _step_check(
    memory: Memory, use: adapter.ToolUse, state: State, path: str | None, pre: Any, tests: dict[str, dict] | None = None
) -> Event | None:
    """Compare what the call changed in the tests and test configuration with
    how they stood at the session's start, so each change is on record as it
    happens and a revert hides nothing (rule 2). A single-file write is seen
    from the entry taken just before it, so a change made since the previous
    call counts too; any other tool not known to be read-only (a shell
    command, a patch, an unknown tool) re-reads the whole project. Not
    caught: one command that edits a test, runs it and reverts the edit
    before it returns, and a backgrounded edit that a later write
    overwrites. `tests` is the project as just read, if it was."""
    start = _read_json(_snapshot_file(memory, use.session_id))
    seen_path = _seen_file(memory, use.session_id)
    seen = _read_json(seen_path)
    if not state.project or not isinstance(start, dict) or not isinstance(seen, dict):
        return None
    key = _snapshot_key(path, state.project) if path else None
    if path and pre is not _NO_ENTRY:
        if key is None:
            return None
        before = {k: v for k, v in seen.items() if k != key} | ({key: pre} if pre else {})
        post = runner_checks.entry(Path(key), memory.cfg)
        after = {k: v for k, v in before.items() if k != key} | ({key: post} if post else {})
        states, on = [seen, before, after], "write"
    elif use.tool in adapter.READ_ONLY_TOOLS:
        return None
    else:
        after = tests if tests is not None else runner_checks.snapshot(Path(state.project), memory.cfg)
        states, on = [seen, after], "shell"
    if after != seen:
        _write_json(seen_path, after)
    event_id = derived_id("ev", "modification", use.session_id, use.tool_use_id) if use.tool_use_id else None
    return runner_checks.step_check(start, states, use.session_id, state, on, event_id)


def _late_writes(memory: Memory, session_id: str) -> list:
    tracked = _read_json(_tracked_file(memory, session_id))
    if not isinstance(tracked, dict):
        return []
    state, state_hash = _session_state(memory, session_id)
    return [
        _mark_unkept(adapter.late_write_event(session_id, written, tracked[written], now, state_hash), memory)
        for written, now in _rewritten(memory, state.project, tracked).items()
    ]


def on_session_end(memory: Memory, payload: Mapping[str, Any]) -> Output:
    sid = adapter.session_id(payload)
    usage = adapter.reported_usage(payload) or adapter.transcript_usage(
        adapter.read_transcript(payload.get("transcript_path"))
    )
    if memory.cfg.hooks_background == "spawn":
        _end_and_hand_over(memory, sid, adapter.session_end_event(payload, usage))
        return None
    end = _end_check(memory, sid, _read_json(_snapshot_file(memory, sid)))
    # The end check goes into the log before the re-run starts, so a hook
    # killed during the re-run leaves the session marked as owing one.
    with memory.ledger.exclusive("tracked", needed=False):
        memory.append(*_late_writes(memory, sid), *([end] if end else []))
    rerun = [_isolation_check(memory, sid, end)] if end and end.payload.get("isolation") == "due" else []
    memory.append(*rerun)
    outcome = _outcome_check(memory, sid)
    memory.append(*outcome, *_check_record(memory, sid, outcome), *_setup_record(memory, sid), adapter.session_end_event(payload, usage))
    shutil.rmtree(_pending(memory, sid), ignore_errors=True)
    if memory.cfg.hooks_background == "inline" and not memory.cfg.mistakes:
        _mine_inline(memory, sid, _syncs(memory))
    _keep_notepad(memory, sid)
    return None


def _syncs(memory: Memory) -> bool:
    return memory.cfg.sync_on_session_end and bool(memory.cfg.core_project_id)


# How long a session's start waits for the check of the session before it in
# the same project, and how long a detached process may take to start.
START_WAIT_SECONDS = 10.0
SPAWN_GRACE_SECONDS = 5.0
EXPORT_WAIT = 1.0  # seconds a session start waits for another export of skill files


@dataclass(frozen=True)
class _Ending:
    """An ended session whose check a detached process owes: the session's
    pending directory, moved out of the way so that a resumed session starts
    its own. The process holds `_lock` for as long as it lives, so a killed
    one is told from one at work, and removes the directory when it is done.
    `_free` appears before that, once a session that starts in the project
    has nothing more to wait for."""

    path: Path
    session_id: str
    project: str | None
    end_id: str
    due_id: str | None

    @classmethod
    def read(cls, path: Path) -> _Ending | None:
        raw = _read_json(path / "_ending.json")
        return cls(path, raw["session_id"], raw["project"], raw["end_id"], raw["due_id"]) if isinstance(raw, dict) else None

    def busy(self) -> bool:
        try:
            with open(self.path / "_lock") as fh:
                fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            pass
        return self.path.is_dir() and self.age() < SPAWN_GRACE_SECONDS

    def awaited(self) -> bool:
        return not (self.path / "_free").exists() and self.busy()

    def let_go(self) -> None:
        (self.path / "_free").touch()

    def age(self) -> float:
        return time.time() - int(self.path.name.partition("-")[0]) / 1e9


def _endings_dir(memory: Memory) -> Path:
    return memory.cfg.ledger_dir / "ending"


def _endings(memory: Memory) -> list[_Ending]:
    """The sessions still being finished, in the order they ended."""
    folder = _endings_dir(memory)
    found = [_Ending.read(p) for p in sorted(folder.iterdir())] if folder.is_dir() else []
    return [e for e in found if e is not None]


def _wait_for(endings: list[_Ending], seconds: float) -> None:
    until = time.monotonic() + seconds
    while any(e.awaited() for e in endings) and time.monotonic() < until:
        time.sleep(0.05)


def _await_checks(memory: Memory, payload: Mapping[str, Any]) -> None:
    """A session that starts while the check of the one before it still runs
    in the same project waits a moment for it: the packet should know the
    verdict, and the check needs its copy of the project before anything here
    changes it. When the check takes longer the session starts without its
    verdict, which is logged under the session it judges."""
    endings = _endings(memory)
    if not endings:
        return
    project = str(state_mod.project_root(Path(payload.get("cwd") or os.getcwd())))
    _wait_for([e for e in endings if e.project == project], START_WAIT_SECONDS)
    for e in endings:
        if e.age() > runner_checks.STALE_SECONDS and not e.busy():  # its process was killed, and the check stays due
            shutil.rmtree(e.path, ignore_errors=True)


def _has_pin(memory: Memory, project: str) -> bool:
    """The user pinned tests in the project."""
    return any(ev.kind is Kind.TESTS_PINNED and ev.payload.get("project") == project for ev in memory.ledger.events_with('"tests_pinned"'))


def _end_and_hand_over(memory: Memory, session_id: str, ended: Event) -> None:
    """Session end where the hook may not take long: Claude Code cancels one
    after about 1.5 seconds. The end goes into the log first, with the marks
    of the checks it owes, so a hook cancelled at any point after leaves a
    session that ended and owes them, which counts against it. What the
    agent's last commands left behind is hashed next, before the user can
    edit it. The rest is for a detached process (`finish_session`), which
    mines after it."""
    pending = _pending(memory, session_id)
    state, _ = _session_state(memory, session_id)
    if state.project and (pending / "_checks.json").is_file():
        ended = replace(ended, payload={**ended.payload, "end_check": "due"})
    owed = [_due(session_id, state)] if state.project and (memory.cfg.outcome.command or _has_pin(memory, state.project)) else []
    memory.append(*owed, ended)
    with memory.ledger.exclusive("tracked", needed=False):
        memory.append(*_late_writes(memory, session_id))
    due_id = owed[0].id if owed else None
    _write_json(pending / "_ending.json", {"session_id": session_id, "project": state.project, "end_id": ended.id, "due_id": due_id})
    work = _endings_dir(memory) / f"{time.time_ns()}-{_safe(session_id)}"
    work.parent.mkdir(parents=True, exist_ok=True)
    os.rename(pending, work)
    commands = [_cli("finish", work.name), _cli("mine", session_id)] + ([_cli("sync")] if _syncs(memory) else [])
    # With a mistake in the config nothing is mined or synced (`config.load_tolerant`); the user's check still runs.
    spawn(commands[:1] if memory.cfg.mistakes else commands, memory.cfg.ledger_dir / "background.log")


def finish_session(memory: Memory, name: str) -> None:
    """What a session's end left to the detached process: the session's tests
    against its start, the user's check and the records it makes, the
    notepad, and the isolation re-run. The check goes first of the slow ones,
    because the next session's packet wants its verdict and because it needs
    its copy of the project while the project is still as the session left it.
    A copy made after another session started in the project judges nothing.
    The re-run goes last, and once it has a copy of its own the next session
    need not wait for it."""
    ending = _Ending.read(_endings_dir(memory) / _safe(name))
    if ending is None:
        return
    sid = ending.session_id
    with open(ending.path / "_lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            end = _end_check(memory, sid, _read_json(ending.path / "_checks.json"))
            memory.append(*([end] if end else []))

            def still_its() -> bool:
                return not _started_since(memory, ending)

            outcome = _outcome_check(memory, sid, ending.due_id is not None, still_its)
            # Verdicts are logged in the order the sessions ended: the project's latest check is its last session's.
            earlier = [e for e in _endings(memory) if e.path.name < ending.path.name and e.project == ending.project]
            _wait_for(earlier, memory.cfg.outcome.budget_seconds + memory.cfg.isolation.budget_seconds + 60)
            if not _ended_again(memory, ending):
                memory.append(*outcome, *_check_record(memory, sid, outcome), *_setup_record(memory, sid))
            _keep_notepad(memory, sid)

            def copied() -> bool:
                mine = still_its()
                ending.let_go()
                return mine

            if end and end.payload.get("isolation") == "due":
                memory.append(_isolation_check(memory, sid, end, copied))
        finally:
            shutil.rmtree(ending.path, ignore_errors=True)


def _started_since(memory: Memory, ending: _Ending) -> bool:
    """A session, this one resumed or another, has started in the project since this one ended."""
    world = memory.current()
    return any(
        ev.kind is Kind.SESSION_START and world.before(ending.end_id, ev.id) and State.from_json(ev.payload.get("state")).project == ending.project
        for ev in world.events.values()
    )


def _ended_again(memory: Memory, ending: _Ending) -> bool:
    """The session was resumed and has ended once more: the later end owes a
    check of its own, and an answer to this one would settle that debt."""
    world = memory.current()
    ended = world.session(ending.session_id).ended
    return ended is not None and world.before(ending.end_id, ended.id)


def _keep_notepad(memory: Memory, session_id: str) -> None:
    """In E2's `notepad` arm (docs/E2.md Section 3) the curator rewrites the
    notes once the user's check has run; a failed call is in its log. Not with
    a mistake in the config, which may be in the backend's own settings."""
    if memory.cfg.mistakes:
        return
    world = memory.current()
    arms = {d.arm for d in world.deliveries if d.event.session_id == session_id and d.channel == "session_start"}
    if arms == {"notepad"}:
        notepad.after_session(memory, session_id)


MINER_ERRORS = "miner-errors.log"


def _mine_inline(memory: Memory, session_id: str, sync: bool) -> None:
    """Mine (which gates and exports) and sync before the hook returns, so a
    workload's ledger order follows its stream exactly. No session start mines
    here as it does in `spawn` mode, so what an earlier run could not read is
    asked for again now, after the session that just ended."""
    from rka_memory.ledger import core
    from rka_memory.miner import miner

    world = memory.current()
    owed = [s.id for s in world.sessions.values() if s.id != session_id and world.owed(s.id)]
    with contextlib.redirect_stdout(io.StringIO()):
        for sid in (session_id, *owed[:CATCHUP_MINES]):
            result = health.mine(memory, sid)
            if result.status in (miner.MineStatus.BACKEND_ERROR, miner.MineStatus.NO_OUTPUT, miner.MineStatus.PARSE_ERROR):
                # What the failed prompt held stays unmined; say why, where a run can find it.
                with open_private(memory.cfg.ledger_dir / MINER_ERRORS) as fh:
                    fh.write(f"{sid} {result.status.value}: {result.detail}\n")
        if sync:
            core.sync(memory)


HANDLERS: dict[str, Callable[[Memory, Mapping[str, Any]], Output]] = {
    "SessionStart": on_session_start,
    "UserPromptSubmit": on_user_prompt_submit,
    "PreToolUse": on_pre_tool_use,
    "PostToolUse": lambda memory, payload: _on_tool(memory, payload, failed=False),
    "PostToolUseFailure": lambda memory, payload: _on_tool(memory, payload, failed=True),
    "SessionEnd": on_session_end,
    "AssistantMessage": on_assistant_message,
    "Stop": on_stop,
}


def log_error(log_dir: Path, event_name: str, raw_stdin: str) -> None:
    try:
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open_private(log_dir / health.HOOK_ERRORS) as fh:
            fh.write(f"--- {datetime.now(UTC).isoformat()} {event_name}\n")
            fh.write(traceback.format_exc())
            fh.write(f"stdin: {raw_stdin[:1000]!r}\n")
    except OSError:
        pass


def _parse(raw_stdin: str) -> dict[str, Any]:
    payload = json.loads(raw_stdin)
    if not isinstance(payload, dict):
        raise ValueError("hook payload is not a JSON object")
    if re.search(r"\\u[dD]", raw_stdin):
        # Text cut in the middle of an emoji holds half a character, which
        # neither a hash nor the ledger can write down.
        payload = json.loads(json.dumps(payload, ensure_ascii=False).encode("utf-8", errors="replace"))
    return payload


def main(event_name: str, raw_stdin: str, agent: str = "claude_code") -> int:
    if os.environ.get(DISABLE_ENV) == "1":
        return 0
    cfg, output, failed, found = None, None, None, {}
    log_dir = Path(os.environ.get("RKA_MEMORY_DIR", "~/.rka-memory")).expanduser()
    try:
        # A mistake in the user's config must not turn the recording and the
        # guard off, so the hooks read it with load_tolerant.
        cfg = config_mod.load_tolerant()
        log_dir = cfg.ledger_dir
        memory = Memory.open(cfg)
        memory.from_user_config = True
        cfg = memory.cfg
        payload = _parse(raw_stdin)
        calls = [(event_name, payload)]
        if agent == "codex":
            from rka_memory.ledger.adapters import codex

            calls = codex.normalize(event_name, payload)
        # One reply per hook call: an apply_patch that maps to several edits
        # answers with the first that has something to say (a denial).
        replies = [handler(memory, body) for name, body in calls if (handler := HANDLERS.get(name))]
        output, found = next((r for r in replies if r), None), memory.troubles
    except Exception as err:
        log_error(log_dir, event_name, raw_stdin)
        failed = health.named(err)
    if event_name == "SessionStart":
        # Outside the handler: a hook that fails, on a full disk say, still tells the user.
        said = health.notice(log_dir, cfg, failed, found=found)
        if said:
            output = {**(output or {}), "systemMessage": said}
    if output:
        with contextlib.suppress(OSError):
            print(json.dumps(output), flush=True)  # ASCII, which every locale can print
    return 0
