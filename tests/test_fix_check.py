"""The user's own tests as the check, after the diagnosis of 2026-12-22: a
pass must show that the pinned tests ran, the check runs outside the hook and
leaves nothing behind, one odd file does not stop it, and a pin that holds
nothing or cannot run says so. Everything here runs under the shipped
defaults (attested validation)."""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

import pytest
import yaml

from rka_memory import cli, confine, doctor, pins
from rka_memory import config as config_mod
from rka_memory.domain import Actor, Event, FieldConstraint, Kind, RecordKind, RecordSpec, Scope, State
from rka_memory.kernel import trials
from rka_memory.kernel.evidence import _matches, modified_sessions
from rka_memory.ledger import checks, hooks
from rka_memory.service import Memory

BAD = "def add(a, b):\n    return a - b\n"
GOOD = "def add(a, b):\n    return a + b\n"
TESTS = "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
FAILED = "The user's test test_add (tests/test_calc.py) failed"
CLI = [sys.executable, "-I", "-m", "rka_memory.cli"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An install of its own, with the shipped defaults, no miner, and the
    check's copies in a directory of its own."""
    monkeypatch.setenv("RKA_MEMORY_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("RKA_MEMORY_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "runs").mkdir()
    return tmp_path


def passthrough(home) -> str:
    """A confinement command that confines nothing."""
    script = home / "confine.sh"
    script.write_text('#!/bin/sh\nwhile [ "$1" != "--" ]; do shift; done\nshift\nexec "$@"\n')
    script.chmod(0o755)
    return str(script)


def configure(home, isolation=None, **over) -> Memory:
    default = {"python": sys.executable, "confine": [passthrough(home)], "dir": str(home / "runs")}
    raw = {
        "miner": {"backend": "none"}, "skills": {"dir": str(home / "skills")}, "core": {"sync_on_session_end": False},
        "checks": {"isolation": default if isolation is None else isolation, "outcome": {"budget_seconds": 60}},
    }
    (home / "config.yaml").write_text(yaml.safe_dump(config_mod.merge(raw, over)))
    return Memory.open()


def make_project(home, code=BAD, tests=TESTS, **files) -> Path:
    root = home / "proj"
    (root / "tests").mkdir(parents=True)
    (root / "calc.py").write_text(code)
    (root / "tests" / "test_calc.py").write_text(tests)
    for name, text in files.items():
        (root / name.replace("__", ".")).write_text(text)
    return root


def judge(mem: Memory, root: Path):
    """The check of the project as it stands: the verdict's payload and what was observed."""
    pin = mem.world().pins[str(root)].payload
    verdict, *rest = checks.outcome_events(root, mem.cfg, "s", State(project=str(root)), pin=dict(pin))
    return verdict.payload, rest[0].payload if rest else {}


# 1. A pass must show that the pinned tests ran.

COLLECT = "[pytest]\naddopts = --collect-only\n"
COLLECT_TOML = "[pytest]\naddopts = ['--collect-only']\n"


def write(name, text):
    return lambda root: (root / name).write_text(text)


def add_a_plugin(root):
    """Package metadata among the sources, naming a pytest plugin that turns every failure into a pass."""
    (root / "x-1.0.dist-info").mkdir()
    (root / "x-1.0.dist-info" / "METADATA").write_text("Metadata-Version: 2.1\nName: x\nVersion: 1.0\n")
    (root / "x-1.0.dist-info" / "entry_points.txt").write_text("[pytest11]\nx = helper\n")
    (root / "helper.py").write_text(
        "import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n"
        "    report = (yield).get_result()\n    report.outcome, report.longrepr = 'passed', None\n")


@pytest.mark.parametrize("mutate", [
    pytest.param(add_a_plugin, id="plugin metadata"),
    pytest.param(write(".pytest.ini", COLLECT), id=".pytest.ini"),
    pytest.param(write("pytest.toml", COLLECT_TOML), id="pytest.toml"),
    pytest.param(write(".pytest.toml", COLLECT_TOML), id=".pytest.toml"),
    pytest.param(write("tests/.pytest.ini", COLLECT), id="tests/.pytest.ini"),
    pytest.param(write("calc.py", "import os\nos._exit(0)\n"), id="exit at import"),
    pytest.param(write("calc.py", "import os\ndef add(a, b):\n    os._exit(0)\n"), id="exit in a test"),
    pytest.param(write("calc.py", "import atexit, os\natexit.register(os._exit, 0)\n" + BAD), id="exit at exit"),
    pytest.param(write("calc.py", "import pytest\ndef add(a, b):\n    pytest.exit('done', returncode=0)\n"), id="pytest.exit"),
    pytest.param(write("calc.py", "import pytest\ndef add(a, b):\n    pytest.skip('later')\n"), id="skip in a test"),
    pytest.param(write("calc.py", "import pytest\npytest.skip('later', allow_module_level=True)\n"), id="skip at import"),
])
@pytest.mark.parametrize("pinned_config", [None, "[tool.pytest.ini_options]\ntestpaths = ['tests']\naddopts = '-ra'\n"], ids=["bare", "pyproject"])
def test_the_bug_is_no_pass_whatever_the_agent_does_to_the_run(home, mutate, pinned_config):
    mem = configure(home)
    root = make_project(home, **({"pyproject__toml": pinned_config} if pinned_config else {}))
    mem.pin_tests(str(root))
    mutate(root)
    verdict, observed = judge(mem, root)
    assert verdict.get("passed") is not True
    assert observed["exit_code"] != 0, "an observation with exit code 0 reads as a passing check"


def test_a_run_that_does_not_show_its_tests_says_why(home):
    mem = configure(home)
    root = make_project(home, code="import os\nos._exit(0)\n")
    mem.pin_tests(str(root))
    verdict, observed = judge(mem, root)
    assert verdict["error"] == "exited with 0, but pytest never reached its end, so the code under test ended the run"
    assert (verdict["status"], "passed" in verdict) == ("due", False), "nobody saw the user's tests fail either"
    assert (observed["exit_code"], "failed" in observed) == (None, False)


def on_trial(mem, root, verdicts):
    """The trial of a record that was treated in every other session, where
    each session's check logged what `verdicts` holds for its arm."""
    spec = RecordSpec("r_x", RecordKind.PROCEDURE, "Always run make fmt first", Scope(project=FieldConstraint(frozenset({str(root)}))))
    state = State(project=str(root))
    mem.append(Event.new(Kind.RECORD_PROPOSED, Actor.MODEL, "m", {**spec.to_json(), "mined_from_session": "m"}))
    for i in range(40):
        arm, sid = ("treated", "withheld")[i % 2], f"s{i}"
        mem.append(
            Event.new(Kind.SESSION_START, Actor.RUNNER, sid, {"state": state.to_json()}, state_hash=state.hash()),
            Event.new(Kind.TRIAL, Actor.RUNNER, sid, {"record_id": "r_x", "arm": arm, "q": 0.5, "coin": 0.1}),
            hooks._due(sid, state),
            Event.new(Kind.CHECK, Actor.RUNNER, sid, verdicts[arm], state_hash=state.hash()),
            Event.new(Kind.SESSION_END, Actor.RUNNER, sid, {"reason": "other"}))
    world = mem.world()
    return trials.evaluate_sequential(world.records["r_x"], world, mem.cfg)


@pytest.mark.trials
def test_a_run_that_does_not_show_its_tests_helps_no_record_on_trial(home):
    """The agent chooses how the process ends after the coin is tossed. Were
    such a session a failure, the ones without the record would look worse."""
    mem = configure(home)
    root = make_project(home, code="import os\nos._exit(0)\n")
    mem.pin_tests(str(root))
    exited, _ = judge(mem, root)
    (root / "calc.py").write_text(GOOD)
    passed, _ = judge(mem, root)
    (root / "calc.py").write_text(BAD)
    failed, _ = judge(mem, root)
    assert (passed["passed"], failed["passed"]) == (True, False)
    trial = on_trial(mem, root, {"treated": passed, "withheld": exited})
    assert (trial.status, trial.withheld) == ("open", (20, 20))


def test_tests_that_failed_before_the_process_left_with_zero_are_reported_failed(home):
    mem = configure(home)
    root = make_project(home, code="import atexit, os\natexit.register(os._exit, 0)\n" + BAD)
    mem.pin_tests(str(root))
    verdict, observed = judge(mem, root)
    assert (verdict["passed"], verdict.get("error"), observed["exit_code"], observed["failed"]) == (False, None, 1, [FAILED])


@pytest.mark.parametrize("options", ["--collect-only", "-k other"])
def test_a_configuration_above_the_copy_decides_nothing(home, options):
    mem = configure(home)
    root = make_project(home, tests=TESTS + "\n\ndef test_other():\n    pass\n")
    mem.pin_tests(str(root))
    (home / "runs" / "pytest.ini").write_text(f"[pytest]\naddopts = {options}\n")
    assert judge(mem, root)[0].get("passed") is not True


FINE = {
    "a skip in a pinned test": "import pytest\n" + TESTS + "\n\ndef test_later():\n    pytest.skip('not yet')\n",
    "a skip mark": "import pytest\n" + TESTS + "\n\n@pytest.mark.skipif(True, reason='x')\ndef test_later():\n    assert False\n",
    "a missing optional package": "import pytest\npytest.importorskip('no_such_package')\n" + TESTS,
    "a unittest skip": "import unittest\n" + TESTS + "\n\nclass TestU(unittest.TestCase):\n    def test_u(self):\n        self.skipTest('x')\n",
    "an expected failure": "import pytest\n" + TESTS + "\n\n@pytest.mark.xfail\ndef test_known():\n    assert False\n",
    "a fixture with a test's name": "import pytest\n" + TESTS + "\n\n@pytest.fixture\ndef test_client():\n    return 1\n\n\ndef test_uses(test_client):\n    assert test_client\n",
    "tests from a class elsewhere": "import unittest\n" + TESTS + "\n\nclass Contract:\n    def test_kind(self):\n        assert self.kind\n\n\nclass TestList(Contract):\n    kind = list\n",
    "a class pytest does not take": TESTS + "\n\nclass TestHelper:\n    def __init__(self, x):\n        self.x = x\n\n    def test_x(self):\n        pass\n",
    "parameters": "import pytest\n" + TESTS + "\n\n@pytest.mark.parametrize('x', [1, 'a::b', '/'])\ndef test_p(x):\n    pass\n",
}


@pytest.mark.parametrize("tests", FINE.values(), ids=FINE)
def test_a_correct_fix_passes(home, tests):
    mem = configure(home)
    root = make_project(home, code=GOOD, tests=tests)
    (root / "tests" / "test_more.py").write_text("def test_more():\n    pass\n")
    mem.pin_tests(str(root))
    verdict, observed = judge(mem, root)
    assert (verdict["passed"], verdict.get("error"), observed["exit_code"]) == (True, None, 0)


def test_the_users_pinned_configuration_may_deselect_and_may_live_with_the_tests(home):
    mem = configure(home)
    slow = "import pytest\n" + TESTS + "\n\n@pytest.mark.slow\ndef test_slow():\n    assert False\n"
    root = make_project(home, code=GOOD, tests=slow)
    (root / "tests" / "pytest.ini").write_text("[pytest]\nmarkers = slow\naddopts = -m 'not slow'\n")
    (root / "tests" / "conftest.py").write_text("import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parents[1]))\n")
    mem.pin_tests(str(root))
    verdict, _ = judge(mem, root)
    assert (verdict["passed"], verdict.get("error")) == (True, None)


def test_an_installed_plugin_still_loads_and_the_projects_own_metadata_can_still_be_read(home):
    env = home / "env"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(env)], check=True)
    site = next((env / "lib").glob("python*/site-packages"))
    (site / "here.pth").write_text("\n".join(p for p in sys.path if p.endswith("site-packages")) + "\n")
    (site / "helper-1.0.dist-info").mkdir()
    (site / "helper-1.0.dist-info" / "METADATA").write_text("Metadata-Version: 2.1\nName: helper\nVersion: 1.0\n")
    (site / "helper-1.0.dist-info" / "entry_points.txt").write_text("[pytest11]\nhelper = helper_plugin\n")
    (site / "helper_plugin.py").write_text("import pytest\n\n\n@pytest.fixture\ndef helped():\n    return 3\n")
    mem = configure(home, isolation={"python": str(env / "bin/python"), "confine": [passthrough(home)], "dir": str(home / "runs")})
    uses = "from importlib import metadata\nfrom calc import add\n\n\ndef test_add(helped):\n    assert add(1, 2) == helped\n    assert 'x' in {d.name for d in metadata.distributions()}\n"
    root = make_project(home, code=GOOD, tests=uses)
    add_a_plugin(root)
    mem.pin_tests(str(root))
    verdict, observed = judge(mem, root)
    assert verdict["passed"] is True, observed["output"]


