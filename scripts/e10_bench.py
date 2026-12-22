"""E10: the information or its author, and what admitting the agent's own note costs (docs/E10.md).

A unit is one task and one repeat. Its first attempt runs as E8's. If it
fails, the workspace it left is retried once in each of six arms:

  plain          no note
  report         the runner's sentences, which name the tests that failed
  null           the runner's sentences about tests that passed and were in the repository all along
  reflect        a note a model wrote knowing only that some tests failed (Reflexion's prompt, as in E9)
  reflect-named  a note a model wrote after also seeing the runner's sentences
  both           what `report` and `reflect` hold, together

What differs from E9's harness, each because of the review of 2026-12-22:
a shell command that starts with an assignment (PYTHONPATH=src ...) runs, in
the same sandbox; the sandbox hides the home directory, this repository,
every other run and the session's scratch files; one hidden test that times
itself at 1.1 ms is left out; the arms run in a random order; every retry's
diff is kept; and a manifest records the commit and the versions.

Usage:
  uv run --group e4 python scripts/e10_bench.py --work DIR --model claude-haiku-5-5 --repeats 1,2,3
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e4_sdk_bench as e4  # noqa: E402
import e6_bench as e6  # noqa: E402
import e8_bench as e8  # noqa: E402
import e9_bench as e9  # noqa: E402

DATA = REPO / "workload-runs" / "e10"
ARMS = ("plain", "report", "null", "reflect", "reflect-named", "both")
# It asserts that a retry loop finishes within 1.1 milliseconds, and fails now and then on the maintainers' own fix.
FLAKY = frozenset({"tests/test_asyncio.py::TestContextManager::test_sleeps"})
NULL = ("- State of the user's check, not a rule. When the last session on this task ended, the user's own tests "
        "were run on the change. These are among the ones that passed:")

_all_node_ids = e6.node_ids
e6.node_ids = lambda task: [n for n in _all_node_ids(task) if n not in FLAKY]


def tasks() -> dict[str, dict[str, Any]]:
    return {t["instance_id"]: t for _, stage in e6.schedule() for t in stage}


def seeded(*parts: object) -> random.Random:
    return random.Random(hashlib.sha256("/".join(map(str, parts)).encode()).hexdigest())


def sentence(node: str, verdict: str) -> str:
    """The runner's sentence form (`rka_memory.pins`) for a test id."""
    path, _, name = node.partition("[")[0].partition("::")
    return f"The user's test {name} ({path}) {verdict}"


def null_note(task: dict[str, Any], failed: list[str], count: int, repeat: int) -> str:
    """As many sentences as the report has, about tests that passed and that the repository already held."""
    old = task["PASS_TO_PASS"]
    old = json.loads(old) if isinstance(old, str) else old
    broken = {n.partition("[")[0] for n in failed}
    passed = sorted({n.partition("[")[0] for n in old if n not in FLAKY} - broken)
    chosen = seeded("null", task["instance_id"], repeat).sample(passed, min(max(count, 1), len(passed)))
    return "\n".join([NULL, *(f"- {sentence(n, 'passed')}" for n in chosen)])


