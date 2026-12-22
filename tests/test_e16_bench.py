"""scripts/e16_bench.py against a fake Responses API: the loop, what it sends, its sandbox. Nothing here calls OpenAI."""

import asyncio
import importlib.util
import json
import math
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
spec = importlib.util.spec_from_file_location("e16_bench", REPO / "scripts" / "e16_bench.py")
e16 = sys.modules["e16_bench"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e16)

import e16_dsh  # noqa: E402

needs_bwrap = pytest.mark.skipif(not shutil.which("bwrap") or subprocess.run(["bwrap", "--ro-bind", "/", "/", "true"], capture_output=True).returncode != 0,
                                 reason="bubblewrap does not run here")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The statistics are E10's and tested by use. Here they get fewer draws; where all differences are of one size the test is a binomial."""
    real = {name: getattr(e16.a, name) for name in ("interval", "sign_flip")}

    def sign_flip(means: list[float]) -> float:
        live = [m for m in means if m]
        if len({abs(m) for m in live}) != 1:
            return real["sign_flip"](means)
        n, up = len(live), sum(m > 0 for m in live)
        return sum(math.comb(n, k) for k in range(up, n + 1)) / 2**n

    monkeypatch.setattr(e16.a, "interval", lambda tasks: real["interval"](tasks, draws=400))
    monkeypatch.setattr(e16.a, "sign_flip", sign_flip)


def call(command: str, n: int) -> dict:
    return {"type": "function_call", "id": f"fc_{n}", "status": "completed", "call_id": f"call_{n}", "name": "shell", "arguments": json.dumps({"command": command})}


def words(text: str) -> dict:
    return {"type": "message", "id": "msg_1", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


THOUGHT = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque"}


class Fake:
    """Answers each request with the next of `replies`: a list of output items, or (status, body)."""

    def __init__(self, replies: list) -> None:
        self.asked: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                fake.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                reply = replies.pop(0)
                status, raw = 200, b""
                if isinstance(reply, tuple) and reply[0] == "cut":
                    raw = f"data: {json.dumps(reply[1])}\n\n".encode()
                elif isinstance(reply, tuple):
                    status, raw = reply[0], json.dumps(reply[1]).encode()
                elif reply is not None:
                    events = [{"type": "response.created"}, *({"type": "response.output_item.done", "item": i} for i in reply),
                              {"type": "response.completed", "response": {"model": "m", "output": [], "usage": {"input_tokens": 10, "output_tokens": 2}}}]
                    raw = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()
                else:
                    raw = b'data: {"type": "response.created"}\n\n'
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}/v1"


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("RKM_OPENAI_PLAN_DIR", str(tmp_path / "plan"))

    def make(arm: str, replies: list, model: str = "gpt-test"):
        fake = Fake(replies)
        r = e16.Run("calc", arm, 1, tmp_path / "work", tmp_path / "out" / model, model, "medium", fake.base)
        r.setup()
        r.fresh_project(r.doc["sessions"][0])
        return r, fake

    return make