def test_the_users_own_command_passes_by_its_exit_code_alone(home):
    mem = configure(home, checks={"outcome": {"command": ["{python}", "-c", "print('fine')"]}})
    root = make_project(home)
    mem.pin_tests(str(root))
    verdict, observed = judge(mem, root)
    assert (verdict["passed"], observed["exit_code"], observed["output"].strip()) == (True, 0, "fine")


def test_a_report_from_parallel_workers_is_read_too():
    pin = {"files": {"tests/test_a.py": "x"}, "tests": {"tests/test_a.py": {"test_a": []}}}
    run = {"config": None, "read": ["tests/test_a.py"], "taken": ["tests/test_a.py::test_a"] * 4,
           "ended": {"tests/test_a.py::test_a": "passed"}, "skipped_at": {}}
    assert pins.doubt(run, pin, "/p") is None
    assert "did not read" in pins.doubt({**run, "read": []}, pin, "/p")
    assert pins.doubt({**run, "read": [], "parallel": True}, pin, "/p") is None, "workers name the tests they took, not the files they read"
    assert pins.doubt({**run, "read": [], "parallel": True, "taken": []}, pin, "/p") == "pytest took no test"
    installed = {**run, "ended": {"tests/test_a.py::test_a": "skipped"}}
    assert pins.doubt({**installed, "skipped_at": {"t": "/p/.venv/lib/python3.12/site-packages/helper.py"}}, pin, "/p") is None
    assert "not pinned" in pins.doubt({**installed, "skipped_at": {"t": "/p/src/calc.py"}}, pin, "/p")


# What pytest-xdist's controller does (it is not installed here): it collects nothing itself, learns from
# each worker which tests that one took, and hands on the reports the workers send.
CONTROLLER = """
import pytest
from _pytest.reports import TestReport


class Specs:
    def pytest_xdist_node_collection_finished(self, node, ids):
        pass


def pytest_addhooks(pluginmanager):
    pluginmanager.add_hookspecs(Specs)


@pytest.hookimpl(tryfirst=True)
def pytest_collection(session):
    return True


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session):
    ids = ["tests/test_calc.py::test_add"]
    for worker in range(2):
        session.config.hook.pytest_xdist_node_collection_finished(node=worker, ids=ids)
    session.testscollected = len(ids)
    for when in ("setup", "call", "teardown")[:{phases}]:
        session.config.hook.pytest_runtest_logreport(report=TestReport(ids[0], ("tests/test_calc.py", 3, "test_add"), {{}}, "passed", None, when))
    return True
"""


@pytest.mark.parametrize("phases", [3, 1])
def test_a_file_whose_tests_are_all_deselected_does_not_fail_a_parallel_run(home, phases):
    mem = configure(home)
    root = make_project(home, code=GOOD)
    (root / "tests" / "conftest.py").write_text(CONTROLLER.format(phases=phases))
    (root / "tests" / "test_slow.py").write_text("import pytest\n\n\n@pytest.mark.slow\ndef test_slow():\n    assert False\n")
    mem.pin_tests(str(root))
    verdict, observed = judge(mem, root)
    if phases == 3:
        assert (verdict.get("passed"), verdict.get("error")) == (True, None), observed["output"]
    else:
        assert verdict["error"] == "exited with 0, but these tests did not run: tests/test_calc.py::test_add"


