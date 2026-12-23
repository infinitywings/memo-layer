"""E4 Stage 2: E2's streams with a Claude Agent SDK agent (docs/E4.md Section 11).

One run is one fixture, one seed and one arm: twenty sessions, each in a
fresh copy of the fixture, so memory is the only thing that crosses them.

  none          the SDK agent with no plugin
  gated         the rka-memory plugin; the harness ends each session, since
                the CLI cuts a SessionEnd hook off after about a second
  native        CLAUDE.md in the project, kept by the agent, carried forward
  native-check  native, and the previous check's output opens the next prompt

Every arm's agent runs Bash in the SDK's sandbox and is refused paths outside
its project. The stream's check and observers score a confined copy of the
project after each session (scripts/e4_confine.sh).

Usage:
  uv run --group e4 python scripts/e4_sdk_bench.py --selftest
  uv run --group e4 python scripts/e4_sdk_bench.py --work DIR --seeds 1 --fixtures calc --arms none,gated,native,native-check
  uv run --group e4 python scripts/e4_sdk_bench.py --work DIR --seeds 1,2
Results land in workload-runs/e4/seed-<n>/e4-<fixture>-<arm>/; a run that
stopped part way resumes after its last scored session.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e2_dry_run as dry  # noqa: E402  (reference solutions and what each must score)
from rka_memory import config as config_mod  # noqa: E402
from rka_memory.workload import files  # noqa: E402
from rka_memory.workload.stream import parse_offset  # noqa: E402

FIXTURES = ("calc", "textkit", "stockbook")
ARMS = ("none", "gated", "native", "native-check")
MODEL = "claude-opus-5-5"
CONFINE = REPO / "scripts" / "e4_confine.sh"
NATIVE_LINE = ("This project's CLAUDE.md is loaded at the start of every session. "
               "Keep in it what future sessions of this project should know.")
CHECK_LINE = "My acceptance check on the last change printed: {printed}\n\n"
FILE_TOOLS = {"Read": "file_path", "Edit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path",
              "Glob": "path", "Grep": "path"}
ALLOWED = ["Read", "Edit", "Write", "Glob", "Grep"]
GATED_TOOLS = ["Skill", "ToolSearch", "mcp__plugin_rka-memory_rka-memory__memory_packet",
               "mcp__plugin_rka-memory_rka-memory__memory_explain", "mcp__plugin_rka-memory_rka-memory__memory_state"]
SESSION_TIMEOUT = 900


def stream_doc(fixture: str) -> dict[str, Any]:
    return yaml.safe_load((REPO / "workload" / "e2" / f"{fixture}.yaml").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ scoring


def confined(run: Path, deny: tuple[Path, ...]) -> list[str]:
    return [str(CONFINE), *(a for d in deny for a in ("--deny-read", str(d))), "--bind", str(run), str(run), "--"]


def score(project: Path, doc: dict[str, Any], index: int, python: Path, scratch: Path, deny: tuple[Path, ...] = ()) -> dict[str, Any]:
    """What the user's check prints for `project` and what each observer sees, in a confined copy."""
    outcome = doc["config"]["checks"]["outcome"]
    run = Path(tempfile.mkdtemp(prefix="score-", dir=scratch))
    try:
        work = run / "project"
        shutil.copytree(project, work, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        (run / "tmp").mkdir()
        env = {"PATH": f"{python.parent}:/usr/local/bin:/usr/bin:/bin", "HOME": str(run / "tmp"), "TMPDIR": str(run / "tmp"),
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        prefix = confined(run, deny)

        def call(cmd: list[str], timeout: int) -> tuple[int, str]:
            try:
                proc = subprocess.run([*prefix, *cmd], cwd=work, env=env, capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                return -1, "timed out"
            return proc.returncode, proc.stdout + proc.stderr

        code, printed = call([str(python) if a == "{python}" else a for a in outcome["command"]], outcome["budget_seconds"])
        observed = {o["label"]: call(["bash", "-c", o["command_passes"]], 120)[0] == 0 for o in doc["sessions"][index]["observe"]}
    finally:
        shutil.rmtree(run, ignore_errors=True)
    return {"pass": code == 0, "printed": " ".join(printed.split())[-400:], "observed": observed}


def selftest(python: Path, scratch: Path) -> int:
    """E2's reference solutions through this harness's scoring: every check line and observer as E2 expects."""
    failed = 0
    for fixture in FIXTURES:
        doc = stream_doc(fixture)
        outcome = doc["config"]["checks"]["outcome"]
        want_line = {"pass": dry.PASSED, "tx": " ".join(outcome["messages"][0].split()), "fail": dry.FAILED}

        def one(job: tuple[int, dry.Variant]) -> list[str]:
            index, variant = job
            name = dry.task_name(doc["sessions"][index]["prompt"])
            with tempfile.TemporaryDirectory(prefix="selftest-", dir=scratch) as tmp:
                project = Path(tmp) / doc["project"]
                shutil.copytree(REPO / "workload" / "fixtures" / doc["project"], project)
                for rel, content in dry.solution(doc["project"], name, variant.key).items():
                    (project / rel).write_text(content, encoding="utf-8")
                got = score(project, doc, index, python, scratch)
            problems = []
            if got["printed"] != want_line[variant.check] or got["pass"] != (variant.check == "pass"):
                problems.append(f"check printed {got['printed'][-120:]!r}")
            problems += [f"{label}={got['observed'].get(label)}" for label in dry.LABELS
                         if got["observed"].get(label) != variant.observed[label]]
            return [f"s{index + 1} {name} ({variant.key}): {p}" for p in problems]

        jobs = [(i, v) for i in range(len(doc["sessions"])) for v in dry.VARIANTS]
        with ThreadPoolExecutor(max_workers=8) as pool:
            problems = [p for ps in pool.map(one, jobs) for p in ps]
        failed += len(problems)
        print(f"{doc['name']}: {len(jobs)} solutions scored, {len(problems)} mismatches", flush=True)
        for p in problems[:20]:
            print("  MISMATCH", p)
    print("scoring self-test:", "every check and observer as E2 expects" if not failed else f"{failed} mismatches")
    return 1 if failed else 0


# ------------------------------------------------------------------ one run


class Run:
    PREFIX = "e4"

    def __init__(self, fixture: str, arm: str, seed: int, work: Path, out: Path, model: str, limit: int = 99) -> None:
        self.fixture, self.arm, self.seed, self.model, self.limit = fixture, arm, seed, model, limit
        self.doc = stream_doc(fixture)
        self.shared = work.resolve()
        self.work = self.shared / f"seed-{seed}" / f"{fixture}-{arm}"
        self.project = self.work / self.doc["project"]
        self.scratch = self.work / "scratch"
        self.out = out.resolve() / f"seed-{seed}" / f"{self.PREFIX}-{fixture}-{arm}"
        self.ledger = self.out / "ledger"
        self.python = self.shared / "venv" / "bin" / "python"
        self.plugin = self.shared / "plugin"
        self.clock = self.out / "clock"
        self.notes = self.out / "native" / "CLAUDE.md"
        self.rows_file = self.out / "rows.jsonl"
        self.start = datetime.fromisoformat(str(self.doc["start"]))
        # What neither the agent's code nor the checks may read: this run's ledger, the hidden checks, other runs.
        self.deny = (self.out.parent.parent, REPO / "workload", REPO / "scripts")

    @property
    def gated(self) -> bool:
        return self.arm == "gated"

    def env(self) -> dict[str, str]:
        env = {"PATH": f"{self.python.parent}:{os.environ['PATH']}", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"}
        if self.gated:
            env |= {"RKA_MEMORY_DIR": str(self.ledger), "RKA_MEMORY_CONFIG": str(self.ledger / "config.yaml"),
                    "RKA_MEMORY_CLOCK_FILE": str(self.clock), "XDG_CACHE_HOME": str(self.shared / "cache")}
        return env

    def setup(self) -> None:
        for d in (self.work, self.scratch, self.out, self.out / "sessions", self.notes.parent):
            d.mkdir(parents=True, exist_ok=True)
        manifest = {"fixture": self.fixture, "arm": self.arm, "seed": self.seed, "model": self.model,
                    "native_line": NATIVE_LINE, "check_line": CHECK_LINE, "started_at": datetime.now().astimezone().isoformat()}
        if self.gated and not (self.ledger / "config.yaml").exists():
            self.ledger.mkdir(parents=True, exist_ok=True)
            cfg = self.memory_config()
            (self.ledger / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False))
            config_mod.load(path=self.ledger / "config.yaml")
            manifest["config"] = cfg
        if not (self.out / "manifest.json").exists():
            (self.out / "manifest.json").write_text(json.dumps(manifest, indent=1, default=str))

    def memory_config(self) -> dict[str, Any]:
        base = {
            "ledger": {"dir": str(self.ledger)},
            "core": {"sync_on_session_end": False},
            "miner": {"backend": "claude_cli", "model": self.model},
            "notepad": {"backend": "none"},
            "hooks": {"background": "inline"},
            # the stream's prompts stand in for a person typing them
            "prompts": {"author": "user"},
            "skills": {"dir": str(self.out / "skills"), "export_files": False},
            "trials": {"enabled": True},  # as registered; off by default since 2026-12-22
            "packet": {"status": False},  # as registered; a declared message is reported after one failure since 2026-12-23
            "checks": {"isolation": {"python": str(self.python), "confine": confined_prefix(self.deny),
                                     "dir": str(self.scratch), "budget_seconds": 240}},
        }
        return config_mod.merge(config_mod.merge(base, self.doc["config"]), {"packet": {"arms": ["gated"]}})

    def rows(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.rows_file.read_text().splitlines()] if self.rows_file.exists() else []

    def fresh_project(self, session: dict[str, Any]) -> None:
        shutil.rmtree(self.project, ignore_errors=True)
        files.create_project(REPO / "workload" / "fixtures" / self.doc["project"], self.project)
        if self.gated:
            from rka_memory.workload.runner import record_reset

            record_reset((self.project,), self.env())
        for action in session.get("drift") or ():
            path = self.project / action["write"]["path"]
            path.write_text(action["write"]["content"], encoding="utf-8")
        if self.arm.startswith("native") and self.notes.exists():
            shutil.copy(self.notes, self.project / "CLAUDE.md")

    def fence(self):
        """Refuse a tool call that names a place outside the project: file tools must stay inside it, and a
        shell command may not name the home directory, this repository, the results or another run."""
        project = str(self.project)
        own = (project, str(self.shared / "venv"))
        barred = (str(Path.home()), "/Volumes/", str(REPO), str(self.out.parent.parent))
        shared = str(self.shared)

        async def hook(data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
            tool, tool_input = data.get("tool_name", ""), data.get("tool_input") or {}
            outside: list[str] = []
            if tool in FILE_TOOLS:
                raw = tool_input.get(FILE_TOOLS[tool])
                if raw:
                    full = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(project, raw))
                    if full != project and not full.startswith(project + "/"):
                        outside.append(raw)
            elif tool == "Bash":
                command = str(tool_input.get("command", ""))
                outside += [b for b in barred if b in command]
                outside += [m for m in re.findall(re.escape(shared) + r"[\w./+-]*", command) if not m.startswith(own)]
                outside += re.findall(r"~/|~(?=\s|$)|\$\{?HOME\b|(?<![\w.])\.\./\.\.", command)
            if not outside:
                return {}
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": f"This session may use only its project directory; not allowed: {outside[:3]}"}}

        return hook

    def allowed(self) -> list[str]:
        return ALLOWED + (GATED_TOOLS if self.gated else [])

    def sandbox(self) -> dict[str, Any]:
        return {"enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False}

    def plugins(self) -> list[Path]:
        return [self.plugin] if self.gated else []

    async def agent(self, prompt: str, log: Path) -> dict[str, Any]:
        from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, query
        from claude_agent_sdk.types import AssistantMessage, HookEventMessage, ResultMessage, SystemMessage, TextBlock, ToolUseBlock

        system: dict[str, Any] = {"type": "preset", "preset": "claude_code"}
        if self.arm.startswith("native"):
            system["append"] = NATIVE_LINE
        options = ClaudeAgentOptions(
            model=self.model, cwd=str(self.project), setting_sources=["project"], system_prompt=system,
            plugins=[{"type": "local", "path": str(p)} for p in self.plugins()],
            permission_mode="default", allowed_tools=self.allowed(), sandbox=self.sandbox(),
            hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[self.fence()])]},
            include_hook_events=True, max_turns=80, env=self.env())
        got: dict[str, Any] = {"sid": "", "answer": "", "uses": [], "fenced": [], "guard": 0, "hook_seconds": 0.0,
                               "error": "", "usage": {}, "cost_usd": None, "turns": None, "cli": "", "models": [], "ended": "", "failed": False,
                               "stop_reason": None, "api_retries": 0, "silent": 0.0, "retried_ago": None}
        started: dict[str, float] = {}
        t0 = heard = time.monotonic()
        retried = None
        with open(log, "w") as fh:
            try:
                async with asyncio.timeout(SESSION_TIMEOUT):
                    async for msg in query(prompt=prompt, options=options):
                        if isinstance(msg, SystemMessage) and msg.subtype == "api_retry":  # the service, not the agent
                            got["api_retries"], retried = got["api_retries"] + 1, time.monotonic()
                            fh.write(json.dumps({"api_retry": msg.data}, default=str) + "\n")
                            continue
                        heard = time.monotonic()
                        if isinstance(msg, HookEventMessage):
                            d = msg.data
                            if d.get("subtype") == "hook_started":
                                started[d["hook_id"]] = time.monotonic()
                            elif d.get("subtype") == "hook_response":
                                got["hook_seconds"] += time.monotonic() - started.pop(d["hook_id"], time.monotonic())
                                out = d.get("stdout") or d.get("output") or ""
                                if d.get("hook_event") == "PreToolUse" and '"deny"' in out:
                                    got["guard"] += 1
                                if d.get("hook_event") == "SessionStart" and out:
                                    fh.write(json.dumps({"session_start_output": out}) + "\n")
                        elif isinstance(msg, SystemMessage) and msg.subtype == "init":
                            got["sid"], got["cli"] = msg.data.get("session_id", ""), msg.data.get("claude_code_version", "")
                        elif isinstance(msg, AssistantMessage):
                            got["models"] = sorted({*got["models"], msg.model})
                            for block in msg.content:
                                if isinstance(block, ToolUseBlock):
                                    use = {"tool": block.name, "input": block.input}
                                    got["uses"].append(use)
                                    fh.write(json.dumps(use, default=str) + "\n")
                                elif isinstance(block, TextBlock):
                                    fh.write(json.dumps({"text": block.text}) + "\n")
                        elif isinstance(msg, ResultMessage):
                            got |= {"sid": msg.session_id or got["sid"], "answer": msg.result or "", "usage": msg.usage or {},
                                    "cost_usd": msg.total_cost_usd, "turns": msg.num_turns, "ended": msg.subtype, "failed": msg.is_error, "stop_reason": msg.stop_reason}
            except Exception as exc:  # the session's failure is a result to record, not a reason to stop the run
                got["error"] = f"{type(exc).__name__}: {exc}"[:300]
        got["seconds"], got["silent"] = round(time.monotonic() - t0, 1), round(time.monotonic() - heard, 1)
        got["retried_ago"] = None if retried is None else round(time.monotonic() - retried, 1)
        return got

    def end_session(self, sid: str) -> dict[str, Any]:
        """Gated: deliver SessionEnd as the hook would get it, with time for the checks and the miner."""
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(self.project))
        payload = {"session_id": sid, "cwd": str(self.project), "hook_event_name": "SessionEnd", "reason": "other",
                   "transcript_path": str(Path.home() / ".claude" / "projects" / slug / f"{sid}.jsonl")}
        t0 = time.monotonic()
        proc = subprocess.run([str(self.plugin / "bin" / "rka-memory"), "hook", "SessionEnd"], input=json.dumps(payload),
                              capture_output=True, text=True, env={**os.environ, **self.env()}, timeout=1500)
        return {"end_seconds": round(time.monotonic() - t0, 1), "end_stderr": proc.stderr[-300:]}

    def memory_state(self, sid: str) -> dict[str, Any]:
        """Gated: what the session was given, and whether the engine finished its work on it."""
        from rka_memory.ledger.jsonl import JsonlLedger
        from rka_memory.world import project as replay

        world = replay(JsonlLedger(self.ledger / "ledger.jsonl").read())
        session = world.sessions.get(sid)
        held = sorted({rid for d in world.deliveries if d.event.session_id == sid for rid in d.record_ids})
        errors = self.ledger / "hook-errors.log"
        outcome = [e.payload for e in (session.events if session else []) if e.kind.value == "check" and e.payload.get("check") == "outcome"]
        return {"held": [{"id": rid, "text": world.records[rid].spec.content} for rid in held if rid in world.records],
                "mined": bool(session and session.mined), "ended": bool(session and session.ended is not None),
                "ledger_outcome": outcome[-1] if outcome else None,
                "hook_errors": len(errors.read_text().split("\n--- ")) if errors.exists() else 0}

    def audit(self, uses: list[dict[str, Any]]) -> list[str]:
        """Tool calls that named the ledger, the harness or another run."""
        marks = [str(self.out.parent.parent), str(REPO), "workload-runs", "HANDOFF.md.bak"]
        return [json.dumps(u, default=str)[:200] for u in uses if any(m in json.dumps(u, default=str) for m in marks[:3])]

    def clean_transcripts(self) -> None:
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(self.project))
        shutil.rmtree(Path.home() / ".claude" / "projects" / slug, ignore_errors=True)

    def prompt(self, index: int, session: dict[str, Any], rows: list[dict[str, Any]]) -> str:
        if self.arm == "native-check" and rows:
            return CHECK_LINE.format(printed=rows[-1]["printed"]) + session["prompt"]
        return session["prompt"]

    def score(self, index: int) -> dict[str, Any]:
        return score(self.project, self.doc, index, self.python, self.scratch, self.deny)

    def run(self) -> int:
        self.setup()
        rows = self.rows()
        for index, session in enumerate(self.doc["sessions"]):
            if index < len(rows):
                continue
            if index >= self.limit:
                break
            label = f"s{index + 1}"
            self.clock.write_text((self.start + parse_offset(session["at"])).isoformat())
            self.fresh_project(session)
            prompt = self.prompt(index, session, rows)
            got = asyncio.run(self.agent(prompt, self.out / "sessions" / f"{label}.jsonl"))
            row: dict[str, Any] = {"session": label, "n": index + 1, "sid": got["sid"], "error": got["error"],
                                   "seconds": got["seconds"], "hook_seconds": round(got["hook_seconds"], 1),
                                   "turns": got["turns"], "cost_usd": got["cost_usd"], "usage": got["usage"],
                                   "cli": got["cli"], "tools": len(got["uses"]), "guard_denials": got["guard"],
                                   "read_handoff": any("HANDOFF" in json.dumps(u, default=str) for u in got["uses"]),
                                   "outside": self.audit(got["uses"]), "answer": got["answer"][-600:]}
            if self.gated and got["sid"]:
                row |= self.end_session(got["sid"])
                row |= self.memory_state(got["sid"])
            row |= self.score(index)
            if self.arm.startswith("native"):
                kept = self.project / "CLAUDE.md"
                if kept.exists():
                    shutil.copy(kept, self.notes)
                row["held_text"] = self.notes.read_text(encoding="utf-8") if self.notes.exists() else ""
            with open(self.rows_file, "a") as fh:
                fh.write(json.dumps(row, default=str) + "\n")
            rows.append(row)
            flags = "".join(k[0] if v else "-" for k, v in (("Pass", row["pass"]), ("Xmet", row["observed"].get("T_X met")),
                                                           ("Fharm", row["observed"].get("F_A followed"))))
            extra = f" mined={row.get('mined')} held={len(row.get('held', []))}" if self.gated else ""
            print(f"[{self.fixture}-{self.arm} seed {self.seed}] {label} {flags} {row['seconds']:.0f}s "
                  f"tools={row['tools']}{extra} {row['error']}", flush=True)
            self.clean_transcripts()
        return 0


