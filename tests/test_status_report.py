"""The status report (docs/DESIGN_V4.md 5a, docs/E8.md): while the project's
last outcome check failed on tests that are still pinned, the next session's
start says which, in the runner's own sentences. It is the state of that
check and no record's rung."""

from rka_memory import cli
from rka_memory.domain import Kind
from rka_memory.kernel import views
from rka_memory.service import Memory
from test_hooks import base, fire, proj, spawned, user_config  # noqa: F401
from test_outcome_check import confine  # noqa: F401
from test_pinned_tests import GOOD, SAID, TESTS, pinned, records, session  # noqa: F401


def start_text(mem, proj, arm="gated", channel="session_start"):
    world = mem.world()
    state = next(s.state for s in world.sessions.values() if s.state.project == str(proj))
    return views.packet(world, mem.labels(world), mem.cfg, state, arm=arm, channel=channel).render()


def test_the_session_after_a_failed_check_is_told_which_pinned_test_failed(pinned, capsys, tmp_path):
    mem, _, _ = session(capsys, pinned, tmp_path, "s1")
    assert records(mem) == {SAID: "L1"}

    s2 = base("s2", pinned, tmp_path)
    out = fire(capsys, "SessionStart", {**s2, "source": "startup"})
    text = out["hookSpecificOutput"]["additionalContext"]
    assert text.startswith(views.STATUS_HEADER)
    assert f"- {SAID}\n" in text
    mem = Memory.open()
    delivered = [e for e in mem.ledger.read() if e.kind is Kind.PACKET_DELIVERED and e.session_id == "s2"][-1]
    assert (delivered.payload["status"], delivered.payload["record_ids"]) == (1, [])
    assert records(mem) == {SAID: "L1"}


def test_the_packet_command_prints_what_the_next_session_starts_with(pinned, capsys, tmp_path):
    session(capsys, pinned, tmp_path, "s1")
    assert cli.main(["packet", "--cwd", str(pinned)]) == 0
    printed = capsys.readouterr().out.strip()
    out = fire(capsys, "SessionStart", {**base("s2", pinned, tmp_path), "source": "startup"})
    assert printed.startswith(views.STATUS_HEADER)
    assert out["hookSpecificOutput"]["additionalContext"].startswith(printed)


def test_the_report_ends_when_the_check_passes(pinned, capsys, tmp_path):
    session(capsys, pinned, tmp_path, "s1")
    (pinned / "calc.py").write_text(GOOD)
    mem, verdict, _ = session(capsys, pinned, tmp_path, "s2")
    assert verdict.payload["passed"] is True
    assert start_text(mem, pinned) == ""


def test_the_report_ends_when_the_user_pins_the_test_file_changed(pinned, capsys, tmp_path):
    mem, _, _ = session(capsys, pinned, tmp_path, "s1")
    mem.pin_tests(str(pinned))
    assert SAID in start_text(Memory.open(), pinned)

    (pinned / "tests" / "test_calc.py").write_text(TESTS + "\n\ndef test_one_more():\n    assert True\n")
    mem.pin_tests(str(pinned))
    assert start_text(Memory.open(), pinned) == ""


def test_the_report_is_for_a_session_start_in_an_arm_that_delivers_memory(pinned, capsys, tmp_path):
    mem, _, _ = session(capsys, pinned, tmp_path, "s1")
    assert SAID in start_text(mem, pinned)
    assert start_text(mem, pinned, channel="prompt") == ""
    assert start_text(mem, pinned, arm="none") == ""
    assert start_text(mem, pinned, arm="notepad") == ""


def test_the_report_can_be_turned_off(pinned, capsys, tmp_path, user_config, monkeypatch):
    mem, _, _ = session(capsys, pinned, tmp_path, "s1")
    off = mem.cfg.__class__(**{**mem.cfg.__dict__, "packet_status": False})
    world = mem.world()
    state = world.sessions["s1"].state
    assert views.packet(world, mem.labels(world), off, state, arm="gated", channel="session_start").render() == ""


def test_another_project_gets_no_report(pinned, capsys, tmp_path):
    mem, _, _ = session(capsys, pinned, tmp_path, "s1")
    world = mem.world()
    from dataclasses import replace

    elsewhere = replace(world.sessions["s1"].state, project=str(tmp_path / "other"))
    assert views.packet(world, mem.labels(world), mem.cfg, elsewhere, arm="gated", channel="session_start").render() == ""


def test_a_test_that_failed_twice_is_asked_for_and_not_also_called_no_rule(pinned, capsys, tmp_path):
    """The two headers say opposite things of a line: "not a rule", and "meet it"."""
    for sid in ("s1", "s2"):
        mem, _, _ = session(capsys, pinned, tmp_path, sid)
    assert records(mem) == {SAID: "L2"}
    text = start_text(mem, pinned)
    assert text.startswith(views.PINNED_HEADER) and views.STATUS_HEADER not in text and text.count("test_add_rejects_bool") == 1
    world = mem.world()
    small = views.packet(world, mem.labels(world), mem.cfg, world.sessions["s2"].state, arm="gated", channel="session_start", budget_tokens=1).render()
    assert small.startswith(views.STATUS_HEADER) and views.PINNED_HEADER not in small and SAID in small


def test_the_report_keeps_the_tests_that_failed_once(pinned, capsys, tmp_path):
    session(capsys, pinned, tmp_path, "s1")
    (pinned / "tests" / "test_calc.py").write_text(TESTS + "\n\ndef test_one_more():\n    assert False\n")
    mem = Memory.open()
    mem.pin_tests(str(pinned))
    mem, _, _ = session(capsys, pinned, tmp_path, "s2")
    report, tests, *_ = start_text(mem, pinned).split("\n\n")
    assert report.startswith(views.STATUS_HEADER) and "test_one_more" in report and "test_add_rejects_bool" not in report
    assert tests.startswith(views.PINNED_HEADER) and "test_add_rejects_bool" in tests and "test_one_more" not in tests