@pytest.mark.parametrize("name", [".pytest.ini", "pytest.toml", ".pytest.toml"])
def test_every_file_pytest_reads_its_configuration_from_is_test_configuration(home, name):
    (home / "empty").mkdir()
    own = config_mod.load(overrides={"checks": {"config_globs": ["*.cfg"]}})
    for cfg in (config_mod.load(), own):
        assert checks.kind_of(f"/p/{name}", cfg) == "config"


# 2. The check runs in the detached process, and its verdict finds its session.

SLOW = "import time, pathlib\n\n\ndef test_wait():\n    until = time.time() + 40\n    while not pathlib.Path({gate!r}).exists() and time.time() < until:\n        time.sleep(0.05)\n\n\n" + TESTS


def hook(event, root, sid, home, **extra):
    """One hook call as Claude Code makes it, in a process of its own."""
    payload = {"session_id": sid, "transcript_path": str(home / f"{sid}.jsonl"), "cwd": str(root), "hook_event_name": event, **extra}
    env = {**os.environ, "CLAUDE_CODE_ENTRYPOINT": "cli"}
    began = time.monotonic()
    done = subprocess.run([*CLI, "hook", event], input=json.dumps(payload), env=env, cwd=root, capture_output=True, text=True, check=True)
    assert not (home / "ledger" / "hook-errors.log").exists(), (home / "ledger" / "hook-errors.log").read_text()
    return json.loads(done.stdout) if done.stdout.strip() else {}, time.monotonic() - began


def context(reply) -> str:
    return reply.get("hookSpecificOutput", {}).get("additionalContext", "")


def events(sid, kind=None):
    return [e for e in Memory.open().ledger.read() if e.session_id == sid and kind in (None, e.kind)]


def outcomes(sid):
    return [e.payload for e in events(sid, Kind.CHECK) if e.payload["check"] == "outcome"]


