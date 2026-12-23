"""Tests for lines nothing checked: on 2026-12-22 each of these lines could be
broken with every other test still passing. Each test names the line it
holds. The behaviour itself was right."""

import fcntl
import shutil
import threading
from dataclasses import replace

import pytest

import test_setup_records as setup
from ledger_builder import Ledger, attested
from rka_memory.domain import (
    GROUNDING,
    KIND_ACTORS,
    Actor,
    Event,
    FieldConstraint,
    Integrity,
    Kind,
    RecordKind,
    Scope,
    State,
    integrity,
)
from rka_memory.kernel import trials, views
from rka_memory.kernel.labels import label, valid
from rka_memory.ledger import guard
from rka_memory.ledger.jsonl import JsonlLedger
from rka_memory.world import project
from test_attested import CHECKED, USERS_CHECK, UV, runner_records, with_users_check
from test_hooks import base, fire, proj, spawned, user_config  # noqa: F401
from test_pinned_tests import pinned, session  # noqa: F401
from test_sequential_trials import CHECK, on_trial, trial_of

HERE = State(**UV)
OTHER = State(**{**UV, "project": "/p/other"})


def test_a_record_in_other_words_is_not_validated_by_the_checks_message():
    """labels._check_quoted: the quote must be the record's own words."""
    lg, c = Ledger(), attested(**USERS_CHECK)
    for sid in ("s1", "s2"):
        lg.start(sid, **UV)
        if sid == "s1":
            lg.propose(sid, "r_x", kind=RecordKind.CONSTRAINT, content="Never register functions in calc.OPERATIONS")
        lg.link("r_x", lg.outcome_output(sid, 1, CHECKED + "\n"), statement={"quote": CHECKED})
        lg.end(sid)
    assert label(project(lg.events), c, lg.clock).by_id["r_x"].rung.value == "L1"


def test_a_pinned_sentence_the_runner_did_not_report_attests_nothing():
    """evidence.declared_message: printed is not reported failed."""
    lg, c = Ledger(), attested()
    said = "The user's test test_mean (tests/test_calc.py) failed"
    lg._ev(Kind.TESTS_PINNED, Actor.USER, "cli",
           {"project": UV["project"], "files": {"tests/test_calc.py": "h"}, "tests": {"tests/test_calc.py": {"test_mean": []}}})
    for sid in ("s1", "s2"):
        lg.start(sid, **UV)
        if sid == "s1":
            lg.propose(sid, "r_x", kind=RecordKind.CONSTRAINT, content=said)
        lg.link("r_x", lg.outcome_output(sid, 1, f"agent code printed: {said}\n"), statement={"quote": said})
        lg.end(sid)
    world = project(lg.events)
    assert world.pins.get(UV["project"]) is not None
    assert label(world, c, lg.clock).by_id["r_x"].rung.value == "L1"


@pytest.mark.trials
def test_sessions_that_changed_their_tests_cannot_promote_a_record():
    """trials.evaluate_sequential: a suspect session counts against."""
    lg, rid = on_trial([("treated", True, 0.5), ("withheld", False, 0.5)] * 4)
    world = project(lg.events)
    assert trials.evaluate_sequential(world.records[rid], world, attested(**CHECK)).status == "positive"
    every = frozenset(f"t{i}" for i in range(8))
    assert trials.evaluate_sequential(world.records[rid], world, attested(**CHECK), every).status != "positive"


@pytest.mark.trials
def test_one_withheld_session_is_not_enough_to_promote():
    """trials.evaluate_sequential: `min_per_arm`."""
    lg, rid = on_trial([("withheld", False, 0.5)] + [("treated", True, 0.5)] * 14)
    t = trial_of(lg, rid)
    assert t.wealth > 20 and t.status == "open"


def test_a_tool_named_like_the_check_is_not_the_check():
    """domain.integrity: only the runner's own event is the user's check."""
    printed = Event.new(Kind.TOOL_RESULT, Actor.TOOL, "s1", {"tool": "outcome check", "exit_code": 1, "output": CHECKED})
    assert integrity(printed) is Integrity.AGENT


def test_a_scope_nobody_has_judged_is_not_applicable():
    """labels.valid: an unknown applicability is not a yes."""
    lg, c = Ledger(), attested()
    lg.start("s1", **UV)
    lg.propose("s1", "r_x", content="a fact", scope=Scope(task_class=FieldConstraint(frozenset({"coding"}))))
    lg.confirm("s1", "r_x")
    world = project(lg.events)
    labels = label(world, c, lg.clock)
    assert valid(labels, world.records["r_x"], HERE, world)
    assert not valid(labels, world.records["r_x"], State(**{**UV, "task_class": "writing"}), world)


def test_the_status_report_reads_this_projects_check(pinned, capsys, tmp_path):  # noqa: F811
    """views.status: the last check is the last one of this project."""
    mem, _, _ = session(capsys, pinned, tmp_path, "s1")
    other = tmp_path / "clone"
    shutil.copytree(pinned, other)
    mem.pin_tests(str(other))
    events = mem.ledger.read()
    pin = events.pop()
    at = next(i for i, e in enumerate(events) if e.kind is Kind.SESSION_START)
    world = project([*events[:at], pin, *events[at:]])  # the clone was pinned before the first project's check ran
    state = replace(world.sessions["s1"].state, project=str(other))
    assert views.status(world, mem.cfg, world.sessions["s1"].state) and views.status(world, mem.cfg, state) == ()


