"""The hooks survive bad input, never block the user by accident, and never
stop working in silence (audits of 2026-12-22, docs in their reports). All of
it under the shipped default config."""

import json
import os
import random
import resource
import shutil
import stat
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ledger_builder import Ledger, attested
from rka_memory import cli, doctor, fingerprint
from rka_memory import config as config_mod
from rka_memory.domain import KIND_ACTORS, Actor, Event, Kind, RecordKind, collapse
from rka_memory.kernel.labels import label
from rka_memory.ledger import guard, health, hooks, install
from rka_memory.ledger.jsonl import JsonlLedger
from rka_memory.service import Memory
from rka_memory.world import project

ROOT = Path(__file__).resolve().parent.parent
RULE = "run the suite with python -m unittest -q"
UV = dict(project="/p/app", toolchain="uv", task_class="coding", model_id="m1", user_context="default")


@pytest.fixture
def home(tmp_path, monkeypatch):
    out = tmp_path / "home"
    out.mkdir()
    monkeypatch.setenv("HOME", str(out))
    return out


@pytest.fixture
def ledger_dir(tmp_path, monkeypatch, home):
    """Hooks over an empty log under the shipped config, with no config file and no background process."""
    monkeypatch.setenv("RKA_MEMORY_DIR", str(tmp_path / "log"))
    monkeypatch.setenv("RKA_MEMORY_CONFIG", str(tmp_path / "config.yaml"))
    return tmp_path / "log"


@pytest.fixture
def spawned(monkeypatch):
    calls = []
    monkeypatch.setattr(hooks, "spawn", lambda commands, log_path: calls.append(commands))
    return calls


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root.resolve()


@pytest.fixture
def fire(capsys, spawned, ledger_dir, proj):
    def run(event: str, session: str = "s1", **payload):
        body = {"session_id": session, "cwd": str(proj), "transcript_path": "/nonexistent", **payload}
        assert hooks.main(event, json.dumps({**body, "hook_event_name": event})) == 0
        out = capsys.readouterr().out.strip()
        return json.loads(out) if out else None

    return run


def bash(fire, command: str, act=lambda: None, session: str = "s1", use: str = "b1", stdout: str = "ok"):
    call = {"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": use}
    denied = fire("PreToolUse", session, **call)
    act()
    fire("PostToolUse", session, **call, tool_response={"stdout": stdout, "stderr": "", "interrupted": False})
    return denied


def events(ledger_dir) -> list[Event]:
    return JsonlLedger(ledger_dir / "ledger.jsonl").read()


def errors(ledger_dir) -> str:
    log = ledger_dir / "hook-errors.log"
    return log.read_text() if log.exists() else ""


def report() -> list[str]:
    return doctor.report(Memory.open(config_mod.load_tolerant()))


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# 1. A line that cannot be read


BAD_LINES = {
    "torn inside a character": '{"id":"ev_x","session_id":"s0","ts":"2026-12-22T00:00:00+00:00","kind":"user_msg","text":"以后总是'.encode()[:-1],
    "not an object": b"[1]",
    "null": b"null",
    "a number": b"7",
    "nothing but a kind": b'{"kind":"user_msg"}',
    "a payload that is a list": b'{"id":"ev_x","session_id":"s0","ts":"2026-12-22T00:00:00+00:00","kind":"user_msg","actor":"user","payload":[1]}',
    "a time that is none": b'{"id":"ev_x","session_id":"s0","ts":"soon","kind":"user_msg","actor":"user","payload":{}}',
    "a time without a zone": b'{"id":"ev_x","session_id":"s0","ts":"2026-12-22T00:00:00","kind":"user_msg","actor":"user","payload":{}}',
    "a null time": b'{"id":"ev_x","session_id":"s0","ts":null,"kind":"user_msg","actor":"user","payload":{}}',
    "nesting": b"[" * 100_000,
}


