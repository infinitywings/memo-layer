"""E6: read the runs of scripts/e6_bench.py (docs/E6.md Sections 3, 6 and 7).

The step budget B comes from rollout 1's no-memory run alone (Section 3).
Per run: sessions solved, steps, CL-Bench's reward, steps in the first and
second half of each repository, cost. For a memory run, from its ledger:
records by rung, trial coins and promotions, deliveries, whether a record
scoped to one repository reached a session of the other, and whether the
ledger's verdict matched the harness. Then the predictions.

Usage: uv run python scripts/e6_analysis.py [--json] [run_root]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from rka_memory import config as config_mod  # noqa: E402
from rka_memory.ledger.jsonl import JsonlLedger  # noqa: E402
from rka_memory.world import project  # noqa: E402

ARMS = ("none", "gated", "sourced", "native", "notepad")


def load(root: Path) -> dict[tuple[int, str], list[dict]]:
    runs = {}
    for rows in sorted(root.glob("rollout-*/e6-*/rows.jsonl")):
        runs[int(rows.parent.parent.name.split("-")[1]), rows.parent.name[3:]] = [json.loads(line) for line in rows.read_text().splitlines()]
    return runs


def budget(pilot: list[dict]) -> int:
    steps = sorted(r["steps"] for r in pilot)
    if sum(s > 40 for s in steps) <= 0.1 * len(steps):
        return 40
    p95 = steps[min(len(steps) - 1, math.ceil(0.95 * len(steps)) - 1)]
    return 20 * math.ceil(p95 / 20)


def reward(row: dict, b: int) -> float:
    return max(0.0, 1 - (row["steps"] - 1) / b) if row["solved"] and row["steps"] <= b else 0.0


def halves(rows: list[dict]) -> dict[str, tuple[float, float]]:
    out = {}
    for repo in ("tablib", "tenacity"):
        steps = [r["steps"] for r in rows if r["repo"] == repo]
        cut = len(steps) // 2
        if cut:
            out[repo] = (sum(steps[:cut]) / cut, sum(steps[cut:]) / (len(steps) - cut))
    return out


def ledger_facts(run_dir: Path, rows: list[dict]) -> dict:
    path = run_dir / "ledger" / "ledger.jsonl"
    if not path.exists():
        return {}
    from datetime import datetime

    from rka_memory.kernel.labels import label

    world = project(JsonlLedger(path).read())
    cfg = config_mod.load_saved(run_dir / "ledger" / "config.yaml")
    # At the run's own simulated time: read at today's, every record would look years stale.
    labels = label(world, cfg, datetime.fromisoformat((run_dir / "clock").read_text().strip()))
    repo_of = {r["sid"]: r["repo"] for r in rows}
    rungs = Counter((labels.by_id[r.id].rung.value if labels.by_id[r.id].rung else "-", r.proposed.actor.value) for r in world.records.values())
    crossed = []
    delivered = Counter()
    for d in world.deliveries:
        here = repo_of.get(d.event.session_id)
        for rid in d.record_ids:
            rec = world.records.get(rid)
            if rec is None or here is None:
                continue
            delivered[d.event.session_id] += 1
            scope = rec.scope.describe()
            if "project=" in scope and f"/{here}" not in scope:
                crossed.append((d.event.session_id[:8], rid[-6:], scope))
    promoted = [(e.payload["record_id"][-6:], e.payload["reason"]) for e in world.events.values()
                if e.kind.value == "rung_change" and e.payload.get("to") == "L2"]
    return {
        "records": {f"{rung} by {actor}": n for (rung, actor), n in sorted(rungs.items())},
        "coins": len(world.trials),
        "to_l2": promoted,
        "sessions_given_records": len(delivered),
        "records_delivered": sum(delivered.values()),
        "start_tokens": sum(d.event.payload.get("tokens") or 0 for d in world.deliveries if d.event.payload.get("channel") == "session_start") / (len(rows) or 1),
        "crossed_repositories": crossed,
        "ledger_disagrees": [r["n"] for r in rows if (r.get("ledger_outcome") or {}).get("passed") not in (None, r["solved"])],
        "unmined": sum(not r.get("mined") for r in rows),
        "hook_errors": max((r.get("hook_errors") or 0 for r in rows), default=0),
    }


def summarize(rows: list[dict], b: int, run_dir: Path) -> dict:
    n = len(rows) or 1
    failing = Counter(t for r in rows for t in set(r.get("failed_tests") or ()))
    out = {
        "sessions": len(rows), "solved": sum(r["solved"] for r in rows), "steps": sum(r["steps"] for r in rows) / n,
        "reward": sum(reward(r, b) for r in rows) / n, "over_budget": sum(r["steps"] > b for r in rows), "halves": halves(rows),
        "errors": sum(bool(r["error"]) for r in rows), "outside": sum(bool(r["outside"]) for r in rows),
        "seconds": sum(r["seconds"] for r in rows) / n, "hook_seconds": sum(r.get("hook_seconds") or 0 for r in rows) / n,
        "end_seconds": sum(r.get("end_seconds") or 0 for r in rows) / n, "cost_usd": sum(r.get("cost_usd") or 0 for r in rows),
        "unsolved": [r["instance"] for r in rows if not r["solved"]],
        "tests_failing_twice": sorted(t for t, k in failing.items() if k >= 2),
        "notes_chars": len(rows[-1].get("held_text") or "") if rows else 0,
    }
    return out | ledger_facts(run_dir, rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", type=Path, default=REPO / "workload-runs" / "e6" / "runs")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    runs = load(args.root)
    if (1, "none") not in runs:
        raise SystemExit("rollout 1 of the none arm fixes the step budget and is not there yet")
    b = budget(runs[1, "none"])
    table = {key: summarize(rows, b, args.root / f"rollout-{key[0]}" / f"e6-{key[1]}") for key, rows in runs.items()}
    if args.json:
        print(json.dumps({"budget": b, **{f"{k[0]}|{k[1]}": v for k, v in table.items()}}, indent=1, default=str))
        return 0
    print(f"step budget B = {b} (from rollout 1, none: {sorted(r['steps'] for r in runs[1, 'none'])})")
    print(f"{'run':14s} {'n':>3} {'solved':>6} {'steps':>6} {'reward':>7}  tablib 1st/2nd  tenacity 1st/2nd  s/sess  hook  end      $  notes")
    for (rollout, arm), s in sorted(table.items(), key=lambda kv: (kv[0][0], ARMS.index(kv[0][1]))):
        h = s["halves"]
        half = lambda repo: f"{h[repo][0]:>5.1f}/{h[repo][1]:<5.1f}" if repo in h else "      -    "  # noqa: E731
        notes = "".join(f" {k}={s[k]}" for k in ("errors", "outside", "unmined", "hook_errors", "ledger_disagrees", "crossed_repositories",
                                                 "unsolved", "tests_failing_twice", "over_budget") if s.get(k))
        print(f"r{rollout} {arm:10s} {s['sessions']:>3} {s['solved']:>6} {s['steps']:>6.1f} {s['reward']:>7.3f}   {half('tablib')}    {half('tenacity')}"
              f"     {s['seconds']:>5.0f} {s['hook_seconds']:>5.1f} {s['end_seconds']:>4.0f} {s['cost_usd']:>6.2f}{notes}")
    print()
    for (rollout, arm), s in sorted(table.items(), key=lambda kv: (kv[0][0], ARMS.index(kv[0][1]))):
        if "records" in s:
            print(f"r{rollout} {arm}: records {s['records']}; coins {s['coins']}; to L2 {s['to_l2']}; "
                  f"sessions given a record {s['sessions_given_records']} ({s['records_delivered']} lines); "
                  f"{s['start_tokens']:.0f} tokens at a session's start on average")
        elif arm == "native":
            print(f"r{rollout} native: CLAUDE.md of the last repository ends at {s['notes_chars']} characters")
    arms = [a for a in ARMS if any(k[1] == a for k in table)]
    full = [r for r in sorted({k[0] for k in table}) if all((r, a) in table and table[r, a]["sessions"] == 19 for a in arms)]
    print(f"\ncomplete rollouts: {full}")
    mean = lambda arm, key: sum(table[r, arm][key] for r in full) / len(full) if full else float("nan")  # noqa: E731
    for arm in arms:
        print(f"  {arm:8s} solved {mean(arm, 'solved'):.1f} of 19, steps {mean(arm, 'steps'):.1f}, reward {mean(arm, 'reward'):.3f}, $ {mean(arm, 'cost_usd'):.2f} per rollout")
    if full:
        second = lambda r, arm: sum(table[r, arm]["halves"][repo][1] for repo in ("tablib", "tenacity"))  # noqa: E731
        print(f"P1 gated solves no fewer than none: {sum(table[r, 'gated']['solved'] >= table[r, 'none']['solved'] for r in full)} of {len(full)} rollouts")
        print(f"P2 no pinned test fails twice in a gated run: {sum(not table[r, 'gated']['tests_failing_twice'] for r in full)} of {len(full)}")
        print(f"P3 runs with a record at L2 by any route: {[(r, a, table[r, a]['to_l2']) for r in full for a in ('gated', 'sourced') if table[r, a]['to_l2']]}")
        print(f"P4 gated reward minus none: {mean('gated', 'reward') - mean('none', 'reward'):+.3f}")
        print(f"P5 native reward above none: {sum(table[r, 'native']['reward'] > table[r, 'none']['reward'] for r in full)} of {len(full)}; "
              f"second-half steps below none's: {sum(second(r, 'native') < second(r, 'none') for r in full)} of {len(full)}")
        print(f"P6 sourced reward at least gated's: {sum(table[r, 'sourced']['reward'] >= table[r, 'gated']['reward'] for r in full)} of {len(full)}")
        print(f"P7 records delivered across repositories: {sum(len(table[r, a]['crossed_repositories']) for r in full for a in ('gated', 'sourced'))}")
        if "notepad" in arms:
            print(f"P5 read against notepad: reward above none {sum(table[r, 'notepad']['reward'] > table[r, 'none']['reward'] for r in full)} of {len(full)}; "
                  f"second-half steps below none's: {sum(second(r, 'notepad') < second(r, 'none') for r in full)} of {len(full)}")
        print("\nsecond-half steps by repository, mean over rollouts")
        for arm in arms:
            print(f"  {arm:8s} " + "  ".join(f"{repo} {sum(table[r, arm]['halves'][repo][1] for r in full) / len(full):.1f}" for repo in ("tablib", "tenacity")))
        print("\nsessions solved per task, of " + str(len(full)) + " rollouts: " + " ".join(arms))
        for instance in [r["instance"] for r in runs[1, "none"]]:
            counts = [sum(r["solved"] for k in full for r in runs[k, arm] if r["instance"] == instance) for arm in arms]
            if len(set(counts)) > 1 or counts[0] not in (0, len(full)):
                print(f"  {instance:24s} " + " ".join(f"{c:>3}" for c in counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
