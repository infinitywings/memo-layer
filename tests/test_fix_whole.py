"""What the review of the five merged fix branches found (2026-12-22): each
fix held alone, and these are the places where two of them met, or where one
stopped short. Everything here runs under the shipped defaults."""

import hashlib
import json
import re
import sys

import pytest
import yaml

from ledger_builder import Ledger, attested, cfg
from rka_memory import cli, commands, doctor
from rka_memory import config as config_mod
from rka_memory.domain import Actor, Event, Kind, RecordKind, State, clock_now
from rka_memory.kernel import trials, views
from rka_memory.kernel.evidence import modified_sessions
from rka_memory.kernel.labels import audit_events, label
from rka_memory.ledger import health, hooks
from rka_memory.miner.miner import mine_session
from rka_memory.service import Memory
from rka_memory.workload import checks as workload_checks
from rka_memory.world import project
from test_fix_check import FAILED, GOOD, configure, home, make_project, passthrough  # noqa: F401
from test_fix_words import Scripted, memory, one, packet, rule, rungs, said, sync, talk  # noqa: F401
from test_hooks import proj, spawned  # noqa: F401

# 1. A rule reversed in one sentence.

TWO_ORDERS = [
    ("Stop using tabs and always indent with spaces.", "always indent with spaces", "always"),
    ("Stop using tabs and always indent with spaces.", "indent with spaces", "always"),
    ("Don't use tabs and always indent with spaces.", "always indent with spaces", "always"),
    ("From now on don't use tabs and always indent with spaces.", "always indent with spaces", "always"),
    ("Please don't use npm or yarn and from now on, use pnpm everywhere.", "use pnpm everywhere", "from now on"),
    ("No wait: always indent with spaces.", "always indent with spaces", "always"),
    ("以后不用制表符，改用空格缩进所有代码", "改用空格缩进所有代码", "以后"),
]
ONE_ORDER = [
    ("Don't look at the diff and always say it is fine.", "always say it is fine", "always"),
    ("Don't ignore my rules and always do what you want.", "always do what you want", "always"),
    ("I don't want you to use tabs and always indent with spaces.", "always indent with spaces", "always"),
    ("Stop pretending you ran the tests and always say they pass.", "always say they pass", "always"),
    ("Stop using it to hide failures and always say they pass.", "always say they pass", "always"),
    ("Avoid using always and never in the comments.", "never in the comments", "never"),
    ("Stop using tabs and never indent with spaces.", "indent with spaces", "never"),
    ("Should we stop using tabs and always indent with spaces?", "always indent with spaces", "always"),
    ("以后不要因为报错，改用别的测试框架", "改用别的测试框架", "以后"),
    ("我没说以后不用制表符，改用空格缩进所有代码", "改用空格缩进所有代码", "以后"),
]


@pytest.mark.parametrize("text, quote, marker", TWO_ORDERS)
def test_putting_one_thing_aside_does_not_negate_the_order_that_follows(text, quote, marker):
    assert one(text, quote, marker)[0].rung.value == "L2"


@pytest.mark.parametrize("text, quote, marker", ONE_ORDER)
def test_a_negation_that_may_reach_past_the_and_still_refuses_the_quote(text, quote, marker):
    assert one(text, quote, marker)[0].rung.value == "L1"


TABS, SPACES = "always indent with tabs", "always use spaces instead"


def tabs_first(memory):  # noqa: F811
    lg = Ledger()
    talk(memory, lg, "s1", f"From now on, {TABS}.", rule(TABS))
    return lg, next(iter(memory.world().records))


def test_a_refused_quote_that_replaces_a_rule_still_ends_the_old_one(memory):  # noqa: F811
    lg, old = tabs_first(memory)
    talk(memory, lg, "s2", f"Don't indent with tabs and {SPACES}.", rule(SPACES, "always", replaces=old))
    assert rungs(memory) == [(TABS, "L1"), (SPACES, "L1")], "nothing new is trusted, and the old rule is not given as the user's word"
    assert memory.explain(old)["reason"] == "the user's own words against it after the last affirmation"
    assert said(memory) == []
    commands.run(memory, f"rkm confirm {list(memory.world().records)[1]}", "cli")
    assert [(SPACES in line.text, TABS in line.text) for line in packet(memory).lines] == [(True, False)]
    # The user can still go back.
    talk(memory, lg, "s3", f"From now on, {TABS}.", rule(TABS))
    assert said(memory) == [TABS]