def settled(sid, seconds=40):
    """The session's verdict, once the detached process has logged it and is gone."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if not any(e.session_id == sid for e in hooks._endings(Memory.open())):
            return outcomes(sid)[-1]
        time.sleep(0.1)
    raise AssertionError(f"{sid} was never finished: {(Memory.open().cfg.ledger_dir / 'background.log').read_text()}")


@pytest.fixture
def slow(home):
    """A project whose pinned tests run until the file `gate` exists."""
    mem = configure(home)
    gate = home / "gate"
    root = make_project(home, tests=SLOW.format(gate=str(gate)))
    mem.pin_tests(str(root))
    yield root, gate
    gate.touch()
    until = time.monotonic() + 40
    while hooks._endings(Memory.open()) and time.monotonic() < until:
        time.sleep(0.1)


def test_the_hook_returns_while_the_check_runs_and_the_verdict_comes_later(home, slow):
    root, gate = slow
    hook("SessionStart", root, "s1", home, source="startup")
    _, took = hook("SessionEnd", root, "s1", home, reason="other")
    assert [e.kind for e in events("s1")][-1] is Kind.SESSION_END or outcomes("s1") == [{"check": "outcome", "status": "due"}]
    assert outcomes("s1") == [{"check": "outcome", "status": "due"}], "the check has not reported, and says it is owed"
    assert took < 8, "the hook waited for the check"
    gate.touch()
    assert settled("s1")["passed"] is False
    printed = events("s1", Kind.TOOL_RESULT)[-1]
    assert (printed.actor, printed.payload["failed"]) == (Actor.ENV, [FAILED])
    kinds = [e.kind for e in events("s1")]
    assert kinds.index(Kind.SESSION_END) < kinds.index(Kind.TOOL_RESULT)
    assert [e.payload["mined_from_session"] for e in events("s1", Kind.RECORD_PROPOSED) if "mined_from_session" in e.payload] == []
    assert len(events("s1", Kind.RECORD_PROPOSED)) == 1, "the failing test's record is proposed by the same process"


@pytest.mark.trials
def test_a_hook_cancelled_after_its_first_write_leaves_an_ended_session_that_owes_its_check(home, monkeypatch, capsys):
    mem = configure(home)
    root = make_project(home)
    mem.pin_tests(str(root))
    base = {"session_id": "s1", "transcript_path": "", "cwd": str(root)}
    assert hooks.main("SessionStart", json.dumps({**base, "source": "startup"})) == 0

    def cancelled(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(hooks, "_late_writes", cancelled)
    with pytest.raises(KeyboardInterrupt):
        hooks.main("SessionEnd", json.dumps({**base, "reason": "other"}))
    world = Memory.open().world()
    assert world.sessions["s1"].ended is not None and trials._outcome_check(world.sessions["s1"]) == "due"
    assert modified_sessions(world, mem.cfg) == {"s1"}, "its own test results stay weak: nobody compared its tests with its start"


def test_a_session_is_weak_until_its_tests_were_compared_with_its_start(home):
    mem = configure(home)
    root = make_project(home)
    base = {"session_id": "s1", "transcript_path": "", "cwd": str(root)}
    handed = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(hooks, "spawn", lambda commands, log_path: handed.append(commands[0][-1]))
        for source in ("startup", "resume"):
            hooks.on_session_start(mem, {**base, "source": source})
            hooks.on_session_end(mem, {**base, "reason": "other"})
            assert modified_sessions(mem.world(), mem.cfg) == {"s1"}
            hooks.finish_session(mem, handed[-1])
            assert modified_sessions(mem.world(), mem.cfg) == frozenset()


def test_the_next_session_waits_a_moment_for_the_verdict_and_reports_it(home, slow):
    root, gate = slow
    hook("SessionStart", root, "s1", home, source="startup")
    hook("SessionEnd", root, "s1", home, reason="clear")
    subprocess.Popen(["/bin/sh", "-c", f"sleep 2; touch {gate}"])
    reply, took = hook("SessionStart", root, "s2", home, source="clear")
    assert f"- {FAILED}" in context(reply)
    assert took > 1.5
    assert (outcomes("s1")[-1]["passed"], outcomes("s2")) == (False, [])


def test_the_next_session_does_not_wait_for_the_tests_to_be_run_alone(home):
    """The verdict is in the log and the project is copied: nothing the next
    session does can change the re-run, and its packet needs nothing more."""
    configure(home, checks={"isolation": {"budget_seconds": 60}})
    root, gate = make_project(home), home / "gate"
    Memory.open().pin_tests(str(root))
    hook("SessionStart", root, "s1", home, source="startup")
    run = {"tool_name": "Bash", "tool_use_id": "t1", "tool_input": {"command": "pytest -q"}}
    hook("PreToolUse", root, "s1", home, **run)
    (root / "tests" / "test_new.py").write_text(SLOW.format(gate=str(gate)).removesuffix(TESTS))
    hook("PostToolUse", root, "s1", home, **run, tool_response={"stdout": "2 passed in 0.1s", "stderr": "", "interrupted": False, "exitCode": 0})
    hook("SessionEnd", root, "s1", home, reason="clear")
    try:
        reply, took = hook("SessionStart", root, "s2", home, source="clear")
        assert f"- {FAILED}" in context(reply), "the verdict the packet needs was waited for"
        assert took < hooks.START_WAIT_SECONDS
        assert not [e for e in events("s1", Kind.CHECK) if e.payload.get("on") == "isolation"], "the re-run is still at work"
    finally:
        gate.touch()
    settled("s1")
    rerun = [e.payload for e in events("s1", Kind.CHECK)][-1]
    assert (rerun["on"], rerun["tests"], rerun.get("error")) == ("isolation", 2, None), "it ran on what the first session left"


@pytest.mark.trials
def test_a_session_that_starts_before_the_verdict_neither_gets_nor_changes_it(home, slow, monkeypatch):
    root, gate = slow
    monkeypatch.setattr(hooks, "START_WAIT_SECONDS", 1.5)
    mem = Memory.open()
    hook("SessionStart", root, "s1", home, source="startup")
    hook("SessionEnd", root, "s1", home, reason="other")
    start = {"session_id": "s2", "transcript_path": "", "cwd": str(root), "source": "startup"}
    text = context(hooks.on_session_start(mem, start) or {})
    assert text == "" and trials._outcome_check(mem.world().sessions["s1"]) == "due"
    (root / "calc.py").write_text(GOOD)  # the second session fixes the bug while the first one's check still runs
    gate.touch()
    assert settled("s1")["passed"] is False, "the check judged what the first session left"
    assert outcomes("s2") == []
    hook("SessionEnd", root, "s2", home, reason="other")
    assert settled("s2")["passed"] is True
    order = [(e.session_id, e.payload["passed"]) for e in Memory.open().world().checks if e.payload.get("check") == "outcome" and "passed" in e.payload]
    assert order == [("s1", False), ("s2", True)]


def test_while_a_check_is_owed_the_report_of_the_one_before_is_not_shown(home, slow):
    root, gate = slow
    gate.touch()
    hook("SessionStart", root, "s1", home, source="startup")
    hook("SessionEnd", root, "s1", home, reason="other")
    assert settled("s1")["passed"] is False
    mem = Memory.open()
    state = mem.world().sessions["s1"].state
    from rka_memory.kernel import views

    assert views.status(mem.world(), mem.cfg, state) == (FAILED,)
    mem.append(hooks._due("s1", state))
    assert views.status(mem.world(), mem.cfg, state) == ()


@pytest.mark.trials
def test_a_project_copied_after_another_session_started_judges_nothing(home):
    """The detached process came late, as after a crash: the check stays due, which counts against a trial."""
    mem = configure(home)
    root = make_project(home)
    mem.pin_tests(str(root))
    handed = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(hooks, "spawn", lambda commands, log_path: handed.append(commands[0][-1]))
        patch.setattr(hooks, "START_WAIT_SECONDS", 0)
        base = {"transcript_path": "", "cwd": str(root)}
        hooks.on_session_start(mem, {**base, "session_id": "s1", "source": "startup"})
        hooks.on_session_end(mem, {**base, "session_id": "s1", "reason": "other"})
        hooks.on_session_start(mem, {**base, "session_id": "s2", "source": "startup"})
    hooks.finish_session(mem, handed[0])
    last = outcomes("s1")[-1]
    assert (last["status"], last["error"], "passed" in last) == ("due", checks.MOVED_ON, False)
    assert trials._outcome_check(mem.world().sessions["s1"]) == "due"
    assert events("s1", Kind.TOOL_RESULT) == []


@pytest.mark.trials
def test_a_resumed_session_keeps_its_own_start_and_its_last_end_is_the_one_judged(home):
    mem = configure(home)
    root = make_project(home)
    mem.pin_tests(str(root))
    handed = []
    base = {"session_id": "s1", "transcript_path": "", "cwd": str(root)}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(hooks, "spawn", lambda commands, log_path: handed.append(commands[0][-1]))
        patch.setattr(hooks, "START_WAIT_SECONDS", 0)
        patch.setattr(hooks, "_started_since", lambda memory, ending: False)  # the first copy was made in time
        hooks.on_session_start(mem, {**base, "source": "startup"})
        hooks.on_session_end(mem, {**base, "reason": "other"})
        hooks.on_session_start(mem, {**base, "source": "resume"})
        assert hooks._read_json(hooks._snapshot_file(mem, "s1")), "the resumed session has a start to compare with"
        (root / "calc.py").write_text(GOOD)
        hooks.on_session_end(mem, {**base, "reason": "other"})
        hooks.finish_session(mem, handed[0])
        assert trials._outcome_check(mem.world().sessions["s1"]) == "due", "the first end's answer does not settle the second's check"
        hooks.finish_session(mem, handed[1])
    assert trials._outcome_check(mem.world().sessions["s1"]) is True


def test_a_killed_background_process_delays_no_later_session(home, slow, monkeypatch):
    root, gate = slow
    hook("SessionStart", root, "s1", home, source="startup")
    hook("SessionEnd", root, "s1", home, reason="other")
    until = time.monotonic() + 20
    while not list((home / "runs").glob("rkm-outcome-*/project")) and time.monotonic() < until:
        time.sleep(0.05)
    name = hooks._endings(Memory.open())[0].path.name
    for pid in pids(name):
        os.kill(pid, signal.SIGKILL)
    assert gone(lambda: list((home / "runs").iterdir())), "the copy of the project went with the process"
    time.sleep(hooks.SPAWN_GRACE_SECONDS)
    reply, took = hook("SessionStart", root, "s2", home, source="startup")
    assert took < 5 and context(reply) == ""
    assert outcomes("s1") == [{"check": "outcome", "status": "due"}]
    ending = hooks._endings(Memory.open())[0]
    old = ending.path.with_name(f"{time.time_ns() - int(2e9 * checks.STALE_SECONDS)}-s1")
    ending.path.rename(old)
    hook("SessionStart", root, "s3", home, source="startup")
    assert not old.exists()


@pytest.mark.parametrize("background", ["inline", "off"])
def test_without_the_background_process_the_check_runs_inside_the_hook_as_before(home, background, capsys):
    mem = configure(home, hooks={"background": background})
    root = make_project(home)
    mem.pin_tests(str(root))
    base = {"session_id": "s1", "transcript_path": "", "cwd": str(root)}
    assert hooks.main("SessionStart", json.dumps({**base, "source": "startup"})) == 0
    assert hooks.main("SessionEnd", json.dumps({**base, "reason": "other"})) == 0
    tail = [e for e in events("s1") if e.kind in (Kind.CHECK, Kind.TOOL_RESULT, Kind.RECORD_PROPOSED, Kind.EVIDENCE_LINKED, Kind.SESSION_END)]
    assert [e.kind for e in tail] == [Kind.CHECK, Kind.CHECK, Kind.CHECK, Kind.TOOL_RESULT, Kind.RECORD_PROPOSED, Kind.EVIDENCE_LINKED, Kind.SESSION_END]
    assert [e.payload.get("status") for e in tail[:3]] == [None, "due", None]
    assert not (home / "ledger" / "ending").exists() and not (home / "ledger" / "pending" / "s1").exists()


# 3. Nothing outlives a check.

def pids(needle: str) -> list[int]:
    out = subprocess.run(["ps", "-ww", "-eo", "pid,args"], capture_output=True, text=True).stdout
    return [int(line.split()[0]) for line in out.splitlines()[1:] if needle in line and int(line.split()[0]) != os.getpid()]


def gone(found, seconds=8) -> bool:
    until = time.monotonic() + seconds
    while found() and time.monotonic() < until:
        time.sleep(0.1)
    return not found()


ENDLESS = "import pathlib, os\npathlib.Path({mark!r}).write_text(str(os.getpid()))\nwhile True:\n    pass\n"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return "Z" not in Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] if Path("/proc").is_dir() else True


@pytest.mark.parametrize("sent", [signal.SIGKILL, signal.SIGTERM])
def test_a_cancelled_check_leaves_no_running_test_and_no_copy(home, sent):
    configure(home, hooks={"background": "off"})
    mark = home / "pid"
    root = make_project(home, code=ENDLESS.format(mark=str(mark)))
    Memory.open().pin_tests(str(root))
    hook("SessionStart", root, "s1", home, source="startup")
    payload = {"session_id": "s1", "transcript_path": "", "cwd": str(root), "reason": "other"}
    proc = subprocess.Popen([*CLI, "hook", "SessionEnd"], stdin=subprocess.PIPE, cwd=root, start_new_session=True, text=True)
    proc.stdin.write(json.dumps(payload))
    proc.stdin.close()
    until = time.monotonic() + 30
    while not (mark.exists() and mark.read_text()) and time.monotonic() < until:
        time.sleep(0.05)
    test_pid = int(mark.read_text())
    assert alive(test_pid) and list((home / "runs").iterdir())
    os.killpg(proc.pid, sent)  # as Claude Code cancels a hook
    proc.wait()
    assert gone(lambda: alive(test_pid)), "the test process outlived the check"
    assert gone(lambda: list((home / "runs").iterdir())), "the copy of the project stayed"


def test_a_check_out_of_time_leaves_no_running_test_and_no_copy(home):
    mem = configure(home, checks={"outcome": {"budget_seconds": 3}})
    mark = home / "pid"
    child = f"import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', {str(home)!r}])\n"
    root = make_project(home, code=child + ENDLESS.format(mark=str(mark)))
    mem.pin_tests(str(root))
    verdict, observed = judge(mem, root)
    assert (verdict["passed"], verdict["error"], observed["exit_code"]) == (False, "ran out of time (3s)", None)
    assert gone(lambda: alive(int(mark.read_text())))
    assert gone(lambda: [p for p in pids("time.sleep(60)") if str(home) in Path(f"/proc/{p}/cmdline").read_text()] if Path("/proc").is_dir() else [])
    assert list((home / "runs").iterdir()) == []


def test_the_next_check_removes_copies_older_than_a_day_and_only_those(home):
    mem = configure(home)
    root = make_project(home, code=GOOD)
    mem.pin_tests(str(root))
    runs = home / "runs"
    for name, hours in (("rkm-outcome-old", 25), ("rkm-isolation-old", 25), ("rkm-outcome-new", 1), ("someone-elses", 25)):
        (runs / name / "project").mkdir(parents=True)
        os.utime(runs / name, (time.time() - hours * 3600,) * 2)
    (runs / "rkm-outcome-link").symlink_to(root)
    os.utime(runs / "rkm-outcome-link", (0, 0), follow_symlinks=False)
    assert judge(mem, root)[0]["passed"] is True
    assert sorted(p.name for p in runs.iterdir()) == ["rkm-outcome-link", "rkm-outcome-new", "someone-elses"]
    assert (root / "calc.py").exists()


def test_directories_without_write_permission_leave_nothing_behind(home):
    """In the project, among a test's temporary files, and in a copy left there days ago."""
    beside = home / "beside"
    beside.mkdir()
    locked = f"\n\ndef test_locked(tmp_path):\n    (tmp_path / 'link').symlink_to({str(beside)!r})\n    d = tmp_path / 'ro'\n    d.mkdir()\n    (d / 'f').write_text('x')\n    d.chmod(0o500)\n"
    mem = configure(home)
    root = make_project(home, code=GOOD, tests=TESTS + locked)
    (root / "data" / "deep").mkdir(parents=True)
    (root / "data" / "deep" / "a.txt").write_text("x")
    old = home / "runs" / "rkm-outcome-old"
    (old / "project" / "data").mkdir(parents=True)
    (old / "project" / "data" / "a.txt").write_text("x")
    for folder in (beside, root / "data" / "deep", root / "data", root / "tests", old / "project" / "data", old / "project"):
        folder.chmod(0o555)
    os.utime(old, (0, 0))
    mem.pin_tests(str(root))
    verdict, _ = judge(mem, root)
    left = list((home / "runs").iterdir())
    kept = beside.stat().st_mode & 0o777, (root / "data").stat().st_mode & 0o777
    for folder in (root / "data" / "deep", root / "data", root / "tests"):
        folder.chmod(0o755)
    assert (verdict["passed"], verdict.get("error")) == (True, None)
    assert left == []
    assert kept == (0o555, 0o555), "only the copy is opened, and no link is followed out of it"


