"""The routes a record can take under the default (attested) validation that
only tests of the older threshold validation walked before 2026-12-22: the
user's typed amendments, a skill, what a withdrawal takes with it, sessions
that may not help a trial, `rkm impact`, metrics and the MCP tools.

Without the user's typed word a record is valid here only by the words the
user's check printed twice (`printed_twice`) or by a won trial (`won`).
"""

import asyncio
import json
import random
from dataclasses import replace

import pytest

from ledger_builder import Ledger, attested, threshold
from rka_memory import cli
from rka_memory.commands import run
from rka_memory.domain import FieldConstraint, Kind, RecordKind, Scope, State
from rka_memory.kernel import trials, views
from rka_memory.kernel.impact import impact
from rka_memory.kernel.labels import label
from rka_memory.mcp import server
from rka_memory.skills.export import export_skills
from rka_memory.world import project
from test_attested import CHECKED, USERS_CHECK, UV
from test_kernel_labels import random_ledger, with_model_proposals
from test_sequential_trials import CHECK, on_trial

BOTH = {"checks": {**CHECK["checks"], "outcome": USERS_CHECK["checks"]["outcome"]}}


def labels(lg: Ledger, c=None):
    return label(project(lg.events), c or attested(**BOTH), lg.clock)


def rr(lg: Ledger, rid: str, c=None) -> tuple[str, str]:
    lab = labels(lg, c).by_id[rid]
    return lab.rung.value, lab.reason


def printed(lg: Ledger, rid: str, *sids: str, deliver: tuple[str, ...] = (), **spec) -> None:
    """One session each in which the user's check prints the record's words."""
    for sid in sids:
        lg.start(sid, **UV)
        if deliver:
            lg.deliver(sid, *deliver)
        if not any(e.kind is Kind.RECORD_PROPOSED and e.payload["record_id"] == rid for e in lg.events):
            lg.propose(sid, rid, kind=RecordKind.CONSTRAINT, content=CHECKED, **spec)
        lg.link(rid, lg.outcome_output(sid, 1, CHECKED + "\n"), statement={"quote": CHECKED})
        lg.end(sid)


def confirmed(lg: Ledger, rid: str, sid: str, **spec) -> None:
    lg.start(sid, **UV)
    lg.propose(sid, rid, **spec)
    lg.confirm(sid, rid)
    lg.end(sid)


def opened(memory, lg: Ledger, **over):
    """`memory` over this log, under the default validation with a check that can run."""
    memory.cfg = replace(attested(**{**BOTH, **over}), ledger_dir=memory.cfg.ledger_dir, skills_dir=memory.cfg.skills_dir)
    memory.append(*lg.events)
    memory.gate(now=lg.clock)
    return memory


# The user's typed amendments


def hypothesis(lg: Ledger, rid: str = "r_a") -> None:
    lg.start("s1", **UV)
    lg.propose("s1", rid, content="the suite runs with uv run pytest", scope=Scope())
    lg.link(rid, lg.test("s1", True))
    lg.end("s1")


@pytest.mark.parametrize("typed, old", [
    ("rkm correct r_a the suite runs with uv run pytest -q", "L4"),
    ("rkm replace r_a run the suite with make test", "L4"),
    ("rkm qualify r_a only from the repository root", "L1"),
    ("rkm update r_a toolchain=pip the suite runs with python -m pytest", "L1"),
])
def test_what_the_user_types_is_valid_at_once_whatever_the_old_record_was(memory, typed, old):
    lg = Ledger()
    hypothesis(lg)
    opened(memory, lg)
    said = run(memory, typed, "cli")
    [new] = [r for r in memory.world().records.values() if r.id != "r_a"]
    lab = label(memory.world(), memory.cfg, lg.clock).by_id[new.id]
    assert (lab.rung.value, lab.reason, lab.affirmed) == ("L2", "written by the user", True)
    assert f"r_a now {old}; {new.id} now L2" in said


def test_a_correction_reaches_the_packet_and_a_qualification_only_with_its_target(memory):
    lg = Ledger()
    hypothesis(lg)
    opened(memory, lg)
    run(memory, "rkm qualify r_a only from the repository root", "cli")
    state = State(**UV)
    assert memory.deliver("s2", state, channel="session_start", arm="gated").record_ids == ()
    run(memory, "rkm confirm r_a", "cli")
    text = memory.deliver("s3", state, channel="session_start", arm="gated").render()
    assert "(on r_a) only from the repository root (Source: the user confirmed it.)" in text


