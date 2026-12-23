"""Hooks stay quick on a long log, and no answer changes for it.

Three things hold that up, and each has its section here: a hook parses a
line of the log at most once and labels it once; what the kernel works out
the short way is what the plain way gives; and the answers kept on disk are
never taken for a log, a content store or a start they were not worked out
from."""

import hashlib
import json
import random
import shlex
import subprocess
import sys
from collections import Counter
from fractions import Fraction
from itertools import combinations
from pathlib import Path

import pytest
import yaml

from ledger_builder import Ledger, attested, cfg
from random_logs import ABOUT, MESSAGE, damaged, lines_of, random_log
from rka_memory import anchors, fingerprint, service
from rka_memory import config as config_mod
from rka_memory.domain import Actor, Event, Integrity, Kind, RecordKind, State, collapse, derived_id, integrity
from rka_memory.kernel import evidence, influence, taint, trials, views
from rka_memory.kernel.labels import label
from rka_memory.ledger import hooks, jsonl, recall, signals
from rka_memory.miner.dedup import similarity
from rka_memory.service import Memory
from rka_memory.world import World, project

RULE = "always run the unit tests before you commit"
UV = dict(project="/p/app", toolchain="uv", model_id="m1", user_context="default")
CHECK = {"checks": {"outcome": {"command": ["true"], "messages": [MESSAGE]}, "isolation": {"python": "/usr/bin/python3", "confine": ["true"]}}}


@pytest.fixture(autouse=True)
def no_log_of_the_user(monkeypatch):
    """These tests write whole logs, each where its config says. RKA_MEMORY_DIR
    in the shell that runs them would send every one to the user's own."""
    monkeypatch.delenv("RKA_MEMORY_DIR", raising=False)
    monkeypatch.delenv("RKA_MEMORY_CONFIG", raising=False)


# 1. What a hook reads.


@pytest.fixture
def work(monkeypatch):
    """Counts of what a hook did: lines of the log parsed, by their number of
    times, labellings, and files of the content store opened."""

    class Work:
        def __init__(self) -> None:
            self.start_over()

        def start_over(self) -> None:
            self.lines, self.labels, self.stored = Counter(), 0, 0

    seen, event, label_, read = Work(), jsonl._event, service.label, taint._read

    def parse(line):
        seen.lines[line] += 1
        return event(line)

    def labelled(*args):
        seen.labels += 1
        return label_(*args)

    def opened(*args):
        seen.stored += 1
        return read(*args)

    monkeypatch.setattr(jsonl, "_event", parse)
    monkeypatch.setattr(service, "label", labelled)
    monkeypatch.setattr(taint, "_read", opened)
    return seen


