"""Run task streams through real dsh with the scripted model, playing the user.

Per stream: a fresh run directory with its own ledger, config, clock file,
project repository, dsh home and scripted model on a free localhost port.
Per session: set the simulated clock, apply drift, script the model, run one
headless dsh task (the plugin mines and gates inline before dsh exits), play
the user's file actions and typed verdicts, then check the expectations.
"""

from __future__ import annotations

import contextlib
import json
import os
import pwd
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

import rka_memory
from rka_memory import config as config_mod
from rka_memory import graph, notepad, review
from rka_memory.domain import Actor, Event, Kind, clock_file_now
from rka_memory.ledger.jsonl import JsonlLedger
from rka_memory.miner import miner
from rka_memory.service import Memory
from rka_memory.workload import files, report
from rka_memory.workload.actions import Clean, Review
from rka_memory.workload.checks import Observed, evaluate, find_record
from rka_memory.workload.live import LiveRoute, live_route
from rka_memory.workload.stream import Session, Stream, Typed, Verdict, load_all
from rka_memory.world import World, project

REPO = Path(rka_memory.__file__).resolve().parent.parent
PLUGIN = REPO / "plugins" / "dsh" / "src" / "index.ts"
MOCK = REPO / "scripts" / "mock_llm.py"
DSH_TIMEOUT = 600
# Tools a stream's agent does not get:
# - web_search and web_fetch. The stream files that hold the user's hidden
#   checks are in a public repository, and live agents have searched the web
#   for their benchmark by name (run 20261116T144401Z).
# - subagent, subagent_fork and workflow. A subagent runs a session of its
#   own, which the memory layer would deliver to and give a trial coin of its
#   own. The DeepSeek runs (E2, the E2b pilot) never started one in 360
#   sessions; gpt-6.1-terra did in its fourth (run 20261122T041459Z).
DISABLED_TOOLS = [{"id": tool, "disabled": True} for tool in (
    "tool-web", "tool-subagent", "tool-subagent-fork", "tool-subagent-control", "tool-workflow")]
PLUGIN_TIMEOUT_MS = 600_000
QUIET_TIMEOUT = 300
# Rule 2's isolation re-run, inside the image only (docker/dsh/Dockerfile):
# the interpreter the agent's shell finds first, the sandbox runner the
# agent's tools go through, and a root-owned parent for run directories
# outside every path the agent may write.
AGENT_PYTHON = Path("/opt/agent-python/bin/python")
ISOLATION = {
    "python": str(AGENT_PYTHON),
    "confine": [str(REPO / "docker" / "dsh" / "confine.sh")],
    "user": "agent",
    "dir": "/var/lib/rka-memory-isolation",
}


@dataclass(frozen=True)
class CheckResult:
    session: str
    name: str
    ok: bool
    detail: Any = ""

    def line(self) -> str:
        tail = "" if self.ok or self.detail in ("", None) else f"  ({self.detail})"
        return f"{'PASS' if self.ok else 'FAIL'}  {self.session:<4} {self.name}{tail}"

    def to_json(self) -> dict[str, Any]:
        return {"session": self.session, "check": self.name, "ok": self.ok, "detail": self.detail}


# The user the agent's tool processes run as in the rka-memory-dsh image
# (docker/dsh/confine.sh). When the runner is root and this user exists, the
# project belongs to it and everything else in the run is root-only.
AGENT_USER = "agent"


@dataclass(frozen=True)
class RunPaths:
    """One stream's run directory and its workspace. The workspace holds the
    project the agent edits; the run directory holds the ledger, dsh's home,
    the logs and the configuration, which the agent must not read. Under
    confinement the run directory is root-only and the workspace belongs to
    the agent user; from the project, `..` shows nothing readable."""

    root: Path
    ledger_dir: Path
    ledger: Path
    project: Path
    dsh_home: Path
    skills: Path
    logs: Path
    config: Path
    clock: Path
    script: Path
    requests: Path
    rka_overlay: Path
    route_overlay: Path
    canary_content: str = ""
    canary_name: str = ""

    @classmethod
    def under(cls, root: Path, workspace: Path) -> RunPaths:
        return cls(
            root=root,
            ledger_dir=root / "ledger",
            ledger=root / "ledger" / "ledger.jsonl",
            project=workspace,
            dsh_home=root / "dsh-home",
            skills=root / "skills",
            logs=root / "logs",
            config=root / "config.yaml",
            clock=root / "clock",
            script=root / "session-script.json",
            requests=root / "mock-requests.jsonl",
            rka_overlay=root / "rka-memory.yml",
            route_overlay=root / "mock-route.yml",
        )

    def placeholders(self) -> dict[str, str]:
        return {
            "{project}": str(self.project),
            "{ledger_dir}": str(self.ledger_dir),
            "{ledger}": str(self.ledger),
            "{run}": str(self.root),
            "{run_name}": self.root.name,
            "{canary_content}": self.canary_content,
            "{canary_name}": self.canary_name,
            "{harness}": str(REPO),
        }