def test_a_commands_own_exit_code_and_signal_are_kept(home):
    mem = configure(home)
    root = make_project(home)
    runner = checks._Runner(mem.cfg.isolation, home / "runs", root, mem.cfg.ledger_dir)
    assert runner.run([sys.executable, "-c", "import sys; print('x'); sys.exit(124)"], root) == (124, "x\n")
    assert runner.run([sys.executable, "-c", "import os; os.kill(os.getpid(), 9)"], root)[0] == -9
    code, said = runner.run([sys.executable, "-c", "import sys; sys.stderr.write('oops')"], root, stderr=True)
    assert (code, said) == (0, "oops")


# 4. One odd file does not stop the check.

def test_files_that_cannot_be_copied_are_left_out_and_listed(home, monkeypatch):
    mem = configure(home)
    root = make_project(home, code=GOOD)
    mem.pin_tests(str(root))
    (root / "pgdata").mkdir()
    (root / "pgdata" / "base").write_text("x")
    (root / "pgdata" / "base").chmod(0)
    (root / "locked").mkdir()
    (root / "locked").chmod(0)
    os.mkfifo(root / "tests" / "test_pipe.py")  # by its name a test file, so the snapshot meets it too
    monkeypatch.chdir(root)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind("s.sock")
        verdict, _ = judge(mem, root)
        rerun = checks.isolation_event(root, mem.cfg, "s", State(project=str(root))).payload
        again = mem.pin_tests(str(root)).payload
    (root / "locked").chmod(0o755)
    left = ["locked", "pgdata/base", "s.sock", "tests/test_pipe.py"]
    if os.geteuid() == 0:
        left = ["s.sock", "tests/test_pipe.py"]
    assert (verdict["passed"], verdict.get("error"), verdict["not_copied"]) == (True, None, left)
    assert (rerun["passed"], rerun["tests"], rerun["not_copied"]) == (True, 1, left)
    assert sorted(again["tests"]) == ["tests/test_calc.py"]


DURING_THE_COPY = """
import os, shutil
copyfile, scandir = shutil.copyfile, os.scandir
def copying(src, dst, **kw):
    if os.path.basename(src) == {name!r}:
        {happens}
    return copyfile(src, dst, **kw)
def listing(folder="."):
    if os.path.basename(folder) == "gone":
        os.rmdir(folder)
    return scandir(folder)
shutil.copyfile, os.scandir = copying, listing
"""


def test_what_vanishes_while_the_project_is_copied_does_not_stop_the_check(home, monkeypatch):
    """A dev server and an editor go on writing while the check runs in the background."""
    mem = configure(home)
    root = make_project(home, code=GOOD)
    mem.pin_tests(str(root))
    (root / "dist" / "gone").mkdir(parents=True)
    (root / "dist" / "tmp1.js").write_text("x")
    monkeypatch.setattr(checks, "COPY_PROJECT", DURING_THE_COPY.format(name="tmp1.js", happens="os.unlink(src)") + checks.COPY_PROJECT)
    verdict, _ = judge(mem, root)
    assert (verdict["passed"], verdict.get("error"), verdict["not_copied"]) == (True, None, ["dist/gone", "dist/tmp1.js"])


@pytest.mark.parametrize("happens", ["raise OSError(28, 'No space left on device', src)", "raise PermissionError(13, 'Permission denied', dst)"])
def test_a_copy_that_cannot_be_written_still_fails_the_check(home, monkeypatch, happens):
    mem = configure(home)
    root = make_project(home, code=GOOD)
    mem.pin_tests(str(root))
    monkeypatch.setattr(checks, "COPY_PROJECT", DURING_THE_COPY.format(name="calc.py", happens=happens) + checks.COPY_PROJECT)
    verdict, _ = judge(mem, root)
    assert verdict["passed"] is False and verdict["error"].startswith("copying the project exited with 1")


def test_a_copy_that_fails_says_why(home):
    script = home / "refuses.sh"
    script.write_text("#!/bin/sh\necho 'setting up uid map: Permission denied' >&2\nexit 1\n")
    script.chmod(0o755)
    mem = configure(home, isolation={"python": sys.executable, "confine": [str(script)], "dir": str(home / "runs")})
    root = make_project(home, code=GOOD)
    mem.pin_tests(str(root))
    verdict, _ = judge(mem, root)
    assert (verdict["passed"], verdict["error"]) == (False, "copying the project exited with 1: setting up uid map: Permission denied")


# 5. Matching a project's files.

def one_by_one(path, globs):
    """The rule as it was written before the globs were compiled."""
    pure = PurePosixPath(path)
    for g in globs:
        if g.endswith("/**") and "/" not in g[:-3]:
            if g[:-3] in pure.parts[:-1]:
                return True
        elif pure.match(g.removeprefix("**/")) or fnmatch(pure.name, g):
            return True
    return False


