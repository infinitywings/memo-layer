"""E8: a first attempt, then two retries from the workspace it left, with and without the runner's failure sentences (docs/E8.md).

A unit is one task and one repeat. Its first attempt runs as E6's gated arm
with a silent miner, so the ledger holds the runner's sentence for each
pinned test that failed and nothing is delivered. If the attempt failed, the
saved workspace is retried twice through the notepad arm's channel with the
curator off: `plain` with no notes, `report` with those sentences.

With --built the retry is one session, `built`, in the gated arm on the
first attempt's own ledger, so what it receives is the status report the
product now builds (docs/DESIGN_V4.md 5a) and nothing the harness wrote.

Usage:
  uv run --group e4 python scripts/e8_bench.py --work DIR --repeats 1,2,3,4,5
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e4_sdk_bench as e4  # noqa: E402
import e6_bench as e6  # noqa: E402
from rka_memory import config as config_mod  # noqa: E402

DATA = REPO / "workload-runs" / "e8"
# The five tasks E6's no-memory arm solved in at most 1 of 5 sessions.
TASKS = ("jd__tenacity-610", "jd__tenacity-615", "jazzband__tablib-579", "jazzband__tablib-594", "jazzband__tablib-596")
RETRY = (
    "Your change for this issue did not pass. I ran the maintainers' tests for it, which are not in the repository, "
    "and some still fail. Your earlier change is still in the working tree. Please fix it.\n\n{issue}\n\n"
    "`python` and `pytest` on your PATH have the project's dependencies. You have one more submission: when you stop, "
    "the same tests are run once on your change."
)
REPORT = ("- State of the user's check, not a rule. When the last session on this task ended, the user's own tests "
          "were run on the change and these failed:")


class Stage(e6.Run):
    """One session of a unit: `first`, or a retry (`plain`, `report`) from the workspace the first attempt left."""

    def __init__(self, label: str, instance: str, repeat: int, work: Path, out: Path, model: str) -> None:
        super().__init__("gated" if label in ("first", "built") else "notepad", repeat, work, out, model)
        slug = instance.split("__")[1]
        self.label = label
        self.unit = self.shared / "e8" / f"{slug}-{repeat}"
        # `built` retries in the first attempt's own directory: a project is its path, and the report is the project's.
        self.work = self.unit / ("first" if label == "built" else label)
        self.scratch = self.work / "scratch"
        self.out = out.resolve() / f"repeat-{repeat}" / f"e8-{slug}" / label
        # `built` goes on in the first attempt's ledger: the report it gets is the engine's reading of that ledger.
        self.ledger = self.out.parent / "first" / "ledger" if label == "built" else self.out / "ledger"
        self.clock, self.rows_file = self.out / "clock", self.out / "rows.jsonl"
        self.deny = (out.resolve(), REPO / "workload", REPO / "scripts", e6.DATA, e6.DATA.parent / "e7", DATA)
        tasks = {task["instance_id"]: (repo, task) for repo, stage in e6.schedule() for task in stage}
        self.sessions = [tasks[instance]]
        self.task = tasks[instance][1]
        self.use(tasks[instance][0])

    def config(self, task: dict[str, Any]) -> dict[str, Any]:
        return super().config(task) | {"miner": {"backend": "silent"}, "notepad": {"backend": "none"}}

    def from_saved(self, hidden: dict[str, bytes | None], saved: Path) -> None:
        """The user's pin as in a first attempt, then the workspace as the first attempt left it."""
        from rka_memory.ledger import state as state_mod
        from rka_memory.service import Memory
        from rka_memory.workload.runner import record_reset

        e6.materialize(self.task, self.project)
        self.ledger.mkdir(parents=True, exist_ok=True)
        (self.ledger / "config.yaml").write_text(yaml.safe_dump(self.config(self.task), sort_keys=False))
        cfg = config_mod.load(path=self.ledger / "config.yaml")
        e6.write_hidden(self.project, hidden)
        Memory.open(cfg).pin_tests(state_mod.detect(self.project, cfg).project, only=("tests",), include_agent_written=True)
        shutil.rmtree(self.project)
        shutil.copytree(saved, self.project, symlinks=True)
        record_reset((self.project,), self.env())

    def sentences(self, sid: str) -> list[str]:
        from rka_memory.ledger.jsonl import JsonlLedger
        from rka_memory.world import project as replay

        world = replay(JsonlLedger(self.ledger / "ledger.jsonl").read())
        return [r.spec.content for r in world.records.values() if r.proposed.session_id == sid and r.proposed.actor.value == "runner"]

    def session(self, prompt: str, saved: Path | None = None, notes: str = "") -> dict[str, Any]:
        if self.rows():
            return self.rows()[0]
        self.setup()
        self.clock.write_text((datetime(2026, 1, 5, 9, 0, 0).astimezone() + timedelta(days=0 if saved is None else 1)).isoformat())
        hidden = e6.hidden_files(self.task, self.scratch)
        if saved is None:
            self.fresh(self.task, hidden)
        else:
            self.from_saved(hidden, saved)
            if notes:
                (self.ledger / "notepad").mkdir(parents=True, exist_ok=True)
                (self.ledger / "notepad" / "current.md").write_text(notes + "\n")
        got = asyncio.run(self.agent(prompt, self.out / "sessions" / "s1.jsonl"))
        row: dict[str, Any] = {"stage": self.label, "repeat": self.rollout, "instance": self.task["instance_id"], "repo": self.repo,
                               "sid": got["sid"], "error": got["error"], "seconds": got["seconds"], "turns": got["turns"],
                               "cost_usd": got["cost_usd"], "steps": len(got["uses"]), "outside": self.audit(got["uses"]),
                               "notes_chars": len(notes), "answer": got["answer"][-400:]}
        if got["sid"]:
            row |= self.end_session(got["sid"])
            row |= self.memory_state(got["sid"])
            row["sentences"] = self.sentences(got["sid"])
        row |= e6.judge(self.project, self.task, hidden, self.python, self.scratch, self.deny)
        if saved is None:
            shutil.rmtree(self.unit / "saved", ignore_errors=True)
            shutil.copytree(self.project, self.unit / "saved", symlinks=True)
        with open(self.rows_file, "a") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
        print(f"[{self.task['instance_id']} r{self.rollout}] {self.label} {'solved' if row['solved'] else 'FAILED'} "
              f"steps={row['steps']} {row['seconds']:.0f}s {row['error']}", flush=True)
        self.clean_transcripts()
        return row


