"""E9: after a hidden failure, who writes the memory (docs/E9.md).

A unit is one task and one repeat. Its first attempt runs as E8's. If it
fails, the workspace it left is retried once in each of four arms: `plain`
(no note), `report` (the runner's failure sentences), `reflect` (a note a
model wrote knowing only that the tests failed) and `reflect-named` (a note
a model wrote after also seeing the sentences). A retry that fails is
retried once more in its own arm, from the workspace it left (`<arm>-2`).

The writer is Reflexion's self-reflection prompt for programming tasks
(Shinn et al., NeurIPS 2023), word for word from
noahshinn/reflexion programming_runs/generators/py_generate.py at commit
49485efc8fa2514dd98edfb8427ed27ad06fb391 (MIT License), without its few-shot
examples. Its message has Reflexion's layout. Where Reflexion puts a function
and its unit test results, the message has the issue with the attempt's diff,
and what the arm may know of the hidden tests.

Usage:
  .venv/bin/python scripts/e9_bench.py --work DIR --repeats 1,2,3,4,5
"""

from __future__ import annotations

import argparse
import json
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

DATA = REPO / "workload-runs" / "e9"
ARMS = ("plain", "report", "reflect", "reflect-named")
REFLEXION = ("You are a Python programming assistant. You will be given a function implementation and a series of unit tests. "
             "Your goal is to write a few sentences to explain why your implementation is wrong as indicated by the tests. "
             "You will need this as a hint when you try again later. Only provide the few sentence description in your answer, "
             "not the implementation.")
FAILED = "The maintainers' tests for this task, which are not in the repository, were run on the change. Some of them failed."
FAILED_AGAIN = "The maintainers' tests for this task, which are not in the repository, were run on the change again. Some of them still fail."
RETRY_AGAIN = e8.RETRY.replace("did not pass", "still does not pass").replace("and some still fail", "again, and some still fail")
DIFF_MAX_CHARS = 24_000
LEFT_OUT = ("-x", ".git", "-x", "__pycache__", "-x", ".pytest_cache", "-x", "htmlcov", "-x", ".coverage", "-x", "coverage.xml",
            "-x", "*.egg-info", "-x", "*.pyc", "-x", ".ruff_cache", "-x", ".mypy_cache")


class Stage(e8.Stage):
    """One session of a unit. A retry that fails leaves its workspace for the retry after it."""

    def __init__(self, label: str, instance: str, repeat: int, work: Path, out: Path, model: str) -> None:
        super().__init__(label, instance, repeat, work, out, model)
        slug = instance.split("__")[1]
        self.unit = self.shared / "e9" / f"{slug}-{repeat}"
        self.work = self.unit / label
        self.scratch = self.work / "scratch"
        self.out = out.resolve() / f"repeat-{repeat}" / f"e9-{slug}" / label
        self.ledger = self.out / "ledger"
        self.clock, self.rows_file = self.out / "clock", self.out / "rows.jsonl"
        self.deny = (*self.deny, DATA)
        self.use(self.repo)

    @property
    def left(self) -> Path:
        return self.unit / ("saved" if self.label == "first" else f"saved-{self.label}")

    def session(self, prompt: str, saved: Path | None = None, notes: str = "") -> dict[str, Any]:
        row = super().session(prompt, saved, notes)
        if saved is not None and not row["solved"] and not self.left.exists() and self.project.exists():
            shutil.copytree(self.project, self.left, symlinks=True)
        return row

    def diff(self, workspace: Path) -> str:
        """What the attempts changed, against the repository as the task gives it."""
        with tempfile.TemporaryDirectory(prefix="base-", dir=self.unit) as tmp:
            base = Path(tmp) / self.repo
            e6.materialize(self.task, base)
            text = subprocess.run(["diff", "-ruN", *LEFT_OUT, str(base), str(workspace)], capture_output=True, text=True).stdout
        text = text.replace(str(base) + "/", "a/").replace(str(workspace) + "/", "b/")
        return text if len(text) <= DIFF_MAX_CHARS else text[:DIFF_MAX_CHARS] + f"\n(... {len(text) - DIFF_MAX_CHARS} characters of the diff left out ...)"

    def reflection(self, workspace: Path, feedback: str) -> str:
        """Reflexion's self-reflection on the attempt. Kept beside the session it is written for."""
        from rka_memory.miner import backends

        kept = self.out / "writer.json"
        if kept.exists():
            return json.loads(kept.read_text())["reflection"]
        impl = f"Task:\n{self.task['problem_statement']}\n\nChange made (a diff against the repository before the attempt):\n{self.diff(workspace)}"
        message = f"[function impl]:\n```\n{impl}\n```\n\n[unit test results]:\n{feedback}\n\n[self-reflection]:"
        # The miner's command: no tools, no MCP servers, no project to read.
        command = ["claude", "-p", "--model", self.model, "--output-format", "json", "--tools", "", "--strict-mcp-config",
                   "--no-session-persistence", "--system-prompt", REFLEXION]
        proc, seconds = backends.run_cli("claude", command, message, backends.miner_env("ANTHROPIC_", "CLAUDE_"), 600)
        done = backends.parse_cli_output(proc.stdout, seconds)
        text = " ".join(done.text.split())
        if not text:
            raise SystemExit(f"the writer returned nothing for {self.task['instance_id']} {self.label}")
        self.out.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"feedback": feedback, "reflection": text, "diff_chars": len(impl), "seconds": round(seconds, 1)}, indent=1))
        return text


