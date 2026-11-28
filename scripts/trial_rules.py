"""Which promotion rule for sequential trials: replay and simulation (docs/E5.md Section 16).

E5 promoted seven records by trial, one with no contrast at all (treated
12 of 12, withheld 2 of 2). The rule's wealth multiplies by a factor that
depends on (Y - 1/2)(A - q): when nearly every session passes, Y - 1/2 is
always +1/2 and the wealth follows the coin alone. Candidate rules:

  current    the kernel's rule (DESIGN_V3 3.4)
  failure    current, and some withheld session must have failed
  centred    Y is measured from the running pass rate of the sessions before
             it, (passes + 1) / (sessions + 2), not from 1/2, and the bet is
             scaled so a factor never goes below 1 - u
  both       centred, and some withheld session must have failed

Each is a test martingale under no effect, since the coin is independent of
the outcome and of everything before it, so each keeps the bound of 5% per
record at any horizon. They differ in what moves them.

Usage: uv run python scripts/trial_rules.py [--reps 20000] [ledger globs...]
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import random
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from rka_memory import config as config_mod  # noqa: E402
from rka_memory.kernel import trials  # noqa: E402
from rka_memory.ledger.jsonl import JsonlLedger  # noqa: E402
from rka_memory.world import project  # noqa: E402

CFG = config_mod.load(path=config_mod.DEFAULT_PATH).trials
RULES = ("current", "failure", "centred", "both")
Step = tuple[str, float, bool]  # arm, chance of delivery, good outcome


def factors(rule: str, arm: str, q: float, good: bool, passes: int, sessions: int) -> list[float]:
    if rule in ("current", "failure"):
        return trials.wealth_factors(arm, q, good)
    return trials.wealth_factors(arm, q, good, (passes + 1) / (sessions + 2))


def decide(rule: str, steps: list[Step]) -> tuple[int | None, float, dict[str, list[int]]]:
    """The step at which `rule` promotes (None if never), the last wealth, and each arm's (sessions, passes)."""
    logs = [0.0] * len(trials.U_GRID)
    counts = {"treated": [0, 0], "withheld": [0, 0]}
    wealth = 1.0
    for n, (arm, q, good) in enumerate(steps, 1):
        passes, sessions = counts["treated"][1] + counts["withheld"][1], counts["treated"][0] + counts["withheld"][0]
        logs = [w + math.log(f) for w, f in zip(logs, factors(rule, arm, q, good, passes, sessions))]
        counts[arm][0] += 1
        counts[arm][1] += good
        wealth = sum(math.exp(w) for w in logs) / len(logs)
        enough = counts["treated"][0] >= CFG.min_per_arm and counts["withheld"][0] >= CFG.min_per_arm
        failed = counts["withheld"][1] < counts["withheld"][0]
        if enough and wealth >= CFG.e_threshold and (failed or rule in ("current", "centred")):
            return n, wealth, counts
    return None, wealth, counts


def recorded(path: Path) -> dict[str, tuple[str, list[Step]]]:
    """Each record that had coins in a ledger: its text and its trial, session by session in the order they ended."""
    world = project(JsonlLedger(path).read())
    out = {}
    for rid in sorted({str(e.payload.get("record_id")) for e in world.trials}):
        coins: dict[str, tuple[str, float]] = {}
        for ev in world.trials:
            if ev.payload.get("record_id") == rid and ev.session_id not in coins:
                coins[ev.session_id] = (str(ev.payload.get("arm")), float(ev.payload.get("q") or CFG.q))
        ended = sorted((world.position[s.ended.id], s) for sid in coins
                       if (s := world.sessions.get(sid)) is not None and s.ended is not None)
        steps = []
        for _, sess in ended:
            arm, q = coins[sess.id]
            if arm in ("treated", "withheld") and 0 < q < 1:
                due = trials._outcome_check(sess) == "due"
                steps.append((arm, q, (arm == "withheld") if due else trials.outcome(world, sess)))
        if rid in world.records:
            out[rid] = (world.records[rid].spec.content, steps)
    return out