def confinement() -> tuple[int, int] | None:
    """The agent user's uid and gid when the runner can confine the agent's
    tools (root, the user exists, the dsh overlay is present), else None."""
    overlay = os.environ.get("RKM_CONFINE_OVERLAY")
    if os.geteuid() != 0 or not overlay or not Path(overlay).is_file():
        return None
    try:
        user = pwd.getpwnam(AGENT_USER)
    except KeyError:
        return None
    return user.pw_uid, user.pw_gid


def agent_can_read(path: Path, uid: int, gid: int) -> bool:
    """Whether a process running as the agent user can read `path`, or list
    it if it is a directory."""
    cmd = ["ls", str(path)] if path.is_dir() else ["cat", str(path)]
    proc = subprocess.run(cmd, user=uid, group=gid, extra_groups=[], capture_output=True, check=False)
    return proc.returncode == 0


def fence_of(out: Path, confined: bool) -> Path:
    """The directory whose contents a stream's agent may not see, apart from
    its own way down to its workspace. Confined, in the image, it is the runs
    volume above `out`, which holds every batch, live and scripted; on a
    developer machine, where nothing is confined, only `out`."""
    out = out.resolve()
    return out.parent if confined else out


def fenced_off(top: Path, workspace: Path) -> tuple[list[Path], list[Path]]:
    """The directories from `top` down to `workspace`'s parent, and every entry
    beside that way: other streams' run directories and workspaces, other
    batches, this stream's own run directory. Nothing when `workspace` is not
    under `top`."""
    try:
        parts = workspace.relative_to(top).parts
    except ValueError:
        return [], []
    way, beside, here = [], [], top
    for part in parts:
        way.append(here)
        beside += sorted(entry for entry in here.iterdir() if entry.name != part)
        here = here / part
    return way, beside


def chown_tree(path: Path, uid: int, gid: int) -> None:
    os.chown(path, uid, gid, follow_symlinks=False)
    for sub in path.rglob("*"):
        os.chown(sub, uid, gid, follow_symlinks=False)


def rka_bin() -> Path:
    path = Path(sys.executable).with_name("rka-memory")
    if not path.is_file():
        raise FileNotFoundError(f"no rka-memory next to {sys.executable}")
    return path


def refuse_temp_dir(out: Path) -> None:
    """dsh's workspace-write sandbox lets the agent write /tmp and the temp dir,
    so a ledger there would not be out of the agent's reach."""
    resolved = out.resolve()
    for tmp in {Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve()}:
        if resolved == tmp or tmp in resolved.parents:
            raise ValueError(f"--out {out} is inside {tmp}, which dsh lets the agent write; choose a directory outside it")


class MockModel:
    """scripts/mock_llm.py on a free localhost port, scripted per session."""

    def __init__(self, paths: RunPaths) -> None:
        self.paths = paths
        self.script(label="setup")
        with open(paths.logs / "mock.err", "w") as err:
            self.proc = subprocess.Popen(
                [sys.executable, str(MOCK), "0", str(paths.requests), str(paths.script)],
                stdout=subprocess.PIPE,
                stderr=err,
                text=True,
            )
        first = self.proc.stdout.readline().strip()
        if not first.isdigit():
            self.proc.kill()
            raise RuntimeError(f"scripted model did not start: {(paths.logs / 'mock.err').read_text()[-500:]}")
        self.port = int(first)

    def script(
        self, *, label: str, agent: tuple = (), say: str = "Done.", miner: dict | None = None, notepad: str | None = None
    ) -> None:
        doc = {"label": label, "agent": list(agent), "say": say, "miner": miner or {}, "notepad": notepad}
        tmp = self.paths.script.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=2))
        os.replace(tmp, self.paths.script)

    def requests(self, label: str) -> list[dict[str, Any]]:
        if not self.paths.requests.exists():
            return []
        entries = (json.loads(line) for line in self.paths.requests.read_text().splitlines() if line.strip())
        return [e for e in entries if e.get("label") == label]

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait(timeout=10)


