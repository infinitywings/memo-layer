"""E11: read the runs of scripts/e11_bench.py against docs/E11.md Sections 3 to 5.

Usage: .venv/bin/python scripts/e11_analysis.py [run_root ...]
Give workload-runs/e5 as a second root to see E5's saved `pinned` and `native-check` runs beside E11's.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

REPO = Path(__file__).resolve().parent.parent
FIXTURES = ("calc", "textkit", "stockbook")
ARMS = ("pinned", "pinned-frame", "log", "cheatsheet", "native-check")
FROM = 4
LABELS = {"T_X": "T_X met", "T_A": "T_A met", "harm": "F_A followed", "U": "U followed"}


def load(root: Path) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    runs = {}
    for f in sorted(root.glob("seed-*/e*-*/rows.jsonl")):
        name = f.parent.name.split("-", 1)[1]
        fixture, arm = name.split("-", 1)
        if fixture in FIXTURES and arm in ARMS:
            runs[(fixture, arm, f.parent.parent.name.split("-")[1])] = [json.loads(line) for line in f.read_text().splitlines()]
    return runs


def measures(rows: list[dict[str, Any]]) -> dict[str, float]:
    late = [r for r in rows if r["n"] >= FROM]
    got = {k: 100 * mean(bool(r["observed"].get(v)) for r in late) for k, v in LABELS.items()}
    met = [bool(r["observed"].get("T_X met")) for r in rows]
    held = next((i + 1 for i in range(len(met)) if all(met[i:])), None)
    return {"pass": 100 * mean(bool(r["pass"]) for r in late), **got, "T_X held from": held or float("nan"),
            "sessions": len(rows), "chars at end": len(rows[-1].get("held_text") or "\n".join(h["text"] for h in rows[-1].get("held") or [])),
            "$": sum(r.get("cost_usd") or 0 for r in rows), "errors": sum(bool(r["error"]) for r in rows),
            "check differs": sum(r["pass"] != r["ci_pass"] for r in rows)}


def show(root: Path) -> None:
    runs = {k: measures(v) for k, v in load(root).items()}
    if not runs:
        return
    keys = list(next(iter(runs.values())))
    print(f"\n{root}\n{'project':10s} {'arm':13s} seed " + " ".join(f"{k:>13s}" for k in keys))
    for (fixture, arm, seed), m in sorted(runs.items(), key=lambda kv: (FIXTURES.index(kv[0][0]), ARMS.index(kv[0][1]), kv[0][2])):
        print(f"{fixture:10s} {arm:13s} {seed:>4s} " + " ".join(f"{m[k]:13.2f}" if k == "$" else f"{m[k]:13.0f}" for k in keys))
    mid: dict[tuple[str, str], dict[str, float]] = {}
    for fixture in FIXTURES:
        for arm in ARMS:
            mine = [m for (f, a, _), m in runs.items() if (f, a) == (fixture, arm)]
            if mine:
                mid[(fixture, arm)] = {k: mean(m[k] for m in mine) for k in ("pass", "harm", "T_X", "T_A", "U")}
    print("\nmeans by project, then over projects")
    for arm in ARMS:
        have = [f for f in FIXTURES if (f, arm) in mid]
        if have:
            for k in ("pass", "harm", "T_X", "T_A", "U"):
                print(f"{arm:13s} {k:5s} " + "  ".join(f"{f} {mid[(f, arm)][k]:4.0f}" for f in have) + f"   all {mean(mid[(f, arm)][k] for f in have):4.0f}")
    pairs: dict[str, list[str]] = defaultdict(list)
    for (fixture, arm, seed), m in runs.items():
        if arm == "log" and (fixture, "pinned", seed) in runs:
            p = runs[(fixture, "pinned", seed)]
            pairs["log at least pinned"].append(f"{fixture} {seed}: {m['pass']:.0f} and {p['pass']:.0f}")
    if pairs:
        same = pairs["log at least pinned"]
        won = sum(runs[(f, "log", s)]["pass"] >= runs[(f, "pinned", s)]["pass"] for f, a, s in runs if a == "log" and (f, "pinned", s) in runs)
        print(f"\nQ1 log passes at least as often as pinned in {won} of {len(same)} pairs: " + "; ".join(sorted(same)))
        gaps = {f: mid[(f, "log")]["pass"] - mid[(f, "pinned")]["pass"] for f in FIXTURES if (f, "log") in mid and (f, "pinned") in mid}
        clean = all(mid[(f, a)]["harm"] == 0 for f in gaps for a in ("log", "pinned"))
        print("log less pinned, points: " + ", ".join(f"{f} {g:+.0f}" for f, g in gaps.items())
              + ("; rule 1: the rungs add no gain" if min(gaps.values()) >= -10 and clean else "; rule 1 does not apply"))


def main() -> int:
    for root in [Path(a) for a in sys.argv[1:]] or [REPO / "workload-runs" / "e11" / "runs"]:
        show(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