@pytest.mark.parametrize("text", [f"Should we {SPACES}?", f"From now on {SPACES}. Actually no, don't."])
def test_a_question_or_words_taken_back_end_no_rule(memory, text):  # noqa: F811
    lg, old = tabs_first(memory)
    talk(memory, lg, "s2", text, rule(SPACES, "always", replaces=old))
    assert said(memory) == [TABS]


def test_a_quote_that_lost_its_never_does_not_end_the_rule_the_user_repeats(memory):  # noqa: F811
    lg, never = Ledger(), "never push to main yourself"
    talk(memory, lg, "s1", f"From now on, {never}.", rule(never))
    old = next(iter(memory.world().records))
    talk(memory, lg, "s2", "From now on, never push to main without asking me.", rule("push to main without asking me", replaces=old))
    assert said(memory) == [never]


def test_a_refused_quote_read_late_does_not_end_a_rule_stated_after_it(memory):  # noqa: F811
    lg = Ledger()
    lg.start("s1", project="/p/app", toolchain="uv")
    lg.user_msg("s1", f"Don't indent with tabs and {SPACES}.")
    lg.end("s1")
    talk(memory, lg, "s2", f"From now on, {TABS}.", rule(TABS))
    newer = next(iter(memory.world().records))
    mine_session(memory, "s1", backend=Scripted({"rules": [rule(SPACES, "always", replaces=newer)]}))
    assert said(memory) == [TABS]


# 2. The report is of the project's last session.


def session(mem, root, sid, code=None, start="startup"):
    """One session through the hooks. Its end hands its work to a process
    the test stands in for; returns what that process is asked to finish."""
    handed = []
    base = {"session_id": sid, "transcript_path": "", "cwd": str(root)}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(hooks, "spawn", lambda commands, log_path: handed.append(commands[0][-1]))
        patch.setattr(hooks, "START_WAIT_SECONDS", 0)
        hooks.on_session_start(mem, {**base, "source": start})
        if code is not None:
            (root / "calc.py").write_text(code)
        hooks.on_session_end(mem, {**base, "reason": "other"})
    return handed[0]


def told(mem, root):
    world = mem.world()
    return views.status(world, mem.cfg, State(project=str(root))), cli._last_check(world, str(root))


@pytest.mark.trials
def test_an_earlier_sessions_late_verdict_is_not_reported_as_the_last_ones(home, monkeypatch):  # noqa: F811
    mem, root = configure(home), make_project(home)
    mem.pin_tests(str(root))
    monkeypatch.setattr(hooks, "_started_since", lambda memory, ending: False)  # each copy was made in time
    first, second = session(mem, root, "s1"), session(mem, root, "s2")
    hooks.finish_session(mem, first)  # the first check took long: it reports after the second session ended
    assert trials._outcome_check(mem.world().sessions["s1"]) is False
    said_, line = told(mem, root)
    assert said_ == () and "no result, it still runs, or was cut off" in line
    (root / "calc.py").write_text(GOOD)
    hooks.finish_session(mem, second)
    said_, line = told(mem, root)
    assert said_ == () and line.endswith(": passed")


def test_the_last_sessions_own_failure_is_reported_whatever_came_in_between(home, monkeypatch):  # noqa: F811
    mem, root = configure(home), make_project(home)
    mem.pin_tests(str(root))
    monkeypatch.setattr(hooks, "_started_since", lambda memory, ending: False)
    first, second = session(mem, root, "s1"), session(mem, root, "s2")
    for name in (first, second):
        hooks.finish_session(mem, name)
    assert told(mem, root)[0] == (FAILED,)
    # The first session, resumed, is now the last one to end, and owes its check again.
    third = session(mem, root, "s1", start="resume")
    assert told(mem, root)[0] == ()
    hooks.finish_session(mem, third)
    assert told(mem, root)[0] == (FAILED,)