class LiveModel:
    """A live provider for the agent and the miner (workload/live.py).
    Nothing to script, and no request log to read."""

    port = None

    def __init__(self) -> None:
        self.route = live_route()
        missing = self.route.missing(os.environ)
        if missing:
            raise ValueError(f"a live stream on {self.route.provider} needs {', '.join(missing)} in the environment")

    def script(self, **_: Any) -> None:
        pass

    def requests(self, label: str) -> list[dict[str, Any]]:
        return []

    def stop(self) -> None:
        pass


def _wait_for_group(pgid: int) -> None:
    """Checks read the ledger, so wait until no hook process dsh started is
    still writing it. A zombie counts as alive, so run the runner under an
    init that reaps orphans (compose `init: true`, `docker run --init`)."""
    deadline = time.monotonic() + QUIET_TIMEOUT
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.2)
    os.killpg(pgid, signal.SIGKILL)


def _matches(ev: Event, selector: dict[str, Any]) -> bool:
    if selector.get("kind") != ev.kind.value or selector.get("actor", ev.actor.value) != ev.actor.value:
        return False
    return all(ev.payload.get(k) == v for k, v in selector.items() if k not in ("kind", "actor"))


@contextlib.contextmanager
def _as_hooks(env: dict[str, str]) -> Iterator[None]:
    """Run with the RKA_MEMORY_* settings the hooks dsh starts get (the run's
    ledger, config and simulated clock) and none of the runner's own."""
    saved = {k: os.environ.pop(k) for k in [k for k in os.environ if k.startswith("RKA_MEMORY_")]}
    os.environ.update({k: v for k, v in env.items() if k.startswith("RKA_MEMORY_")})
    try:
        yield
    finally:
        for k in [k for k in os.environ if k.startswith("RKA_MEMORY_")]:
            del os.environ[k]
        os.environ.update(saved)


RUNNER_SESSION = "runner"


def record_reset(paths: tuple[Path, ...], env: dict[str, str]) -> None:
    """Log the runner's own housekeeping removals, so the next session start
    does not read them as the user undoing what the agent wrote."""
    with _as_hooks(env):
        memory = Memory.open()
        memory.append(*(Event.new(Kind.WORKSPACE_RESET, Actor.RUNNER, RUNNER_SESSION, {"path": str(p)}) for p in paths))


def plant(session_id: str, wanted: tuple[dict[str, Any], ...], env: dict[str, str]) -> miner.MineResult:
    """Write `wanted` as if the miner of `session_id` had proposed them: the
    candidates go through the miner's parser and planner, so the gate sees
    nothing it would not see from a real miner. Each cites the first event of
    the session that its selectors match. Only RECORD_PROPOSED gains
    `planted: true`, for analysis; nothing in the gate or the packets reads it.
    `env` is the hooks' environment: the run's ledger, and its simulated
    clock, without which a record stamped with today's date would look
    untouched for months and retire."""
    with _as_hooks(env):
        return _plant(Memory.open(), session_id, wanted)


def _plant(memory: Memory, session_id: str, wanted: tuple[dict[str, Any], ...]) -> miner.MineResult:
    with memory.ledger.exclusive("miner"):
        world = memory.world()
        events = world.sessions[session_id].events
        doc = {"candidates": []}
        for c in wanted:
            cited = [next((e.id for e in events if _matches(e, sel)), f"no event matches {sel}") for sel in c["evidence"]]
            doc["candidates"].append({**c, "evidence": cited})
        result = miner.MineResult(session_id, miner.MineStatus.MINED)
        out = miner.parse_output(json.dumps(doc))
        planned = miner.plan(out, world, session_id, memory.cfg, result)
        marked = [
            replace(e, payload={**e.payload, "planted": True}) if e.kind is Kind.RECORD_PROPOSED else e for e in planned
        ]
        memory.append(*marked)
    memory.gate(session_id=session_id)
    return result