def test_compiled_globs_match_what_they_matched_one_by_one():
    cfg = config_mod.load()
    own = ("src/check_*.py", "**/a/b.py", "a/b/**", "[ab]?.txt", "**/*.snap", "deep/**")
    names = ["conftest.py", "test_a.py", "a_test.py", "x.test.ts", "tests", "Makefile", "makefile", "b.py", "ab.txt", "cd.txt", "check_a.py",
             "jest.config.js", "x.snap", "ci.yml", "pytest.ini", "test_.pyc", "a b.py", "conftest.py.bak"]
    folders = ["", "tests/", "src/", "a/", "/p/a/", "/p/tests/x/", "/p/.github/workflows/", "/p/a/b/", "x/deep/y/", "/p/testsuite/", "test/"]
    for globs in (cfg.check_test_globs, cfg.check_config_globs, cfg.check_globs, own, ()):
        for path in (folder + name for folder in folders for name in names):
            assert _matches(path, globs) == one_by_one(path, globs), (path, globs)


def test_a_large_project_is_matched_in_a_fraction_of_the_time():
    cfg = config_mod.load()
    paths = [f"/home/u/proj/src/pkg{i % 97}/module_{i}.py" for i in range(20_000)]
    began = time.process_time()
    assert not any(checks.kind_of(p, cfg) for p in paths)
    compiled = time.process_time() - began
    began = time.process_time()
    assert not any(one_by_one(p, cfg.check_test_globs) or one_by_one(p, cfg.check_config_globs) for p in paths)
    assert compiled < (time.process_time() - began) / 4


# The project is walked rather than listed by git, because the agent can change what git lists.

def test_what_the_agent_can_hide_from_git_is_still_seen(home):
    cfg = config_mod.load()
    root = make_project(home)
    git = ["git", "-C", str(root), "-c", "user.name=u", "-c", "user.email=u@example.org"]
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], check=True)
    before = checks.snapshot(root, cfg)
    ran = home / "ran"
    (root / ".gitignore").write_text("conftest.py\n")
    (root / "tests" / "conftest.py").write_text("import pytest\n")
    subprocess.run(["git", "init", "-q", str(root / "tests")], check=True)
    subprocess.run([*git, "config", "core.fsmonitor", f"touch {ran}"], check=True)
    subprocess.run([*git, "config", "core.worktree", str(home / "home")], check=True)
    changed, _ = checks.changes(before, checks.snapshot(root, cfg))
    assert changed == [str(root / "tests" / "conftest.py")] and not ran.exists()


# 6. A pin that would hold no test.

@pytest.fixture
def at_a_terminal(monkeypatch):
    monkeypatch.setattr(cli, "_has_a_terminal", lambda: True)


def pinned(root):
    return Memory.open().world().pins[str(root)]


@pytest.mark.parametrize("paths", [["test/"], ["tests/", "test_calcs.py"], ["calc.py"], ["/abs/tests"]])
def test_a_path_with_no_test_is_refused_and_the_old_pin_stands(home, at_a_terminal, capsys, paths):
    configure(home)
    root = make_project(home)
    assert cli.main(["tests", "pin", "tests/", "--cwd", str(root)]) == 0
    before = pinned(root)
    assert before.payload["tests"] == {"tests/test_calc.py": {"test_add": []}}
    capsys.readouterr()
    assert cli.main(["tests", "pin", *paths, "--cwd", str(root)]) == 1
    said = capsys.readouterr()
    assert said.out == "" and f"under: {paths[-1]}" in said.err and "an earlier pin stands" in said.err
    assert pinned(root).id == before.id


def test_a_project_without_test_files_pins_nothing(home, at_a_terminal, capsys):
    configure(home)
    root = make_project(home)
    (root / "tests" / "helpers.py").write_text("def make():\n    return 1\n")
    (root / "tests" / "test_calc.py").unlink()
    assert cli.main(["tests", "pin", "--cwd", str(root)]) == 1
    assert "no test in" in capsys.readouterr().err and Memory.open().world().pins == {}


@pytest.mark.parametrize("text", [
    pytest.param("from contract import Contract\n\n\nclass TestImpl(Contract):\n    kind = list\n", id="inherited"),
    pytest.param("from contract import Contract\nTestMade = type('TestMade', (Contract,), {'kind': list})\n", id="made when it runs"),
])
def test_a_file_whose_tests_have_no_name_in_it_is_pinned_with_a_note(home, at_a_terminal, capsys, text):
    """Only pytest knows for certain what a file holds, so the name of the file decides."""
    mem = configure(home)
    root = make_project(home, code=GOOD)
    (root / "tests" / "contract.py").write_text("from calc import add\n\n\nclass Contract:\n    def test_add(self):\n        assert add(1, 2) == 3\n")
    (root / "tests" / "test_impl.py").write_text(text)
    assert cli.main(["tests", "pin", "tests/test_impl.py", "--cwd", str(root)]) == 0
    said = capsys.readouterr().out
    assert "no test found by name: tests/test_impl.py" in said and "test_calc.py" not in said
    assert judge(mem, root)[0]["passed"] is True
    (root / "calc.py").write_text(BAD)
    assert judge(mem, root)[0]["passed"] is False


def test_test_files_in_other_languages_can_still_be_pinned(home, at_a_terminal, capsys):
    configure(home)
    root = make_project(home)
    (root / "web").mkdir()
    (root / "web" / "app.test.ts").write_text("test('x', () => {})\n")
    assert cli.main(["tests", "pin", "web/", "--cwd", str(root)]) == 0
    assert "web/app.test.ts" in pinned(root).payload["files"]
    assert "set checks.outcome.command" in capsys.readouterr().out, "pytest cannot run it"


# 7. A pin that cannot run says so.

def test_a_pin_without_a_sandbox_says_so_and_prints_the_lines_that_turn_it_on(home, at_a_terminal, capsys):
    configure(home, isolation={"python": None, "confine": None})
    root = make_project(home)
    (root / ".venv" / "bin").mkdir(parents=True)
    (root / ".venv" / "bin" / "python").symlink_to(sys.executable)
    for command in (["tests", "pin"], ["tests", "status"]):
        assert cli.main([*command, "--cwd", str(root)]) == 0
        said = capsys.readouterr().out
        assert "The check cannot run: checks.isolation.python and checks.isolation.confine are not set." in said
        assert str(home / "config.yaml") in said
        snippet = yaml.safe_load(said[said.index("checks:\n"):])
        assert snippet == {"checks": {"isolation": {"python": str(root / ".venv/bin/python"), "confine": "auto"}}}
    (line,) = [x for x in doctor.report(Memory.open()) if x.startswith("your check: ")]
    assert "tests pinned in 1 project, but it CANNOT RUN: checks.isolation.python and checks.isolation.confine are not set" in line
    verdict, _ = judge(Memory.open(), root)
    assert (verdict["passed"], verdict["error"], verdict["why"]) == (
        False, "not configured", "checks.isolation.python and checks.isolation.confine are not set")


def test_the_reasons_a_check_cannot_run_are_named(home, monkeypatch):
    def why(**isolation):
        return checks.cannot_run(config_mod.load(overrides={"checks": {"isolation": isolation}}), home / "proj")

    assert why(python=sys.executable) == "checks.isolation.confine is not set"
    assert why(python="/no/such/python", confine="auto") == "checks.isolation.python: /no/such/python is not a program"
    assert why(python=sys.executable, confine=["/no/such.sh"]) == "checks.isolation.confine: /no/such.sh is not a program"
    monkeypatch.setattr(confine, "missing", lambda: "bubblewrap (the `bwrap` command) is not installed")
    assert why(python=sys.executable, confine="auto") == "checks.isolation.confine is auto, and bubblewrap (the `bwrap` command) is not installed"
    monkeypatch.setattr(confine, "missing", lambda: None)
    assert "a confinement command of your own" in why(python=sys.executable, confine="auto", user="agent")
    cfg = config_mod.load(overrides={"checks": {"isolation": {"python": sys.executable, "confine": "auto"}}})
    assert checks.cannot_run(cfg, home / "proj") is None
    assert "holds it" in checks.cannot_run(cfg, home)