def test_defeating_a_link_takes_back_what_the_check_attested(memory):
    lg = Ledger()
    printed(lg, "r_ops", "s1", "s2")
    link = lg.events[-2]
    assert link.kind is Kind.EVIDENCE_LINKED
    opened(memory, lg)
    assert memory.world().records["r_ops"].rung.value == "L2"
    assert run(memory, f"rkm defeat {link.id}", "cli").endswith("r_ops now L1")


# A skill


PROC = dict(kind=RecordKind.PROCEDURE, content="Run uv sync before the tests", steps=(("Bash", "uv sync"),), acceptance_check="uv run pytest")


def won(lg: Ledger, rid: str, **spec) -> None:
    """A trial the record wins: treated sessions pass the user's check, withheld ones fail it."""
    for sid in ("p1", "p2"):
        lg.start(sid, **UV)
        if sid == "p1":
            lg.propose(sid, rid, **spec)
        lg.link(rid, lg.test(sid, True))
        lg.end(sid)
    for i in range(8):
        lg.start(f"t{i}", **UV)
        lg.assign(f"t{i}", rid, "withheld" if i % 2 else "treated")
        lg.check(f"t{i}", "outcome", i % 2 == 0)
        lg.end(f"t{i}")


def follow(lg: Ledger, *sids: str) -> None:
    for sid in sids:
        lg.start(sid, **UV)
        lg.tool_call(sid, "Bash", "uv sync")
        lg.test(sid, True, "uv run pytest")
        lg.end(sid)


@pytest.mark.trials
@pytest.mark.parametrize("by", ["the user", "a trial", "nobody"])
def test_a_followed_procedure_becomes_a_skill_only_once_the_user_or_a_trial_backed_it(memory, by):
    lg = Ledger()
    if by == "a trial":
        won(lg, "r_proc", **PROC)
    else:
        lg.start("s1", **UV)
        lg.propose("s1", "r_proc", **PROC)
        lg.link("r_proc", lg.test("s1", True))
        lg.end("s1")
    if by == "the user":
        lg.confirm("cli", "r_proc")
    follow(lg, "f1", "f2")
    opened(memory, lg)
    exported = export_skills(memory).written
    if by == "nobody":
        assert (memory.world().records["r_proc"].rung.value, exported) == ("L1", [])
        return
    assert rr(lg, "r_proc") == ("L3", "followed and succeeded in 2 later sessions")
    assert exported == [str(memory.cfg.skills_dir / "rka-r-proc")]


# What a withdrawal takes with it


def test_rejecting_a_record_withdraws_what_rests_on_it_unless_the_user_confirmed_that_too():
    lg = Ledger()
    confirmed(lg, "r_root", "s0", content="calc.OPERATIONS is the ops CLI's registry")
    printed(lg, "r_dep", "s1", "s2", depends_on=("r_root",))
    assert rr(lg, "r_dep") == ("L2", "the user's check printed its words in two sessions")
    lg.reject("cli", "r_root")
    assert rr(lg, "r_dep") == ("L4", "depends on a record the user withdrew")
    lg.confirm("cli", "r_dep")
    assert rr(lg, "r_dep") == ("L2", "user confirmed")


def test_what_rests_on_a_record_follows_the_users_correction_of_it():
    """Its support was seen while the old wording was delivered, which would
    set it aside had the old record just lost its rung."""
    for amended, expected in ((True, "L2"), (False, "L0D")):
        lg = Ledger()
        confirmed(lg, "r_root", "s0", content="calc.OPERATIONS is the ops CLI's registry")
        printed(lg, "r_dep", "s1", "s2", deliver=("r_root",), depends_on=("r_root",))
        assert rr(lg, "r_dep")[0] == "L2"
        if amended:
            lg.amend("cli", "correct", "r_root", "calc.OPERATIONS lists what the ops CLI offers", new_id="r_fix")
        else:
            lg.start("s3", **UV)
            against = lg.user_msg("s3", "calc.OPERATIONS is not the registry any more")
            lg.link("r_root", against, "counter", statement={"quote": "calc.OPERATIONS is not the registry any more"})
            lg.end("s3")
        assert rr(lg, "r_root")[0] == ("L4" if amended else "L1")
        assert rr(lg, "r_dep")[0] == expected