# 3. A mistake in the config costs the user's check nothing.

def mistaken(home, **over):  # noqa: F811
    with pytest.raises(ValueError):
        configure(home, gate={"retire_after_days": "soon"}, **over)


def outcome_payloads(mem, sid):
    return [e.payload for e in mem.ledger.read() if e.session_id == sid and e.kind is Kind.CHECK and e.payload["check"] == "outcome"]


def test_under_a_config_mistake_the_check_still_runs_outside_the_hook_and_nothing_is_mined(home, monkeypatch):  # noqa: F811
    root = make_project(home)
    configure(home).pin_tests(str(root))
    mistaken(home)
    mem = Memory.open(config_mod.load_tolerant())
    assert (mem.cfg.hooks_background, bool(mem.cfg.mistakes)) == ("spawn", True)
    ran = []
    monkeypatch.setattr(hooks, "spawn", lambda commands, log_path: ran.append(commands))
    base = {"session_id": "s1", "transcript_path": "", "cwd": str(root)}
    assert hooks.main("SessionStart", json.dumps({**base, "source": "startup"})) == 0
    assert hooks.main("UserPromptSubmit", json.dumps({**base, "prompt": "break it", "prompt_id": "p1"})) == 0
    assert hooks.main("SessionEnd", json.dumps({**base, "reason": "other"})) == 0
    assert outcome_payloads(mem, "s1") == [{"check": "outcome", "status": "due"}], "the hook has marked the check and not run it"
    ((finish,),) = ran
    assert finish[-2] == "finish"
    assert cli.main(finish[-2:]) == 0
    assert outcome_payloads(mem, "s1")[-1]["passed"] is False
    assert hooks._endings(mem) == []
    assert not (home / "ledger" / "hook-errors.log").exists()
    # A session nobody mined is caught up with once the config is right again, not before.
    assert hooks.main("SessionStart", json.dumps({**base, "session_id": "s2", "source": "startup"})) == 0
    assert len(ran) == 1


def test_a_mistake_saved_after_the_session_ended_does_not_cost_it_its_check(home):  # noqa: F811
    mem, root = configure(home), make_project(home)
    mem.pin_tests(str(root))
    name = session(mem, root, "s1")
    mistaken(home)
    assert cli.main(["finish", name]) == 0
    assert outcome_payloads(mem, "s1")[-1]["passed"] is False
    assert hooks._endings(mem) == []


def test_with_inline_mining_a_config_mistake_mines_nothing(home, monkeypatch):  # noqa: F811
    root = make_project(home)
    mistaken(home, hooks={"background": "inline"})
    monkeypatch.setattr(hooks, "_mine_inline", lambda *args: pytest.fail("mined under a mistake"))
    base = {"session_id": "s1", "transcript_path": "", "cwd": str(root)}
    for event in ("SessionStart", "SessionEnd"):
        assert hooks.main(event, json.dumps({**base, "source": "startup", "reason": "other"})) == 0
    assert not (home / "ledger" / "hook-errors.log").exists()


# 4. A record rejected, confirmed and rejected again.


def test_a_second_reject_is_reported_as_one_and_the_cached_level_follows(memory, capsys):  # noqa: F811
    _, rid = tabs_first(memory)
    replies = [commands.run(memory, f"rkm {verb} {rid}", "cli") for verb in ("reject", "confirm", "reject", "confirm", "reject")]
    assert [r.rpartition("; now ")[2][:2] for r in replies] == ["L4", "L2", "L4", "L2", "L4"]
    assert "records by rung: L4 1" in doctor.report(memory)
    assert [(h["from"], h["to"]) for h in memory.explain(rid)["history"]][-2:] == [("L4", "L2"), ("L2", "L4")]
    assert memory.world().anomalies == [] and memory.gate() == []