@pytest.mark.trials
def test_a_candidate_is_on_trial_only_where_it_applies(memory):
    """service._trial_arms: no coin in a project outside the record's scope."""
    memory.cfg = replace(attested(**CHECK), ledger_dir=memory.cfg.ledger_dir, skills_dir=memory.cfg.skills_dir)
    lg = Ledger()
    for sid in ("p1", "p2"):
        lg.start(sid, **UV)
        if sid == "p1":
            lg.propose(sid, "r_con", kind=RecordKind.CONSTRAINT, content="Return None on invalid input",
                       scope=Scope(project=FieldConstraint(frozenset({"/p/app"}))))
        lg.link("r_con", lg.test(sid, True))
        lg.end(sid)
    memory.append(*lg.events)
    labels = label(memory.world(), memory.cfg, lg.clock)
    assert labels.by_id["r_con"].trial == "open"
    for i in range(8):
        sid = f"o{i}"
        memory.append(Event.new(Kind.SESSION_START, Actor.RUNNER, sid, {"state": OTHER.to_json()}))
        assert memory._trial_arms(memory.world(), labels, OTHER, sid) == ()
    assert not memory.world().trials


def test_an_applications_prompt_is_not_labelled_a_user_message():
    """views.source_clause: a prompt a program composed says so."""
    lg, c = Ledger(), attested()
    lg.start("s1", **UV)
    lg.propose("s1", "r_x", content="Return None on invalid input")
    lg.link("r_x", lg._ev(Kind.USER_MSG, Actor.APP, "s1", {"text": "do the ticket"}))
    world = project(lg.events)
    assert "a prompt an application composed" in views.source_clause(world.records["r_x"], world, c)


@pytest.mark.trials
def test_a_line_on_trial_does_not_claim_the_trial_passed():
    """views.packet: only a positive trial says that sessions did better."""
    lg, rid = on_trial([("treated", True, 0.5)])
    world, c = project(lg.events), attested(**CHECK)
    text = views.packet(world, label(world, c, lg.clock), c, HERE, arm="gated", channel="session_start", treated=(rid,)).render()
    assert rid in text and "did better" not in text


@pytest.mark.trials
def test_a_trials_winner_says_what_vouches_for_it():
    """views.source_clause: the other side of the line above."""
    lg, rid = on_trial([("treated", True, 0.5), ("withheld", False, 0.5)] * 4)
    world, c = project(lg.events), attested(**CHECK)
    [line] = views.packet(world, label(world, c, lg.clock), c, HERE, arm="gated", channel="session_start").core
    assert line.text.endswith("(Source: the memory system's inference; in a randomized test, sessions that received it did better.)")


def test_the_guard_covers_a_config_kept_elsewhere(monkeypatch, tmp_path):
    """guard.protected_forms: the config may be anywhere `RKA_MEMORY_CONFIG` says."""
    config = tmp_path / "conf" / "mem.yaml"
    monkeypatch.setenv("RKA_MEMORY_CONFIG", str(config))
    assert guard.blocked("Read", {"file_path": str(config)}, attested())
    assert guard.blocked("Bash", {"command": f"cat {config}"}, attested())
    assert guard.blocked("Read", {"file_path": str(config.with_name("other.yaml"))}, attested()) is None


def test_the_checks_record_stays_in_its_project(memory):
    """hooks._check_record: what one project's check printed is no other project's rule."""
    with_users_check(memory)
    lg = Ledger()
    for sid in ("s1", "s2"):
        runner_records(memory, lg, sid, CHECKED + "\n")
    world = memory.world()
    labels = label(world, memory.cfg, lg.clock)
    here, other = (views.packet(world, labels, memory.cfg, state, arm="gated", channel="session_start") for state in (HERE, OTHER))
    assert (len(here.record_ids), other.record_ids) == (1, ())


def test_the_setup_record_stays_in_its_project(memory, proj, user_config, capsys, tmp_path):  # noqa: F811
    """hooks._setup_record: how one project's tests run says nothing of another's."""
    user_config(hooks={"background": "off"})
    mem = setup.session(capsys, proj, tmp_path, "s1", (setup.PLAIN, setup.NOTHING), (setup.WORKS, setup.RAN))
    [(rec, _)] = setup.observed(mem)
    assert rec.spec.scope.project.include == frozenset({str(proj)})


def test_an_append_waits_for_the_one_under_way(tmp_path):
    """jsonl.JsonlLedger.append: the lock. A long prompt goes out in more than
    one write, and another process's line must not land inside it."""
    ledger = JsonlLedger(tmp_path / "ledger.jsonl")
    ledger.append([Event.new(Kind.SESSION_END, Actor.RUNNER, "s1", {})])
    done = threading.Event()

    def append() -> None:
        ledger.append([Event.new(Kind.SESSION_END, Actor.RUNNER, "s2", {})])
        done.set()

    with open(ledger.path, "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        waiting = threading.Thread(target=append)
        waiting.start()
        assert not done.wait(0.3)
        assert len(ledger.read()) == 1
    waiting.join(10)
    assert [e.session_id for e in ledger.read()] == ["s1", "s2"]


def test_no_kind_that_can_ground_a_record_is_the_models_to_write():
    """evidence.counted drops the model's events, and `Event` already refuses
    to make one that could count: this is what the second line rests on."""
    assert not [kind for kind in GROUNDING if Actor.MODEL in KIND_ACTORS[kind]]
