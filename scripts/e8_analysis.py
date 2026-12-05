"""E8: read the runs of scripts/e8_bench.py against docs/E8.md Sections 3 to 5.

Usage: uv run python scripts/e8_analysis.py [run_root]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from e8_bench import TASKS  # noqa: E402
from rka_memory.kernel.trials import wealth_factors  # noqa: E402


def load(root: Path) -> dict[tuple[str, int], dict[str, dict]]:
    units: dict[tuple[str, int], dict[str, dict]] = {}
    for rows in sorted(root.glob("repeat-*/e8-*/*/rows.jsonl")):
        row = json.loads(rows.read_text().splitlines()[0])
        units.setdefault((row["instance"], row["repeat"]), {})[row["stage"]] = row
    return units


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", type=Path, default=REPO / "workload-runs" / "e8" / "runs")
    args = ap.parse_args()
    units = load(args.root)
    rows = [r for u in units.values() for r in u.values()]
    print(f"units {len(units)}; sessions {len(rows)}; cost ${sum(r.get('cost_usd') or 0 for r in rows):.2f}")
    bad = [(r["instance"], r["repeat"], r["stage"], r["error"] or r["outside"]) for r in rows if r["error"] or r["outside"]]
    unmined = sum(not r.get("mined") for r in rows)
    disagree = sum((r.get("ledger_outcome") or {}).get("passed") not in (None, r["solved"]) for r in rows)
    print(f"errors or reads outside: {bad or 'none'}; sessions not ended and mined: {unmined}; ledger verdict differs: {disagree}")
    pairs = sorted(((t, r) for (t, r), u in units.items() if {"plain", "report"} <= set(u)), key=lambda k: (k[1], TASKS.index(k[0])))
    empty = [(t, r) for t, r in pairs if not units[t, r]["report"]["notes_chars"]]
    print(f"pairs {len(pairs)}; pairs whose report had no sentence: {empty or 'none'}")
    print(f"\n{'task':16s} first solved  pairs  plain solved (steps)  report solved (steps)  wins  losses")
    grid = [1.0] * len(wealth_factors("treated", 0.5, True))
    total = {"plain": 0, "report": 0, "wins": 0, "losses": 0}
    won_on = set()
    for task in TASKS:
        firsts = [u["first"] for (t, _), u in units.items() if t == task and "first" in u]
        mine = [units[k] for k in pairs if k[0] == task]
        n = len(mine) or 1
        plain, report = sum(u["plain"]["solved"] for u in mine), sum(u["report"]["solved"] for u in mine)
        wins = sum(u["report"]["solved"] and not u["plain"]["solved"] for u in mine)
        losses = sum(u["plain"]["solved"] and not u["report"]["solved"] for u in mine)
        won_on |= {task} if wins else set()
        for key, value in (("plain", plain), ("report", report), ("wins", wins), ("losses", losses)):
            total[key] += value
        print(f"{task.split('__')[1]:16s} {sum(f['solved'] for f in firsts):>5d} of {len(firsts)}  {len(mine):>5d}  "
              f"{plain:>6d} ({sum(u['plain']['steps'] for u in mine) / n:4.1f})        {report:>6d} ({sum(u['report']['steps'] for u in mine) / n:4.1f})"
              f"         {wins:>4d}  {losses:>6d}")
    peak = 1.0
    for key in pairs:
        with_, without = units[key]["report"]["solved"], units[key]["plain"]["solved"]
        if with_ != without:
            grid = [g * f for g, f in zip(grid, wealth_factors("treated", 0.5, bool(with_)), strict=True)]
            peak = max(peak, sum(grid) / len(grid))
    end = sum(grid) / len(grid)
    n = len(pairs) or 1
    steps = {s: sum(units[k][s]["steps"] for k in pairs) / n for s in ("plain", "report")}
    cost = {s: sum(units[k][s].get("cost_usd") or 0 for k in pairs) / n for s in ("plain", "report")}
    print(f"\nretries solved: plain {total['plain']} of {len(pairs)}, report {total['report']} of {len(pairs)}; "
          f"winning pairs {total['wins']}, losing {total['losses']}; wealth {end:.1f}, peak {peak:.1f}")
    print(f"mean steps: plain {steps['plain']:.1f}, report {steps['report']:.1f}; mean $: plain {cost['plain']:.2f}, report {cost['report']:.2f}")
    holds = lambda ok: "holds" if ok else "fails"  # noqa: E731
    key = [units[k] for k in pairs if k[0] == TASKS[0]]
    kr, kp = sum(u["report"]["solved"] for u in key), sum(u["plain"]["solved"] for u in key)
    print(f"\nP1 more winning pairs than losing: {total['wins']} and {total['losses']}. {holds(total['wins'] > total['losses'])}")
    print(f"P2 on the task E7 turned on, report >= 3 and plain <= 1: {kr} and {kp} of {len(key)}. {holds(kr >= 3 and kp <= 1)}")
    print(f"P3 plain solves at most 1 retry in 5: {total['plain']} of {len(pairs)}. {holds(total['plain'] * 5 <= len(pairs))}")
    print(f"P4 report wins pairs on at least 3 tasks: {len(won_on)}. {holds(len(won_on) >= 3)}")
    print(f"P5 report takes no more steps than plain: {steps['report']:.1f} and {steps['plain']:.1f}. {holds(steps['report'] <= steps['plain'])}")
    print(f"P6 the wealth reaches 20: peak {peak:.1f}. {holds(peak >= 20)}")
    rule = ("wealth at least 20 with wins on at least 3 tasks: build the status report" if peak >= 20 and len(won_on) >= 3 else
            "wins minus losses at most 2: do not build it" if total["wins"] - total["losses"] <= 2 else "mixed: repeats may be added")
    print(f"\ndecision rule: {rule}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