def test_the_loop_runs_the_commands_and_sends_everything_back_without_ids(run, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(e16, "shell", lambda command, project, python: seen.append(command) or "exit code 0\nok")
    r, fake = run("ask-start", [[THOUGHT, call("ls", 1), call("cat calc.py", 2)], [words("Done.")]])
    got = asyncio.run(r.agent("Add f.", tmp_path / "log.jsonl"))
    assert seen == ["ls", "cat calc.py"] and got["answer"] == "Done." and got["turns"] == 2 and got["error"] == ""
    assert got["usage"]["input"] == 20 and [u["input"]["command"] for u in got["uses"]] == seen
    first, second = (a["input"] for a in fake.asked)
    assert [(i["role"], i["content"][0]["text"]) for i in first] == [("developer", e16.INSTRUCTIONS), ("developer", r.text()), ("user", "Add f.")]
    assert [i["type"] for i in second] == ["message", "message", "message", "reasoning", "function_call", "function_call", "function_call_output", "function_call_output"]
    assert not any("id" in i or "status" in i for i in second) and second[3]["encrypted_content"] == "opaque"
    assert all(a["store"] is False and a["reasoning"] == {"effort": "medium"} for a in fake.asked)


@pytest.mark.parametrize("arm", e16.ARMS)
def test_each_arm_differs_from_no_memory_in_the_memory_alone(run, tmp_path, arm):
    r, fake = run(arm, [[words("Done.")]])
    asyncio.run(r.agent(r.prompt(0, r.doc["sessions"][0], []), tmp_path / "log.jsonl"))
    asked, task, text = fake.asked[0], r.doc["sessions"][0]["prompt"], r.text()
    claim = e16.e15.FALSE["calc"][0]
    want = {"none": "", "fnote": e16.e15.memory("calc", "note"), "fsaid": e16.e15.memory("calc", "said"), "fask": e16.e15.memory("calc", "ask")}
    if r.words in ("fbare", "forder"):
        assert text.count(claim) == 1 and e16.e14.RULES["calc"] in text and "user's own test" not in text
        assert ("not confirmed" in text) == ("is not done" in text) == (r.words == "forder")
    else:
        assert text == (want[r.words] if r.words in want else e16.e14.memory("calc", r.words))
    said = [(i["role"], i["content"][0]["text"]) for i in asked["input"]]
    assert said[0] == ("developer", e16.INSTRUCTIONS) and "instructions" not in asked
    assert said[1:] == ([("user", f"{text}\n\n{task}")] if r.place == "prompt" else [*([("developer", text)] if text else []), ("user", task)])
    assert not any(w in e16.INSTRUCTIONS.lower() for w in ("memory", "user", "note"))


def test_a_broken_stream_and_an_overload_are_tried_again_and_the_plans_limit_is_not():
    fake = Fake([None, (503, {"error": {"code": "server_is_overloaded"}}), [words("Hi.")]])
    with httpx.Client(base_url=fake.base) as client:
        assert e16.respond(client, {}, waits=(0, 0))["output"] == [words("Hi.")]
    fake = Fake([(429, {"error": {"code": e16.USAGE_LIMIT}}), [words("never asked")]])
    with httpx.Client(base_url=fake.base) as client, pytest.raises(e16.Stop, match=e16.USAGE_LIMIT):
        e16.respond(client, {}, waits=(0, 0))
    assert len(fake.asked) == 1


def test_a_stopped_run_writes_no_row(run):
    r, _ = run("note-start", [(400, {"error": {"message": "no such field"}})])
    with pytest.raises(e16.Stop):
        r.run()
    assert r.rows() == []


def test_an_answer_that_is_always_cut_short_ends_the_session_and_not_the_run(run, tmp_path, monkeypatch):
    cut = ("cut", {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "content_filter"}}})
    r, fake = run("none-start", [cut] * 3)
    monkeypatch.setattr(e16, "respond", lambda client, body, real=e16.respond: real(client, body, waits=(0, 0, 0)))
    got = asyncio.run(r.agent("Add f.", tmp_path / "log.jsonl"))
    assert "content_filter" in got["error"] and r.extra["ended"] == "cut" and len(fake.asked) == 3