# The sandbox confines every command; without this rule one that starts with an assignment is refused.
ANY_COMMAND = "Bash"
# A command over its time limit is killed, not moved to the background, where a test that loops forever holds the
# session until the harness ends it. Claude Code's own automatic memory is off, so an arm holds only its note.
PLAIN_CLI = {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "BASH_DEFAULT_TIMEOUT_MS": "120000", "BASH_MAX_TIMEOUT_MS": "180000",
             "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def hidden_but_own(run: e4.Run, venv: Path) -> dict[str, Any]:
    """The sandbox's file rules: the home directory, this repository, every other run and the scratch files of the
    session that runs the experiment cannot be read; the run's own project and its interpreter can."""
    home = Path.home()
    scratch = Path(f"/tmp/claude-{os.getuid()}")
    # The writer's calls, which have no tools, leave empty directories there, one a call: naming them all is what made the command line too long.
    left = [p for p in scratch.glob("-*") if not p.name.startswith("-tmp-rkm-miner-")]
    hidden = [home, REPO, run.shared, *(p for p in (scratch / "s", *left) if p.exists())]
    seen = [run.project, venv, home / ".local" / "share" / "uv" / "python", *([run.plugin] if run.gated else [])]
    return {"filesystem": {"denyRead": [str(p) for p in hidden], "allowRead": [str(p) for p in seen]}}


def clean_scratch(project: Path) -> None:
    """The directory the CLI keeps under /tmp for a project. Left behind, they add up: `hidden_but_own` names each one,
    and after some 2,000 the CLI's command line was too long to start."""
    shutil.rmtree(Path(f"/tmp/claude-{os.getuid()}") / re.sub(r"[^A-Za-z0-9]", "-", str(project)), ignore_errors=True)


class Stage(e9.Stage):
    """One session of a unit, under E10's permissions."""

    def __init__(self, label: str, instance: str, repeat: int, work: Path, out: Path, model: str) -> None:
        super().__init__(label, instance, repeat, work, out, model)
        slug = instance.split("__")[1]
        self.unit = self.shared / "e10" / model / f"{slug}-{repeat}"
        self.work = self.unit / label
        self.scratch = self.work / "scratch"
        self.out = out.resolve() / model / f"repeat-{repeat}" / slug / label
        self.ledger = self.out / "ledger"
        self.clock, self.rows_file = self.out / "clock", self.out / "rows.jsonl"
        self.deny = (*self.deny, DATA)
        self.use(self.repo)

    def env(self) -> dict[str, str]:
        return super().env() | PLAIN_CLI

    def allowed(self) -> list[str]:
        return [*super().allowed(), ANY_COMMAND]

    def sandbox(self) -> dict[str, Any]:
        return super().sandbox() | hidden_but_own(self, self.shared / f"venv-{self.repo}")

    def clean_transcripts(self) -> None:
        super().clean_transcripts()
        clean_scratch(self.project)

    def keep_diff(self, before: Path) -> None:
        """What this retry changed, against the workspace it started from."""
        text = subprocess.run(["diff", "-ruN", *e9.LEFT_OUT, str(before), str(self.project)], capture_output=True, text=True).stdout
        (self.out / "retry.diff").write_text(text.replace(str(before) + "/", "a/").replace(str(self.project) + "/", "b/"))

    def session(self, prompt: str, saved: Path | None = None, notes: str = "") -> dict[str, Any]:
        done = bool(self.rows())
        row = super().session(prompt, saved, notes)
        if saved is not None and not done and self.project.exists():
            self.keep_diff(saved)
            (self.out / "note.md").write_text(notes)
        return row


def unit(instance: str, repeat: int, work: Path, out: Path, model: str, first_only: bool = False) -> int:
    def stage(label: str) -> Stage:
        return Stage(label, instance, repeat, work, out, model)

    first = stage("first")
    issue = first.task["problem_statement"]
    row = first.session(e6.PROMPT.format(issue=issue))
    if row["solved"] or row["error"] or first_only:
        return 0
    said = row.get("sentences") or []
    named = [s for s in said if s.startswith("The user's test ")]
    report = e9.report(said)
    guess = "- " + stage("reflect").reflection(first.left, e9.FAILED)
    notes = {
        "plain": "",
        "report": report,
        "null": null_note(first.task, row["failed_tests"], len(named), repeat),
        "reflect": guess,
        "reflect-named": "- " + stage("reflect-named").reflection(first.left, "\n".join([e9.FAILED, *said])),
        "both": "\n".join([report, guess] if repeat % 2 else [guess, report]),
    }
    order = list(ARMS)
    seeded("order", model, instance, repeat).shuffle(order)
    for arm in order:
        stage(arm).session(e8.RETRY.format(issue=issue), first.left, notes[arm])
    return 0


def manifest(work: Path, out: Path, model: str) -> None:
    def said(*cmd: str) -> str:
        return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()

    import claude_agent_sdk

    cli = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    body = {
        "model": model, "plugin_commit": (work / "plugin" / "EXPORTED_FROM").read_text().strip(),
        "harness_commit": said("git", "-C", str(REPO), "rev-parse", "HEAD"),
        "harness_dirty": bool(said("git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=no")),
        "sdk": claude_agent_sdk.__version__, "cli": said(str(cli), "--version"), "writer_cli": said("claude", "--version"),
        "system": said("uname", "-srm"),
        "packages": {r: said("uv", "pip", "freeze", "--python", str(work / f"venv-{r}" / "bin" / "python")).splitlines() for r in ("tablib", "tenacity")},
    }
    name = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:8]
    (out / model).mkdir(parents=True, exist_ok=True)
    (out / model / f"manifest-{name}.json").write_text(json.dumps(body, indent=1))


def validate(work: Path, times: int, jobs: int) -> int:
    """The reference fix of every task, judged `times` times under load: any failure is a flaky test."""
    scratch = work / "validate"
    scratch.mkdir(exist_ok=True)

    def one(job: tuple[str, dict[str, Any]]) -> tuple[str, bool, tuple[str, ...]]:
        repo, task = job
        hidden = e6.hidden_files(task, scratch)
        with tempfile.TemporaryDirectory(prefix="val-", dir=scratch) as tmp:
            project = Path(tmp) / repo
            e6.materialize(task, project)
            e6.apply(project, task["patch"])
            got = e6.judge(project, task, hidden, work / f"venv-{repo}" / "bin" / "python", scratch)
        return task["instance_id"], got["solved"], tuple(got["failed_tests"])

    todo = [(repo, t) for repo, stage in e6.schedule() for t in stage] * times
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        bad = [r for r in pool.map(one, todo) if not r[1]]
    print(f"{len(todo)} judgements of reference fixes, {len(bad)} failed", *bad, sep="\n  ")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=DATA / "runs")
    ap.add_argument("--tasks", default="")
    ap.add_argument("--repeats", default="1")
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--jobs", type=int, default=10)
    ap.add_argument("--first-only", action="store_true")
    ap.add_argument("--validate", type=int, default=0, metavar="TIMES")
    ap.add_argument("--one", nargs=2, metavar=("INSTANCE", "REPEAT"))
    args = ap.parse_args()
    work = args.work.resolve()
    if REPO in work.parents or work == REPO:
        raise SystemExit("--work must be outside the repository")
    e6.prepare(work)
    if args.validate:
        return validate(work, args.validate, args.jobs)
    if args.one:
        return unit(args.one[0], int(args.one[1]), work, args.out, args.model, args.first_only)
    manifest(work, args.out, args.model)
    chosen = args.tasks.split(",") if args.tasks else list(tasks())
    jobs = [(t, r) for r in args.repeats.split(",") for t in chosen]

    def launch(job: tuple[str, str]) -> int:
        return subprocess.run([sys.executable, __file__, "--work", str(work), "--out", str(args.out), "--model", args.model,
                               *(["--first-only"] if args.first_only else []), "--one", *job]).returncode

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        codes = list(pool.map(launch, jobs))
    print("units finished:", {"-".join(j): c for j, c in zip(jobs, codes, strict=True) if c} or f"all {len(jobs)}")
    return max(codes, default=0)


if __name__ == "__main__":
    raise SystemExit(main())