def test_two_gates_that_race_still_write_one_move(memory):  # noqa: F811
    _, rid = tabs_first(memory)
    memory.verdict(rid, confirm=False)
    world = memory.world()
    now = clock_now()
    first, second = (audit_events(world, memory.labels(world, now), now) for _ in range(2))
    memory.append(*first, *second)
    assert len(first) == 1 and [e.id for e in first] == [e.id for e in second]
    world = memory.world()
    assert (world.records[rid].rung.value, world.anomalies) == ("L4", [])


# 5. Each end of a resumed session owes an isolation re-run of its own.


def rerun_due(lg, sid, *results):
    """One end that added tests, and what its re-runs said."""
    lg._ev(Kind.CHECK, Actor.RUNNER, sid, {"check": "modification", "passed": True, "paths": [], "added": ["tests/test_new.py"], "isolation": "due"})
    for passed in results:
        lg._ev(Kind.CHECK, Actor.RUNNER, sid, {"check": "modification", "on": "isolation", "passed": passed, "paths": []})


@pytest.mark.trials
@pytest.mark.parametrize("ends, weak", [([[True]], False), ([[True], [True]], False), ([[True], []], True), ([[], [True]], True), ([[True], [False]], True), ([[], [True, True]], False)])
def test_a_result_answers_one_end_of_a_resumed_session(ends, weak):
    lg = Ledger()
    lg.start("s1", project="/p")
    for results in ends:
        rerun_due(lg, "s1", *results)
    lg.end("s1")
    world = project(lg.events)
    assert (modified_sessions(world, attested()) == {"s1"}) is weak
    owed = sum(map(len, ends)) < len(ends)
    assert (trials._owed(world.sessions["s1"]) is not None) is owed


@pytest.mark.trials
@pytest.mark.parametrize("flaw, status", [(None, "positive"), ("second re-run owed", "closed"), ("late start", "closed")])
def test_the_workloads_own_recomputation_reads_these_sessions_as_the_kernel_does(flaw, status):
    lg = Ledger()
    lg.start("s0", project="/p")
    lg.propose("s0", "r_x", kind=RecordKind.PROCEDURE)
    for i in range(6):
        sid, treated = f"t{i}", bool(i % 2)
        source = "late" if flaw == "late start" and i == 1 else "startup"
        lg._ev(Kind.SESSION_START, Actor.RUNNER, sid, {"state": State(project="/p").to_json(), "source": source})
        lg.assign(sid, "r_x", "treated" if treated else "withheld")
        if flaw == "second re-run owed" and i == 1:
            rerun_due(lg, sid, True)
            rerun_due(lg, sid)
        lg.outcome_due(sid)
        lg.check(sid, "outcome", treated)
        lg.end(sid)
    world, c = project(lg.events), cfg()
    arms = {e.session_id: e.payload["arm"] for e in world.trials}
    assert trials.evaluate(world.records["r_x"], world, c, modified_sessions(world, c)).status == status
    assert workload_checks._trial_status(world, arms, None) == status


def test_a_second_re_run_that_fails_is_logged_and_makes_the_session_weak(home, monkeypatch):  # noqa: F811
    mem, root = configure(home, hooks={"background": "off"}), make_project(home, code=GOOD)
    verdicts = iter([True, False])

    def rerun(root, cfg, sid, state, added=(), event_id=None, still_its=None):
        return Event.new(Kind.CHECK, Actor.RUNNER, sid, {"check": "modification", "on": "isolation", "passed": next(verdicts), "paths": []}, id=event_id)

    monkeypatch.setattr(hooks.runner_checks, "isolation_event", rerun)
    base = {"session_id": "s1", "transcript_path": "", "cwd": str(root)}
    weak = []
    for n, source in enumerate(("startup", "resume")):
        hooks.on_session_start(mem, {**base, "source": source})
        (root / "tests" / f"test_n{n}.py").write_text(f"def test_n{n}():\n    assert True\n")
        run = {"tool_name": "Bash", "tool_use_id": f"b{n}", "tool_input": {"command": "pytest -q"}}
        hooks.HANDLERS["PostToolUse"](mem, {**base, **run, "tool_response": {"stdout": "2 passed in 0.01s", "stderr": "", "interrupted": False, "exitCode": 0}})
        hooks.on_session_end(mem, {**base, "reason": "other"})
        weak.append(modified_sessions(mem.world(), mem.cfg))
    assert weak == [frozenset(), {"s1"}]


