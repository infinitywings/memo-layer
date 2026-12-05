"""E7: fixed notes, one part of E6's notepad each, on five of its tasks (docs/E7.md).

Every arm is E6's notepad arm with the curator off and the notes fixed, so
the arms differ only in the text delivered at session start. The texts are
lines of the notes E6's rollout 2 delivered to one session; they describe
fixes to benchmark tasks, so they are written to workload-runs/e7/arms,
which git ignores, and never into this repository.

Usage:
  uv run --group e4 python scripts/e7_bench.py --work DIR --make-arms
  uv run --group e4 python scripts/e7_bench.py --work DIR --repeats 1,2,3,4,5
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e4_sdk_bench as e4  # noqa: E402
import e6_bench as e6  # noqa: E402

DATA = REPO / "workload-runs" / "e7"
ARMS = ("full", "scope", "scope-list", "sibling", "effort", "inert")
# Held out from the notes' failures: the task in question, the other one the notepad solved once, and the guard.
# Then the two source tasks.
TASKS = ("jd__tenacity-610", "jd__tenacity-615", "jd__tenacity-603", "jazzband__tablib-579", "jazzband__tablib-594")
SOURCE = (e6.DATA / "runs" / "rollout-2" / "e6-notepad", "jd__tenacity-610")
EFFORT = ("- Biggest process lesson (4 failures): the hidden tests run once and there is no second submission. Before "
          "stopping, run the full test suite again and reread your whole diff line by line. If anything looks "
          "unfinished, finish it before stopping; never rush it.")


def delivered(run: Path, instance: str) -> str:
    """The notes a notepad run's session on `instance` received: the last version written for the session before it."""
    rows = [json.loads(line) for line in (run / "rows.jsonl").read_text().splitlines()]
    index = next(i for i, r in enumerate(rows) if r["instance"] == instance)
    files = sorted((run / "ledger" / "notepad").glob("[0-9]*.md"))
    return next(f for f in reversed(files) if f.stem.split("-", 2)[2] == rows[index - 1]["sid"]).read_text()


def make_arms() -> None:
    notes = delivered(*SOURCE)
    line = lambda start: next(ln for ln in notes.splitlines() if ln.startswith(start))  # noqa: E731
    lesson = line("- Biggest process lesson")
    head, rest = lesson.split(" variant: ", 1)
    arms = {
        "full": notes.strip(),
        "scope": f"{head} variant. {rest.split('. ', 1)[1]}",
        "scope-list": lesson,
        "sibling": line("- tenacity generator support (passed)"),
        "effort": EFFORT,
        "inert": line("- General: the shell cwd"),
    }
    (DATA / "arms").mkdir(parents=True, exist_ok=True)
    for arm, text in arms.items():
        (DATA / "arms" / f"{arm}.md").write_text(text + "\n")
        print(f"{arm:11s} {len(text):5d} characters")


class Run(e6.Run):
    """One repeat of one arm: the five tasks, each from its own snapshot, with the same notes before each."""

    def __init__(self, label: str, repeat: int, work: Path, out: Path, model: str, limit: int = 99) -> None:
        super().__init__("notepad", repeat, work, out, model, limit)
        self.label = label
        self.work = self.shared / "e7" / f"{label}-{repeat}"
        self.scratch = self.work / "scratch"
        self.out = out.resolve() / f"repeat-{repeat}" / f"e7-{label}"
        self.ledger, self.clock, self.rows_file = self.out / "ledger", self.out / "clock", self.out / "rows.jsonl"
        self.deny = (self.out.parent.parent, REPO / "workload", REPO / "scripts", e6.DATA, DATA)
        tasks = {task["instance_id"]: (repo, task) for repo, stage in e6.schedule() for task in stage}
        self.sessions = [tasks[i] for i in TASKS]
        self.use(self.sessions[0][0])

    def config(self, task: dict[str, Any]) -> dict[str, Any]:
        return super().config(task) | {"notepad": {"backend": "none"}}

    def setup(self) -> None:
        super().setup()
        notes = self.ledger / "notepad" / "current.md"
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_text((DATA / "arms" / f"{self.label}.md").read_text())
        manifest = json.loads((self.out / "manifest.json").read_text())
        (self.out / "manifest.json").write_text(json.dumps(manifest | {"arm": self.label, "repeat": self.rollout}, indent=1))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=DATA / "runs")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--repeats", default="1")
    ap.add_argument("--model", default=e4.MODEL)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--sessions", type=int, default=99)
    ap.add_argument("--make-arms", action="store_true")
    ap.add_argument("--one", nargs=2, metavar=("ARM", "REPEAT"))
    args = ap.parse_args()
    if args.make_arms:
        make_arms()
        return 0
    work = args.work.resolve()
    if REPO in work.parents or work == REPO:
        raise SystemExit("--work must be outside the repository")
    e6.prepare(work)
    if args.one:
        return Run(args.one[0], int(args.one[1]), work, args.out, args.model, args.sessions).run()
    jobs = [(a, r) for r in args.repeats.split(",") for a in args.arms.split(",")]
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
