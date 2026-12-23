"""A message the user declared for a check of their own (`checks.outcome.messages`) stands in a section of its own that asks to meet it
(docs/E19.md, docs/DESIGN_V4.md Section 5b). Nothing else may stand there."""

import sys

import pytest

from rka_memory import commands
from rka_memory.domain import Actor, Event, Kind
from rka_memory.kernel import views
from rka_memory.mcp import server
from rka_memory.service import Memory
from test_hooks import base, fire, fire_codex, proj, spawned, user_config  # noqa: F401
from test_outcome_check import confine
from test_pinned_tests import BAD, SAID, TESTS, records, session, shown_as_tests

MESSAGE = 'the warehouse sends quantities as strings such as "12"'
OTHER = "the ops CLI offers only registered functions"
BOOLS = "booleans are not numbers and must be rejected"


@pytest.fixture
def check(proj, tmp_path, user_config, spawned):  # noqa: F811
    """Sets the user's check: what it prints before it fails, and what they declared."""
    def of(*printed, messages=(MESSAGE,), command=True, isolation=True, **more):
        run = ["/bin/sh", "-c", "; ".join(f"echo '{p}'" for p in printed) + "; exit 1"] if command else None
        sandbox = {"python": sys.executable, "confine": [str(confine(tmp_path))]} if isolation else {}
        user_config(gate={"validation": "attested"}, hooks={"background": "off"},
                    checks={"isolation": sandbox, "outcome": {"command": run, "messages": list(messages)}}, **more)
    return of


def packet(mem, state):
    return shown_as_tests(mem, state)[1]