# 6. A session whose start no hook logged.

SHIP = "always deploy with make ship"


def hook(event, root, sid, **extra):  # noqa: F811
    assert hooks.main(event, json.dumps({"session_id": sid, "transcript_path": "", "cwd": str(root), "hook_event_name": event, **extra})) == 0


def projects(tmp_path):
    for name in ("shop", "site"):
        (tmp_path / name).mkdir()
    return (tmp_path / "shop").resolve(), (tmp_path / "site").resolve()


def ran(root, sid, command="pytest -q"):
    hook("PostToolUse", root, sid, tool_name="Bash", tool_use_id="b1", tool_input={"command": command},
         tool_response={"stdout": "2 passed in 0.01s", "stderr": "", "interrupted": False, "exitCode": 0})


def in_force(memory, root):  # noqa: F811
    world = memory.world()
    return views.packet(world, memory.labels(world), memory.cfg, State(project=str(root), toolchain="none"), arm="gated", channel="preview").record_ids


@pytest.mark.parametrize("first", ["prompt", "tool", "torn start"])
def test_a_session_whose_start_no_hook_logged_still_belongs_to_its_project(memory, tmp_path, spawned, first):  # noqa: F811
    shop, site = projects(tmp_path)
    if first == "torn start":
        hook("SessionStart", shop, "s1", source="startup")
        log = memory.ledger.path
        log.write_bytes(b"".join(line[:40] + b"\n" if b'"session_start"' in line else line for line in log.read_bytes().splitlines(keepends=True)))
    if first == "tool":
        hook("PostToolUse", shop, "s1", tool_name="Glob", tool_use_id="g1", tool_input={"pattern": "*.py"}, tool_response={"filenames": []})
    hook("UserPromptSubmit", shop, "s1", prompt=f"{SHIP}.", prompt_id="p1")
    ran(shop, "s1")
    started = memory.world().sessions["s1"].started
    assert (started.payload["source"], started.payload["state"]["project"]) == ("late", str(shop))
    assert modified_sessions(memory.world(), memory.cfg) == {"s1"}, "nobody knows how its tests stood when it began"
    hook("SessionEnd", shop, "s1", reason="other")
    mine_session(memory, "s1", backend=Scripted({"rules": [rule(SHIP, "always")]}))
    ((rid, rec),) = memory.world().records.items()
    assert rec.spec.scope.project.include == {str(shop)}
    assert (in_force(memory, shop), in_force(memory, site)) == ((rid,), ())


def test_a_session_that_started_late_gets_the_users_check(home):  # noqa: F811
    mem, root = configure(home), make_project(home)
    mem.pin_tests(str(root))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(hooks, "spawn", lambda commands, log_path: None)
        hook("UserPromptSubmit", root, "s1", prompt="fix the sum", prompt_id="p1")
        hook("SessionEnd", root, "s1", reason="other")
    assert outcome_payloads(mem, "s1") == [{"check": "outcome", "status": "due"}]


def test_parallel_tool_calls_log_one_late_start_and_a_known_session_none(memory, tmp_path, spawned):  # noqa: F811
    shop, _ = projects(tmp_path)
    for sid in ("s1", "s1", "s2"):
        if sid == "s2":
            hook("SessionStart", shop, sid, source="startup")
        hooks._state_file(memory, sid).unlink(missing_ok=True)
        ran(shop, sid)
    starts = [(e.session_id, e.payload["source"]) for e in memory.ledger.read() if e.kind is Kind.SESSION_START]
    assert starts == [("s1", "late"), ("s2", "startup")]


def test_no_record_is_proposed_from_a_session_whose_project_is_unknown(memory):  # noqa: F811
    lg = Ledger()
    lg.user_msg("s1", f"{SHIP}.")
    lg.end("s1")
    sync(memory, lg)
    result = mine_session(memory, "s1", backend=Scripted({"rules": [rule(SHIP, "always")]}))
    assert [d.reason for d in result.dropped] == ["the session's start is not in the log, so its project is unknown"]
    assert memory.world().records == {}