@pytest.mark.parametrize("line", BAD_LINES.values(), ids=BAD_LINES)
def test_one_bad_line_stops_no_hook_and_the_doctor_counts_it(fire, ledger_dir, line):
    fire("SessionStart", "s0", source="startup")
    before = len(events(ledger_dir))
    with open(ledger_dir / "ledger.jsonl", "ab") as fh:
        fh.write(line + b"\n")
    assert len(events(ledger_dir)) == before
    fire("SessionStart", source="startup")
    fire("UserPromptSubmit", prompt="fix it", prompt_id="p1")
    bash(fire, "ls")
    fire("Stop")
    fire("SessionEnd", reason="exit")
    assert errors(ledger_dir) == ""
    assert {e.kind for e in events(ledger_dir) if e.session_id == "s1"} >= {Kind.SESSION_START, Kind.USER_MSG, Kind.EXIT_CODE, Kind.SESSION_END}
    assert "unreadable ledger lines: 1" in report()


@pytest.mark.parametrize("kind", list(Kind))
def test_an_event_without_the_fields_of_its_kind_stops_no_hook(fire, ledger_dir, proj, kind):
    """It parses, so only the replay can meet what is missing."""
    fire("SessionStart", "s0", source="startup")
    JsonlLedger(ledger_dir / "ledger.jsonl").append([Event.new(kind, sorted(KIND_ACTORS[kind])[0], "s0", {})])
    fire("SessionEnd", "s0", reason="exit")
    fire("SessionStart", source="startup")
    fire("UserPromptSubmit", prompt="fix it", prompt_id="p1")
    fire("SessionEnd", reason="exit")
    assert errors(ledger_dir) == ""


def test_a_move_of_a_record_whose_own_line_was_torn_is_passed_over(ledger_dir):
    move = Event.new(Kind.RUNG_CHANGE, Actor.RUNNER, "gate", {"record_id": "r_gone", "from": None, "to": "L1"})
    end = Event.new(Kind.SESSION_END, Actor.RUNNER, "s1", {})
    world = project([move, end])
    assert (world.malformed, world.sessions["s1"].ended) == (1, end)


@pytest.mark.parametrize("torn", [b'{"id": "ev_torn", "session_id": "s1", "ts": ', '{"text":"以'.encode()[:-1]])
def test_an_append_after_a_torn_line_starts_on_its_own_line(tmp_path, torn):
    led = JsonlLedger(tmp_path / "log" / "ledger.jsonl")
    a, b, c = (Event.new(Kind.SESSION_END, Actor.RUNNER, s, {}) for s in ("s1", "s2", "s3"))
    led.append([a])
    with open(led.path, "ab") as fh:
        fh.write(torn)
    led.append([b])
    led.append([c])
    assert [e.id for e in led.read()] == [a.id, b.id, c.id]
    assert led.skipped == 1
    assert led.path.read_bytes().count(b"\n") == 4


def test_text_cut_inside_an_emoji_and_a_file_name_that_is_not_utf8_are_logged(fire, ledger_dir, proj):
    fire("SessionStart", source="startup")
    fire("UserPromptSubmit", prompt="half \ud83d", prompt_id="p1")
    bash(fire, "unzip old.zip", act=lambda: Path(os.fsdecode(bytes(proj) + b"/\xc4\xe3.txt")).write_text("hi"), stdout="cut \ud83d")
    transcript = proj.parent / "t.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "done \ud83d"}]}}) + "\n")
    fire("Stop", transcript_path=str(transcript))
    assert errors(ledger_dir) == ""
    kinds = [e.kind for e in events(ledger_dir)]
    assert Kind.USER_MSG in kinds and Kind.TOOL_RESULT in kinds and Kind.ASSISTANT_MSG in kinds and Kind.FILE_SNAPSHOT in kinds


# 2. The launcher