def report(sentences: list[str]) -> str:
    return "\n".join([e8.REPORT, *(f"- {s}" for s in sentences)]) if sentences else ""


def unit(instance: str, repeat: int, work: Path, out: Path, model: str) -> int:
    def stage(label: str) -> Stage:
        return Stage(label, instance, repeat, work, out, model)

    first = stage("first")
    issue = first.task["problem_statement"]
    row = first.session(e6.PROMPT.format(issue=issue))
    if row["solved"] or row["error"]:
        return 0
    said = row.get("sentences") or []
    notes = {"plain": "", "report": report(said),
             "reflect": "- " + stage("reflect").reflection(first.left, FAILED),
             "reflect-named": "- " + stage("reflect-named").reflection(first.left, "\n".join([FAILED, *said]))}
    for arm in ARMS:
        this = stage(arm)
        got = this.session(e8.RETRY.format(issue=issue), first.left, notes[arm])
        if got["solved"] or got["error"]:
            continue
        again = stage(f"{arm}-2")
        said2 = got.get("sentences") or []
        if arm == "report":
            note = report(said2)
        elif arm == "reflect":
            note = "\n".join([notes[arm], "- " + again.reflection(this.left, FAILED_AGAIN)])
        elif arm == "reflect-named":
            note = "\n".join([notes[arm], "- " + again.reflection(this.left, "\n".join([FAILED_AGAIN, *said2]))])
        else:
            note = ""
        again.session(RETRY_AGAIN.format(issue=issue), this.left, note)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=DATA / "runs")
    ap.add_argument("--tasks", default=",".join(e8.TASKS))
    ap.add_argument("--repeats", default="1")
    ap.add_argument("--model", default=e4.MODEL)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--one", nargs=2, metavar=("INSTANCE", "REPEAT"))
    args = ap.parse_args()
    work = args.work.resolve()
    if REPO in work.parents or work == REPO:
        raise SystemExit("--work must be outside the repository")
    e6.prepare(work)
    if args.one:
        return unit(args.one[0], int(args.one[1]), work, args.out, args.model)
    jobs = [(t, r) for r in args.repeats.split(",") for t in args.tasks.split(",")]

    def launch(job: tuple[str, str]) -> int:
        return subprocess.run([sys.executable, __file__, "--work", str(work), "--out", str(args.out), "--model", args.model,
                               "--one", *job]).returncode

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        codes = list(pool.map(launch, jobs))
    print("units finished:", dict(zip(("-".join(j) for j in jobs), codes, strict=True)))
    return max(codes, default=0)


if __name__ == "__main__":
    raise SystemExit(main())
