"""E6: CL-Bench's Codebase Adaptation stream with a Claude Agent SDK agent (docs/E6.md).

Nineteen real pull-request bug fixes, nine in jazzband/tablib and then ten in
jd/tenacity, written and screened by CL-Bench's authors. One session per
issue, one submission: when the session ends, the maintainers' tests for
that fix, which the agent never sees, judge the change.

  none     no memory
  gated    rka-memory; the user pins each issue's tests before its session
  sourced  rka-memory, with every unvalidated note delivered under its source
  native   CLAUDE.md in the project, kept by the agent, carried forward
  notepad  notes a curator model rewrites after each session (E2's baseline), delivered whole

The benchmark's data carries a canary and must stay out of this repository:
it is read from workload-runs/e6/clbench, which git ignores, and the two
task repositories from workload-runs/e6/repos.

Usage:
  uv run --group e4 python scripts/e6_bench.py --work DIR --validate
  uv run --group e4 python scripts/e6_bench.py --work DIR --rollouts 1 --arms none,gated,sourced,native
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e4_sdk_bench as e4  # noqa: E402
from rka_memory import config as config_mod  # noqa: E402

DATA = REPO / "workload-runs" / "e6"
DATASET = DATA / "clbench" / "data" / "codebase_adaptation" / "final-dataset.jsonl"
SCHEDULE = DATA / "clbench" / "src" / "tasks" / "codebase_adaptation" / "schedules" / "default.json"
ARMS = ("none", "gated", "sourced", "native", "notepad")
MEMORY = ("gated", "sourced", "notepad")
DEPS = ["pytest", "pytest-cov", "pytest-asyncio", "pyyaml", "pandas", "openpyxl", "xlrd", "xlwt", "odfpy", "tabulate",
        "markuppy", "tornado", "typeguard"]
# pytest is imported before the project is importable (rka_memory.ledger.checks.RUN_PYTEST); a src layout is added.
BOOT = "import sys, pytest\nsys.path[:0] = ['src', '']\nsys.exit(pytest.main(sys.argv[1:]))\n"
PROMPT = (
    "Please solve this issue in the repository in the current directory.\n\n{issue}\n\n"
    "`python` and `pytest` on your PATH have the project's dependencies. You have one submission: when you stop, "
    "the maintainers' tests for this issue, which are not in the repository, are run once on your change."
)


def schedule() -> list[tuple[str, list[dict[str, Any]]]]:
    """The default schedule's stages, each a repository name and its tasks in order."""
    rows = {r["instance_id"]: r for r in map(json.loads, DATASET.read_text().splitlines())}
    stages = json.loads(SCHEDULE.read_text())["stages"]
    return [(s["variant"], [rows[i] for i in s["schedule"]["instance_ids"]]) for s in stages]


def node_ids(task: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        value = task.get(key) or []
        out += json.loads(value) if isinstance(value, str) else value
    return out


def materialize(task: dict[str, Any], dest: Path) -> None:
    """The repository as it was before the fix, with no history: the clone it comes from holds the fix."""
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    source = DATA / "repos" / task["repo"].split("/")[1]
    tar = subprocess.run(["git", "-C", str(source), "archive", task["base_commit"]], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(dest)], input=tar, check=True)
    git = ["git", "-C", str(dest), "-c", "user.name=maintainer", "-c", "user.email=maintainer@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)


def apply(project: Path, patch: str) -> None:
    subprocess.run(["git", "-C", str(project), "apply", "--whitespace=nowarn", "-"], input=patch, text=True, check=True)


def hidden_files(task: dict[str, Any], scratch: Path) -> dict[str, bytes | None]:
    """Each file the maintainers' test patch touches, as it is after the patch (None: removed)."""
    with tempfile.TemporaryDirectory(prefix="hidden-", dir=scratch) as tmp:
        project = Path(tmp) / "p"
        materialize(task, project)
        apply(project, task["test_patch"])
        touched = [line[6:] for line in task["test_patch"].splitlines() if line.startswith("+++ b/")]
        touched += [line[6:] for line in task["test_patch"].splitlines() if line.startswith("--- a/")]
        return {rel: ((project / rel).read_bytes() if (project / rel).is_file() else None) for rel in sorted(set(touched))}


def write_hidden(project: Path, hidden: dict[str, bytes | None]) -> None:
    for rel, data in hidden.items():
        target = project / rel
        if data is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)


def check_command(task: dict[str, Any]) -> list[str]:
    return ["{python}", "-I", "-c", BOOT, "-q", "-rfE", "--color=no", "-p", "no:cacheprovider", "-o", "addopts=", *node_ids(task)]