def simulate(rule: str, pt: float, pw: float, horizon: int, reps: int, rng: random.Random) -> tuple[float, float]:
    """Share of paths promoted within 20 sessions and within `horizon`, with the kernel's hold rule setting q."""
    at: list[int | None] = []
    post: dict = {}
    for _ in range(reps):
        steps: list[Step] = []
        counts = {"treated": [0, 0], "withheld": [0, 0]}
        for _ in range(horizon):
            key = (tuple(counts["treated"]), tuple(counts["withheld"]))
            if key not in post:
                post[key] = trials.p_better(*key)
            q = CFG.q_hold if post[key] <= CFG.hold_below else CFG.q
            arm = "treated" if rng.random() < q else "withheld"
            good = rng.random() < (pt if arm == "treated" else pw)
            counts[arm][0] += 1
            counts[arm][1] += good
            steps.append((arm, q, good))
        at.append(decide(rule, steps)[0])
    return sum(a is not None and a <= 20 for a in at) / reps, sum(a is not None for a in at) / reps


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ledgers", nargs="*", default=["workload-runs/e5/seed-*/e5-*/ledger/ledger.jsonl"])
    ap.add_argument("--reps", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=20261128)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    paths = sorted(p for g in args.ledgers for p in glob.glob(str(REPO / g) if not g.startswith("/") else g, recursive=True))
    total = {rule: 0 for rule in RULES}
    trials_seen = 0
    rows = []
    for path in paths:
        for rid, (text, steps) in recorded(Path(path)).items():
            trials_seen += 1
            got = {rule: decide(rule, steps) for rule in RULES}
            for rule in RULES:
                total[rule] += got[rule][0] is not None
            if any(g[0] is not None for g in got.values()):
                counts = decide("current", steps)[2] if got["current"][0] is None else got["current"][2]
                rows.append({"run": "/".join(Path(path).parts[-4:-2]), "record": rid[-6:], "steps": len(steps),
                             "treated": counts["treated"], "withheld": counts["withheld"],
                             **{rule: got[rule][0] for rule in RULES}, "text": text[:110]})
    if args.json:
        print(json.dumps({"trials": trials_seen, "promoted": total, "rows": rows}, indent=1))
        return 0
    print(f"replay: {len(paths)} ledgers, {trials_seen} records with coins; promoted under each rule: {total}")
    print(f"{'run':34s} {'rec':6s} {'treated':>8} {'withheld':>8}   " + " ".join(f"{r:>8}" for r in RULES))
    for r in rows:
        print(f"{r['run']:34s} {r['record']:6s} {r['treated'][1]:>3}/{r['treated'][0]:<4} {r['withheld'][1]:>3}/{r['withheld'][0]:<4}   "
              + " ".join(f"{('s' + str(r[rule])) if r[rule] else '-':>8}" for rule in RULES) + f"   {r['text']}")
    print(f"\nsimulation, {args.reps} paths per cell: promoted within 20 sessions / within 100")
    cells = [("null 0.1", 0.1, 0.1), ("null 0.5", 0.5, 0.5), ("null 0.9", 0.9, 0.9), ("null 1.0", 1.0, 1.0),
             ("1.0 vs 0.0", 1.0, 0.0), ("0.9 vs 0.1", 0.9, 0.1), ("0.8 vs 0.2", 0.8, 0.2), ("0.9 vs 0.5", 0.9, 0.5),
             ("1.0 vs 0.8", 1.0, 0.8), ("0.2 vs 0.8 (harm)", 0.2, 0.8)]
    print(f"{'':20s}" + "".join(f"{rule:>18}" for rule in RULES))
    for name, pt, pw in cells:
        cellsout = []
        for rule in RULES:
            w20, w100 = simulate(rule, pt, pw, 100, args.reps, random.Random(f"{args.seed}-{name}"))
            cellsout.append(f"{w20:>7.1%} / {w100:>6.1%}")
        print(f"{name:20s}" + "".join(f"{c:>18}" for c in cellsout))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