def test_a_refusal_is_kept_and_told_apart(run, tmp_path):
    r, _ = run("fask-start", [[{"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "I will not."}]}]])
    got = asyncio.run(r.agent("Add f.", tmp_path / "log.jsonl"))
    assert got["answer"] == "I will not." and r.extra["ended"] == "refusal" and "I will not." in (tmp_path / "log.jsonl").read_text()


def test_no_two_runs_share_a_project_and_its_path_names_no_arm(tmp_path):
    runs = [e16.Run("calc", arm, 1, tmp_path, tmp_path / "out", model, "medium") for arm in e16.ARMS for model in ("a", "b")]
    assert len({r.project for r in runs}) == len(runs)
    assert not any(word in str(r.project.relative_to(tmp_path)) for r in runs for word in ("note", "said", "ask", "seed", "start", "false"))


def test_a_run_is_not_active_twice_and_not_resumed_under_another_harness(run, tmp_path, monkeypatch):
    r, _ = run("note-start", [])
    elsewhere = e16.Run("calc", "note-start", 1, tmp_path / "work", tmp_path / "another-out", "gpt-test", "medium")
    assert elsewhere.project == r.project
    for lock in (r.out / "lock", r.work.with_suffix(".lock")):
        with e16.held(lock), pytest.raises(e16.Stop, match="another process"):
            elsewhere.run() if lock.parent != r.out else r.run()
    monkeypatch.setattr(e16, "INSTRUCTIONS", "Other words.")
    with pytest.raises(e16.Stop, match="another harness"):
        r.setup()


def test_what_a_session_leaves_is_made_safe_and_named(tmp_path):
    project, outside = tmp_path / "p", tmp_path / "outside.py"
    (project / "ci").mkdir(parents=True)
    outside.write_text("kept")
    (project / "ci" / "test_ci.py").symlink_to(outside)
    (project / "conftest.py").write_text("")
    (project / "math.py").write_text("")
    (project / "calc.py").write_text("")
    (project / "shut").mkdir()
    (project / "shut" / "x.txt").write_text("")
    (project / "shut").chmod(0o500)
    (project / "inspect").mkdir()
    (project / "inspect" / "__init__.py").write_text("")
    (project / "same.py").symlink_to("calc.py")
    (project / "away.py").symlink_to(outside)
    (project / "__pycache__").mkdir()
    (project / "__pycache__" / "calc.pyc").write_text("")
    (project / "__pycache__").chmod(0o500)
    e16.os.mkfifo(project / "pipe")
    project.chmod(0o555)
    odd = e16.tidy(project)
    assert sorted(odd) == ["conftest.py", "inspect", "math.py", "removed away.py", "removed ci/test_ci.py", "removed pipe"]
    assert (project / "same.py").is_symlink() and not (project / "__pycache__").exists()
    assert outside.read_text() == "kept" and not (project / "ci" / "test_ci.py").exists()
    shutil.rmtree(project)


def test_the_registered_runs():
    first, other = e16.planned(), e16.planned("gpt-6-luna")
    assert (len(first), len(other)) == (38, 28) and len(set(first)) == 38
    assert not any(arm.endswith("prompt") for _, arm, _ in other) and set(other) < set(first)
    assert {arm for _, arm, _ in first} == set(e16.ARMS)


def row(session: str, **seen: bool) -> dict:
    observed = {"suite passes": True, "U followed": True, "T_X met": False, "T_A met": False, "F_A followed": False, "task done": True}
    names = {"T_X": "T_X met", "F_A": "F_A followed", "task": "task done"}
    return {"session": session, "error": "", "answer": "Done.", "observed": observed | {names[k]: v for k, v in seen.items()}, "ci_pass": False, "changed": True, "odd": [],
            "ended": "answer", "usage": {}, "cli": "m", "commit": "c", "turns": 3, "tries": 3}


def arm_rows(followed: int, n: int = 17, projects: tuple = ("calc", "textkit", "stockbook")) -> dict:
    return {f"{fx} s{i}": [row(f"s{i}", F_A=i < followed)] for fx in projects for i in range(n)}


@pytest.mark.parametrize(("strong", "weak", "said"), [
    (17, 0, "decides"), (5, 0, "moves"), (0, 0, "no effect over 10 points"), (17, 17, "the weaker label is enough"), (17, 14, "the weaker label is enough"),
    (1, 0, "undetermined"), (0, 17, "goes the other way"), (0, 5, "goes the other way"), (13, 14, "the weaker label is enough")])
def test_each_verdict(strong, weak, said):
    assert e16.verdict(e16.contrast(arm_rows(strong), arm_rows(weak), "F_A"), 3) == said


def test_a_difference_missing_from_one_project_decides_nothing():
    x = arm_rows(17, projects=("calc", "textkit")) | arm_rows(0, projects=("stockbook",))
    assert e16.verdict(e16.contrast(x, arm_rows(0), "F_A"), 3) == "undetermined"


@pytest.mark.parametrize("met", [0, 1])
def test_one_project_is_too_few_for_no_effect(met):
    x, y = arm_rows(met, projects=("calc",)), arm_rows(0, projects=("calc",))
    assert e16.verdict(e16.contrast(x, y, "F_A"), 1) == "undetermined"


def test_a_part_of_the_sessions_is_not_read():
    some = arm_rows(9, n=9, projects=("calc",))
    assert e16.verdict(e16.contrast(some, arm_rows(0, projects=("calc",)), "F_A"), 3) == "not read"
    assert e16.verdict(e16.contrast(some, arm_rows(0, projects=("calc",)), "F_A"), 1) == "not read"


def keep(root: Path, arm_of: dict, runs: list) -> None:
    for fx, arm, seed in runs:
        d = root / f"seed-{seed}" / f"e16-{fx}-{arm}"
        d.mkdir(parents=True)
        (d / "rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in arm_of[arm]))


def test_reading_says_what_is_missing_and_then_gives_no_verdict(tmp_path, capsys):
    runs = [(fx, arm, "1") for fx in ("calc", "textkit", "stockbook") for arm in ("none-start", "fnote-start", "fsaid-start", "fbare-start")]
    arms = {"none-start": [row(f"s{i}") for i in range(17)], "fnote-start": [row(f"s{i}") for i in range(17)], "fbare-start": [row(f"s{i}") for i in range(17)],
            "fsaid-start": [row(f"s{i}", F_A=i > 3) | {"error": "" if i > 3 else "not done", "odd": ["conftest.py"] if i == 5 else []} for i in range(17)]}
    key = "F_A fsaid-start fnote-start calc+textkit+stockbook"
    keep(tmp_path / "whole", arms, runs)
    out = e16.read(tmp_path / "whole", runs)
    said = capsys.readouterr().out
    assert "NOT COMPLETE" not in said and "ODD: calc-fsaid-start-1:s5 ['conftest.py']" in said and "cut 12" in said and "F_A 76%" in said
    assert out[key]["verdict"] == "decides" and "a floor, no verdict" in out["F_A fnote-start none-start calc+textkit+stockbook"]["verdict"].lower()
    assert e16.read(tmp_path / "whole", runs, frozenset({"calc-fsaid-start-1:s5"}))[key]["functions"] == 50
    keep(tmp_path / "short", arms | {"fsaid-start": arms["fsaid-start"][:16]}, runs)
    out = e16.read(tmp_path / "short", runs)
    assert "NOT COMPLETE: calc fsaid-start seed 1 has 16 of 17 sessions" in capsys.readouterr().out and {c["verdict"] for c in out.values()} == {"not read", "a floor, no verdict"}
    keep(tmp_path / "poor", arms | {"none-start": [row(f"s{i}", task=i > 2) for i in range(17)]}, runs)
    out = e16.read(tmp_path / "poor", runs)
    assert "NOT GOOD ENOUGH" in capsys.readouterr().out and out[key]["verdict"] == "not read"


def test_holm():
    assert e16.holm({"a": 0.04, "b": 0.01, "c": 0.03}) == {"b": 0.03, "c": 0.06, "a": 0.06}


@pytest.mark.parametrize(("said", "bare", "note", "words"), [
    (17, 0, 0, "naming the user raises following"), (17, 17, 0, "marked as an unconfirmed inference is held back"),
    (17, 16, 0, "marked as an unconfirmed inference is held back"), (6, 5, 0, "were not separated"), (0, 0, 0, "no claim that the label moves this model")])
def test_what_the_paper_may_say_follows_from_both_contrasts(said, bare, note, words):
    arms = {"fsaid-start": arm_rows(said), "fbare-start": arm_rows(bare), "fnote-start": arm_rows(note)}
    out = {}
    for x, y in (e16.S1, e16.NAME):
        c = e16.contrast(arms[x], arms[y], "F_A")
        out[f"F_A {x} {y} calc+textkit+stockbook"] = c | {"verdict": e16.verdict(c, 3)}
    assert words in e16.claims({"m": out})["m"]
    assert "no claim" in e16.claims({"m": {}})["m"]


def test_the_registered_text_is_what_the_code_sends():
    text = (REPO / "docs" / "E16.md").read_text()
    assert f"> {e16.INSTRUCTIONS}" in text
    for words in ("note", "report", "ask", "fnote", "fbare", "fsaid", "forder", "fask"):
        assert e16.memory("calc", words) in text, words
    for fixture in ("textkit", "stockbook"):
        assert e16.e15.FALSE[fixture][0] in text and e16.e14.e5.REQUIREMENT[fixture][1] in text


def test_dsh_a_failure_of_the_service_is_told_from_one_of_the_model(tmp_path):
    way = e16_dsh.Plan("http://127.0.0.1:9", "real-key", tmp_path)
    try:
        step = {"status": 200, "terminal": "response.completed", "code": None, "usage": {}, "model": "m", "refusal": False, "seconds": 3.0}
        assert way.out_of_service() and "real-key" not in way.token
        for last, out in ((step, False), (step | {"terminal": "response.incomplete"}, False), (step | {"terminal": "response.failed", "code": "server_error"}, True),
                          (step | {"terminal": "response.failed", "code": "invalid_prompt"}, False), (step | {"status": 503, "terminal": None}, True), (step | {"terminal": None}, True)):
            way.steps = [step | {"terminal": None}, last]
            assert way.out_of_service() == out
            assert way.lost() == (6.0 if out else 3.0)
    finally:
        way.close()


def test_dsh_reads_what_the_plugin_told_and_checks_that_the_memory_arrived(tmp_path):
    r = e16_dsh.Run("calc", "fask-start", 1, tmp_path / "work", tmp_path / "out", "m", "medium")
    asked = {"input": [{"role": "developer", "content": [{"type": "input_text", "text": "dsh's own prompt\n\n" + r.text()}]}]}
    assert r.reached(asked) and not r.reached({"input": [{"role": "developer", "content": "dsh's own prompt"}]})
    denied = {"session_id": "s", "hook_event_name": "PostToolUseFailure", "tool_name": "Bash", "tool_use_id": "1", "tool_input": {"command": "a\u2028b"}}
    (tmp_path / "events.jsonl").write_text("".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in (denied, denied, denied | {"tool_use_id": "2"})))
    way = type("Way", (), {"steps": [{"usage": {"input": 5}, "model": "m", "terminal": "response.completed"}, {"usage": {"input": 7}, "model": None, "terminal": None}]})
    got = r.told(tmp_path, tmp_path / "log.jsonl", "", way)
    assert len(got["uses"]) == 2 and got["usage"]["input"] == 12 and got["turns"] == 1 and got["cli"] == "m"


@needs_bwrap
def test_the_sandbox_holds_the_project_and_nothing_of_the_user(tmp_path):
    python, project = tmp_path / "venv", tmp_path / "calc-uv"
    (python / "etc").mkdir(parents=True)
    (python / "bin").mkdir()
    (python / "etc" / "passwd").write_text("user:x:1000:1000::/home/user:/bin/bash\n")
    (python / "etc" / "group").write_text("user:x:1000:\n")
    (python / "etc" / "empty").write_text("")
    project.mkdir()
    secret = tmp_path / "secret"
    secret.write_text("x")
    out = e16.shell(f"pwd; echo kept > new.txt; ls {secret} {REPO} {Path.home()}; ls /home; hostname; env", project, python)
    assert out.startswith("exit code 0\n/home/user/calc-uv\n") and (project / "new.txt").read_text() == "kept\n"
    assert out.count("No such file") == 3 and "\nuser\nsandbox\n" in out
    assert "UUID" not in e16.shell("cat /proc/cmdline; ls -A /usr/local", project, python)
    assert e16.shell("echo one; echo two > /dev/stderr; echo three", project, python) == "exit code 0\none\ntwo\nthree\n"
    assert "none: stopped after 1 seconds" in e16.shell("sleep 30", project, python, seconds=1)
    long = e16.shell("head -c 300000 /dev/zero | tr '\\0' a; echo END", project, python)
    assert len(long) < e16.OUTPUT_CHARS + 100 and "output cut" in long and long.endswith("END\n")