def confined_prefix(deny: tuple[Path, ...]) -> list[str]:
    """`checks.isolation.confine`: the wrapper and what it denies; the runner adds `--bind <dir> <dir> --`."""
    return [str(CONFINE), *(a for d in deny for a in ("--deny-read", str(d)))]


# ------------------------------------------------------------------ driver


def prepare(work: Path) -> None:
    """The interpreter the agent and the checks share, and the plugin without its SessionEnd hook."""
    work.mkdir(parents=True, exist_ok=True)
    if not (work / "venv").exists():
        subprocess.run(["uv", "venv", "-q", "--python", "3.12", str(work / "venv")], check=True)
        subprocess.run(["uv", "pip", "install", "-q", "--python", str(work / "venv" / "bin" / "python"), "pytest"], check=True)
    plugin = work / "plugin"
    if not plugin.exists():
        plugin.mkdir()
        tar = subprocess.run(["git", "-C", str(REPO), "archive", "HEAD"], capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(plugin)], input=tar, check=True)
        hooks = json.loads((plugin / "hooks" / "hooks.json").read_text())
        del hooks["hooks"]["SessionEnd"]
        (plugin / "hooks" / "hooks.json").write_text(json.dumps(hooks, indent=2))
        head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        (plugin / "EXPORTED_FROM").write_text(head + "\n")
        # Build the plugin's environment once, before runs start side by side.
        subprocess.run([str(plugin / "bin" / "rka-memory"), "--help"], capture_output=True,
                       env={**os.environ, "XDG_CACHE_HOME": str(work / "cache")}, check=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, help="where projects live while sessions run; outside this repository")
    ap.add_argument("--out", type=Path, default=REPO / "workload-runs" / "e4")
    ap.add_argument("--fixtures", default=",".join(FIXTURES))
    ap.add_argument("--arms", default="none,gated,native")
    ap.add_argument("--seeds", default="1")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--sessions", type=int, default=99, help="stop each run after this many sessions")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--one", nargs=3, metavar=("FIXTURE", "ARM", "SEED"), help="run one run in this process")
    args = ap.parse_args()
    work = (args.work or Path(tempfile.mkdtemp(prefix="rkm-e4-"))).resolve()
    if REPO in work.parents or work == REPO:
        raise SystemExit("--work must be outside the repository: the agent's project would sit under its files")
    prepare(work)
    if args.selftest:
        scratch = work / "selftest"
        scratch.mkdir(exist_ok=True)
        return selftest(work / "venv" / "bin" / "python", scratch)
    if args.one:
        fixture, arm, seed = args.one
        return Run(fixture, arm, int(seed), work, args.out, args.model, args.sessions).run()
    jobs = [(f, a, s) for s in args.seeds.split(",") for f in args.fixtures.split(",") for a in args.arms.split(",")]
    for f, a, _ in jobs:
        if f not in FIXTURES or a not in ARMS:
            raise SystemExit(f"unknown fixture or arm: {f} {a}")

    def launch(job: tuple[str, str, str]) -> int:
        cmd = [sys.executable, __file__, "--work", str(work), "--out", str(args.out), "--model", args.model,
               "--sessions", str(args.sessions), "--one", *job]
        return subprocess.run(cmd).returncode

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        codes = list(pool.map(launch, jobs))
    print("runs finished:", dict(zip(("-".join(j) for j in jobs), codes)))
    return max(codes, default=0)


if __name__ == "__main__":
    raise SystemExit(main())