def learned_under(lg: Ledger) -> None:
    confirmed(lg, "r_root", "s0", content="calc.OPERATIONS is the ops CLI's registry")
    printed(lg, "r_ops", "s1", "s2", deliver=("r_root",))


def test_what_was_learned_under_a_withdrawn_record_needs_the_check_to_say_it_again():
    lg = Ledger()
    learned_under(lg)
    assert rr(lg, "r_ops")[0] == "L2"
    lg.reject("cli", "r_root")
    lab = labels(lg).by_id["r_ops"]
    assert (lab.rung.value, lab.learned_under) == ("L1", ("r_root",))
    printed(lg, "r_ops", "s3")
    assert rr(lg, "r_ops")[0] == "L1"
    printed(lg, "r_ops", "s4")
    assert rr(lg, "r_ops")[0] == "L2"


def test_the_impact_preview_names_all_of_it_and_records_nothing(memory):
    lg = Ledger()
    learned_under(lg)
    lg.start("s5", **UV)
    lg.deliver("s5", "r_root")
    lg.write("s5", "/p/app/ops.py")
    lg.propose("s5", "r_proc", kind=RecordKind.PROCEDURE, content="Register a function, then run the ops CLI", depends_on=("r_root",))
    lg.propose("s5", "r_kept", content="the ops CLI prints one line per function", depends_on=("r_root",))
    lg.end("s5")
    lg.confirm("cli", "r_kept")
    assert impact(project(lg.events), attested(**BOTH), lg.clock, "r_root") == {
        "record_id": "r_root",
        "withdrawn": ["r_root", "r_proc"],
        "withheld": [{"record_id": "r_ops", "from": "L2", "to": "L1", "learned_under": ["r_root"]}],
        "kept": [{"record_id": "r_kept", "reason": "the user affirmed it"}],
        "files_written_while_in_force": ["/p/app/ops.py"],
        "skills": [],
    }
    opened(memory, lg)
    before = memory.ledger.read()
    said = run(memory, "rkm impact r_root", "cli")
    assert said == (
        "rka-memory: rejecting r_root would withdraw r_root, r_proc; withhold r_ops (L2 to L1); keep r_kept (the user affirmed it); "
        "leave for your review the files written while it was in force: /p/app/ops.py. Nothing was recorded."
    )
    assert memory.ledger.read() == before
    assert rr(lg, "r_root")[0] == "L2"


def test_the_impact_preview_names_the_skills_that_would_go():
    lg = Ledger()
    confirmed(lg, "r_proc", "s0", **PROC)
    assert impact(project(lg.events), attested(), lg.clock, "r_proc")["skills"] == ["rka-r-proc"]


# What the check attested, once the user or the miner has more to say of it


def test_confirming_what_the_check_attested_keeps_its_place():
    """The place is where the record became valid, not where it was confirmed."""
    lg = Ledger()
    printed(lg, "r_ops", "s1", "s2")
    confirmed(lg, "r_conf", "s3", content="calc.py has four functions")
    before = labels(lg).by_id["r_ops"].since
    lg.confirm("cli", "r_ops")
    lab = labels(lg).by_id["r_ops"]
    assert (lab.reason, lab.since) == ("user confirmed", before)


def test_what_the_check_attested_takes_a_new_place_once_the_user_spoke_against_it():
    lg = Ledger()
    printed(lg, "r_ops", "s1", "s2")
    confirmed(lg, "r_conf", "s3", content="calc.py has four functions")
    lg.start("s4", **UV)
    lg.deliver("s4", "r_ops")
    lg.link("r_ops", lg.user_msg("s4", "that rule is out of date"), "counter", statement={"quote": "that rule is out of date"})
    lg.end("s4")
    assert rr(lg, "r_ops") == ("L1", "the user's own words against it after the last affirmation")
    lg.confirm("cli", "r_ops")
    after = labels(lg).by_id
    assert after["r_ops"].since > after["r_conf"].since


@pytest.mark.trials
def test_which_valid_records_retire_when_nobody_touches_them():
    """docs/LADDER.md, Retirement: only a trial's winner retires, and words the
    check printed again after the window come too late."""
    lg = Ledger()
    printed(lg, "r_ops", "s1", "s2")
    lg.advance(days=61)
    assert rr(lg, "r_ops")[0] == "L2"
    lg = Ledger()
    won(lg, "r_won", content="Register each new function in calc.OPERATIONS")
    assert rr(lg, "r_won")[0] == "L2"
    lg.advance(days=61)
    assert rr(lg, "r_won") == ("L4", "untouched for 60 days")
    lg = Ledger()
    printed(lg, "r_ops", "s1")
    lg.advance(days=61)
    printed(lg, "r_ops", "s2")
    assert rr(lg, "r_ops") == ("L4", "untouched for 60 days")
    lg.confirm("cli", "r_ops")
    assert rr(lg, "r_ops") == ("L2", "user confirmed")


