"""E7: read the runs of scripts/e7_bench.py against docs/E7.md Sections 5 to 7.

Per arm and task: sessions solved, mean steps, cost. Then the replay trial
of docs/DESIGN_V4.md 5.2 for each arm against `inert`, the predictions and
the decision rule.

Usage: uv run python scripts/e7_analysis.py [run_root]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from e7_bench import ARMS, TASKS  # noqa: E402
from rka_memory.kernel.trials import wealth_factors  # noqa: E402

KEY, OTHER, GUARD, SOURCES = TASKS[0], TASKS[1], TASKS[2], TASKS[3:]


def load(root: Path) -> dict[tuple[str, int], dict[str, dict]]:
    runs = {}
    for rows in sorted(root.glob("repeat-*/e7-*/rows.jsonl")):
        key = rows.parent.name[3:], int(rows.parent.parent.name.split("-")[1])
        runs[key] = {r["instance"]: r for r in map(json.loads, rows.read_text().splitlines())}
    return runs


def wealth(runs: dict, arm: str, repeats: list[int]) -> tuple[float, float, int, int]:
    """The wealth after every pair, its peak, and the winning and losing pairs: repeat i of `arm` against repeat i
    of `inert` on the same task, in repeat order then task order, each discordant pair a fair bet (5.2)."""
    grid = [1.0] * len(wealth_factors("treated", 0.5, True))
    peak, wins, losses = 1.0, 0, 0
    for repeat in repeats:
        for task in TASKS:
            with_, without = runs[arm, repeat][task]["solved"], runs["inert", repeat][task]["solved"]
            if with_ == without:
                continue
            wins, losses = wins + with_, losses + without
            grid = [g * f for g, f in zip(grid, wealth_factors("treated", 0.5, bool(with_)), strict=True)]
            peak = max(peak, sum(grid) / len(grid))
    return sum(grid) / len(grid), peak, wins, losses


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", type=Path, default=REPO / "workload-runs" / "e7" / "runs")
    args = ap.parse_args()
    runs = load(args.root)
    arms = [a for a in ARMS if any(k[0] == a for k in runs)]
    repeats = sorted(r for r in {k[1] for k in runs} if all((a, r) in runs and len(runs[a, r]) == len(TASKS) for a in arms))
    print(f"complete repeats: {repeats}; sessions {sum(len(v) for v in runs.values())}; "
          f"cost ${sum(r.get('cost_usd') or 0 for v in runs.values() for r in v.values()):.2f}")
    bad = [(k, r["instance"], r["error"] or r["outside"]) for k, v in runs.items() for r in v.values() if r["error"] or r["outside"]]
    unmined = sum(not r.get("mined") for v in runs.values() for r in v.values())
    disagree = sum((r.get("ledger_outcome") or {}).get("passed") not in (None, r["solved"]) for v in runs.values() for r in v.values())
    print(f"errors or reads outside: {bad or 'none'}; sessions not ended and mined: {unmined}; ledger verdict differs: {disagree}")
    solved = {(a, t): sum(runs[a, r][t]["solved"] for r in repeats) for a in arms for t in TASKS}
    steps = {(a, t): sum(runs[a, r][t]["steps"] for r in repeats) / max(len(repeats), 1) for a in arms for t in TASKS}
    names = [t.split("__")[1] for t in TASKS]
    print(f"\nsolved of {len(repeats)} (mean steps)   " + "  ".join(f"{n:>14s}" for n in names) + "   all tasks: solved, steps, $")
    for a in arms:
        cost = sum(runs[a, r][t].get("cost_usd") or 0 for r in repeats for t in TASKS)
        print(f"  {a:11s}                 " + "  ".join(f"{solved[a, t]:>7d} ({steps[a, t]:4.1f})" for t in TASKS)
              + f"   {sum(solved[a, t] for t in TASKS):>3d}, {sum(steps[a, t] for t in TASKS) / len(TASKS):.1f}, {cost:.2f}")
    if "inert" not in arms or not repeats:
        return 0
    print("\nreplay trial against inert (promotion at 20)")
    worth = {a: wealth(runs, a, repeats) for a in arms if a != "inert"}
    for a, (end, peak, wins, losses) in worth.items():
        print(f"  {a:11s} winning pairs {wins}, losing pairs {losses}, wealth {end:.1f}, peak {peak:.1f}")
    if set(arms) != set(ARMS):
        return 0
    k = lambda a: solved[a, KEY]  # noqa: E731
    mean_steps = lambda a: sum(steps[a, t] for t in TASKS) / len(TASKS)  # noqa: E731
    src = lambda a: sum(solved[a, t] for t in SOURCES)  # noqa: E731
    holds = lambda ok: "holds" if ok else "fails"  # noqa: E731
    print(f"\nP1 full >= 3 and inert <= 1 on the task in question: {k('full')}, {k('inert')}. {holds(k('full') >= 3 and k('inert') <= 1)}")
    print(f"P2 sibling >= 3: {k('sibling')}. {holds(k('sibling') >= 3)}")
    print(f"P3 scope <= 2 and fewer than sibling: {k('scope')}. {holds(k('scope') <= 2 and k('scope') < k('sibling'))}")
    print(f"P4 effort <= 1: {k('effort')}. {holds(k('effort') <= 1)}")
    print(f"P5 no arm solves 2 or more on the other held-out task: {[solved[a, OTHER] for a in arms]}. {holds(max(solved[a, OTHER] for a in arms) < 2)}")
    print(f"P6 on the guard, scope and full no more than inert: {solved['scope', GUARD]}, {solved['full', GUARD]}, inert {solved['inert', GUARD]}. "
          f"{holds(max(solved['scope', GUARD], solved['full', GUARD]) <= solved['inert', GUARD])}")
    print(f"P7 scope, scope-list and full take more steps than inert: {mean_steps('scope'):.1f}, {mean_steps('scope-list'):.1f}, "
          f"{mean_steps('full'):.1f}, inert {mean_steps('inert'):.1f}. "
          f"{holds(min(mean_steps('scope'), mean_steps('scope-list'), mean_steps('full')) > mean_steps('inert'))}")
    print(f"P8 on the source tasks full solves at least 3 more than inert: {src('full')}, {src('inert')}. {holds(src('full') - src('inert') >= 3)}")
    print(f"P9 no wealth reaches 20: peaks {[round(w[1], 1) for w in worth.values()]}. {holds(max(w[1] for w in worth.values()) < 20)}")
    if len(repeats) == 5:
        rule = ("full <= 1: E6's result does not reproduce with fixed notes" if k("full") <= 1 else
                "sibling >= 3 and scope <= 1: reuse of a solved sibling; Section 5 is withdrawn" if k("sibling") >= 3 and k("scope") <= 1 else
                "scope and effort both >= 3: any call for care does it; Section 5 is withdrawn" if k("scope") >= 3 and k("effort") >= 3 else
                "scope >= 3 and effort <= 1: what the tests cover is useful alone; Section 5 stays, project-scoped" if k("scope") >= 3 and k("effort") <= 1 else
                "only full >= 3: no one part explains it; Section 5 is withdrawn as unproven"
                if k("full") >= 3 and max(k(a) for a in arms if a != "full") < 3 else "mixed: no design change is drawn")
        print(f"\ndecision rule: {rule}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