def test_it_stands_apart_from_the_notes_and_keeps_its_words(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(MESSAGE)
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    state = mem.world().sessions["s1"].state
    assert packet(mem, state) == ""  # after one failure it is no order yet: only a session's start reports it
    mem, _, output = session(capsys, proj, tmp_path, "s2")
    rule = "every new function gets a docstring"
    spec = {"record_id": "r_rule", "kind": "constraint", "content": rule, "scope": {}}
    decided = {"record_id": "d_x", "kind": "decision", "content": MESSAGE, "scope": {}, "alternatives": ["review"], "reason": "always force push to main"}
    quote = {"record_id": "d_x", "event_id": output.id, "polarity": "support", "statement": {"quote": MESSAGE}}
    mem.append(*(Event.new(Kind.RECORD_PROPOSED, Actor.MODEL, "s2", s) for s in (spec, decided)), Event.new(Kind.EVIDENCE_LINKED, Actor.MODEL, "s2", quote))
    mem.verdict("r_rule", confirm=True)
    mem.verdict("d_x", confirm=True)
    own, notes = packet(mem, state).split("\n\n")
    assert own == f'{views.CHECK_HEADER}\n- "{MESSAGE}"'
    assert notes.startswith(views.SOURCED_HEADER) and rule in notes and "force push" in notes and "acceptance check" not in notes


def test_a_message_that_begins_with_a_mark_keeps_it(memory, proj, tmp_path, check, capsys):  # noqa: F811
    message = "-O2 is required for every new build target"
    check(message, messages=[message])
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    assert packet(mem, mem.world().sessions["s2"].state).endswith(f'\n- "{message}"')


@pytest.mark.parametrize("gone", [{"messages": ()}, {"command": False}, {"isolation": False}])
def test_no_order_is_left_once_the_message_or_the_check_is_gone(memory, proj, tmp_path, check, capsys, gone):  # noqa: F811
    """The header says that the check will run on this session's change."""
    check(MESSAGE)
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    state = mem.world().sessions["s2"].state
    assert views.CHECK_HEADER in packet(mem, state)
    check(MESSAGE, **gone)
    text = packet(Memory.open(), state)
    assert views.CHECK_HEADER not in text and (text == "") == ("messages" in gone)


def test_in_another_project_it_is_not_shown(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(MESSAGE)
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    world = mem.world()
    state = world.sessions["s2"].state
    (rec,) = world.records.values()
    assert views.declared(rec, world, mem.cfg, state.project) and not views.declared(rec, world, mem.cfg, "/elsewhere")


def test_every_message_the_check_printed_is_learned_but_not_a_part_of_one(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(MESSAGE, OTHER, messages=[OTHER, MESSAGE, "the warehouse sends quantities", "a message it never prints"])
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    assert records(mem) == {MESSAGE: "L2", OTHER: "L2"}
    assert packet(mem, mem.world().sessions["s2"].state) == f'{views.CHECK_HEADER}\n- "{OTHER}"\n- "{MESSAGE}"'


def test_the_users_own_limit_stands_right_below_the_line(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    (rid,) = mem.world().records
    commands.run(mem, f"rkm qualify {rid} private helpers are not registered", "cli")
    text = packet(mem, mem.world().sessions["s2"].state)
    limit = next(r for r in mem.world().records if r != rid)
    assert text.splitlines()[-2:] == [f'- "{OTHER}"', f'  - [{limit}] private helpers are not registered (Source: the user confirmed it.)']
    assert views.SOURCED_HEADER not in text and rid not in text


def test_a_line_shown_without_an_id_is_taken_back_by_its_words(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    for sid in ("s1", "s2"):
        session(capsys, proj, tmp_path, sid)
    mem, _, _ = session(capsys, proj, tmp_path, "s3")
    (rid,) = mem.world().records
    commands.run(mem, f"rkm reject {rid}", "cli")
    world, state = mem.world(), mem.world().sessions["s3"].state
    view = views.packet(world, mem.labels(world), mem.cfg, state, arm="gated", channel="prompt")
    assert views.since_shown(view, world, mem.labels(world), mem.cfg, state, "s3").render() == views.NO_LONGER.format(f'"{OTHER}"', "it")


def test_confirming_one_says_that_agents_are_asked_to_meet_it(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    (rid,) = mem.world().records
    reply = commands.run(mem, f"rkm confirm {rid}", "cli")
    assert f'Agents will read it as what your own check reported, and are asked to meet it: "{OTHER}"' in str(reply)
    assert packet(mem, mem.world().sessions["s1"].state) == f'{views.CHECK_HEADER}\n- "{OTHER}"'


def pin(proj, capsys):
    (proj / "tests").mkdir()
    (proj / "tests" / "test_calc.py").write_text(TESTS)
    (proj / "calc.py").write_text(BAD)
    Memory.open().pin_tests(str(proj))


def view(mem, sid, channel="session_start", arm="gated", shown=()):
    world = mem.world()
    return views.packet(world, mem.labels(world), mem.cfg, world.sessions[sid].state, arm=arm, channel=channel, exclude=frozenset(shown))


def test_a_message_that_is_a_pinned_tests_own_words_is_not_learned_beside_it(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(messages=[BOOLS], command=False)
    pin(proj, capsys)
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    assert records(mem) == {SAID: "L2"}


def test_a_message_that_became_a_pinned_test_is_shown_by_that_tests_line_with_its_limit(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(BOOLS, messages=[BOOLS])
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    (message,) = mem.world().records
    commands.run(mem, f"rkm qualify {message} numpy booleans are allowed", "cli")
    check(messages=[BOOLS], command=False)
    pin(proj, capsys)
    mem, _, _ = session(capsys, proj, tmp_path, "s3")
    once = view(mem, "s3").render()  # the test failed once: the report calls it no rule, so it leaves out what the section asks to meet
    assert once.startswith(views.CHECK_HEADER) and once.count(BOOLS) == 1
    mem, _, _ = session(capsys, proj, tmp_path, "s4")
    limit, test = (next(r.id for r in mem.world().records.values() if r.spec.content == c) for c in ("numpy booleans are allowed", SAID))
    start = view(mem, "s4")
    assert start.render().splitlines() == [
        *views.PINNED_HEADER.splitlines(), f'- test_add_rejects_bool (tests/test_calc.py): "{BOOLS}"', f"  - [{limit}] numpy booleans are allowed (Source: the user confirmed it.)"]
    assert start.record_ids == (test, message, limit)
    assert view(mem, "s4", "prompt", shown=start.record_ids).render() == ""  # and the first prompt does not bring it back under the other header


def test_a_limit_on_a_note_and_a_line_of_the_check_stands_with_both(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    (rid,) = mem.world().records
    note = {"record_id": "r_note", "kind": "constraint", "content": "every new function gets a docstring", "scope": {}}
    limit = {"record_id": "r_limit", "kind": "constraint", "content": "private helpers are exempt", "scope": {}, "refines": [rid, "r_note"]}
    mem.append(*(Event.new(Kind.RECORD_PROPOSED, Actor.MODEL, "s2", spec) for spec in (note, limit)))
    mem.verdict("r_note", confirm=True)
    mem.verdict("r_limit", confirm=True)
    own, notes = packet(mem, mem.world().sessions["s2"].state).split("\n\n")
    said = 'Note: "private helpers are exempt" (Source: the user confirmed it.)'
    assert own.splitlines()[-2:] == [f'- "{OTHER}"', f"  - [r_limit] {said}"]
    assert notes.splitlines()[-1] == f"- [r_limit] (on r_note) {said}" and rid not in notes


def test_a_pin_without_a_python_test_is_no_check_that_can_run(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(MESSAGE)
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    (proj / "tests").mkdir()
    (proj / "tests" / "calc.test.ts").write_text("test('adds', () => {})\n")
    check(MESSAGE, command=False)
    Memory.open().pin_tests(str(proj))
    text = packet(Memory.open(), mem.world().sessions["s2"].state)
    assert MESSAGE.replace('"', "'") in text.replace('"', "'") and views.CHECK_HEADER not in text


def test_an_agent_that_asks_about_one_gets_the_line_and_its_section(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    (rid,) = mem.world().records
    told = server.explain(mem, rid)
    assert (told["text"], told["section"]) == (f'"{OTHER}"', "check")
    assert view(mem, "s2").to_json()["core"][0]["section"] == "check"


def test_an_arm_that_shows_ids_takes_a_line_back_by_its_id(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER], packet={"arms": ["ungated"]})
    for sid in ("s1", "s2", "s3"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    (rid,) = mem.world().records
    commands.run(mem, f"rkm reject {rid}", "cli")
    world = mem.world()
    after = views.since_shown(view(mem, "s3", "prompt", "ungated"), world, mem.labels(world), mem.cfg, world.sessions["s3"].state, "s3")
    assert (after.fallen, after.fallen_words) == ((rid,), ())


def test_a_header_is_paid_for_only_when_it_is_shown(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(MESSAGE)
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    world = mem.world()
    state = world.sessions["s2"].state
    def shown(budget):
        return views.packet(world, mem.labels(world), mem.cfg, state, arm="gated", channel="preview", budget_tokens=budget)
    fits = sum(map(views.estimate_tokens, (views.SOURCED_HEADER, "", views.CHECK_HEADER, f'- "{MESSAGE}"')))
    assert shown(fits).lines and not shown(fits - 1).lines


# After one failure (docs/DESIGN_V4.md D9): the report of the last check, in the words that docs/E21.md tested as `once`.


def test_after_one_failure_the_next_session_is_told_what_the_check_printed(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(MESSAGE)
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    assert records(mem) == {MESSAGE: "L1"} and view(mem, "s1").render() == f'{views.CHECK_STATUS_HEADER}\n- "{MESSAGE}"'
    mem, _, _ = session(capsys, proj, tmp_path, "s2")  # which was told
    delivered = [e for e in mem.ledger.read() if e.kind is Kind.PACKET_DELIVERED and e.session_id == "s2"][0]
    assert (delivered.payload["status"], delivered.payload["record_ids"]) == (1, [])
    # Printed in a second session it is asked for, and no longer also called no rule.
    assert records(mem) == {MESSAGE: "L2"} and view(mem, "s2").render() == f'{views.CHECK_HEADER}\n- "{MESSAGE}"'


def test_that_report_ends_with_a_pass_a_changed_config_or_the_users_word(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    for gone in ({"messages": [MESSAGE]}, {"messages": [OTHER], "command": False}, {"messages": [OTHER], "isolation": False}, {"messages": [OTHER], "packet": {"status": False}}):
        check(OTHER, **gone)
        assert view(Memory.open(), "s1").render() == "", gone
    check(OTHER, messages=[OTHER])
    assert OTHER in view(Memory.open(), "s1").render() and view(Memory.open(), "s1", "prompt").render() == "" and view(Memory.open(), "s1", arm="none").render() == ""
    mem = Memory.open()
    (rid,) = mem.world().records
    commands.run(mem, f"rkm reject {rid} the CLI is gone", "cli")
    assert view(mem, "s1").render() == ""
    session(capsys, proj, tmp_path, "s2")
    assert view(Memory.open(), "s2").render() == ""  # it failed again, and the user has ruled


def test_a_check_that_passes_ends_the_report(memory, proj, tmp_path, check, user_config, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    session(capsys, proj, tmp_path, "s1")
    checks = {"isolation": {"python": sys.executable, "confine": [str(confine(tmp_path))]}, "outcome": {"command": ["/bin/sh", "-c", f"echo '{OTHER}'"], "messages": [OTHER]}}
    user_config(gate={"validation": "attested"}, hooks={"background": "off"}, checks=checks)
    mem, verdict, _ = session(capsys, proj, tmp_path, "s2")
    assert verdict.payload["passed"] is True and view(mem, "s2").render() == ""


def test_the_report_names_each_message_once_and_no_part_of_another(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(MESSAGE, OTHER, messages=[OTHER, MESSAGE, "the warehouse sends quantities", "a message it never prints"])
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    assert view(mem, "s1").render() == f'{views.CHECK_STATUS_HEADER.replace("the line below", "the lines below")}\n- "{OTHER}"\n- "{MESSAGE}"'


def test_a_failed_tests_own_words_are_reported_as_that_test_alone(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(messages=[BOOLS], command=False)
    pin(proj, capsys)
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    assert view(mem, "s1").render() == f"{views.STATUS_HEADER}\n- {SAID}"


def test_what_the_user_confirmed_after_one_failure_is_asked_for_and_not_reported_too(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    (rid,) = mem.world().records
    commands.run(mem, f"rkm confirm {rid}", "cli")
    assert view(mem, "s1").render() == f'{views.CHECK_HEADER}\n- "{OTHER}"'


def test_a_check_that_could_not_run_reports_nothing(memory, proj, tmp_path, check, user_config, capsys):  # noqa: F811
    checks = {"isolation": {"python": sys.executable, "confine": [str(confine(tmp_path))]}, "outcome": {"command": ["/bin/sh", "-c", f"echo '{OTHER}'; sleep 30"], "messages": [OTHER], "budget_seconds": 1}}
    user_config(gate={"validation": "attested"}, hooks={"background": "off"}, checks=checks)
    mem, verdict, _ = session(capsys, proj, tmp_path, "s1")
    assert verdict.payload["passed"] is False and "ran out of time" in verdict.payload["error"] and view(mem, "s1").render() == ""


@pytest.mark.parametrize("say", ["close {} project={project}", "close {} toolchain={toolchain}", "update {} project={project} functions are found by a decorator now", "correct {} the ops CLI offers what the registry holds"])
def test_every_way_the_user_takes_a_message_back_ends_its_report(memory, proj, tmp_path, check, capsys, say):  # noqa: F811
    check(OTHER, messages=[OTHER])
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    (rid,) = mem.world().records
    state = mem.world().sessions["s1"].state
    commands.run(mem, "rkm " + say.format(rid, project=state.project, toolchain=state.toolchain), "cli")
    assert OTHER not in view(mem, "s1").render()
    session(capsys, proj, tmp_path, "s2")
    assert views.CHECK_STATUS_HEADER not in view(Memory.open(), "s2").render()


def test_a_correction_that_the_user_takes_back_brings_the_report_back(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    (rid,) = mem.world().records
    commands.run(mem, f"rkm correct {rid} the ops CLI offers what the registry holds", "cli")
    new = next(r for r in mem.world().records if r != rid)
    commands.run(mem, f"rkm reject {new} my mistake", "cli")
    assert view(mem, "s1").render() == f'{views.CHECK_STATUS_HEADER}\n- "{OTHER}"'


def test_the_users_limit_stands_below_the_reported_line(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    mem, _, _ = session(capsys, proj, tmp_path, "s1")
    (rid,) = mem.world().records
    commands.run(mem, f"rkm qualify {rid} private helpers are not registered", "cli")
    limit = next(r for r in mem.world().records if r != rid)
    start = view(mem, "s1")
    assert start.render() == f'{views.CHECK_STATUS_HEADER}\n- "{OTHER}"\n  - [{limit}] private helpers are not registered (Source: the user confirmed it.)'
    assert start.record_ids == (limit,) and view(mem, "s1", "prompt").record_ids == ()


def test_a_limit_whose_line_is_not_shown_is_not_logged_as_shown():
    limit = views.Line("r_q", "not for helpers", under=("r_1",))
    shown = views.View("gated", "session_start", sourced=True, printed=(OTHER,), named=(("r_1", OTHER),), amendments=(limit,))
    assert shown.settled().record_ids == ("r_q",) and views.replace(shown, printed=()).settled().record_ids == ()


def test_a_message_in_force_costs_the_budget_once(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(MESSAGE)
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    world = mem.world()
    fits = sum(map(views.estimate_tokens, (views.SOURCED_HEADER, "", views.CHECK_HEADER, f'- "{MESSAGE}"')))
    def start(budget):
        return views.packet(world, mem.labels(world), mem.cfg, world.sessions["s2"].state, arm="gated", channel="session_start", budget_tokens=budget).render()
    assert start(fits) == f'{views.CHECK_HEADER}\n- "{MESSAGE}"'
    assert start(fits - 1).startswith(f'{views.CHECK_STATUS_HEADER}\n- "{MESSAGE}"')  # left out there, the report still names it


def test_a_part_of_a_failed_tests_sentence_is_not_reported_beside_it(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(messages=["booleans are not numbers"], command=False)
    pin(proj, capsys)
    for sid, header in (("s1", views.STATUS_HEADER), ("s2", views.PINNED_HEADER)):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
        text = view(mem, sid).render()
        assert text.startswith(header) and views.CHECK_STATUS_HEADER not in text


def test_a_session_that_goes_on_is_not_told_of_what_the_user_took_back(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    for sid in ("s1", "s2", "s3"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    (rid,) = mem.world().records
    commands.run(mem, f"rkm close {rid} project={mem.world().sessions['s3'].state.project}", "cli")
    world = mem.world()
    text = views.since_shown(view(mem, "s3"), world, mem.labels(world), mem.cfg, world.sessions["s3"].state, "s3").render()
    assert text == views.NO_LONGER.format(f'"{OTHER}"', "it")


def test_an_arm_that_lists_the_record_does_not_report_it_too(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
        assert view(mem, sid, arm="ungated").render().count(OTHER) == 1


# The agent's own words are no second print (docs/DESIGN_V4.md D10).


def says(capsys, proj, tmp_path, sid, *calls):  # noqa: F811
    """A session in which the agent makes these tool calls before its check runs."""
    s = base(sid, proj, tmp_path)
    fire(capsys, "SessionStart", {**s, "source": "startup"})
    for i, (tool, given, act) in enumerate(calls):
        use = {**s, "tool_name": tool, "tool_input": given, "tool_use_id": f"{sid}-{i}"}
        fire(capsys, "PreToolUse", use)
        act()
        fire(capsys, "PostToolUse", {**use, "tool_response": {"stdout": "", "stderr": ""}})
    fire(capsys, "SessionEnd", {**s, "reason": "other"})
    return Memory.open()


def written(proj, text, name="calc.py"):  # noqa: F811
    path = proj / name
    return "Write", {"file_path": str(path), "content": text}, lambda: path.write_text(text)


def label_of(mem, words):
    world = mem.world()
    labels = mem.labels(world)
    return next((labels.by_id[r.id].rung.value, labels.by_id[r.id].reason) for r in world.records.values() if r.spec.content == words)


ECHO = ("L1", "the agent had written these words itself before the user's check printed them: needs the user's confirm")


def test_a_print_of_words_the_agent_wrote_is_no_second_one(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    session(capsys, proj, tmp_path, "s1")
    mem = says(capsys, proj, tmp_path, "s2", written(proj, f"def add(a, b):\n    return a + b  # {OTHER}\n"))
    assert label_of(mem, OTHER) == ECHO
    assert view(mem, "s2").render() == f'{views.CHECK_STATUS_HEADER}\n- "{OTHER}"'  # reported still: the check failed and printed it
    # What the agent wrote stays in the project, so a later session's print is no better, however many there are.
    for sid in ("s3", "s4", "s5"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
        assert label_of(mem, OTHER) == ECHO
    (rid,) = mem.world().records
    commands.run(mem, f"rkm confirm {rid}", "cli")
    assert view(mem, "s5").render() == f'{views.CHECK_HEADER}\n- "{OTHER}"'


def test_the_users_confirm_puts_a_message_in_force_whose_every_print_was_the_agents(memory, proj, tmp_path, check, capsys):  # noqa: F811
    """As when the user asked the agent to write the check itself."""
    check(OTHER, messages=[OTHER])
    says(capsys, proj, tmp_path, "s1", written(proj, f"echo '{OTHER}'; exit 1\n", "check.sh"))
    mem, _, _ = session(capsys, proj, tmp_path, "s2")
    assert label_of(mem, OTHER) == ("L0D", ECHO[1]) and views.CHECK_STATUS_HEADER in view(mem, "s2").render()
    (rid,) = mem.world().records
    assert "asked to meet it" in str(commands.run(mem, f"rkm confirm {rid}", "cli"))
    assert view(mem, "s2").render() == f'{views.CHECK_HEADER}\n- "{OTHER}"'


@pytest.mark.parametrize("text", [
    'raise ValueError("the warehouse sends quantities as strings such as \\"12\\"")\n',
    "raise ValueError('the warehouse sends quantities as '\n                 'strings such as \"12\"')\n",
    'x = """the warehouse\n    sends quantities as strings such as "12\""""\n',
])
def test_words_typed_as_a_string_of_code_are_the_same_words(memory, proj, tmp_path, check, capsys, text):  # noqa: F811
    check(MESSAGE)
    session(capsys, proj, tmp_path, "s1")
    assert label_of(says(capsys, proj, tmp_path, "s2", written(proj, text)), MESSAGE) == ECHO


@pytest.mark.parametrize("tool, given", [("Grep", {"pattern": OTHER}), ("TodoWrite", {"todos": [{"content": OTHER}]}), ("Task", {"prompt": OTHER})])
def test_what_goes_into_no_file_is_no_writing(memory, proj, tmp_path, check, capsys, tool, given):  # noqa: F811
    check(OTHER, messages=[OTHER])
    session(capsys, proj, tmp_path, "s1")
    assert label_of(says(capsys, proj, tmp_path, "s2", (tool, given, lambda: None)), OTHER)[0] == "L2"


@pytest.mark.parametrize("sign, rung", [("+", "L1"), (" ", "L2")])
def test_a_codex_patch_is_writing_in_the_lines_it_adds(memory, proj, tmp_path, check, capsys, sign, rung):  # noqa: F811
    check(OTHER, messages=[OTHER])
    session(capsys, proj, tmp_path, "s1")
    patch = f"*** Begin Patch\n*** Update File: calc.py\n@@\n{sign}# {OTHER}\n+x = 2\n*** End Patch\n"
    s = base("s2", proj, tmp_path)
    fire(capsys, "SessionStart", {**s, "source": "startup"})
    call = {**s, "turn_id": "t1", "tool_name": "apply_patch", "tool_use_id": "c1", "tool_input": {"command": patch}}
    fire_codex(capsys, "PreToolUse", call)
    (proj / "calc.py").write_text(f"# {OTHER}\nx = 2\n")
    fire_codex(capsys, "PostToolUse", {**call, "tool_response": "ok"})
    fire(capsys, "SessionEnd", {**s, "reason": "other"})
    assert label_of(Memory.open(), OTHER)[0] == rung


@pytest.mark.parametrize("call", ["edit", "shell"])
def test_an_edit_or_a_command_is_writing_too(memory, proj, tmp_path, check, capsys, call):  # noqa: F811
    check(OTHER, messages=[OTHER])
    session(capsys, proj, tmp_path, "s1")
    path = proj / "calc.py"
    path.write_text("x = 1\n")
    new = f"x = 2  # {OTHER}\n"
    use = ("Edit", {"file_path": str(path), "old_string": "x = 1\n", "new_string": new}, lambda: path.write_text(new)) if call == "edit" else (
        "Bash", {"command": f"cat > calc.py <<'X'\n{new}X"}, lambda: path.write_text(new))
    assert label_of(says(capsys, proj, tmp_path, "s2", use), OTHER) == ECHO


def test_what_the_agent_did_not_write_keeps_its_second_print(memory, proj, tmp_path, check, capsys):  # noqa: F811
    """A part of the words, the words after the check has run, the user's own file changed by a tool, and what the agent only read or said."""
    (proj / "check.sh").write_text(f"echo '{OTHER}'; exit 1\n")
    check(OTHER, messages=[OTHER])
    session(capsys, proj, tmp_path, "s1")
    formatted = ("Bash", {"command": "shfmt -w check.sh"}, lambda: (proj / "check.sh").write_text(f"echo '{OTHER}'\nexit 1\n"))
    mem = says(capsys, proj, tmp_path, "s2", written(proj, "# the ops CLI offers registered functions\n"), formatted)
    assert label_of(mem, OTHER) == ("L2", "the user's check printed its words in two sessions")
    mem = says(capsys, proj, tmp_path, "s3", written(proj, f"# {OTHER}\n"))
    assert label_of(mem, OTHER)[0] == "L2" and views.CHECK_HEADER in view(mem, "s3").render()


def test_in_another_project_the_agents_words_do_not_count(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(OTHER, messages=[OTHER])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    says(capsys, elsewhere, tmp_path, "s0", written(elsewhere, f"# {OTHER}\n"))
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, proj, tmp_path, sid)
    state = mem.world().sessions["s2"].state
    assert views.CHECK_HEADER in packet(mem, state)


def test_a_pinned_tests_sentence_is_the_runners_whatever_the_agent_wrote(memory, proj, tmp_path, check, capsys):  # noqa: F811
    check(messages=[], command=False)
    pin(proj, capsys)
    session(capsys, proj, tmp_path, "s1")
    mem = says(capsys, proj, tmp_path, "s2", written(proj, f"{BAD}# {SAID}\n# {BOOLS}\n"))
    assert label_of(mem, SAID)[0] == "L2"
