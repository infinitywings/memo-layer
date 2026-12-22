"""E10, read after the results: how each arm did on the units whose own note was right and on those whose note was wrong.

Not registered. docs/E10.md Section 10 marks what comes from here as exploratory.

Usage:
  .venv/bin/python scripts/e10_split.py            print the split for the three models
  .venv/bin/python scripts/e10_split.py --sample N write N notes for a person to label, and the key apart from them
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import e10_analysis as a  # noqa: E402

DATA = REPO / "workload-runs" / "e10"


def split(model: str) -> None:
    units = {k: u for k, u in a.load(DATA / "runs", model).items() if all(arm in u for arm in a.ARMS)}
    labels = json.loads((DATA / "labels" / f"notes-{model}.json").read_text())
    print(f"\n=== {model}: {len(units)} units")
    for label in ("wrong", "mixed", "right"):
        mine = {k: u for k, u in units.items() if labels[f"{k[0]}/{k[1]}/reflect"]["final"] == label}

        def pair(x: str, y: str, mine: dict = mine) -> str:
            more = sum(a.solved(u, x) > a.solved(u, y) for u in mine.values())
            return f"{x} over {y} {more} to {sum(a.solved(u, x) < a.solved(u, y) for u in mine.values())}"

        counts = "  ".join(f"{arm} {sum(a.solved(u, arm) for u in mine.values()):.0f}" for arm in a.ARMS)
        print(f"note {label}: {len(mine)} units | {counts} | {pair('plain', 'reflect')}; {pair('report', 'both')}")
        tasks: dict[str, list[dict]] = defaultdict(list)
        for k, u in mine.items():
            tasks[k[0].split("__")[-1]].append(u)
        for task, us in sorted(tasks.items()):
            print(f"    {task:14}{len(us):3}  " + "  ".join(f"{arm} {sum(a.solved(u, arm) for u in us):.0f}" for arm in ("plain", "reflect", "report", "both")))


def sample(n: int) -> None:
    """The labellers' own items, in a random order, without their answers. They hold text of the benchmark, so they stay under workload-runs/."""
    import e10_labels as items

    tasks = items.e10.tasks()
    pool = [(m, (f"{task}/{repeat}/{arm}", items.note_item(tasks[task], u, arm))) for m in a.MODELS
            for (task, repeat), u in sorted(a.load(DATA / "runs", m).items()) if set(a.ARMS) <= set(u) for arm in ("reflect", "reflect-named")]
    chosen = random.Random(10).sample(pool, n)
    out = DATA / "labels" / "for-a-person"
    out.mkdir(exist_ok=True)
    key = {}
    text = ["# Notes to label\n", items.QUESTION["notes"][1], "\nWrite one label under each item. The models' answers are in key.json: open it last.\n"]
    for i, (model, (name, body)) in enumerate(chosen, 1):
        text.append(f"\n---\n\n## Item {i}\n\n{body}\n\nLabel:\n")
        key[i] = {"model": model, "item": name, "final": json.loads((DATA / "labels" / f"notes-{model}.json").read_text())[name]["final"]}
    (out / "items.md").write_text("\n".join(text))
    (out / "key.json").write_text(json.dumps(key, indent=1))
    print(f"{n} items in {out}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sample", type=int, metavar="N")
    args = ap.parse_args()
    if args.sample:
        sample(args.sample)
    else:
        for model in a.MODELS:
            split(model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