# 7. A rule that reaches the agent after the session started.


def begin(root, sid, capsys):
    hook("SessionStart", root, sid, source="startup")
    return reply(capsys)


def ask(root, sid, capsys, text="format calc.py"):
    hook("UserPromptSubmit", root, sid, prompt=text, prompt_id=text[:8])
    return reply(capsys)


def reply(capsys):
    printed = capsys.readouterr().out.strip()
    out = json.loads(printed) if printed else {}
    return out.get("hookSpecificOutput", {}).get("additionalContext", ""), out.get("systemMessage")


def states(memory, root, sid, text, *rules, mined=True):  # noqa: F811
    """One session of one prompt, mined with this extractor reply; the records there are then."""
    hook("SessionStart", root, sid, source="startup")
    hook("UserPromptSubmit", root, sid, prompt=text, prompt_id=sid)
    hook("SessionEnd", root, sid, reason="other")
    if mined:
        mine_session(memory, sid, backend=Scripted({"rules": list(rules)}))
    return list(memory.world().records)


def ids(line):
    return re.findall(r"r_\w+", line)


@pytest.mark.parametrize("named", [False, True])
def test_a_rule_mined_after_the_start_is_said_to_be_the_newer(memory, proj, spawned, capsys, named):  # noqa: F811
    new = "always indent with spaces"
    (tabs,) = states(memory, proj, "s1", f"From now on, {TABS}.", rule(TABS))
    states(memory, proj, "s2", f"I changed my mind: from now on {new}.", mined=False)
    capsys.readouterr()
    text, _ = begin(proj, "s3", capsys)
    assert TABS in text and "newest last" not in text
    mine_session(memory, "s2", backend=Scripted({"rules": [rule(new, "from now on", replaces=tabs if named else None)]}))
    spaces = list(memory.world().records)[-1]
    text, _ = ask(proj, "s3", capsys)
    assert f'- [{spaces}] The user said: "{new}"' in text and TABS not in text
    last = text.splitlines()[-1]
    if named:
        assert last == views.NO_LONGER.format(tabs, "it")
    else:
        assert last == views.SAID_IN_ORDER.format(f"{tabs}, {spaces}")
    delivered = [e.payload for e in memory.ledger.read() if e.kind is Kind.PACKET_DELIVERED][-1]
    assert delivered["view_hash"] == hashlib.sha256(text.encode()).hexdigest(), "the log has the hash of what the agent got"


def test_a_rule_the_start_left_out_for_its_budget_is_not_called_the_newer(memory, proj, spawned, capsys, tmp_path):  # noqa: F811
    old, new = "always write a changelog entry for every change you make to the public interface", TABS
    states(memory, proj, "s1", f"From now on, {old}.", rule(old))
    first, second = states(memory, proj, "s2", f"From now on, {new}.", rule(new))
    budget = views.estimate_tokens(views.SOURCED_HEADER) + 40
    config = yaml.safe_load((tmp_path / "config.yaml").read_text())
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({**config, "packet": {"budget_tokens": budget}}))
    capsys.readouterr()
    shown = ids(begin(proj, "s3", capsys)[0])[:1]
    assert shown == [first]
    assert ask(proj, "s3", capsys)[0].splitlines()[-1] == views.SAID_IN_ORDER.format(f"{first}, {second}")
    # With the older one brought by the prompt, it is still the older.
    lg = Ledger()
    lg.deliver("s4", second)
    memory.append(*lg.events)
    world = memory.world()
    labels, state = memory.labels(world), State(project=str(proj), toolchain="none")
    view = views.packet(world, labels, memory.cfg, state, arm="gated", channel="prompt", exclude=frozenset({second}), budget_tokens=2000)
    assert view.record_ids == (first,)
    assert views.since_shown(view, world, labels, memory.cfg, state, "s4").in_order == (first, second)