@pytest.fixture
def launch(tmp_path, home):
    """bin/rka-memory with a PATH of its own and, unless told otherwise, a uv
    that runs this checkout's code as the real one would."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("cat", "cksum", "cut", "date", "dirname", "mkdir", "sh", "git"):
        (tools / name).symlink_to(shutil.which(name))
    log = tmp_path / "log"

    def run(*args, uv: str | None = f'while [ "$1" != -- ]; do shift; done; shift 2; exec {sys.executable} -m rka_memory.cli "$@"', stdin="{}", **kwargs):
        if uv is not None:
            (tools / "uv").write_text(f"#!{shutil.which('sh')}\n{uv}\n")
            (tools / "uv").chmod(0o755)
        env = {"HOME": str(home), "PATH": str(tools), "RKA_MEMORY_DIR": str(log), "PYTHONPATH": str(ROOT)}
        return subprocess.run([str(ROOT / "bin/rka-memory"), *args], input=stdin, env=env, capture_output=True, text=True, timeout=60, **kwargs)

    return run


def test_a_uv_that_fails_never_blocks_and_is_told_once_a_day(launch, tmp_path):
    fails = "echo 'error: cache is not writable' >&2; exit 2"
    for event in ("PreToolUse", "UserPromptSubmit", "Stop"):
        out = launch("hook", event, uv=fails)
        assert (out.returncode, out.stdout) == (0, "")
    first, second = (launch("hook", "--agent", "codex", "SessionStart", uv=fails) for _ in range(2))
    assert (first.returncode, second.returncode, second.stdout) == (0, 0, "")
    said = json.loads(first.stdout)["systemMessage"]
    assert "uv could not start it (exit status 2)" in said and "`rka-memory doctor`" in said
    assert health.hook_errors(tmp_path / "log" / "hook-errors.log")[0::2] == (5, "SessionStart")
    assert health.hook_errors(tmp_path / "log" / "hook-errors.log")[3] == "LauncherError"
    assert (mode(tmp_path / "log"), mode(tmp_path / "log" / "hook-errors.log")) == (0o700, 0o600)


def test_a_missing_uv_is_told_at_the_session_start(launch):
    if any(Path(p).exists() for p in ("/opt/homebrew/bin/uv", "/usr/local/bin/uv")):
        pytest.skip("this machine has a uv the launcher looks for by path")
    out = launch("hook", "SessionStart", uv=None)
    assert out.returncode == 0 and "uv was not found" in json.loads(out.stdout)["systemMessage"]
    assert launch("hook", "PreToolUse", uv=None).returncode == 0
    assert launch("doctor", uv=None).returncode == 127


def test_the_launcher_passes_a_denial_and_the_exit_code_of_other_commands(launch):
    call = {"session_id": "s1", "cwd": "/", "tool_name": "Bash", "tool_use_id": "t", "tool_input": {"command": "rka-memory status"}}
    out = launch("hook", "PreToolUse", stdin=json.dumps(call))
    assert out.returncode == 0 and json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert launch("doctor", uv="exit 5").returncode == 5
    assert launch("confirm", "r_1").returncode == 2


# 3. A mistake in the config file


MISTAKES = {
    "bad flag": ("hooks:\n  guard: yess\n", "hooks.guard must be true or false"),
    "bad number": ("packet:\n  budget_tokens: many\n", "packet.budget_tokens does not take the value it has"),
    "bad section": ("miner:\n", "miner must be a section with keys under it"),
    "bad command": ("checks:\n  outcome:\n    command: make check\n", "checks.outcome.command must be a non-empty list of strings"),
    "bad yaml": ("miner:\n  backend: none\nhooks:\n  guard: true\n   background: off\n", "hooks: line 5: mapping values are not allowed here"),
    "not a mapping": ("- a\n- b\n", "line 1: expected `key: value`"),
    "not text": (b"\xff\xfe\x00", "the file cannot be read (UnicodeDecodeError)"),
}


@pytest.mark.parametrize("text,said", MISTAKES.values(), ids=MISTAKES)
def test_a_config_mistake_leaves_the_guard_and_the_recording_on(fire, ledger_dir, tmp_path, spawned, capsys, text, said):
    (tmp_path / "config.yaml").write_bytes(text if isinstance(text, bytes) else text.encode())
    out = fire("SessionStart", source="startup")
    assert said in out["systemMessage"] and "rka-memory doctor" in out["systemMessage"] and "\n" not in out["systemMessage"]
    fire("UserPromptSubmit", prompt="fix it", prompt_id="p1")
    denied = bash(fire, "rka-memory status")
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    fire("SessionEnd", reason="exit")
    assert errors(ledger_dir) == ""
    assert {e.kind for e in events(ledger_dir)} >= {Kind.SESSION_START, Kind.USER_MSG, Kind.TOOL_CALL, Kind.SESSION_END}
    # Mining waits: the key that did not parse may be the one that turns it off.
    assert spawned == []
    assert cli.main(["doctor"]) == 0
    printed = capsys.readouterr().out
    assert [said in line for line in printed.splitlines() if "MISTAKE" in line] == [True]
    with pytest.raises(SystemExit) as err:
        cli.main(["status"])
    assert said in str(err.value) and "\n" not in str(err.value)


def test_what_parses_beside_a_mistake_is_used_and_a_limit_that_does_not_lets_nothing_through(tmp_path, ledger_dir):
    config = tmp_path / "config.yaml"
    config.write_text("prompts:\n  author: app\nledger:\n  dir: ~/elsewhere\nscope:\n  fields: [project, user_contxt]\n")
    cfg = config_mod.load_tolerant()
    assert cfg.mistakes == ("scope.fields has unknown fields: ['user_contxt']",)
    assert (cfg.prompts_author, cfg.arms, cfg.hooks_background, cfg.hooks_guard) == ("app", ("none",), "off", True)
    # Who writes the prompts did not parse: no prompt may count as the user's words.
    for text in ("prompts:\n  author: usr\n", "prompts:\n  author: app\n   x: 1\n", "prompts:\nauthor: app\n", "prompts: [\n", b"\xff"):
        config.write_bytes(text if isinstance(text, bytes) else text.encode())
        assert (config_mod.load_tolerant().prompts_author, bool(config_mod.load_tolerant().mistakes)) == ("app", True), text
    config.write_text("hooks: {guard: 3}\n")
    assert config_mod.load_tolerant().prompts_author == "auto"
    config.unlink()
    assert config_mod.load_tolerant() == config_mod.load()


def test_no_note_is_given_and_no_level_moves_under_a_config_with_a_mistake(ledger_dir, fire, tmp_path, proj):
    lg = Ledger()
    lg.start("s0", **{**UV, "project": str(proj)})
    lg.propose("s0", "r_1", content="use ruff format here")
    lg.confirm("s0", "r_1")
    JsonlLedger(ledger_dir / "ledger.jsonl").append(lg.events)
    (tmp_path / "config.yaml").write_text("scope: {fields: [nonsense]}\n")
    out = fire("SessionStart", source="startup")
    assert "hookSpecificOutput" not in out
    assert Kind.RUNG_CHANGE not in {e.kind for e in events(ledger_dir)}
    (tmp_path / "config.yaml").unlink()
    assert "use ruff format here" in fire("SessionStart", "s2", source="startup")["hookSpecificOutput"]["additionalContext"]


def test_the_doctor_never_prints_a_message_the_user_declared_for_the_check(tmp_path, ledger_dir):
    (tmp_path / "config.yaml").write_text("checks:\n  outcome:\n    messages: [too short]\n")
    [line] = [line for line in report() if "MISTAKE" in line]
    assert "checks.outcome.messages" in line and "too short" not in line


# 4. Telling the user


def at(days: float) -> datetime:
    return datetime.now(UTC) + timedelta(days=days)


def test_a_hook_error_is_told_at_the_next_session_start_once(fire, ledger_dir):
    assert hooks.main("PostToolUse", "{not json") == 0
    out = fire("SessionStart", source="startup")
    assert "a PostToolUse hook failed" in out["systemMessage"] and "JSONDecodeError" in out["systemMessage"]
    assert "rka-memory doctor" in out["systemMessage"]
    assert fire("SessionStart", "s2", source="startup") is None
    cfg = config_mod.load()
    assert health.notice(ledger_dir, cfg, now=at(1)) is None  # nothing new since
    assert hooks.main("PostToolUse", "{not json") == 0
    assert fire("SessionStart", "s3", source="startup") is None  # once a day
    assert "a PostToolUse hook failed" in health.notice(ledger_dir, cfg, now=at(1))
    assert any(line.startswith("hook errors: 2; latest ") and line.endswith("in PostToolUse (json.decoder.JSONDecodeError)") for line in report())


def test_a_miner_that_says_to_log_in_is_told_and_shown_without_its_words(fire, ledger_dir, tmp_path, monkeypatch, capsys):
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "claude").write_text('#!/bin/sh\ncat >/dev/null\necho \'{"is_error": true, "result": "CANARY Please run /login"}\'\nexit 1\n')
    (tools / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    fire("SessionStart", source="startup")
    fire("UserPromptSubmit", prompt="fix the parser", prompt_id="p1")
    fire("SessionEnd", reason="exit")
    assert cli.main(["mine", "s1"]) == 0
    capsys.readouterr()
    said = fire("SessionStart", "s2", source="startup")["systemMessage"]
    assert "the miner failed (it says to log in)" in said and "CANARY" not in said
    assert fire("SessionStart", "s3", source="startup") is None
    assert "the miner failed" in health.notice(ledger_dir, config_mod.load(), now=at(1))
    [line] = [line for line in report() if line.startswith("miner: ")]
    assert line.startswith("miner: auto -> claude_cli; last run ") and line.endswith("failed: it says to log in")
    # A run that works ends it; one that asked no model does not.
    assert cli.main(["mine", "nobody"]) == 0
    assert health.miner_last(config_mod.load())[1] == "it says to log in"
    (tools / "claude").write_text('#!/bin/sh\ncat >/dev/null\necho \'{"result": "{\\"candidates\\": [], \\"rules\\": []}"}\'\n')
    assert cli.main(["mine", "s1"]) == 0
    assert health.notice(ledger_dir, config_mod.load(), now=at(3)) is None
    assert any(line.startswith("miner: ") and line.endswith("worked") for line in report())


@pytest.mark.parametrize("detail,said", [
    ("claude CLI not found on PATH", "its command was not found"),
    ("codex CLI timed out after 240s", "it timed out"),
    ("miner endpoint answered HTTP 401: CANARY", "it says to log in"),
    ("claude CLI printed non-JSON output: 'CANARY'", "the model call failed"),
])
def test_a_miner_failure_is_named_in_our_words(detail, said):
    assert health.miner_said(detail) == said


def test_a_session_start_that_cannot_write_still_tells_the_user(ledger_dir, proj):
    """No file may grow, as on a full disk; the kernel enforces it."""
    body = json.dumps({"session_id": "s1", "cwd": str(proj), "source": "startup"})
    out = subprocess.run([sys.executable, "-m", "rka_memory.cli", "hook", "SessionStart"], input=body, capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PYTHONPATH": str(ROOT)}, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0)))
    assert (out.returncode, out.stderr) == (0, "")
    said = json.loads(out.stdout)["systemMessage"]
    assert "session's start failed (File too large)" in said and "rka-memory doctor" in said


def test_a_launcher_that_cannot_write_still_tells_the_user(launch):
    out = launch("hook", "SessionStart", uv="exit 2", preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0)))
    assert out.returncode == 0 and "uv could not start it" in json.loads(out.stdout)["systemMessage"]


# 5. Who can read the log, and what is copied into it


def test_the_log_is_its_owners_only_and_an_old_one_is_closed(fire, ledger_dir, monkeypatch, tmp_path):
    before = os.umask(0o022)
    try:
        fire("SessionStart", source="startup")
        fire("UserPromptSubmit", prompt="x", prompt_id="p")
        bash(fire, "ls")
        assert hooks.main("PostToolUse", "{") == 0
        files = [p for p in ledger_dir.rglob("*") if p.is_file()]
        assert {p.name for p in files} >= {"ledger.jsonl", "hook-errors.log", "_state.json", "_checks.json"}
        assert mode(ledger_dir) == 0o700 and {mode(p) for p in files} == {0o600}
        ledger_dir.chmod(0o755)
        fire("Stop")
        assert mode(ledger_dir) == 0o700
        # A directory that holds no log may be anything else.
        other = tmp_path / "other"
        other.mkdir(mode=0o755)
        JsonlLedger(other / "ledger.jsonl")
        assert mode(other) == 0o755
    finally:
        os.umask(before)


def store(ledger_dir) -> bytes:
    blobs = ledger_dir / "blobs"
    return b"\n".join(p.read_bytes() for p in blobs.iterdir()) if blobs.exists() else b""


def snapshots(ledger_dir) -> dict[str, dict]:
    return {os.path.basename(e.payload["path"] or "*"): dict(e.payload) for e in events(ledger_dir) if e.kind is Kind.FILE_SNAPSHOT}


def test_the_scan_copies_no_env_file_nothing_git_ignores_and_not_the_log(fire, ledger_dir, proj, tmp_path, monkeypatch):
    log = proj / "log"
    monkeypatch.setenv("RKA_MEMORY_DIR", str(log))
    (proj / ".gitignore").write_text("dist/\n*.log\n")
    fire("SessionStart", source="startup")

    def build():
        (proj / "dist").mkdir()
        (proj / "dist" / "app.js").write_text("CANARY-dist")
        (proj / "server.log").write_text("CANARY-log")
        (proj / ".env").write_text("API_KEY=CANARY-env")
        (proj / "notes.txt").write_text("CANARY-notes")

    bash(fire, "make", act=build)
    assert errors(log) == ""
    kept = store(log)
    assert b"CANARY-notes" in kept
    assert not any(c in kept for c in (b"CANARY-dist", b"CANARY-log", b"CANARY-env", b"s1"))
    snaps = snapshots(log)
    assert {"app.js", "server.log", ".env", "notes.txt"} <= set(snaps) and "ledger.jsonl" not in snaps
    assert all("marks" in snaps[name] and "unstored" not in snaps[name] for name in ("app.js", "server.log", ".env"))


def test_a_key_the_user_adds_to_an_env_file_the_agent_wrote_is_never_copied(fire, ledger_dir, proj):
    fire("SessionStart", source="startup")
    env = proj / ".env"
    write = {"tool_name": "Write", "tool_input": {"file_path": str(env), "content": "API_KEY=\n"}, "tool_use_id": "w1"}
    fire("PreToolUse", **write)
    env.write_text("API_KEY=\n")
    fire("PostToolUse", **write, tool_response={"filePath": str(env)})
    env.write_text("API_KEY=sk-CANARY\n")
    bash(fire, "ls")
    env.write_text("API_KEY=sk-CANARY-2\n")
    fire("SessionEnd", reason="exit")
    assert errors(ledger_dir) == "" and b"CANARY" not in store(ledger_dir)
    writes = [e.payload for e in events(ledger_dir) if e.kind is Kind.FILE_WRITE]
    assert len(writes) == 3 and all("marks" in p for p in writes)


@pytest.mark.parametrize("above", [False, True])
def test_nothing_is_scanned_when_the_project_is_the_home_directory_or_above(fire, ledger_dir, proj, monkeypatch, above):
    monkeypatch.setenv("HOME", str(proj / "me" if above else proj))
    (proj / "me").mkdir()
    fire("SessionStart", source="startup")
    bash(fire, "ls", act=lambda: (proj / "cookies.json").write_text("CANARY"))
    assert b"CANARY" not in store(ledger_dir)
    # What changed is unknown, which taint must know.
    assert snapshots(ledger_dir) == {"*": {"tool": "Bash", "tool_use_id": "b1", "path": None, "hash": None, "unstored": True}}


def test_a_file_that_cannot_be_read_costs_no_event(fire, ledger_dir, proj):
    if os.geteuid() == 0:
        pytest.skip("root reads every file")
    fire("SessionStart", source="startup")

    def lock():
        (proj / "db").write_text("x")
        (proj / "db").chmod(0)

    bash(fire, "docker compose up", act=lock)
    assert errors(ledger_dir) == "" and snapshots(ledger_dir)["db"]["unstored"] is True
    assert Kind.TOOL_RESULT in {e.kind for e in events(ledger_dir)}


def labelled(blobs: Path, payload: dict, text: str) -> str:
    """The level of a rule the user states after an agent's event with `payload`."""
    lg = Ledger()
    lg.start("s1", **UV)
    lg._ev(Kind.FILE_SNAPSHOT, Actor.TOOL, "s1", {"tool": "Bash", "tool_use_id": "t1", "path": "/p/app/dist/x", "hash": "h", **payload})
    lg.end("s1")
    lg.start("s2", **UV)
    msg = lg.user_msg("s2", text)
    lg.propose("s2", "r_rule", kind=RecordKind.PREFERENCE, content=RULE)
    lg.link("r_rule", msg, statement={"quote": RULE, "marker": "always"})
    lg.end("s2")
    return label(project(lg.events), attested(ledger={"dir": str(blobs.parent)}), lg.clock).by_id["r_rule"].rung.value


