"""E13: does a cause that several sessions name turn out right more often than one that a single session names? docs/E13.md.

  group    two labellers group E10's `reflect` notes on a task by the main cause they name
  read     the measures and the rule, under each labeller's groups

The items hold text of the benchmark, so they stay under workload-runs/.

Usage:
  .venv/bin/python scripts/e13_agree.py group
  .venv/bin/python scripts/e13_agree.py read
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e10_analysis as a  # noqa: E402
import e10_labels as labels  # noqa: E402

E10 = REPO / "workload-runs" / "e10"
OUT = REPO / "workload-runs" / "e13"
DRAWS = 4000
QUESTION = """An agent tried to resolve the ISSUE several times, in sessions that knew nothing of one another. Each time some hidden tests failed, and a NOTE was written about why. Group the notes by the main cause they name.

- The main cause of a note is the one it names first, or calls most likely.
- Two notes belong together when someone who acted on either would change the same thing in the code for the same reason. Other wording, other detail and other secondary causes do not separate them.
- Notes that blame different parts, or the same part for a different fault, belong apart.
- A note that belongs with no other is a group of one.

Answer with one JSON object: {"groups": [{"cause": "a few words", "notes": [numbers]}, ...]}. Every number appears exactly once."""

Note = tuple[str, str, int]  # model, task, repeat


def notes() -> dict[Note, str]:
    return {(m, task, repeat): u["reflect"]["writer"]["reflection"] for m in a.MODELS
            for (task, repeat), u in sorted(a.load(E10 / "runs", m).items()) if set(a.ARMS) <= set(u)}


def right() -> dict[Note, bool]:
    out = {}
    for m in a.MODELS:
        for name, got in json.loads((E10 / "labels" / f"notes-{m}.json").read_text()).items():
            task, repeat, arm = name.split("/")
            if arm == "reflect":
                out[m, task, int(repeat)] = got["final"] == "right"
    return out


def ask(task: str, mine: list[Note], text: dict[Note, str], issue: str, who: str) -> dict[Note, int]:
    """The group each note is in, by one labeller."""
    kept = OUT / "groups" / f"{hashlib.sha256(task.encode()).hexdigest()[:12]}.{who}.json"
    if not kept.exists():
        body = f"{QUESTION}\n\nISSUE:\n{issue}\n\n" + "\n\n".join(f"NOTE {i}:\n{text[n]}" for i, n in enumerate(mine, 1))
        command = ["claude", "-p", "--model", who, "--output-format", "json", "--tools", "", "--strict-mcp-config",
                   "--no-session-persistence", "--system-prompt", labels.SYSTEM]
        for _ in range(4):
            proc, seconds = labels.backends.run_cli("claude", command, body, labels.backends.miner_env("ANTHROPIC_", "CLAUDE_"), 900)
            reply = labels.backends.parse_cli_output(proc.stdout, seconds).text
            try:
                groups = json.loads(re.search(r"\{.*\}", reply, re.DOTALL).group(0))["groups"]
                if sorted(n for g in groups for n in g["notes"]) == list(range(1, len(mine) + 1)):
                    break
            except (AttributeError, KeyError, TypeError, ValueError):
                pass
        else:
            raise RuntimeError(f"{who} gave no usable groups for {task}: {reply[:200]}")
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"task": task, "by": who, "notes": [list(n) for n in mine], "groups": groups}, indent=1))
    got = json.loads(kept.read_text())
    return {tuple(got["notes"][n - 1]): i for i, g in enumerate(got["groups"]) for n in g["notes"]}


def grouped() -> dict[str, dict[Note, int]]:
    """Per labeller, the group of every note. Group numbers mean something only inside one task."""
    text, tasks = notes(), labels.e10.tasks()
    by_task: dict[str, list[Note]] = defaultdict(list)
    for n in text:
        by_task[n[1]].append(n)
    for task, mine in by_task.items():
        random.Random(f"e13 {task}").shuffle(mine)
    jobs = [(who, task) for who in labels.LABELLERS for task in sorted(by_task)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        done = pool.map(lambda j: ask(j[1], by_task[j[1]], text, labels.clip(tasks[j[1]]["problem_statement"]), j[0]), jobs)
    out: dict[str, dict[Note, int]] = {who: {} for who in labels.LABELLERS}
    for (who, _), got in zip(jobs, done, strict=True):
        out[who].update(got)
    return out


def first_to(k: int, mine: list[Note], group: dict[Note, int], truth: dict[Note, bool], voter=lambda n: n) -> tuple[float, float]:
    """The chance that some cause is named by `k` voters, and that the first such cause is right, over random orders."""
    good = {g: [truth[n] for n in mine if group[n] == g] for g in {group[n] for n in mine}}
    rng, admitted, correct = random.Random(0), 0, 0
    for _ in range(DRAWS):
        named: dict[int, set] = defaultdict(set)
        for n in rng.sample(mine, len(mine)):
            named[group[n]].add(voter(n))
            if len(named[group[n]]) == k:
                admitted += 1
                correct += sum(good[group[n]]) * 2 > len(good[group[n]])
                break
    return admitted / DRAWS, (correct / admitted if admitted else float("nan"))


def read() -> None:
    truth = right()
    by_labeller = grouped()
    first, second = (by_labeller[who] for who in labels.LABELLERS)
    pairs = [(first[x] == first[y], second[x] == second[y]) for x, y in combinations(sorted(first), 2) if x[1] == y[1]]
    print(f"{len(first)} notes on {len({n[1] for n in first})} tasks; pairs of notes on a task: {len(pairs)}, agreed on {sum(p == q for p, q in pairs)}, kappa {labels.kappa(pairs):.2f}")
    for who, group in by_labeller.items():
        print(f"\n=== groups by {who}")
        for m in a.MODELS:
            tasks: dict[str, list[Note]] = defaultdict(list)
            for n in group:
                if n[0] == m:
                    tasks[n[1]].append(n)
            print(f"{m}\n  {'task':14}{'notes':>6}{'right':>6}{'causes':>7}{'largest':>8}   S(1)  S(2)  S(3)")
            gain: dict[int, dict[str, float]] = {2: {}, 3: {}}
            wrong_first = reached = 0
            alike: dict[bool, list[float]] = {True: [], False: []}
            for task, mine in sorted(tasks.items()):
                one, two, three = (first_to(k, mine, group, truth) for k in (1, 2, 3))
                sizes = [sum(group[n] == g for n in mine) for g in {group[n] for n in mine}]
                print(f"  {task.split('__')[-1]:14}{len(mine):6}{sum(truth[n] for n in mine):6}{len(sizes):7}{max(sizes):8}   "
                      + "  ".join("   -" if s[0] == 0 else f"{100 * s[1]:4.0f}" for s in (one, two, three)))
                for k, s in ((2, two), (3, three)):
                    if s[0]:
                        gain[k][task] = 100 * (s[1] - one[1])
                if three[0]:
                    reached += 1
                    wrong_first += three[1] < 0.5
                for good in (True, False):
                    same = [group[x] == group[y] for x, y in combinations(mine, 2) if truth[x] == truth[y] == good]
                    if same:
                        alike[good].append(100 * sum(same) / len(same))
            for k, g in gain.items():
                if g:
                    values = {t: [v] for t, v in g.items()}
                    i = a.interval(values)
                    print(f"  D({k}) {sum(g.values()) / len(g):+.1f} points on {len(g)} tasks, 90% [{i['lo90']:+.0f}, {i['hi90']:+.0f}], 95% [{i['lo95']:+.0f}, {i['hi95']:+.0f}], p(>0) {a.sign_flip(list(g.values())):.4f}")
            print(f"  the first cause to reach three sessions is wrong on {wrong_first} of {reached} tasks")
            print("  two notes on a task name the same cause: " + "; ".join(
                f"both {'right' if good else 'not right'} {sum(v) / len(v):.0f}% over {len(v)} tasks" for good, v in alike.items() if v))
        print("across models: the first cause that two models name, less the first that two sessions of one model name")
        for task in sorted({n[1] for n in group}):
            mine = [n for n in group if n[1] == task]
            if len({n[0] for n in mine}) > 1:
                p, s = first_to(2, mine, group, truth, voter=lambda n: n[0])
                own = [first_to(2, [n for n in mine if n[0] == m], group, truth) for m in sorted({n[0] for n in mine})]
                own = [s for p, s in own if p]
                print(f"  {task.split('__')[-1]:14} two models: " + (f"{100 * s:4.0f}" if p else "   -") + "  two sessions of one model: " + (f"{100 * sum(own) / len(own):4.0f}" if own else "   -"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("group", "read"))
    if ap.parse_args().what == "group":
        print({who: len(g) for who, g in grouped().items()})
    else:
        read()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