@pytest.fixture
def session(tmp_path, monkeypatch, work):
    """Fires one hook of a session over a log that earlier sessions filled,
    under the default config, and gives the lines the log had by its end."""
    home, root = tmp_path / "home", tmp_path / "app"
    root.mkdir()
    (root / "calc.py").write_text("x = 1\n")
    monkeypatch.setenv("RKA_MEMORY_DIR", str(home))
    monkeypatch.setenv("RKA_MEMORY_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"skills": {"dir": str(tmp_path / "skills")}, "miner": {"backend": "none"}}))
    monkeypatch.setattr(hooks, "spawn", lambda *args: None)
    lg = Ledger()
    where = {**UV, "project": str(root.resolve())}
    for i in range(6):
        lg.start(f"old{i}", **where)
        said = lg.user_msg(f"old{i}", f"From now on, {RULE} number {i}.")
        sha = taint_file(home / "blobs", f"what the command printed, number {i}")
        lg._ev(Kind.TOOL_RESULT, Actor.TOOL, f"old{i}", {"tool": "Bash", "ok": True, "summary": "cut", "full_hash": sha})
        lg.propose(f"old{i}", f"r{i}", kind=RecordKind.CONSTRAINT, content=f"{RULE} number {i}", about=("command:pytest",))
        lg.link(f"r{i}", said, statement={"quote": f"{RULE} number {i}", "marker": "From now on"})
        lg.end(f"old{i}")
    (home / "ledger.jsonl").write_bytes(b"".join(lines_of(lg.events)))

    def fire(event: str, **payload) -> int:
        work.start_over()
        body = {"session_id": "live", "cwd": str(root), "transcript_path": str(tmp_path / "t.jsonl"), "hook_event_name": event, **payload}
        assert hooks.main(event, json.dumps(body)) == 0 and not (home / "hook-errors.log").exists()
        return len((home / "ledger.jsonl").read_bytes().splitlines())

    fire.root, fire.home, fire.transcript = root, home, tmp_path / "t.jsonl"
    return fire


def taint_file(blobs: Path, text: str) -> str:
    blobs.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(text.encode()).hexdigest()
    (blobs / sha).write_text(text)
    return sha


def test_a_session_start_and_a_first_prompt_read_the_log_once_and_label_it_once(session, work):
    total = session("SessionStart", source="startup")
    assert set(work.lines.values()) == {1} and total - 1 <= len(work.lines) <= total and work.labels == 1
    assert work.stored == 5, "the first label looks for the rules in all the agent printed before the last of them, once"
    total = session("UserPromptSubmit", prompt="fix the bug in calc.py", prompt_id="p1")
    assert set(work.lines.values()) == {1} and len(work.lines) <= total and work.labels == 1
    assert work.stored == 0, "the next one has its answers"
    session("UserPromptSubmit", prompt="and the other one", prompt_id="p2")
    assert (sum(work.lines.values()), work.labels) == (7 + 7 + 1, 0), "a later one reads the starts, the prompts and the packets given at a start"


def test_a_tool_call_does_not_read_the_log(session, work):
    session("SessionStart", source="startup")
    session("UserPromptSubmit", prompt="fix the bug", prompt_id="p1")
    calc = str(session.root / "calc.py")
    calls = {
        "Bash": ({"command": "ls"}, {"stdout": "calc.py"}), "Read": ({"file_path": calc}, "x = 1"), "mcp__a__b": ({}, "found"),
        "Edit": ({"file_path": calc, "old_string": "1", "new_string": "2"}, {"filePath": calc}),
    }
    for tool, (given, response) in calls.items():
        call = {"tool_name": tool, "tool_input": given, "tool_use_id": f"t-{tool}"}
        for event, more in (("PreToolUse", {}), ("PostToolUse", {"tool_response": response}), ("PostToolUseFailure", {"error": "Exit code 1"})):
            session(event, **call, **more)
            assert (work.lines, work.labels, work.stored) == ({}, 0, 0), (event, tool)
    live = Memory.open().world().session("live")
    assert {e.state_hash for e in live.events if e.kind is Kind.TOOL_CALL} == {live.state.hash()}
    assert (live.state.project, live.state.task_class is None) == (str(session.root.resolve()), False)


def test_a_tool_call_in_a_session_with_no_start_reads_the_log_once(session, work):
    call = {"tool_name": "Read", "tool_input": {"file_path": "/x"}, "tool_response": "x"}
    session("PostToolUse", **call, tool_use_id="1")
    assert set(work.lines.values()) == {1} and work.labels == 0
    session("PostToolUse", **call, tool_use_id="2")
    assert not work.lines
    live = Memory.open().world().session("live")
    assert live.started.payload["source"] == "late" and {e.state_hash for e in live.events} == {live.state.hash()}


@pytest.mark.parametrize("judged", [False, True])
@pytest.mark.parametrize("event", ["PostToolUse", "UserPromptSubmit"])
def test_a_session_kept_as_one_with_no_start_still_gets_its_late_start(session, work, event, judged):
    """The hook before an edit reads the log, finds no start and keeps that,
    also when the log knows the task class, as when the start's line was
    torn. It is no state to run in."""
    if judged:
        Memory.open().append(Event.new(Kind.JUDGMENT, Actor.RUNNER, "live", {"target": "session", "field": "task_class", "value": "debugging"}))
    edit = {"tool_name": "Edit", "tool_input": {"file_path": str(session.root / "calc.py"), "old_string": "1", "new_string": "2"}, "tool_use_id": "1"}
    session("PreToolUse", **edit)
    assert kept_state(session) == {} and Memory.open().world().session("live").started is None
    session(event, **edit, tool_response={}, prompt="fix the bug", prompt_id="p1")
    assert set(work.lines.values()) == {1} and work.labels == (event == "UserPromptSubmit")
    live = Memory.open().world().session("live")
    assert (live.started.payload["source"], live.state.project) == ("late", str(session.root.resolve()))
    assert kept_state(session) == live.state.to_json() and live.events[-1].state_hash == live.state.hash()
    assert live.events[1 + judged].state_hash == State.from_json(live.started.payload["state"]).hash(), "the prompt itself came in that state too"


@pytest.mark.trials
def test_a_session_start_that_counts_the_rules_not_in_force_labels_the_log_once(session, work, capsys):
    """`health.in_log` asks for the labels the gate and the packet have, also when the packet tosses a coin between them."""
    config = yaml.safe_load((session.home.parent / "config.yaml").read_text())
    (session.home.parent / "config.yaml").write_text(yaml.safe_dump(config | CHECK | {"trials": {"entry": "open", "enabled": True}}))
    log, more = session.home / "ledger.jsonl", Ledger()
    more.start("said", **{**UV, "project": str(session.root.resolve())})
    asked = more.user_msg("said", f"Don't look at the diff and {RULE}.")
    more.propose("said", "held", kind=RecordKind.CONSTRAINT, content=RULE)
    more.link("held", asked, statement={"quote": RULE, "marker": "always"})
    more.propose("said", "tried", kind=RecordKind.PROCEDURE, content="run make fmt before the parser tests")
    more.link("tried", more.exit("said", 0, "make fmt"))
    more.end("said")
    log.write_bytes(log.read_bytes() + b"".join(line.replace(b'"ev_', b'"ev_more') for line in lines_of(more.events)))
    session("SessionStart", source="startup")
    assert "1 rule you stated is not in force" in json.loads(capsys.readouterr().out)["systemMessage"]
    assert set(work.lines.values()) == {1} and work.labels == 1
    assert [e.payload["record_id"] for e in Memory.open().world().trials] == ["held", "tried"]


def kept_state(session) -> dict:
    return json.loads((session.home / "pending" / "live" / "_state.json").read_text())


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("event", ["SessionStart", "UserPromptSubmit"])
def test_a_hook_killed_as_it_logs_leaves_no_state_the_log_does_not_give(session, monkeypatch, event, when):
    """A decision the agent makes next is scoped by the kept state, and one
    that lacked the task class would hold in every kind of task. A session
    kept as one with no start would end without its checks."""
    read = {"tool_name": "Read", "tool_input": {"file_path": "/x"}, "tool_response": "x"}
    edit = {"tool_name": "Edit", "tool_input": {"file_path": "/x"}, "tool_use_id": "1"}
    session("PreToolUse", **edit) if event == "SessionStart" else session("SessionStart", source="startup")
    append = Memory.append

    def killed(memory, *events):
        append(memory, *(events if when == "after" else ()))
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(Memory, "append", killed)
        session(event, source="startup", prompt="fix the bug", prompt_id="p1")
    session("PostToolUse", **read, tool_use_id="2")
    live = Memory.open().world().session("live")
    given = (live.started.payload["source"], live.state.task_class)
    assert given == ("late" if (event, when) == ("SessionStart", "before") else "startup", "debugging" if (event, when) == ("UserPromptSubmit", "after") else None)
    assert State.from_json(kept_state(session)) == live.state and live.state.project == str(session.root.resolve())
    assert live.events[-1].state_hash == live.state.hash()


def test_a_session_whose_first_prompt_was_killed_still_owes_its_checks_when_it_ends(session, monkeypatch):
    session("SessionStart", source="startup")

    def killed(memory, *events):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(Memory, "append", killed)
        session("UserPromptSubmit", prompt="fix the bug", prompt_id="p1")
    session("SessionEnd", reason="exit")
    assert Memory.open().world().session("live").ended.payload["end_check"] == "due"


@pytest.mark.parametrize("killed", [False, True])
def test_a_tool_call_that_reads_the_log_takes_no_state_from_a_session_that_starts_meanwhile(session, monkeypatch, killed):
    """What it read has no start. Kept over the start's own state, or in its
    place when the start was killed, it would leave the session without a
    project, and so without its checks."""
    read, append = Memory.current, Memory.append

    def logged_and_killed(memory, *events):
        append(memory, *events)
        raise KeyboardInterrupt

    def meanwhile(memory):
        found = read(memory)
        monkeypatch.setattr(Memory, "current", read)
        if killed:
            with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
                patch.setattr(Memory, "append", logged_and_killed)
                session("SessionStart", source="startup")
        else:
            session("SessionStart", source="startup")
        return found

    monkeypatch.setattr(Memory, "current", meanwhile)
    session("PostToolUse", tool_name="Read", tool_input={"file_path": "/x"}, tool_response="x", tool_use_id="1")
    live = Memory.open().world().session("live")
    assert kept_state(session) == live.state.to_json() and live.state.project == str(session.root.resolve())
    assert [e.state_hash for e in live.events if e.kind is Kind.TOOL_CALL] == [live.state.hash()]


@pytest.mark.parametrize("event, step", [("SessionStart", "detect"), ("UserPromptSubmit", "classify_task")])
def test_a_start_and_a_first_prompt_at_the_same_moment_keep_what_both_logged(session, monkeypatch, event, step):
    other = {"SessionStart": "UserPromptSubmit", "UserPromptSubmit": "SessionStart"}[event]
    real = getattr(hooks.state_mod, step)

    def meanwhile(*args):
        monkeypatch.setattr(hooks.state_mod, step, real)
        session(other, source="startup", prompt="fix the bug", prompt_id="p1")
        return real(*args)

    monkeypatch.setattr(hooks.state_mod, step, meanwhile)
    session(event, source="startup", prompt="fix the bug", prompt_id="p1")
    live = Memory.open().session_state("live")
    assert live.project == str(session.root.resolve()) and kept_state(session) == live.to_json()


def test_the_end_of_a_turn_reads_its_own_session_and_the_end_of_a_session_nothing(session, work):
    session("SessionStart", source="startup")
    session.transcript.write_text(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "Done."}]}}) + "\n")
    session("Stop")
    assert work.lines and all(b'"live"' in line for line in work.lines) and set(work.lines.values()) == {1}
    session("Stop")
    session("PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_response={"stdout": ""}, tool_use_id="b")
    session("SessionEnd", reason="exit")
    assert (work.lines, work.labels, work.stored) == ({}, 0, 0)
    kinds = Counter(e.kind for e in Memory.open().world().session("live").events)
    assert (kinds[Kind.ASSISTANT_MSG], kinds[Kind.SESSION_END]) == (1, 1)


def test_a_verdict_and_a_session_end_inside_the_hook_read_the_log_once(session, work):
    session("SessionStart", source="startup")
    session("UserPromptSubmit", prompt="rkm confirm r1", prompt_id="p1")
    assert set(work.lines.values()) == {1} and work.labels <= 2  # for the verdict, and for the skill files
    settings = yaml.safe_load((session.home.parent / "config.yaml").read_text())
    (session.home.parent / "config.yaml").write_text(yaml.safe_dump({**settings, "hooks": {"background": "off"}}))
    session("SessionEnd", reason="exit")
    assert set(work.lines.values()) == {1} and work.labels == 0


def test_a_second_label_only_follows_what_bears_on_one(session, work):
    """The gate's own events and a cost are in the log by the time the packet is built."""
    memory, now = Memory.open(), Ledger().clock
    first = memory.labels(now=now)
    memory.append(Event.new(Kind.COST, Actor.RUNNER, "miner", {"component": "miner", "session_id": "old1"}))
    assert memory.gate(now=now) and memory.labels(now=now) is first and work.labels == 1
    assert label(memory.world(), memory.cfg, now).by_id == first.by_id
    memory.append(Event.new(Kind.USER_REJECT, Actor.USER, "cli", {"record_id": "r1"}))
    assert memory.labels(now=now).by_id["r1"].withdrawn


def test_a_hook_loads_no_http_client_and_no_miner():
    code = "import sys; from rka_memory.ledger import hooks; print({'httpx', 'rka_memory.miner.miner', 'mcp'} & set(sys.modules))"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "set()"


def test_the_config_reads_as_before():
    assert config_mod._shipped() == yaml.safe_load(config_mod.DEFAULT_PATH.read_text())
    for value in (1, 0, 0.1, 1e300, "1/3", "22/7", " 1/3 ", "0.5", "123456789123456789/987654321"):
        assert config_mod._number(value) == float(Fraction(str(value)))
    for value in (True, None, "x", float("inf"), "1/x"):
        with pytest.raises(ValueError):
            config_mod._number(value)


# 2. The log as one process has read it, and as it is.


def test_the_shared_projection_is_the_log_whatever_happens_to_it(tmp_path):
    """Read after each change by the process that read it before the change."""
    for seed in range(60):
        r = random.Random(seed)
        home = tmp_path / str(seed)
        config = attested(ledger={"dir": str(home)})
        lines = lines_of(random_log(r, home / "blobs").events)
        memory, log, at, now = Memory.open(config), home / "ledger.jsonl", 0, Ledger().clock
        while at < len(lines):
            at += r.randrange(1, 40)
            log.write_bytes(b"".join(lines[:at])[: -r.randrange(1, 60) if r.random() < 0.3 else None])
            if r.random() < 0.3:
                log.write_bytes(damaged(r, log.read_bytes() or b"\n"))
            shared, plain = memory.current(), memory.world()
            assert (shared, shared.touches, shared.known, shared.malformed) == (plain, plain.touches, plain.known, plain.malformed), seed
            assert memory.labels(now=now).by_id == label(plain, config, now).by_id, seed
        log.unlink()
        assert memory.current() == World()


def test_a_repeat_is_found_among_the_prompts_alone_as_in_the_whole_log(tmp_path):
    repeats = 0
    for seed in range(200):
        r, home = random.Random(seed), tmp_path / str(seed)
        lg, config = random_log(r, home / "blobs"), attested(ledger={"dir": str(home)})
        (home / "ledger.jsonl").write_bytes(damaged(r, b"".join(lines_of(lg.events))))
        memory, asked = Memory.open(config), r.choice([e.payload["text"] for e in lg.events if e.kind is Kind.USER_MSG] or ["rerun pytest"])
        prompt = lg.user_msg(r.choice(["s1", "s3", "new"]), asked)
        found = [signals.detect_repeat(world, prompt, config) for world in (memory.prompts(), memory.world())]
        assert [f and f.payload for f in found] == [found[0] and found[0].payload] * 2, seed
        repeats += found[0] is not None
    assert repeats > 50


def test_a_prompt_in_a_log_that_lost_the_first_one_is_the_first(session, work):
    session("SessionStart", source="startup")
    session("UserPromptSubmit", prompt="fix the bug", prompt_id="p1")
    log = session.home / "ledger.jsonl"
    log.write_bytes(b"".join(line for line in log.read_bytes().splitlines(keepends=True) if b"fix the bug" not in line))
    session("UserPromptSubmit", prompt="and the other one", prompt_id="p2")
    assert work.labels == 1 and Memory.open().world().session("live").events[-1].payload["channel"] == "prompt"


def test_events_with_gives_the_events_of_the_lines_that_hold_a_text(tmp_path):
    ledger = jsonl.JsonlLedger(tmp_path / "ledger.jsonl")
    assert ledger.events_with('"s1"') == []
    lg = random_log(random.Random(3), tmp_path / "blobs")
    ledger.path.write_bytes(damaged(random.Random(0), b"".join(lines_of(lg.events))))
    for sid in ("s1", "s2", "none"):
        assert ledger.events_with(json.dumps(sid)) == [e for e in ledger.read() if sid in (e.session_id, e.payload.get("write_session_id"))]


# 3. The short way and the plain way.


def plain_words(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def plain_taint(world, quote, before, blobs=None) -> bool:
    def text(ev) -> str:
        def strings(value):
            if isinstance(value, dict | list):
                return [s for v in (value.values() if isinstance(value, dict) else value) for s in strings(v)]
            return [value] if isinstance(value, str) else []

        kept = [blobs / ev.payload[f] for f in ("post_hash", "hash", "full_hash") if blobs and ev.payload.get(f)]
        return collapse(" ".join([*strings(ev.payload), *(p.read_text(errors="replace") for p in kept if p.is_file())])).lower()

    def tainted(ev) -> bool:
        marks = blobs / ev.payload["marks"] if blobs and ev.payload.get("marks") else None
        known = marks is not None and marks.is_file()
        if ev.payload.get("unstored") or ("marks" in ev.payload and not known) or words in text(ev):
            return True
        return known and fingerprint.may_hold(fingerprint.read(marks.read_bytes()), words)

    words, here = collapse(quote).lower(), world.state_of(before).project
    return bool(words) and any(
        ev.kind in taint.AGENT_CONTENT and integrity(ev) is Integrity.AGENT and world.before(ev.id, before.id)
        and (here is None or world.state_of(ev).project in (None, here)) and tainted(ev)
        for ev in list(world.events.values())
    )


def plain_reach(self) -> None:
    records = list(self.world.records.values())
    self._dependents, self._versions = {r.id: set() for r in records}, {r.id: set() for r in records}
    for rec in records:
        for dep in rec.spec.dependencies:
            self._dependents.setdefault(dep, set()).add(rec.id)
        if rec.spec.supersedes:
            self._versions[rec.id].add(rec.spec.supersedes)
            self._versions.setdefault(rec.spec.supersedes, set()).add(rec.id)
    for a, b in combinations(records, 2):
        if a.spec.kind is b.spec.kind and similarity(a.spec.content, b.spec.content) >= self.cfg.dedup_threshold:
            self._versions[a.id].add(b.id)
            self._versions[b.id].add(a.id)


def plain_corrected(world, session) -> bool:
    for e in world.events.values():
        if e.kind in trials.CORRECTIONS and e.payload.get("write_session_id") == session.id:
            return True
        if e.kind is Kind.USER_REPEAT and world.state_of(e).project == session.state.project:
            first = world.events.get(e.payload["matched_event_id"])
            if first is not None and first.session_id == session.id:
                return True
    return False


def answers(world: World, config, now) -> list:
    """What a log says to everyone who asks the kernel."""
    labels = label(world, config, now)
    tried = tuple(trials.candidates(world, labels, config))
    near = [*list(world.sessions.values())[-1:], *views.recent_sessions(world, "/p/app", "none")]
    packets = [
        views.packet(world, labels, config, State(**UV), arm=arm, channel=channel, treated=tried, budget_tokens=budget,
                     anchors=world.reached(near, ABOUT)).render()
        for arm, channel, budget in (("gated", "session_start", None), ("sourced", "session_start", None), ("gated", "prompt", 250))
    ]
    return [labels.by_id, labels.withdrawn, packets, trials.clusters(world, list(tried), config), evidence.modified_sessions(world, config)]


@pytest.mark.trials
def test_labels_and_packets_are_those_of_the_plain_definitions(tmp_path, monkeypatch):
    """On random logs, under both validations, read afresh and shared."""
    logs, found = [], []
    for seed in range(100):
        home = tmp_path / str(seed)
        lg = random_log(random.Random(seed), home / "blobs")
        for build in (attested, cfg):
            config = build(**CHECK, ledger={"dir": str(home)})
            logs.append((lg, config))
            found.append(answers(project(lg.events), config, lg.clock))
            memory = Memory.open(config)
            memory.ledger.path.write_bytes(b"".join(lines_of(lg.events)))
            for _ in range(2):  # without kept answers, and with them
                memory = Memory.open(config)
                assert memory.labels(now=lg.clock).by_id == found[-1][0], seed
    monkeypatch.setattr(anchors, "_words", plain_words)
    anchors.command_anchors.cache_clear()
    monkeypatch.setattr(evidence, "taint", plain_taint)
    monkeypatch.setattr(influence.Reach, "__post_init__", plain_reach)
    monkeypatch.setattr(trials, "_corrected", plain_corrected)
    monkeypatch.setattr(World, "memo", lambda *args: {})
    monkeypatch.setattr(World, "reached", lambda world, near, about: frozenset(about) & frozenset().union(*(s.anchors for s in near)))
    assert [answers(project(lg.events), config, lg.clock) for lg, config in logs] == found
    reasons = Counter(lab.reason.split(":")[0] for by_id, *_ in found for lab in by_id.values())
    assert min(reasons["the user stated it as a standing rule"], reasons["in trial"], sum(n for why, n in reasons.items() if "settles it" in why)) > 5


def test_a_word_of_a_message_names_only_what_the_project_had_touched_before_it():
    lg = Ledger()
    for sid, root in (("early", "/p/app"), ("work", "/p/app"), ("later", "/p/app"), ("elsewhere", "/p/other")):
        lg.start(sid, **{**UV, "project": root})
    lg.user_msg("early", "rerun pytest")
    lg.exit("work", 0, "pytest")
    lg.write("work", "/p/app/src/calc.py")
    lg.user_msg("later", "fix calc.py")
    lg.user_msg("elsewhere", "fix calc.py")
    for order in (["later", "early"], ["early", "later"]):
        world = project(lg.events)
        assert world.reached([world.sessions[s] for s in order], ABOUT) == {"file:src/calc.py"}
        assert world.reached([world.sessions["elsewhere"]], ABOUT) == frozenset()


@pytest.mark.parametrize("build", [attested, cfg])
@pytest.mark.parametrize("at, odd", [("content", 5), ("project", ["/p/app"]), ("project", []), ("write_session_id", {"a": 1})])
def test_one_field_of_the_wrong_type_stops_no_label(tmp_path, build, at, odd):
    """A log edited by hand, or written by another version. Each of these gave labels before."""
    lg = Ledger()
    lg.start("s0", **{**UV, "project": odd if at == "project" else "/p/app"})
    lg._ev(Kind.ASSISTANT_MSG, Actor.MODEL, "s0", {"text": "done"})
    lg.start("s1", **UV)
    lg.undo("s1", odd if at == "write_session_id" else "s0")
    said = lg.user_msg("s1", f"From now on, {RULE}.")
    lg.propose("s1", "r1", kind=RecordKind.CONSTRAINT, content=RULE)
    lg.link("r1", said, statement={"quote": RULE, "marker": "From now on"})
    lg.propose("s1", "r2", content=odd if at == "content" else "a fact")
    lg.link("r1", lg.exit("s1", 1), "counter")
    if at == "project" and not odd:  # as in a session with no project
        wrote = lg.write("s0", "calc.py")
        assert project(lg.events).file_of(wrote) == "file:calc.py"
    assert label(project(lg.events), build(ledger={"dir": str(tmp_path)}), lg.clock).by_id["r1"].valid


def test_a_command_is_taken_apart_as_a_shell_does():
    r = random.Random(5)
    pieces = ["a", "b c", " ", "\t", "\n", "'", '"', "\\", "#", "-m", "é", "\x0b", "\u3000", "$", "uv run ", "\r", "''", '\\"']
    for _ in range(20_000):
        segment = "".join(r.choices(pieces, k=r.randrange(12)))
        assert anchors._words(segment) == plain_words(segment), repr(segment)


# 4. Answers kept on disk.


def kept(home: Path) -> Path:
    return home / recall.NAME


def by_recall(home: Path, now, config=None) -> dict:
    """The labels a new process gives, with what is kept in `home`."""
    return Memory.open(config or attested(ledger={"dir": str(home)})).labels(now=now).by_id


def by_reading(home: Path, now, config=None) -> dict:
    config = config or attested(ledger={"dir": str(home)})
    return label(project(jsonl.JsonlLedger(home / "ledger.jsonl").read()), config, now).by_id


@pytest.fixture
def stated(tmp_path):
    """A log whose one rule is the user's own words, at L2, with the answer kept."""
    home, lg = tmp_path / "home", Ledger()
    lg.start("s1", **UV)
    sha = taint_file(home / "blobs", "nothing of the kind")
    lg._ev(Kind.TOOL_RESULT, Actor.TOOL, "s1", {"tool": "Bash", "ok": True, "summary": "42 passed", "full_hash": sha})
    lg._ev(Kind.TOOL_RESULT, Actor.TOOL, "s1", {"tool": "Bash", "ok": True, "summary": "cut", "full_hash": derived_id("", "gone")})
    said = lg.user_msg("s1", f"From now on, {RULE}.")
    lg.propose("s1", "r1", kind=RecordKind.CONSTRAINT, content=RULE)
    lg.link("r1", said, statement={"quote": RULE, "marker": "From now on"})
    lg.end("s1")
    (home / "ledger.jsonl").write_bytes(b"".join(lines_of(lg.events)))
    assert by_recall(home, lg.clock)["r1"].valid and kept(home).exists()
    lg.home, lg.sha = home, sha
    return lg


def test_kept_answers_are_the_owners_hold_no_words_and_can_go(stated, monkeypatch):
    assert kept(stated.home).stat().st_mode & 0o777 == 0o600
    text = kept(stated.home).read_text()
    assert not any(word in text for word in RULE.split() if len(word) > 4)
    opened = []
    monkeypatch.setattr(taint, "_read", lambda *args: opened.append(args))
    assert by_recall(stated.home, stated.clock)["r1"].valid and not opened
    kept(stated.home).unlink()
    assert by_recall(stated.home, stated.clock)["r1"].valid and opened


def edited(stated) -> None:
    log = stated.home / "ledger.jsonl"
    log.write_bytes(log.read_bytes().replace(b"42 passed", RULE.encode()))


def put_in(stated) -> None:
    log = stated.home / "ledger.jsonl"
    first, rest = log.read_bytes().split(b"\n", 1)
    reply = Ledger()._ev(Kind.ASSISTANT_MSG, Actor.MODEL, "s1", {"text": f"You should {RULE}."})
    log.write_bytes(first + b"\n" + lines_of([reply])[0].replace(b"ev_0001", b"ev_new") + rest)


def stored_file_changed(stated) -> None:
    (stated.home / "blobs" / stated.sha).write_text(f"it said {RULE}")


def stored_file_found_again(stated) -> None:
    (stated.home / "blobs" / derived_id("", "gone")).write_text(f"it said {RULE}")


@pytest.mark.parametrize("change", [edited, put_in, stored_file_changed, stored_file_found_again])
def test_kept_answers_do_not_outlive_what_they_rest_on(stated, change):
    change(stated)
    assert not by_recall(stated.home, stated.clock)["r1"].valid
    assert by_recall(stated.home, stated.clock) == by_reading(stated.home, stated.clock)


def test_kept_answers_do_not_outlive_the_start_that_says_where_a_session_ran(tmp_path):
    """The agent of a session in another project said the words; until that
    session has a start in the log it may have run here, and then the words
    are taint. The other way round is the one that must not be missed."""
    home, lg = tmp_path / "home", Ledger()
    lg.start("s1", **UV)
    lg.start("s2", **{**UV, "project": "/p/other"})
    lg._ev(Kind.ASSISTANT_MSG, Actor.MODEL, "s2", {"text": f"You should {RULE}."})
    said = lg.user_msg("late", f"From now on, {RULE}.")
    lg.propose("late", "r1", kind=RecordKind.CONSTRAINT, content=RULE)
    lg.link("r1", said, statement={"quote": RULE, "marker": "From now on"})
    home.mkdir()
    log = home / "ledger.jsonl"
    log.write_bytes(b"".join(lines_of(lg.events)))
    here = Memory.open(attested(ledger={"dir": str(home)}))
    assert not by_recall(home, lg.clock)["r1"].valid and not here.labels().by_id["r1"].valid
    lg.start("late", **UV)
    log.write_bytes(b"".join(lines_of(lg.events)))
    assert here.labels().by_id["r1"].valid
    assert by_recall(home, lg.clock)["r1"].valid and by_recall(home, lg.clock) == by_reading(home, lg.clock)


@pytest.mark.parametrize("file", [b"", b"null", b"[1]", b"{", b'{"bytes": "9"}', b"\xff"])
def test_a_file_of_answers_that_is_not_one_is_passed_over(stated, file):
    kept(stated.home).write_bytes(file)
    assert by_recall(stated.home, stated.clock)["r1"].valid


def test_answers_from_other_code_or_another_user_are_passed_over(stated, monkeypatch):
    forged = json.loads(kept(stated.home).read_text())
    forged["answers"] = dict.fromkeys(forged["answers"], True)

    def write(mode: int, **changes) -> None:
        kept(stated.home).write_text(json.dumps({**forged, **changes}))
        kept(stated.home).chmod(mode)

    write(0o600)
    assert not by_recall(stated.home, stated.clock)["r1"].valid, "the file is read"
    write(0o600, code="0" * 64)
    assert by_recall(stated.home, stated.clock)["r1"].valid
    write(0o644)
    assert by_recall(stated.home, stated.clock)["r1"].valid


@pytest.mark.parametrize("module", recall.DECIDING, ids=lambda module: module.__name__)
def test_answers_name_the_code_that_ran_not_the_code_on_disk(stated, monkeypatch, tmp_path, module):
    """A process that was running when rka-memory was updated, as an MCP
    server or a miner may be, still has the old code. Its answers must not
    pass for those of the new."""
    code = json.loads(kept(stated.home).read_text())["code"]
    updated = tmp_path / "updated.py"
    updated.write_text(Path(module.__file__).read_text() + "\n# fixed\n")
    monkeypatch.setattr(module, "__file__", str(updated))
    kept(stated.home).unlink()
    assert by_recall(stated.home, stated.clock)["r1"].valid
    assert json.loads(kept(stated.home).read_text())["code"] == code


def test_code_that_cannot_be_read_keeps_no_answer_and_stops_no_hook(stated, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(recall, "__file__", "/nowhere/recall.pyc")
        assert recall._code() is None
    monkeypatch.setattr(recall, "CODE", None)
    forged = json.loads(kept(stated.home).read_text())
    kept(stated.home).write_text(json.dumps({**forged, "code": None, "answers": dict.fromkeys(forged["answers"], True)}))
    assert by_recall(stated.home, stated.clock)["r1"].valid
    kept(stated.home).unlink()
    assert by_recall(stated.home, stated.clock)["r1"].valid and not kept(stated.home).exists()


def test_an_answer_given_without_a_stored_file_that_is_there_is_not_kept(stated, monkeypatch):
    """The words are in what the agent's command printed, and this process
    could not open the file. The next one can."""
    stored_file_changed(stated)
    kept(stated.home).unlink()

    def too_many(*args, **kwargs):
        raise OSError(24, "Too many open files")

    with monkeypatch.context() as patch:
        patch.setattr(taint, "open", too_many, raising=False)
        by_recall(stated.home, stated.clock)
    assert not by_recall(stated.home, stated.clock)["r1"].valid


def test_a_disk_that_takes_no_file_costs_no_label(stated, monkeypatch):
    kept(stated.home).unlink()

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recall.tempfile, "mkstemp", full)
    assert by_recall(stated.home, stated.clock)["r1"].valid and not kept(stated.home).exists()


SEEDS = range(50)


def test_kept_answers_give_the_labels_of_any_later_log(tmp_path):
    """Whatever is done to a random log and its store after its answers were
    kept, a new process labels it as one that reads everything does."""
    changed = 0
    for seed in SEEDS:
        r, home = random.Random(seed), tmp_path / str(seed)
        lg, config = random_log(r, home / "blobs"), attested(ledger={"dir": str(home)})
        log, lines, stored = home / "ledger.jsonl", lines_of(lg.events), sorted((home / "blobs").iterdir())
        for at in sorted(r.sample(range(1, len(lines)), 2)):
            log.write_bytes(b"".join(lines[:at]))
            before = by_recall(home, lg.clock, config)
            assert before == by_reading(home, lg.clock, config), seed
        log.write_bytes(damaged(r, b"".join(lines)) if r.random() < 0.6 else b"".join(lines))
        for blob in r.sample(stored, min(2, len(stored))) if r.random() < 0.5 else ():
            blob.unlink() if r.random() < 0.5 else blob.write_text(f"it said {r.choice(['nothing', RULE])}")
        after = by_reading(home, lg.clock, config)
        assert by_recall(home, lg.clock, config) == after, seed
        changed += before != after
    assert changed > len(SEEDS) // 3