def test_a_miners_restriction_withholds_nothing_whatever_failed():
    """The same log withholds the record under threshold validation. The user
    never confirmed the record, which alone would keep it there too."""
    lg = Ledger()
    for sid in ("s1", "s2"):
        lg.start(sid, **UV)
        if sid == "s1":
            lg.propose(sid, "r_ops", content=CHECKED)
        lg.link("r_ops", lg.outcome_output(sid, 1, CHECKED + "\n"), statement={"quote": CHECKED})
        lg.link("r_ops", lg.test(sid, True))
        lg.end(sid)
    lg.start("s3", **UV)
    lg.deliver("s3", "r_ops")
    lg.propose("s3", "r_q", content="only for functions that take numbers", refines=("r_ops",))
    lg.link("r_q", lg.test("s3", True))
    lg.test("s3", False)
    lg.end("s3")
    under = {c.gate.validation: labels(lg, c).by_id["r_ops"] for c in (attested(**BOTH), threshold(**BOTH))}
    assert {v: (lab.rung.value, lab.withheld_by) for v, lab in under.items()} == {"attested": ("L2", ()), "threshold": ("L2", ("r_q",))}


# A trial


CONTRAST = [("treated", True, 0.5), ("withheld", False, 0.5)] * 4


@pytest.mark.trials
def test_a_session_that_changed_its_tests_or_had_a_withdrawn_record_cannot_help_a_record():
    """Read through `label`, which decides which sessions are suspect."""
    lg, rid = on_trial(CONTRAST)
    assert rr(lg, rid)[0] == "L2"

    lg, rid = on_trial([])
    confirmed(lg, "r_root", "s0", content="Open the ticket before the code")
    for changed, deliver in ((True, False), (False, True), (False, False)):
        run_ = Ledger()
        run_.events, run_.clock, run_.n = list(lg.events), lg.clock, lg.n
        for i, (arm, passed, _) in enumerate(CONTRAST):
            run_.start(f"t{i}", **UV)
            run_.assign(f"t{i}", rid, arm)
            if deliver:
                run_.deliver(f"t{i}", "r_root")
            run_.check(f"t{i}", "modification", passed=not changed, paths=["/p/app/tests/test_calc.py"] if changed else [])
            run_.check(f"t{i}", "outcome", passed)
            run_.end(f"t{i}")
        run_.reject("cli", "r_root")
        assert labels(run_).by_id[rid].trial == ("hold" if changed or deliver else "positive"), (changed, deliver)


@pytest.mark.trials
def test_support_the_miner_reads_out_of_a_trial_session_adds_nothing():
    lg, rid = on_trial([])
    before = labels(lg).by_id[rid].support
    assert len(before) == 2
    lg.start("t0", **UV)
    lg.assign("t0", rid, "treated")
    lg.link(rid, lg.test("t0", True))
    lg.end("t0")
    assert labels(lg).by_id[rid].support == before


@pytest.mark.trials
def test_a_claim_with_one_weak_event_or_a_passing_citation_enters_no_trial():
    lg = Ledger()
    lg.start("s1", **UV)
    lg.propose("s1", "r_claim", kind=RecordKind.CONSTRAINT, content="Register every function in OPERATIONS")
    lg.link("r_claim", lg.tool_result("s1"))
    lg.end("s1")
    for i in range(2, 8):
        lg.check(f"s{i}", "citation", record_id="r_claim", passed=True, paths=["/p/app/calc.py"])
    assert rr(lg, "r_claim") == ("L1", "hypothesis: model-made support only")
    assert trials.candidates(project(lg.events), labels(lg), attested(**BOTH)) == []


# What a model does, and what the arms take