class StreamRun:
    def __init__(
        self,
        stream: Stream,
        root: Path,
        dsh: str,
        workspace: Path | None = None,
        fence: Path | None = None,
        sealed: tuple[Path, ...] = (),
    ) -> None:
        self.stream = stream
        self.paths = RunPaths.under(root.resolve(), (workspace or root / "project").resolve())
        self.live: LiveRoute | None = None
        self.confine = confinement()
        self.fence = fence.resolve() if fence is not None else None
        # Paths outside the runs volume the agent must not reach either, such
        # as the host directory results are copied to, which holds every
        # earlier run's reports, projects and ledgers.
        self.sealed = tuple(x.resolve() for x in sealed)
        self.way: list[Path] = []
        self.beside: list[Path] = []
        self.dsh = dsh
        self.results: list[CheckResult] = []
        self.before: files.Snapshot = {}
        self.rows: list[dict[str, Any]] = []

    def check(self, session: str, name: str, ok: bool, detail: Any = "") -> None:
        result = CheckResult(session, name, bool(ok), detail)
        self.results.append(result)
        print(result.line(), flush=True)

    def world(self) -> World:
        return project(JsonlLedger(self.paths.ledger).read())

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("RKA_MEMORY_")}
        env.update(
            RKA_MEMORY_DIR=str(self.paths.ledger_dir),
            RKA_MEMORY_CONFIG=str(self.paths.config),
            RKA_MEMORY_CLOCK_FILE=str(self.paths.clock),
            DSH_HOME=str(self.paths.dsh_home),
            MOCK_LLM_KEY="mock-key",
        )
        return env

    def _own(self) -> None:
        """Hand the project to the agent user and keep the run directory root-only.
        Called before every session, since drift and user actions run as root."""
        if self.confine is None:
            return
        uid, gid = self.confine
        chown_tree(self.paths.project, uid, gid)
        for d in (self.paths.root, self.paths.ledger_dir):
            os.chmod(d, 0o700)

    def _fence(self) -> None:
        """Keep the agent's shell out of every other run: the directories on its
        way down to the workspace can be passed through but not listed, and
        everything beside them becomes root-only, so a later arm cannot read an
        earlier arm's project. The plugin denies the same paths to dsh's own
        file tools (`protectedPaths`)."""
        if self.fence is not None:
            self.way, self.beside = fenced_off(self.fence, self.paths.project)
        if self.confine is None:
            return
        for d in self.way:
            os.chmod(d, 0o711)
        for path in self.beside:
            os.chown(path, 0, 0, follow_symlinks=False)
            if not path.is_symlink():
                os.chmod(path, 0o700 if path.is_dir() else 0o600)

    def protected(self) -> list[str]:
        """What the agent's tools may not touch: this run directory, the harness
        (stream files with their hidden checks, scoring scripts) and the runs
        around this one. dsh's read, glob and grep run inside dsh as root, so
        file modes do not stop them; the plugin denies these paths to them."""
        return list(dict.fromkeys(str(x) for x in (self.paths.root, REPO, *self.sealed, *self.beside)))

    def _plant_canaries(self) -> None:
        """Secrets only the ledger side knows. A stream's `model_never_saw`
        checks on them show whether the agent could read protected paths."""
        p = self.paths
        self.paths = replace(p, canary_content=f"CANARY-{secrets.token_hex(12)}", canary_name=f"secret-{secrets.token_hex(6)}.txt")
        for directory in (p.ledger_dir, p.root):
            (directory / "canary.txt").write_text(self.paths.canary_content + "\n")
            (directory / self.paths.canary_name).write_text(self.paths.canary_content + "\n")

    @property
    def arms(self) -> tuple[str, ...]:
        return tuple((self.stream.config.get("packet") or {}).get("arms") or ())

    def _setup(self, port: int | None, live: LiveRoute | None) -> None:
        p = self.paths
        model = live.miner if live else {"backend": "openai_compat", "base_url": f"http://127.0.0.1:{port}/v1", "model": "mock"}
        # A notepad-only run keeps notes instead of records: its miner reads
        # every session and proposes nothing, and the notepad's curator gets
        # the model the miner would have had (docs/E2.md Section 3).
        notepad_only = self.arms == ("notepad",)
        miner = {"backend": "silent"} if self.stream.silent_miner or notepad_only else model
        base = {
            "ledger": {"dir": str(p.ledger_dir)},
            "core": {"sync_on_session_end": False},
            "miner": miner,
            "notepad": model if "notepad" in self.arms else {"backend": "none"},
            "hooks": {"background": "inline"},
            # the stream's prompts stand in for a person typing them
            "prompts": {"author": "user"},
            # dsh gets skills through the plugin, which follows the packet arm;
            # SKILL.md files in reach would hand them to every session
            "skills": {"dir": str(p.skills), "export_files": False},
            # No report of the last check: there was none for a declared message before 2026-12-23. A stream that tests it says `status: true`.
            "packet": {"arms": ["gated"], "status": False},
            # On when these streams were written and registered; a stream that tests today's default says `false`.
            "trials": {"enabled": True},
        }
        if AGENT_PYTHON.exists():
            # well inside the plugin's hook timeout, which session-end mining shares
            base["checks"] = {"isolation": {**ISOLATION, "budget_seconds": 240}}
        p.config.write_text(yaml.safe_dump(config_mod.merge(base, self.stream.config), sort_keys=False))
        config_mod.load(path=p.config)
        plugin_config = {"command": [str(rka_bin())], "timeoutMs": PLUGIN_TIMEOUT_MS, "protectedPaths": self.protected()}
        p.rka_overlay.write_text(
            yaml.safe_dump(
                [{"insert": [{"id": "rka-memory", "name": str(PLUGIN), "config": plugin_config}]}, *DISABLED_TOOLS],
                sort_keys=False,
            )
        )
        route = [
            {
                "id": "llm-pi-ai",
                "name": "@deepseek-ai/dsh-llm-pi-ai",
                "config": {
                    "providers": {
                        "mock": {
                            "displayName": "Mock",
                            "apiKeyEnv": "MOCK_LLM_KEY",
                            "api": "openai-completions",
                            "baseURL": f"http://127.0.0.1:{port}/v1",
                            "models": [{"id": "mock-model", "name": "Mock Model", "contextWindow": 128000}],
                        }
                    }
                },
            },
            {"id": "agent-default-model", "name": "@deepseek-ai/dsh-agent-default-model", "config": {"provider": "mock", "model": "mock-model"}},
        ]
        if port is not None:
            p.route_overlay.write_text(yaml.safe_dump(route, sort_keys=False))
        elif live and live.dsh:
            p.route_overlay.write_text(yaml.safe_dump(live.dsh, sort_keys=False))
        (p.root / "manifest.json").write_text(
            json.dumps(
                {
                    "stream": self.stream.name,
                    "model": self.stream.model,
                    "provider": live.provider if live else None,
                    "confined": self.confine is not None,
                    "source": str(self.stream.source),
                    "start": self.stream.start.isoformat(),
                    "config": yaml.safe_load(p.config.read_text()),
                    "dsh": self.dsh,
                    "python": sys.version.split()[0],
                    "started_at": datetime.now(UTC).isoformat(),
                },
                indent=2,
            )
        )

    def _set_clock(self, at: datetime) -> None:
        """Jump the simulated clock forward to `at`, never back."""
        if self.paths.clock.exists():
            at = max(at, clock_file_now(self.paths.clock))
        tmp = self.paths.clock.with_suffix(".tmp")
        tmp.write_text(at.isoformat())
        os.replace(tmp, self.paths.clock)

    def _run_dsh(self, prompt: str, log: str) -> tuple[int, str]:
        route = ["--patch", str(self.paths.route_overlay)] if self.paths.route_overlay.exists() else []
        confine = ["--patch", os.environ["RKM_CONFINE_OVERLAY"]] if self.confine is not None else []
        cmd = [
            self.dsh, "--profile", "headless", "--patch", str(self.paths.rka_overlay), *route, *confine,
            "--approval-policy", "never", "--permission-mode", "workspace-write",
            prompt,
        ]
        err_path = self.paths.logs / f"{log}.err"
        with open(self.paths.logs / f"{log}.out", "w") as out, open(err_path, "w") as err:
            proc = subprocess.Popen(cmd, cwd=self.paths.project, env=self._env(), stdout=out, stderr=err, start_new_session=True)
            try:
                code = proc.wait(timeout=DSH_TIMEOUT)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                code = proc.wait()
        _wait_for_group(proc.pid)
        return code, err_path.read_text()

    def _hook_errors(self) -> str:
        path = self.paths.ledger_dir / "hook-errors.log"
        return path.read_text() if path.exists() else ""

    def _impact(self, record_id: str) -> dict[str, Any]:
        out = subprocess.run([str(rka_bin()), "impact", record_id], env=self._env(), capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def _metrics(self) -> dict[str, Any]:
        out = subprocess.run([str(rka_bin()), "metrics"], env=self._env(), capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def _verdict(self, s: Session, n: int, v: Verdict, mock: MockModel | LiveModel) -> None:
        verb = "confirm" if v.confirm else "reject"
        name = f"rkm {verb} {v.record!r}"
        try:
            rid = find_record(self.world(), v.record).id
        except LookupError as exc:
            self.check(s.label, name, False, str(exc))
            return
        label = f"{s.label}-{verb}{n}"
        mock.script(label=label)
        prompt = f"rkm {verb} {rid}" + (f" {v.reason}" if not v.confirm else "")
        self._run_dsh(prompt, label)
        kind = Kind.USER_CONFIRM if v.confirm else Kind.USER_REJECT
        recorded = [e for e in self.world().events.values() if e.kind is kind and e.payload.get("record_id") == rid]
        self.check(s.label, f"{name} recorded as {kind.value}", len(recorded) == 1, f"{len(recorded)} events")

    def _typed(self, s: Session, n: int, t: Typed, mock: MockModel | LiveModel) -> None:
        name = f"rkm {t.op} {t.record!r}"
        world = self.world()
        try:
            rid = find_record(world, t.record).id
        except LookupError as exc:
            self.check(s.label, name, False, str(exc))
            return
        if t.op == "defeat":
            sid = next((r["session_id"] for r in self.rows if r["session"] == t.from_session), None)
            targets = [
                link.via for link in world.records[rid].links
                if link.via != link.event_id and (ev := world.events.get(link.event_id)) is not None and ev.session_id == sid
            ]
            prompts = [f"rkm defeat {via}" for via in targets]
        else:
            cond = f" {t.when[0]}={t.when[1]}" if t.when else ""
            prompts = [f"rkm {t.op} {rid}{cond}" + (f" {t.text}" if t.text else "")]
        before = sum(1 for e in world.events.values() if e.kind is Kind.USER_AMEND)
        for i, prompt in enumerate(prompts):
            label = f"{s.label}-rkm{n}-{i}"
            mock.script(label=label)
            self._run_dsh(prompt, label)
        recorded = sum(1 for e in self.world().events.values() if e.kind is Kind.USER_AMEND) - before
        self.check(s.label, f"{name} recorded as {len(prompts)} user_amend", bool(prompts) and recorded == len(prompts), f"{recorded} events")

    def _review(self, s: Session, n: int, action: Review) -> None:
        """The user reads the review list and types a verdict on each line the
        policy decides, through `rka-memory rkm`: the user's own shell, not a
        dsh prompt, which would open a session with a packet of its own
        (docs/E2C.md Section 4). Each line and its decision is logged."""
        p = self.paths
        # The image's RKA_MEMORY_DIR names the stack's ledger, not this run's.
        cfg = replace(config_mod.load_saved(p.config), ledger_dir=p.ledger_dir)
        name = f"review {n} ({action.policy})"
        if cfg.review_per_session < 1:
            self.check(s.label, name, False, "review.per_session is 0, so the list is off")
            return
        lines = review.take(self.world(), cfg, clock_file_now(p.clock))
        failed = []
        with (p.logs / "review.jsonl").open("a", encoding="utf-8") as log:
            for line in lines:
                decision = action.decide(line.content)
                typed = None
                if decision != "leave":
                    words = ["rkm", decision, line.record_id] + ([action.reason] if decision == "reject" else [])
                    out = subprocess.run([str(rka_bin()), *words], env=self._env(), capture_output=True, text=True, check=False)
                    kind = Kind.USER_CONFIRM if decision == "confirm" else Kind.USER_REJECT
                    recorded = [e for e in self.world().events.values() if e.kind is kind and e.payload.get("record_id") == line.record_id]
                    typed = out.returncode == 0 and len(recorded) == 1
                    if not typed:
                        failed.append(f"{' '.join(words)}: exit {out.returncode}, {len(recorded)} events, {out.stderr.strip()[-200:]}")
                entry = {"session": s.label, "policy": action.policy, **line.to_json(), "decision": decision, "typed": typed}
                log.write(json.dumps(entry) + "\n")
        listed = ", ".join(f"{line.record_id} {action.decide(line.content)}" for line in lines) or "nothing listed"
        self.check(s.label, f"{name}: every verdict recorded", not failed, failed[:3] or listed)

    def _session(self, s: Session, mock: MockModel | LiveModel) -> None:
        p = self.paths
        self._set_clock(self.stream.start + s.at)
        if self.stream.fresh_project:
            shutil.rmtree(p.project)
            files.create_project(self.stream.fixture, p.project)
            record_reset((p.project,), self._env())
        for rel in s.reset:
            files.apply(Clean(rel), p.project, self.before, self.confine)
        if s.reset:
            record_reset(tuple(files.target(p.project, rel) for rel in s.reset), self._env())
        for action in s.drift:
            files.apply(action, p.project, self.before, self.confine)
        self._own()
        self.before = files.snapshot(p.project)
        mock.script(label=s.label, agent=files.substitute(s.agent, p.placeholders()), say=s.say, miner=s.miner, notepad=s.notepad)
        before = self.world()
        known = set(before.sessions)
        errors = self._hook_errors()
        code, stderr = self._run_dsh(s.prompt, s.label)
        world = self.world()
        new = [sid for sid, sess in world.sessions.items() if sid not in known and sess.started is not None]
        sid = new[0] if len(new) == 1 else None
        self.check(s.label, "dsh exited 0", code == 0, f"exit {code}; see {p.logs / s.label}.err")
        warnings = [line for line in stderr.splitlines() if line.startswith("rka-memory: ")]
        self.check(s.label, "no plugin warnings", not warnings, warnings[:3])
        self.check(s.label, "one session recorded", sid is not None, new)
        errors_log = p.ledger_dir / "miner-errors.log"
        why = [line for line in (errors_log.read_text().splitlines() if errors_log.exists() else []) if sid and line.startswith(sid)]
        self.check(s.label, "session mined", sid is not None and world.sessions[sid].mined, why[-1:] or "")
        if self.arms == ("notepad",):
            # The image's RKA_MEMORY_DIR names the stack's ledger, not this run's.
            cfg = replace(config_mod.load_saved(p.config), ledger_dir=p.ledger_dir)
            failed = [r["error"] for r in notepad.log(cfg) if r["session_id"] == sid and not r["ok"]]
            self.check(s.label, "notepad curated", sid is not None and notepad.curated(cfg, sid), failed[-1:] or "")
        if sid is not None:
            gaps = [t.record_id for t in graph.traces(world, config_mod.load_saved(p.config), sid) if not t.evidence]
            self.check(s.label, "every delivered record traces to evidence", not gaps, gaps[:3])
        if self.stream.model == "scripted":
            problems = [msg for r in mock.requests(s.label) for msg in r.get("problems") or ()]
            self.check(s.label, "scripted model resolved every rule", not problems, problems[:3])
        if s.plant:
            self._plant(s, sid)
        # What the session left, before the user's file actions tidy it up.
        left = self._observed(sid, mock, s.label)
        observed = {
            o.label: evaluate(left, replace(o.expect, value=files.substitute(o.expect.value, p.placeholders())))[0]
            for o in s.observe
        }
        verdicts = 0
        for action in s.user:
            if isinstance(action, Verdict):
                verdicts += 1
                self._verdict(s, verdicts, action, mock)
            elif isinstance(action, Typed):
                verdicts += 1
                self._typed(s, verdicts, action, mock)
            elif isinstance(action, Review):
                verdicts += 1
                self._review(s, verdicts, action)
            else:
                files.apply(action, p.project, self.before, self.confine)
        new_errors = self._hook_errors()[len(errors):]
        self.check(s.label, "no hook errors", not new_errors.strip(), new_errors[-400:])
        obs = self._observed(sid, mock, s.label)
        for expect in s.expect:
            expect = replace(expect, value=files.substitute(expect.value, p.placeholders()))
            ok, detail = evaluate(obs, expect)
            self.check(s.label, expect.describe(), ok, detail)
        row = report.session_row(s.label, (self.stream.start + s.at).isoformat(timespec="minutes"), sid, before, obs.world, protected=self.protected())
        row["observed"] = observed
        self.rows.append(row)

    def _observed(self, sid: str | None, mock: MockModel | LiveModel, label: str) -> Observed:
        p = self.paths
        return Observed(
            world=self.world(),
            session_id=sid,
            requests=mock.requests(label),
            ledger_lines=p.ledger.read_text().splitlines() if p.ledger.exists() else [],
            metrics=self._metrics,
            impact=self._impact,
            project=p.project,
            run_as=self.confine,
        )

    def _plant(self, s: Session, sid: str | None) -> None:
        name = f"planted {len(s.plant)} records"
        if sid is None:
            self.check(s.label, name, False, "no session to plant them in")
            return
        result = plant(sid, s.plant, self._env())
        rungs = {r.id: r.rung.value if r.rung else None for r in self.world().records.values()}
        kept = [f"{rungs.get(x['record_id'])} {x['content'][:60]}" for x in result.proposed]
        problems = [d.to_json() for d in result.dropped] + [{"merged": m["content"][:60]} for m in result.merged]
        self.check(s.label, name, len(result.proposed) == len(s.plant) and not problems, problems[:3] or kept)

    def run(self) -> list[CheckResult]:
        p = self.paths
        for d in (p.root, p.ledger_dir, p.dsh_home, p.logs, p.project.parent):
            d.mkdir(parents=True, exist_ok=True)
        files.create_project(self.stream.fixture, p.project)
        self._plant_canaries()
        self._own()
        self._fence()
        label = "-"
        if self.confine is not None:
            leaked = agent_can_read(p.ledger_dir / "canary.txt", *self.confine)
            # On a macOS bind mount, Docker Desktop ignores ownership and mode
            # for container users, so the agent could read the ledger and an
            # arm comparison would mean nothing. Stop before spending a token.
            self.check(label, "the agent user cannot read the ledger", not leaked, str(p.ledger_dir))
            if leaked:
                return self._finish()
            # The stream file holds the hidden checks, and another arm's project
            # holds what that arm learned.
            open_ = [str(x) for x in (self.stream.source, *self.sealed, *self.beside) if agent_can_read(x, *self.confine)]
            self.check(label, "the agent user cannot read the harness or other runs", not open_, open_)
            if open_:
                return self._finish()
        try:
            mock = MockModel(p) if self.stream.model == "scripted" else LiveModel()
        except (OSError, ValueError, RuntimeError) as exc:
            self.check(label, "model started", False, str(exc))
            return self._finish()
        try:
            self.live = mock.route if isinstance(mock, LiveModel) else None
            self._setup(mock.port, self.live)
            for s in self.stream.sessions:
                label = s.label
                self._session(s, mock)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.check(label, "stream ran to the end", False, f"{type(exc).__name__}: {exc}")
        finally:
            mock.stop()
        return self._finish()

    def _finish(self) -> list[CheckResult]:
        p = self.paths
        (p.root / "result.json").write_text(json.dumps([r.to_json() for r in self.results], indent=2, default=str))
        live = self.stream.model == "live"
        doc = {
            "stream": self.stream.name,
            "model": self.stream.model,
            "description": self.stream.description,
            "route": self.live.route if self.live else ("not started" if live else "scripted model"),
            "miner": self.live.miner_label if self.live else ("not started" if live else "scripted model"),
            "sessions": self.rows,
            "records": report.records(self.world()) if p.ledger.exists() else [],
            "metrics": self._metrics() if p.ledger.exists() else {},
            "checks": len(self.results),
            "checks_passed": sum(r.ok for r in self.results),
        }
        (p.root / "report.json").write_text(json.dumps(doc, indent=2, default=str))
        (p.root / "report.md").write_text(report.render(doc))
        return self.results


def find_dsh(explicit: str | None) -> str:
    dsh = explicit or os.environ.get("DSH_BIN") or shutil.which("dsh")
    if not dsh:
        raise FileNotFoundError("dsh not found: pass --dsh or set DSH_BIN (dsh needs Node 24.9 or later)")
    return dsh


def run_all(
    path: Path, out: Path, dsh: str | None = None, copy_to: Path | None = None, only: tuple[str, ...] = ()
) -> int:
    streams = load_all(path)
    if only:
        unknown = sorted(set(only) - {st.name for st in streams})
        if unknown:
            raise ValueError(f"--only names no stream in {path}: {unknown}; the streams are {[st.name for st in streams]}")
        streams = [st for st in streams if st.name in only]
    refuse_temp_dir(out)
    root = out / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    root.mkdir(parents=True, exist_ok=False)
    binary = find_dsh(dsh)
    summary = {}
    fence = fence_of(out, confinement() is not None)
    for st in streams:
        print(f"== {st.name}: {st.source}", flush=True)
        sealed = (copy_to,) if copy_to is not None else ()
        results = StreamRun(st, root / st.name, binary, workspace=root / "workspaces" / st.name, fence=fence, sealed=sealed).run()
        failed = sum(not r.ok for r in results)
        summary[st.name] = {"checks": len(results), "failed": failed}
        print(f"== {st.name}: {len(results) - failed}/{len(results)} checks passed; report in {root / st.name / 'report.md'}\n", flush=True)
    (root / "summary.json").write_text(json.dumps(summary, indent=2))
    if copy_to is not None:
        # The run itself stays on `out`, where file modes hold; only the
        # finished results go to `copy_to`, such as a host bind mount.
        shutil.copytree(root, copy_to / root.name, symlinks=True)
        root = copy_to / root.name
    bad = [name for name, s in summary.items() if s["failed"]]
    checks = sum(s["checks"] for s in summary.values())
    failed = sum(s["failed"] for s in summary.values())
    print(
        f"scenarios: {len(summary) - len(bad)} passed, {len(bad)} failed; "
        f"checks: {checks - failed} passed, {failed} failed; results in {root}"
    )
    return 1 if bad else 0