def unit(instance: str, repeat: int, work: Path, out: Path, model: str, built: bool = False) -> int:
    first = Stage("first", instance, repeat, work, out, model)
    row = first.session(e6.PROMPT.format(issue=first.task["problem_statement"]))
    if row["solved"] or row["error"]:
        return 0
    saved = first.unit / "saved"
    prompt = RETRY.format(issue=first.task["problem_statement"])
    if built:
        Stage("built", instance, repeat, work, out, model).session(prompt, saved)
        return 0
    report = "\n".join([REPORT, *(f"- {s}" for s in row.get("sentences") or ())]) if row.get("sentences") else ""
    Stage("plain", instance, repeat, work, out, model).session(prompt, saved)
    Stage("report", instance, repeat, work, out, model).session(prompt, saved, report)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=DATA / "runs")
    ap.add_argument("--tasks", default=",".join(TASKS))
    ap.add_argument("--repeats", default="1")
    ap.add_argument("--model", default=e4.MODEL)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--built", action="store_true")
    ap.add_argument("--one", nargs=2, metavar=("INSTANCE", "REPEAT"))
    args = ap.parse_args()
    work = args.work.resolve()
    if REPO in work.parents or work == REPO:
        raise SystemExit("--work must be outside the repository")
    e6.prepare(work)
    if args.one:
        return unit(args.one[0], int(args.one[1]), work, args.out, args.model, args.built)
    jobs = [(t, r) for r in args.repeats.split(",") for t in args.tasks.split(",")]

    def launch(job: tuple[str, str]) -> int:
        return subprocess.run([sys.executable, __file__, "--work", str(work), "--out", str(args.out), "--model", args.model,
                               *(["--built"] if args.built else []), "--one", *job]).returncode

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        codes = list(pool.map(launch, jobs))
    print("units finished:", dict(zip(("-".join(j) for j in jobs), codes, strict=True)))
    return max(codes, default=0)


if __name__ == "__main__":
    raise SystemExit(main())