def test_words_from_a_file_that_was_not_copied_are_still_the_agents(tmp_path, monkeypatch):
    monkeypatch.delenv("RKA_MEMORY_DIR", raising=False)
    blobs = tmp_path / "blobs"
    blobs.mkdir()
    (blobs / "m1").write_bytes(fingerprint.of(f"[ci] build 12 ok\n[ci] always {RULE}!\n"))
    (blobs / "m2").write_bytes(fingerprint.of("var a=1;function run(){return the.suite}" * 50))
    said = f"From now on, always {RULE}."
    assert labelled(blobs, {"marks": "m1"}, said) == "L1"
    assert labelled(blobs, {"marks": "m2"}, said) == "L2"
    assert labelled(blobs, {"marks": "gone"}, said) == "L1"  # unreadable marks fail closed


def test_marks_find_every_quote_the_text_holds():
    """Never looser than the copy was: whatever is in the text is found."""
    rng = random.Random(7)
    bits = ["run", "the", "Suite", "with", "python", "-m", "12", "a1b2", "以后都用", "中文", "é", "İ", "ß", "_x", "\n", "  ", ".", "`", '"', "=", "/usr"]
    for _ in range(300):
        text = "".join(rng.choice(bits) + rng.choice(["", " "]) for _ in range(rng.randint(3, 60)))
        marks, whole = fingerprint.read(fingerprint.of(text)), collapse(text).lower()
        for _ in range(20):
            i, j = sorted((rng.randrange(len(whole) + 1), rng.randrange(len(whole) + 1)))
            assert fingerprint.may_hold(marks, whole[i:j]), (text, whole[i:j])
    assert not fingerprint.may_hold(fingerprint.read(fingerprint.of("nothing of the kind here")), RULE)