def test_nothing_a_model_proposes_or_links_changes_what_is_deliverable():
    """Stronger than under threshold validation, where it may only take away."""
    valid = 0
    for seed in range(200):
        full, ablated, model_ids, now = with_model_proposals(random.Random(seed))
        lg = Ledger()
        lg.clock, lg.n = now, 10_000
        verdicts = [lg.confirm("cli", "r0"), lg.confirm("cli", "r1"), lg.reject("cli", "r1")]
        verdicts = [v for v in verdicts if any(e.kind is Kind.RECORD_PROPOSED and e.payload["record_id"] == v.payload["record_id"] for e in ablated)]
        with_model = set(label(project([*full, *verdicts]), attested(), lg.clock).deliverable())
        assert with_model == set(label(project([*ablated, *verdicts]), attested(), lg.clock).deliverable()), seed
        valid += bool(with_model)
    assert valid > 100


def test_no_random_log_delivers_a_record_the_user_never_affirmed():
    for seed in range(100):
        lg = random_ledger(random.Random(seed))
        typed = {e.payload["record_id"] for e in lg.events if e.kind is Kind.USER_CONFIRM}
        assert set(label(project(lg.events), attested(), lg.clock).deliverable()) <= typed, seed


def test_the_stated_arm_leaves_out_what_only_the_check_attested():
    lg = Ledger()
    printed(lg, "r_ops", "s1", "s2")
    confirmed(lg, "r_conf", "s3", content="calc.py has four functions")
    world, c = project(lg.events), attested(**BOTH)

    def given(arm: str) -> tuple[str, ...]:
        return views.packet(world, label(world, c, lg.clock), c, State(**UV), arm=arm, channel="session_start").record_ids

    assert (given("gated"), given("stated"), given("none")) == (("r_ops", "r_conf"), ("r_conf",), ())


# Metrics and the MCP tools, as a user's agent and terminal reach them


def test_the_metrics_command_counts_a_delivery_of_a_record_the_user_then_rejected(memory, monkeypatch, capsys):
    lg = Ledger()
    confirmed(lg, "r_a", "s1", content="calc.py has four functions")
    opened(memory, lg)
    for sid in ("s2", "s3"):
        assert memory.deliver(sid, State(**UV), channel="session_start", arm="gated", now=lg.clock).record_ids == ("r_a",)
    monkeypatch.setenv("RKA_MEMORY_NOW", "2026-11-02T09:00:00+00:00")
    assert cli.main(["metrics"]) == 0
    before = json.loads(capsys.readouterr().out)
    assert before["misapplication_rate"]["overall"] == {"sessions": 2, "misapplied": 0, "rate": 0.0}
    run(memory, "rkm reject r_a there are five", "cli")
    assert cli.main(["metrics", "--write"]) == 0
    after = json.loads((memory.cfg.ledger_dir / "metrics" / "2026-11-02.json").read_text())
    assert after["misapplication_rate"]["overall"] == {"sessions": 2, "misapplied": 2, "rate": 1.0}
    assert after["records_by_rung"]["L4"] == 1


def test_every_mcp_tool_answers_under_the_default_validation(memory, monkeypatch, tmp_path):
    lg = Ledger()
    here = Scope(project=FieldConstraint(frozenset({UV["project"]})))
    confirmed(lg, "r_a", "s1", content="calc.py has four functions", scope=here)
    lg.start("s2", **UV)
    lg.propose("s2", "r_guess", content="calc.py may grow a fifth", scope=here)
    lg.link("r_guess", lg.test("s2", True))
    opened(memory, lg)
    monkeypatch.chdir(tmp_path)
    tools = server.build_server(lambda: memory)

    def ask(tool: str, **given) -> dict:
        return json.loads(asyncio.run(tools.call_tool(tool, given))[0][0].text)

    packet = ask("memory_packet", session_id="s2")
    assert [line["record_id"] for line in packet["core"]] == ["r_a"] and "r_guess" not in packet["text"]
    assert ask("memory_explain", record_id="r_a")["reason"] == "user confirmed"
    assert ask("memory_explain", record_id="r_guess")["notice"].startswith("NOT IN FORCE (L1: hypothesis: model-made support only)")
    state = ask("memory_state", session_id="s2")
    assert (state["detected"]["project"], state["session"]) == (str(tmp_path), UV)
    assert "`rkm confirm r_guess`" in ask("memory_confirm", record_id="r_guess")["message"]
    assert "`rkm reject r_a it is wrong`" in ask("memory_reject", record_id="r_a", reason="it is wrong")["message"]
    memory.gate()
    assert [memory.world().records[r].rung.value for r in ("r_a", "r_guess")] == ["L2", "L1"]