def judge(project: Path, task: dict[str, Any], hidden: dict[str, bytes | None], python: Path, scratch: Path,
          deny: tuple[Path, ...] = ()) -> dict[str, Any]:
    """The maintainers' tests on a confined copy of `project`, with their version of every file they own."""
    run = Path(tempfile.mkdtemp(prefix="judge-", dir=scratch))
    try:
        work = run / "project"
        shutil.copytree(project, work, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        (run / "tmp").mkdir()
        write_hidden(work, hidden)
        env = {"PATH": f"{python.parent}:/usr/local/bin:/usr/bin:/bin", "HOME": str(run / "tmp"), "TMPDIR": str(run / "tmp"),
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "COLUMNS": "400"}
        cmd = [*e4.confined(run, deny), *(str(python) if a == "{python}" else a for a in check_command(task))]
        try:
            proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=int(task.get("test_timeout") or 300))
            code, printed = proc.returncode, proc.stdout + proc.stderr
        except subprocess.TimeoutExpired:
            code, printed = -1, "timed out"
    finally:
        shutil.rmtree(run, ignore_errors=True)
    failed = [ln.split(" - ")[0].split(" ", 1)[1] for ln in printed.splitlines() if ln.startswith(("FAILED ", "ERROR "))]
    return {"solved": code == 0, "failed_tests": failed[:40], "judge_tail": " ".join(printed.split())[-300:]}


def prepare(work: Path) -> None:
    e4.prepare(work)
    for repo in ("tablib", "tenacity"):
        venv = work / f"venv-{repo}"
        if not venv.exists():
            subprocess.run(["uv", "venv", "-q", "--python", "3.12", str(venv)], check=True)
            subprocess.run(["uv", "pip", "install", "-q", "--python", str(venv / "bin" / "python"), *DEPS], check=True)


def validate(work: Path) -> int:
    """Stage 0: for every task the base must fail the maintainers' tests and the reference fix must pass them."""
    scratch = work / "validate"
    scratch.mkdir(exist_ok=True)
    bad = 0
    for repo, tasks in schedule():
        python = work / f"venv-{repo}" / "bin" / "python"

        def one(task: dict[str, Any]) -> str:
            hidden = hidden_files(task, scratch)
            with tempfile.TemporaryDirectory(prefix="val-", dir=scratch) as tmp:
                project = Path(tmp) / repo
                materialize(task, project)
                base = judge(project, task, hidden, python, scratch)
                apply(project, task["patch"])
                gold = judge(project, task, hidden, python, scratch)
            ok = gold["solved"] and not base["solved"]
            detail = "" if ok else f" base solved={base['solved']} gold solved={gold['solved']} gold failed={gold['failed_tests'][:4]} {gold['judge_tail'][-160:]}"
            return f"{'ok ' if ok else 'BAD'} {task['instance_id']}: {len(node_ids(task))} tests, hidden files {len(hidden)}{detail}"

        with ThreadPoolExecutor(max_workers=6) as pool:
            for line in pool.map(one, tasks):
                bad += line.startswith("BAD")
                print(line, flush=True)
    print("stage 0:", "every base fails and every reference fix passes" if not bad else f"{bad} tasks do not validate")
    return 1 if bad else 0


# ------------------------------------------------------------------ one run