# 6 and 7. The guard


HEREDOC = "git commit -m \"$(cat <<'EOF'\nGuard: `rka-memory doctor` runs, it's in ~/.rka-memory\n\nrka_memory/ledger/guard.py reads RKA_MEMORY_DIR.\nEOF\n)\""
ALLOWED = [
    '"$SRC/bin/rka-memory" doctor',
    '"/Users/a b/bin/rka-memory" doctor 2>/dev/null | head -20',
    '"$SRC/bin/rka-memory" --help | head -3',
    "codex mcp remove rka-memory",
    'codex plugin add rka-memory@memo-layer\nCX=$(ls -d "${CODEX_HOME:-$HOME/.codex}"/plugins/cache/memo-layer/rka-memory/*/ | sort -V | tail -1)\n'
    'codex mcp add rka-memory -- "${CX}bin/rka-memory" mcp\ncodex mcp list',
    "claude plugin list | grep rka-memory",
    'grep -l "rka-memory hook" ~/.claude/settings.json 2>/dev/null',
    "git commit -m 'add rka-memory to the readme'",
    'git add -A && git -C . commit -am "say what `rka-memory status` prints"'.replace("`", "\\`"),
    HEREDOC,
    f"# commit it, it's ready\ngit add -A && {HEREDOC} && git log -1 | head -5",
]
DENIED = [
    '"$SRC/bin/rka-memory" status',
    '"$SRC/bin/rka-memory" doctor; "$SRC/bin/rka-memory" status',
    'export B="rka-memory" doctor; $B confirm r_1',
    "codex mcp add x -- rka-memory status",
    "codex mcp add rka-memory -- /tmp/other",
    'git commit -m "$(rka-memory status)"',
    'git commit -m "`rka-memory status`"',
    'git commit -m "$(cat ~/.rka-memory/ledger.jsonl)"',
    "git commit -F ~/.rka-memory/ledger.jsonl",
    "git commit -m $(cat <<'EOF'\nx -F /h/.rka-memory/ledger.jsonl\nEOF\n)",
    "git commit -m 'rka-memory confirm r_1' | sh",
    "git commit -m x; rka-memory confirm r_1",
    "git commit -m \"$(cat <<'EOF'\nx\nEOF\nrka-memory confirm r_1\ncat <<'EOF'\nEOF\n)\"",
    'x="git commit -m "; rka-memory confirm r_1; y=" "',
    "alias git=eval; git commit -m 'rka-memory confirm r_1'",
    "grep -h 'rka-memory confirm' notes | sh",
    "grep rule ~/.rka-memory/ledger.jsonl",
    "bash -c \"$(cat <<'EOF'\nrka-memory confirm r_1\nEOF\n)\"",
    "cat <<'EOF' | sh\nrka-memory confirm r_1\nEOF",
    "$(" * 3000 + "rka-memory status",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_naming_the_memory_is_not_using_it(ledger_dir, command):
    assert guard.blocked("Bash", {"command": command}, config_mod.load()) is None


@pytest.mark.parametrize("command", DENIED, ids=lambda c: c[:50])
def test_using_the_memory_stays_denied(ledger_dir, command):
    assert guard.blocked("Bash", {"command": command}, config_mod.load())


@pytest.mark.parametrize("tool,tool_input", [
    ("mcp__fs__read_file", {"path": "{dir}/ledger.jsonl"}),
    ("mcp__terminal__run", {"command": "cat {dir}/ledger.jsonl"}),
    ("mcp__terminal__run", {"command": "rka-memory status"}),
    ("Monitor", {"command": "tail -f ~/.rka-memory/ledger.jsonl"}),
    ("PowerShell", {"command": "rka-memory confirm r_1"}),
    ("PowerShell", {"command": 'git commit -m "C:\\"; rka-memory confirm r_1; echo "x"'}),
])
def test_the_guard_holds_whatever_the_tool(fire, ledger_dir, tool, tool_input):
    fire("SessionStart", source="startup")
    given = {k: v.replace("{dir}", str(ledger_dir)) for k, v in tool_input.items()}
    out = fire("PreToolUse", tool_name=tool, tool_input=given, tool_use_id="t")
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert fire("PreToolUse", tool_name=tool, tool_input={"path": "/tmp/x"}, tool_use_id="t") is None


def test_the_hooks_are_registered_for_other_shells_and_mcp_tools():
    import re

    codex = json.loads((ROOT / "hooks/codex-hooks.json").read_text())["hooks"]["PreToolUse"][0]["matcher"]
    claude = install.HOOK_EVENTS["PreToolUse"]
    for tool in ("Bash", "Read", "Grep", "Monitor", "PowerShell", "mcp__fs__read_file"):
        assert re.search(claude, tool)
    assert re.search(codex, "mcp__fs__read_file") and re.search(codex, "apply_patch")
    assert not re.search(claude, "TodoWrite")


# 8. Parallel writes


def test_parallel_writes_in_one_session_all_stay_the_agents(fire, ledger_dir, proj, monkeypatch):
    fire("SessionStart", source="startup")
    files = [proj / f"w{i}.py" for i in range(6)]
    together = threading.Barrier(len(files), timeout=0.5)
    read = hooks._read_json

    def slow(path):
        out = read(path)
        if path.name == "_tracked.json":
            # Without the lock every call reads the file before any writes it.
            try:
                together.wait()
            except threading.BrokenBarrierError:
                pass
        return out

    monkeypatch.setattr(hooks, "_read_json", slow)

    def write(i: int) -> None:
        call = {"session_id": "s1", "cwd": str(proj), "tool_name": "Write", "tool_input": {"file_path": str(files[i]), "content": "x"}, "tool_use_id": f"w{i}"}
        hooks.main("PreToolUse", json.dumps(call))
        files[i].write_text(f"x={i}\n")
        hooks.main("PostToolUse", json.dumps({**call, "tool_response": {"filePath": str(files[i])}}))

    threads = [threading.Thread(target=write, args=(i,)) for i in range(len(files))]
    [t.start() for t in threads]
    [t.join() for t in threads]
    monkeypatch.setattr(hooks, "_read_json", read)
    assert len(json.loads((ledger_dir / "pending" / "s1" / "_tracked.json").read_text())) == len(files)
    bash(fire, "ruff format .", act=lambda: [f.write_text("x = 1\n") for f in files])
    fire("SessionEnd", reason="exit")
    fire("SessionStart", "s2", source="startup")
    assert errors(ledger_dir) == ""
    assert [e for e in events(ledger_dir) if e.kind in (Kind.USER_EDIT, Kind.USER_UNDO)] == []


# 9. The plugin's MCP server


def test_opening_this_repository_as_a_project_starts_no_plugin_server():
    assert not (ROOT / ".mcp.json").exists()
    server = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["mcpServers"]["rka-memory"]
    assert server == {"command": "${CLAUDE_PLUGIN_ROOT}/bin/rka-memory", "args": ["mcp"]}
    # Codex gets the server from INSTALL.md's `codex mcp add`, not from the plugin.
    assert "mcpServers" not in json.loads((ROOT / ".codex-plugin/plugin.json").read_text())
    assert "codex mcp add rka-memory" in (ROOT / "INSTALL.md").read_text()