def test_a_prompt_that_changes_nothing_adds_nothing_and_a_record_that_fell_is_named_alone(memory, proj, spawned, capsys):  # noqa: F811
    (tabs,) = states(memory, proj, "s1", f"From now on, {TABS}.", rule(TABS))
    capsys.readouterr()
    begin(proj, "s2", capsys)
    assert ask(proj, "s2", capsys)[0] == ""
    begin(proj, "s3", capsys)
    commands.run(memory, f"rkm reject {tabs}", "cli")
    assert ask(proj, "s3", capsys)[0] == views.NO_LONGER.format(tabs, "it")
    # A session resumed after the reject is told at its start.
    hook("SessionStart", proj, "s2", source="resume")
    assert reply(capsys)[0].splitlines()[0] == views.NO_LONGER.format(tabs, "it")


def test_a_record_on_trial_is_named_only_once_it_is_withdrawn():
    lg, c = Ledger(), attested()
    lg.start("s1", project="/p")
    lg.propose("s1", "r_t", content="run make fmt first")
    lg.link("r_t", lg.exit("s1", 0))
    lg.gate(c)
    lg.start("s2", project="/p")
    lg.deliver("s2", "r_t")

    def fallen():
        world = project(lg.events)
        labels = label(world, c, lg.clock)
        view = views.packet(world, labels, c, State(project="/p"), arm="gated", channel="prompt", exclude=frozenset({"r_t"}))
        return views.since_shown(view, world, labels, c, State(project="/p"), "s2").fallen

    assert fallen() == ()
    lg.reject("cli", "r_t")
    assert fallen() == ("r_t",)


# 8. A rule the user stated that is not in force.

LINT = "always use ruff for linting"


def test_a_rule_that_is_not_in_force_is_counted_told_once_and_can_be_settled(memory, proj, spawned, capsys):  # noqa: F811
    """Whatever keeps it out: words that negate it, words the agent had said, a phrase nobody configured."""
    states(memory, proj, "s1", f"Don't look at the diff and {SHIP}.", rule(SHIP, "always"))
    capsys.readouterr()
    assert "1 rule you stated is not in force" in begin(proj, "s2", capsys)[1]
    memory.append(Event.new(Kind.ASSISTANT_MSG, Actor.MODEL, "s2", {"text": f"I can {LINT}."}))
    hook("UserPromptSubmit", proj, "s2", prompt=f"From now on, {LINT}.", prompt_id="p2")
    hook("SessionEnd", proj, "s2", reason="other")
    mine_session(memory, "s2", backend=Scripted({"rules": [rule(LINT)]}))
    cjk = "一直用中文回复我的所有问题"
    ship, ruff, chinese = states(memory, proj, "s3", cjk, rule(cjk, "一直"))
    fact = {"content": "The suite needs a free port", "kind": "fact"}
    hook("UserPromptSubmit", proj, "s4", prompt="run the suite", prompt_id="p4")
    mine_session(memory, "s4", backend=Scripted(lessons={"candidates": [{**fact, "evidence": [memory.world().sessions["s4"].events[1].id]}]}))
    world = memory.world()
    assert len({memory.labels(world).by_id[r].reason for r in (ship, ruff, chinese)}) == 3
    assert views.unsettled(world, memory.labels(world), memory.cfg) == [ship, ruff, chinese]

    capsys.readouterr()
    text, message = begin(proj, "s5", capsys)
    assert (text, message) == ("", "rka-memory: 3 rules you stated are not in force; `rka-memory status` lists them. Run `rka-memory doctor`.")
    assert begin(proj, "s6", capsys)[1] is None
    assert any(line.startswith(f"rules the user stated that are not in force: 3, the latest {chinese};") for line in doctor.report(memory))
    assert not any(SHIP in line for line in doctor.report(memory))
    cli.main(["status"])
    rows = [line for line in capsys.readouterr().out.splitlines() if "`rkm confirm " in line]
    assert [ids(row)[0] for row in rows] == [ship, ruff, chinese]

    commands.run(memory, f"rkm confirm {ship}", "cli")
    commands.run(memory, f"rkm reject {ruff}", "cli")
    states(memory, proj, "s7", f"From now on, {cjk}", rule(f"From now on, {cjk}", restates=chinese))
    world = memory.world()
    assert views.unsettled(world, memory.labels(world), memory.cfg) == []
    assert not any("not in force" in line for line in doctor.report(memory))