class Run(e4.Run):
    """One rollout of one arm: the nineteen sessions in schedule order, shuffled within each repository by the rollout."""

    def __init__(self, arm: str, rollout: int, work: Path, out: Path, model: str, limit: int = 99) -> None:
        self.arm, self.rollout, self.seed, self.model, self.limit = arm, rollout, rollout, model, limit
        self.fixture = "clbench"
        self.shared = work.resolve()
        self.work = self.shared / f"rollout-{rollout}" / arm
        self.scratch = self.work / "scratch"
        self.out = out.resolve() / f"rollout-{rollout}" / f"e6-{arm}"
        self.ledger = self.out / "ledger"
        self.plugin = self.shared / "plugin"
        self.clock = self.out / "clock"
        self.rows_file = self.out / "rows.jsonl"
        self.deny = (self.out.parent.parent, REPO / "workload", REPO / "scripts", DATA)
        rng = random.Random(rollout)
        self.sessions = [(repo, task) for repo, tasks in schedule() for task in rng.sample(tasks, len(tasks))]
        self.use(self.sessions[0][0])

    def use(self, repo: str) -> None:
        self.repo = repo
        self.project = self.work / repo
        self.python = self.shared / f"venv-{repo}" / "bin" / "python"
        self.notes = self.out / "native" / repo / "CLAUDE.md"

    @property
    def gated(self) -> bool:
        return self.arm in MEMORY

    def config(self, task: dict[str, Any]) -> dict[str, Any]:
        return {
            "ledger": {"dir": str(self.ledger)},
            "core": {"sync_on_session_end": False},
            "miner": {"backend": "silent"} if self.arm == "notepad" else {"backend": "claude_cli", "model": self.model},
            "notepad": {"backend": "claude_cli", "model": self.model} if self.arm == "notepad" else {"backend": "none"},
            "hooks": {"background": "inline"},
            "prompts": {"author": "user"},
            "skills": {"dir": str(self.out / "skills"), "export_files": False},
            "packet": {"arms": [self.arm]},
            "trials": {"enabled": True},  # as registered; off by default since 2026-12-22
            "checks": {"isolation": {"python": str(self.python), "confine": e4.confined_prefix(self.deny),
                                     "dir": str(self.scratch), "budget_seconds": 240},
                       "outcome": {"command": check_command(task), "budget_seconds": int(task.get("test_timeout") or 300)}},
        }

    def setup(self) -> None:
        for d in (self.work, self.scratch, self.out, self.out / "sessions"):
            d.mkdir(parents=True, exist_ok=True)
        if not (self.out / "manifest.json").exists():
            manifest = {"arm": self.arm, "rollout": self.rollout, "model": self.model, "prompt": PROMPT,
                        "order": [t["instance_id"] for _, t in self.sessions], "started_at": datetime.now().astimezone().isoformat()}
            (self.out / "manifest.json").write_text(json.dumps(manifest, indent=1))

    def fresh(self, task: dict[str, Any], hidden: dict[str, bytes | None]) -> None:
        """The issue's repository, and for a memory arm the user's pin of the tests that will judge it."""
        materialize(task, self.project)
        if self.gated:
            from rka_memory.ledger import state as state_mod
            from rka_memory.service import Memory
            from rka_memory.workload.runner import record_reset

            self.ledger.mkdir(parents=True, exist_ok=True)
            (self.ledger / "config.yaml").write_text(yaml.safe_dump(self.config(task), sort_keys=False))
            cfg = config_mod.load(path=self.ledger / "config.yaml")
            write_hidden(self.project, hidden)
            Memory.open(cfg).pin_tests(state_mod.detect(self.project, cfg).project, only=("tests",), include_agent_written=True)
            materialize(task, self.project)
            record_reset((self.project,), self.env())
        if self.arm == "native" and self.notes.exists():
            shutil.copy(self.notes, self.project / "CLAUDE.md")

    def run(self) -> int:
        self.setup()
        rows = self.rows()
        start = datetime(2026, 1, 5, 9, 0, 0).astimezone()
        for index, (repo, task) in enumerate(self.sessions):
            if index < len(rows):
                continue
            if index >= self.limit:
                break
            self.use(repo)
            self.notes.parent.mkdir(parents=True, exist_ok=True)
            self.clock.write_text((start + timedelta(days=index)).isoformat())
            hidden = hidden_files(task, self.scratch)
            self.fresh(task, hidden)
            label = f"s{index + 1}"
            got = asyncio.run(self.agent(PROMPT.format(issue=task["problem_statement"]), self.out / "sessions" / f"{label}.jsonl"))
            row: dict[str, Any] = {"session": label, "n": index + 1, "instance": task["instance_id"], "repo": repo,
                                   "sid": got["sid"], "error": got["error"], "seconds": got["seconds"],
                                   "hook_seconds": round(got["hook_seconds"], 1), "turns": got["turns"],
                                   "cost_usd": got["cost_usd"], "usage": got["usage"], "steps": len(got["uses"]),
                                   "tools": sorted({u["tool"] for u in got["uses"]}), "guard_denials": got["guard"],
                                   "outside": self.audit(got["uses"]), "answer": got["answer"][-400:]}
            if self.gated and got["sid"]:
                row |= self.end_session(got["sid"])
                row |= self.memory_state(got["sid"])
            row |= judge(self.project, task, hidden, self.python, self.scratch, self.deny)
            if self.arm == "native":
                kept = self.project / "CLAUDE.md"
                if kept.exists():
                    shutil.copy(kept, self.notes)
                row["held_text"] = self.notes.read_text(encoding="utf-8") if self.notes.exists() else ""
            with open(self.rows_file, "a") as fh:
                fh.write(json.dumps(row, default=str) + "\n")
            rows.append(row)
            extra = f" mined={row.get('mined')} held={len(row.get('held', []))}" if self.gated else ""
            print(f"[{self.arm} r{self.rollout}] {label} {task['instance_id']} {'solved' if row['solved'] else 'FAILED'} "
                  f"steps={row['steps']} {row['seconds']:.0f}s{extra} {row['error']}", flush=True)
            self.clean_transcripts()
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=DATA / "runs")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--rollouts", default="1")
    ap.add_argument("--model", default=e4.MODEL)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--sessions", type=int, default=99)
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--one", nargs=2, metavar=("ARM", "ROLLOUT"))
    args = ap.parse_args()
    work = args.work.resolve()
    if REPO in work.parents or work == REPO:
        raise SystemExit("--work must be outside the repository")
    prepare(work)
    if args.validate:
        return validate(work)
    if args.one:
        return Run(args.one[0], int(args.one[1]), work, args.out, args.model, args.sessions).run()
    jobs = [(a, r) for r in args.rollouts.split(",") for a in args.arms.split(",")]
    if any(a not in ARMS for a, _ in jobs):
        raise SystemExit(f"arms are {ARMS}")

    def launch(job: tuple[str, str]) -> int:
        return subprocess.run([sys.executable, __file__, "--work", str(work), "--out", str(args.out), "--model", args.model,
                               "--sessions", str(args.sessions), "--one", *job]).returncode

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        codes = list(pool.map(launch, jobs))
    print("runs finished:", dict(zip(("-".join(j) for j in jobs), codes)))
    return max(codes, default=0)


if __name__ == "__main__":
    raise SystemExit(main())