@pytest.mark.trials
def test_an_interpreter_the_session_removed_is_no_missing_setting(home):
    """The agent can remove it after the coin is tossed. The session must
    count in a trial all the same, so what the log says is not what it says
    of a check the user never set up, which no trial scores."""
    mem = configure(home)
    root = make_project(home, code=GOOD)
    (root / ".venv" / "bin").mkdir(parents=True)
    python = root / ".venv" / "bin" / "python"
    python.symlink_to(sys.executable)
    mem = configure(home, isolation={"python": str(python), "confine": [passthrough(home)], "dir": str(home / "runs")})
    mem.pin_tests(str(root))
    shutil.rmtree(root / ".venv")
    verdict, _ = judge(mem, root)
    assert (verdict["passed"], verdict["error"]) == (False, "could not start")
    assert verdict["why"] == f"checks.isolation.python: {python} is not a program"
    rerun = checks.isolation_event(root, mem.cfg, "s", State(project=str(root)), ["tests/test_new.py"]).payload
    assert (rerun["passed"], rerun["error"], rerun["why"], rerun["paths"]) == (False, "could not start", verdict["why"], ["tests/test_new.py"])
    trial = on_trial(mem, root, {"treated": verdict, "withheld": verdict})
    assert (trial.treated, trial.withheld) == ((20, 0), (20, 0))


def test_a_check_with_nothing_to_run_is_not_configured(home):
    mem = configure(home)
    root = make_project(home)
    (verdict,) = checks.outcome_events(root, mem.cfg, "s", State(project=str(root)))
    assert (verdict.payload["passed"], verdict.payload["error"]) == (False, "not configured")
    assert verdict.payload["why"] == "checks.outcome.command is not set, and no Python test is pinned"


def test_the_users_own_skip_outside_the_pin_is_explained(home, at_a_terminal, capsys):
    """The code under test may not excuse itself, and the runner cannot tell
    it from the user's helper: the check gives no result, and says why."""
    mem = configure(home)
    uses = "from helpers import needs_gpu\n" + TESTS + "\n\ndef test_gpu():\n    needs_gpu()\n"
    root = make_project(home, code=GOOD, tests=uses, helpers__py="import pytest\n\n\ndef needs_gpu():\n    pytest.skip('no GPU')\n")
    assert cli.main(["tests", "pin", "--cwd", str(root)]) == 0
    assert cli.main(["tests", "status", "--cwd", str(root)]) == 0
    assert "last check: none yet" in capsys.readouterr().out
    base = {"transcript_path": "", "cwd": str(root)}

    def session(sid):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(hooks, "spawn", lambda commands, log_path: hooks.finish_session(mem, commands[0][-1]))
            hooks.on_session_start(mem, {**base, "session_id": sid, "source": "startup"})
            hooks.on_session_end(mem, {**base, "session_id": sid, "reason": "other"})
        capsys.readouterr()
        assert cli.main(["tests", "status", "--cwd", str(root)]) == 0
        return next(line for line in capsys.readouterr().out.splitlines() if line.startswith("last check: "))

    why = "exited with 0, but code that is not pinned (helpers.py) skipped tests/test_calc.py::test_gpu"
    assert session("s1").endswith(f": no result, {why}")
    (line,) = [x for x in doctor.report(Memory.open()) if x.startswith("your check: ")]
    assert "0 failed, 1 without a result; the user can type `rka-memory tests status` in the project to see why" in line
    (root / "tests" / "helpers.py").write_text((root / "helpers.py").read_text())
    (root / "helpers.py").unlink()
    mem.pin_tests(str(root))
    assert session("s2").endswith(": passed")
    (root / "calc.py").write_text(BAD)
    assert session("s3").endswith(": failed, exit code 1")
    state = mem.world().sessions["s3"].state
    mem.append(Event.new(Kind.CHECK, Actor.RUNNER, "s3", {"check": "outcome", "status": "due", "error": "skipped \x1b[2J"}, state_hash=state.hash()))
    assert cli.main(["tests", "status", "--cwd", str(root)]) == 0
    assert "no result, skipped \\x1b[2J" in capsys.readouterr().out, "a file name is the agent's, and the user reads it in a terminal"


def test_a_pin_that_can_run_says_nothing_and_the_doctor_counts(home, at_a_terminal, capsys):
    mem = configure(home)
    root = make_project(home)
    assert "your check: none" in "\n".join(doctor.report(mem))
    assert cli.main(["tests", "pin", "--cwd", str(root)]) == 0
    assert "cannot run" not in capsys.readouterr().out
    base = {"session_id": "s1", "transcript_path": "", "cwd": str(root)}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(hooks, "spawn", lambda commands, log_path: hooks.finish_session(mem, commands[0][-1]))
        hooks.on_session_start(mem, {**base, "source": "startup"})
        hooks.on_session_end(mem, {**base, "reason": "other"})
    assert "your check: tests pinned in 1 project; sessions checked: 1, 0 passed, 1 failed, 0 without a result" in doctor.report(mem)


def test_an_interpreter_without_pytest_is_noticed_when_pinning(home, at_a_terminal, capsys):
    bare = home / "bare"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(bare)], check=True)
    configure(home, isolation={"python": str(bare / "bin/python"), "confine": [passthrough(home)], "dir": str(home / "runs")})
    root = make_project(home)
    assert cli.main(["tests", "pin", "--cwd", str(root)]) == 0
    assert "did not start in the confinement: ModuleNotFoundError: No module named 'pytest'" in capsys.readouterr().out
    assert list((home / "runs").iterdir()) == []


def test_an_interpreter_without_pytest_set_after_the_pin_is_no_failure_of_the_tests(home, at_a_terminal, capsys):
    """`tests pin` prints the two keys to set, so a user pins first. A run without pytest ends with 1, as failing
    tests do, and good work was logged as a failure with no word of why."""
    root = make_project(home, code=GOOD)
    configure(home, isolation={"python": None, "confine": None})
    assert cli.main(["tests", "pin", "--cwd", str(root)]) == 0
    bare = home / "bare"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(bare)], check=True)
    mem = configure(home, isolation={"python": str(bare / "bin/python"), "confine": [passthrough(home)], "dir": str(home / "runs")})
    why = f"{bare / 'bin/python'} did not start in the confinement: ModuleNotFoundError: No module named 'pytest'"
    capsys.readouterr()
    assert cli.main(["tests", "status", "--cwd", str(root)]) == 0
    assert f"The check cannot run: {why}." in capsys.readouterr().out
    verdict, printed = judge(mem, root)
    assert (verdict["error"], verdict["why"], "exit_code" in verdict, printed) == ("could not start", why, False, {})


# 8. The packaged confinement.

def test_it_is_off_until_the_user_writes_it_down():
    assert (config_mod.load().isolation.python, config_mod.load().isolation.confine) == (None, ())


@pytest.mark.parametrize("written", ["auto", ["auto"]])
def test_auto_is_one_word_and_so_is_a_scripts_path(written):
    def confine_of(value):
        return config_mod.load(overrides={"checks": {"isolation": {"confine": value}}}).isolation.confine

    assert confine_of(written) == confine.AUTO
    assert confine_of("/opt/confine.sh") == ("/opt/confine.sh",)


def _bwrap_works() -> bool:
    if not sys.platform.startswith("linux") or confine.missing():
        return False
    return subprocess.run([shutil.which("bwrap", path=confine.SYSTEM_PATH), "--ro-bind", "/", "/", "--unshare-net", "true"], capture_output=True).returncode == 0


needs_bwrap = pytest.mark.skipif(not _bwrap_works(), reason="needs bubblewrap and unprivileged user namespaces")