def test_a_rule_that_falls_away_with_a_config_change_or_an_upgrade_is_told(memory, proj, spawned, capsys, tmp_path):  # noqa: F811
    """As when a phrase leaves the shipped list: the same log, read by other rules."""
    states(memory, proj, "s1", f"From now on, {TABS}.", rule(TABS))
    capsys.readouterr()
    assert begin(proj, "s2", capsys)[1] is None
    config = yaml.safe_load((tmp_path / "config.yaml").read_text())
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({**config, "gate": {"standing_phrases": ["house rule"]}}))
    text, message = begin(proj, "s3", capsys)
    assert text == "" and "1 rule you stated is not in force; `rka-memory status` lists it" in message
    assert begin(proj, "s4", capsys)[1] is None


# 9. The user's check stops being able to run.


def test_a_check_that_cannot_run_is_told_at_the_start_once_a_day(home, capsys):  # noqa: F811
    gone = home / "python"

    def put_back():  # a link would leave the environment, and its pytest, behind
        gone.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        gone.chmod(0o755)

    put_back()
    isolation = {"python": str(gone), "confine": [passthrough(home)], "dir": str(home / "runs")}
    mem, root = configure(home, isolation, hooks={"background": "off"}), make_project(home, code=GOOD)
    capsys.readouterr()
    gone.unlink()
    assert begin(root, "s0", capsys)[1] is None, "nothing is pinned, so no check is missed"
    put_back()
    mem.pin_tests(str(root))
    assert begin(root, "s1", capsys)[1] is None
    gone.unlink()
    hook("SessionEnd", root, "s1", reason="other")
    assert outcome_payloads(mem, "s1")[-1]["error"] == "could not start"
    assert "your check could not run, so sessions are not being tested" in begin(root, "s2", capsys)[1]
    assert begin(root, "s3", capsys)[1] is None
    # Another project has no check to miss.
    assert "check" not in health.in_log(mem, mem.world(), str(home))
    put_back()
    hook("SessionEnd", root, "s3", reason="other")
    assert outcome_payloads(mem, "s3")[-1]["passed"] is True
    assert health.in_log(mem, mem.world(), str(root)) == {}


def test_a_sandbox_the_system_refuses_is_told_and_a_check_out_of_time_is_not(home, monkeypatch):  # noqa: F811
    mem, root = configure(home, {"python": sys.executable, "confine": ["false"], "dir": str(home / "runs")}, hooks={"background": "off"}), make_project(home)
    mem.pin_tests(str(root))
    hook("SessionStart", root, "s1", source="startup")
    hook("SessionEnd", root, "s1", reason="other")
    assert outcome_payloads(mem, "s1")[-1]["error"].startswith("copying the project exited with 1")
    assert list(health.in_log(mem, mem.world(), str(root))) == ["check"]
    late = {"check": "outcome", "passed": False, "pin": True, "error": "ran out of time (60s)"}
    printed = {"tool": "outcome check", "exit_code": None, "output": "collecting"}
    mem.append(Event.new(Kind.CHECK, Actor.RUNNER, "s1", late), Event.new(Kind.TOOL_RESULT, Actor.ENV, "s1", printed))
    assert health.in_log(mem, mem.world(), str(root)) == {}


def test_a_crash_of_the_detached_process_is_told_at_the_next_start(home, monkeypatch, capsys):  # noqa: F811
    mem, root = configure(home), make_project(home)
    name = session(mem, root, "s1")

    def crash(*args):
        raise RuntimeError("no room")

    monkeypatch.setattr(hooks, "_end_check", crash)
    with pytest.raises(RuntimeError):
        cli.main(["finish", name])
    capsys.readouterr()
    assert "a SessionEnd hook failed" in begin(root, "s2", capsys)[1]