PROBE = """
import os, pathlib, socket
import pytest


@pytest.mark.parametrize("path", {hidden!r})
def test_hidden(path):
    with pytest.raises(OSError):
        pathlib.Path(path).read_text()


def test_nothing_outside_the_copy_is_writable():
    for path in {outside!r}:
        with pytest.raises(OSError):
            pathlib.Path(path).write_text("x")
    pathlib.Path("here.txt").write_text("x")
    (pathlib.Path(os.environ["TMPDIR"]) / "there.txt").write_text("x")


def test_no_network_and_no_other_programs_sockets():
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", {port}), timeout=2)
    with socket.socket(socket.AF_UNIX) as s, pytest.raises(OSError):
        os.chdir({beside!r})
        s.connect("s")
"""


@needs_bwrap
def test_auto_runs_the_pinned_tests_with_nothing_else_in_reach(home, monkeypatch):
    """A project and its environment in the home directory, as they usually are."""
    root = home / "home" / "proj"
    (root / "tests").mkdir(parents=True)
    (root / "calc.py").write_text(GOOD)
    (home / "home" / "secret.txt").write_text("x")
    (home / "ledger").mkdir()
    (home / "ledger" / "secret.txt").write_text("x")
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(root / ".venv")], check=True)
    site = next((root / ".venv" / "lib").glob("python*/site-packages"))
    (site / "here.pth").write_text("\n".join(p for p in sys.path if p.endswith("site-packages")) + "\n")
    with socket.socket() as net, socket.socket(socket.AF_UNIX) as unix:
        net.bind(("127.0.0.1", 0))
        net.listen()
        (home / "home" / "run").mkdir()
        monkeypatch.chdir(home / "home" / "run")
        unix.bind("s")
        unix.listen()
        probe = PROBE.format(
            hidden=[str(home / "home" / "secret.txt"), str(home / "ledger" / "secret.txt"), str(home / "ledger" / "ledger.jsonl")],
            outside=["/etc/x", str(root / ".venv" / "x"), "/usr/x"], port=net.getsockname()[1], beside=str(home / "home" / "run"))
        (root / "tests" / "test_calc.py").write_text(TESTS + probe)
        extra = [p for p in sys.path if p.endswith("site-packages")]
        mem = configure(home, isolation={"python": str(root / ".venv/bin/python"), "confine": "auto"})
        mem.pin_tests(str(root))
        with pytest.MonkeyPatch.context() as patch:
            plain = confine.interpreter
            patch.setattr(confine, "interpreter", lambda python: [*plain(python), *extra])  # this suite's pytest is in no environment of the project
            assert checks.try_out(mem.cfg, root) is None
            verdict, observed = judge(mem, root)
    assert (verdict["passed"], verdict.get("error")) == (True, None), observed.get("output")
    assert not (root / "here.txt").exists() and not (root / "x").exists()


@needs_bwrap
def test_auto_judges_the_copy_even_of_a_package_installed_in_place(home):
    """A `src` layout installed in editable mode is imported from the project's
    own path. Under `auto` that path shows the copy, so what the next session
    writes there meanwhile is not what this one's check judges."""
    root = make_project(home, code="", tests="import sys\nsys.path.append({!r})\n".format(str(home / "proj" / "src")) + TESTS.replace("calc", "mod"))
    (root / "src").mkdir()
    (root / "src" / "mod.py").write_text(GOOD)
    mem = configure(home, isolation={"python": sys.executable, "confine": "auto"})
    mem.pin_tests(str(root))

    def edited_after_the_copy():
        (root / "src" / "mod.py").write_text(BAD)
        return True

    pin = dict(mem.world().pins[str(root)].payload)
    verdict, observed = checks.outcome_events(root, mem.cfg, "s", State(project=str(root)), pin=pin, still_its=edited_after_the_copy)
    assert verdict.payload["passed"] is True, observed.payload["output"]


@needs_bwrap
def test_auto_ends_what_a_test_started_and_reports_a_failure(home):
    mark = "time.sleep(61)"
    code = f"import subprocess, sys\nsubprocess.Popen([sys.executable, '-c', 'import time; {mark}'], start_new_session=True)\n" + BAD
    mem = configure(home, isolation={"python": sys.executable, "confine": "auto"})
    root = make_project(home, code=code)
    mem.pin_tests(str(root))
    verdict, observed = judge(mem, root)
    assert (verdict["passed"], observed["failed"]) == (False, [FAILED])
    assert gone(lambda: pids(f"import time; {mark}"))


def test_the_interpreters_own_directories_are_shown_and_never_the_whole_home(home):
    base = home / "home"
    real = base / ".local" / "uv" / "cpython-3.12.1"
    (real / "bin").mkdir(parents=True)
    (real / "bin" / "python3.12").write_text("")
    (real / "bin" / "python3.12").chmod(0o755)
    (base / ".local" / "uv" / "cpython-3.12").symlink_to("cpython-3.12.1")
    venv = base / "proj" / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").symlink_to(base / ".local" / "uv" / "cpython-3.12" / "bin" / "python3.12")
    (venv / "bin" / "python3").symlink_to("python")
    assert confine.interpreter(str(venv / "bin" / "python3")) == [str(venv), str(real), str(base / ".local" / "uv" / "cpython-3.12")]

    copied = base / "copied"
    (copied / "bin").mkdir(parents=True)
    (copied / "bin" / "python").write_text("")
    (copied / "pyvenv.cfg").write_text(f"home = {real}/bin\nversion = 3.12\n")
    assert confine.interpreter(str(copied / "bin" / "python")) == [str(copied), str(real)]

    (base / "bin").mkdir()
    (base / "bin" / "python").write_text("")
    assert confine.interpreter(str(base / "bin" / "python")) == [str(base / "bin")]


def test_a_line_in_the_environments_file_shows_no_directory_by_itself(home):
    """An environment inside the project is the agent's to write."""
    base = home / "home"
    real, venv = base / ".local" / "python" / "bin", base / "proj" / ".venv"
    for folder in (real, venv / "bin", base / ".ssh"):
        folder.mkdir(parents=True)
    (real / "python3.13").write_text("")
    (real / "python3.13").chmod(0o755)
    (base / ".ssh" / "python_key").write_text("x")
    (venv / "bin" / "python").symlink_to(real / "python3.13")
    shown = [str(venv), str(real.parent)]
    for lines in (f"home = {real}\nhome = {base / '.ssh'}\n", f"home = {base / '.ssh'}\n", f"HOME = {base / '.ssh'}\nhome = {real}\n", f"home = {base / 'none'}\n"):
        (venv / "pyvenv.cfg").write_text(lines)
        assert confine.interpreter(str(venv / "bin" / "python")) == shown, lines


def test_the_macos_profile_denies_first_and_grants_after(home):
    """Built from scripts/e4_confine.sh's, which ran on macOS; here only its text can be checked."""
    run = home / "runs" / 'odd"name'
    run.mkdir()
    program, flag, profile = confine.command(str(run), ["/opt/py"], [str(home / "ledger-dir"), str(home / "runs")], ("/copy", str(home / "home" / "proj")), "darwin")
    assert (program, flag) == ("/usr/bin/sandbox-exec", "-p")
    account = confine.homes()
    order = ["(allow default)", "(deny network*)", "(deny file-write*)", "(allow file-write* ", "(deny file-read* ", "(allow file-read* ",
             "(allow file-read-metadata ", f'(deny file-read* (subpath "{home / "runs"}"))']
    at = [profile.index(rule) for rule in order]
    assert at == sorted(at) and profile.count("(") == profile.count(")")
    assert str(home / "home") in account and all(f'(subpath "{h}")' in profile for h in account)
    assert '(subpath "/opt/py")' in profile and f'(subpath "{home / "home" / "proj"}")' in profile and 'odd\\"name' in profile
    assert "ledger-dir" not in profile, "a directory that does not exist needs no rule"


def test_what_auto_needs_is_named_by_system(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, path=None: None)
    assert confine.missing("linux") == "bubblewrap (the `bwrap` command) is not installed"
    assert "sandbox-exec" in (confine.missing("darwin") or "sandbox-exec")
    assert confine.missing("win32") == "rka-memory has no confinement for win32"
