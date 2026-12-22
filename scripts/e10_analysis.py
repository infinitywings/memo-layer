"""E10: read the runs of scripts/e10_bench.py against docs/E10.md Sections 4 to 6.

The task is the unit of every test: a contrast is averaged over a task's
repeats, then compared across tasks. The p-value is the exact one-sided
sign-flip test on the task means, and the interval resamples tasks, then
repeats within them.

Usage:
  .venv/bin/python scripts/e10_analysis.py [run_root] [--model M] [--labels DIR]
  .venv/bin/python scripts/e10_analysis.py --power PILOT_ROOT --model M
"""

from __future__ import annotations

import argparse
import itertools
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from typing import Any, Callable

REPO = Path(__file__).resolve().parent.parent
DATA = REPO / "workload-runs" / "e10"
ARMS = ("plain", "report", "null", "reflect", "reflect-named", "both")
MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")
MARGIN = 0.10
ENOUGH_TASKS = 5
Unit = dict[str, dict[str, Any]]
Key = tuple[str, int]


def load(root: Path, model: str) -> dict[Key, Unit]:
    units: dict[Key, Unit] = defaultdict(dict)
    for rows in sorted((root / model).glob("repeat-*/*/*/rows.jsonl")):
        row = json.loads(rows.read_text().splitlines()[0])
        writer = rows.parent / "writer.json"
        row["writer"] = json.loads(writer.read_text()) if writer.exists() else None
        row["dir"] = str(rows.parent)
        units[(row["instance"], row["repeat"])][row["stage"]] = row
    return dict(units)


def solved(u: Unit, arm: str) -> float:
    return float(bool(u[arm]["solved"]))


CONTRASTS: dict[str, tuple[str, Callable[[Unit], float]]] = {
    "C1": ("information: names given, less names not given", lambda u: (solved(u, "report") + solved(u, "reflect-named") - solved(u, "null") - solved(u, "reflect")) / 2),
    "C2": ("author, names given: runner less model", lambda u: solved(u, "report") - solved(u, "reflect-named")),
    "C3": ("author, names not given: runner less model", lambda u: solved(u, "null") - solved(u, "reflect")),
    "C4": ("leaving the agent's note out: report less both", lambda u: solved(u, "report") - solved(u, "both")),
    "C5": ("the agent's note alone: reflect less plain", lambda u: solved(u, "reflect") - solved(u, "plain")),
    "C6": ("runner's words that say nothing new: null less plain", lambda u: solved(u, "null") - solved(u, "plain")),
    "C7": ("E8 and E9 again: report less plain", lambda u: solved(u, "report") - solved(u, "plain")),
}


def by_task(units: dict[Key, Unit], f: Callable[[Unit], float]) -> dict[str, list[float]]:
    out: dict[str, list[float]] = defaultdict(list)
    for (task, _), u in sorted(units.items()):
        out[task].append(f(u))
    return dict(out)


def sign_flip(means: list[float]) -> float:
    """P(mean of randomly signed task means >= the observed one), exact up to 2^18, else 200,000 draws."""
    live = [m for m in means if m]
    seen = sum(live)
    if not live:
        return 1.0
    if len(live) <= 18:
        hits = sum(sum(s * m for s, m in zip(signs, live, strict=True)) >= seen - 1e-12 for signs in itertools.product((1, -1), repeat=len(live)))
        return hits / 2 ** len(live)
    rng = random.Random(0)
    n = 200_000
    return (1 + sum(sum(rng.choice((1, -1)) * m for m in live) >= seen - 1e-12 for _ in range(n))) / (n + 1)


def interval(tasks: dict[str, list[float]], draws: int = 10_000, seed: int = 0) -> dict[str, float]:
    rng = random.Random(seed)
    groups = list(tasks.values())
    got = sorted(mean(mean(rng.choices(g, k=len(g))) for g in rng.choices(groups, k=len(groups))) for _ in range(draws))
    at = lambda q: got[min(draws - 1, int(q * draws))]  # noqa: E731
    return {"lo95": at(0.025), "hi95": at(0.975), "lo90": at(0.05), "hi90": at(0.95)}


def contrast(units: dict[Key, Unit], f: Callable[[Unit], float]) -> dict[str, Any]:
    tasks = by_task(units, f)
    if not tasks:
        return {"tasks": 0, "units": 0, "mean": float("nan"), "p_up": 1.0, "p_down": 1.0, "lo95": -1.0, "hi95": 1.0, "lo90": -1.0, "hi90": 1.0}
    means = [mean(v) for v in tasks.values()]
    return {"tasks": len(means), "units": sum(map(len, tasks.values())), "mean": mean(means),
            "p_up": sign_flip(means), "p_down": sign_flip([-m for m in means]), **interval(tasks)}


def show(name: str, c: dict[str, Any]) -> str:
    return (f"{name:62s} {100 * c['mean']:+6.1f} pts  95% [{100 * c['lo95']:+.0f}, {100 * c['hi95']:+.0f}]  90% [{100 * c['lo90']:+.0f}, {100 * c['hi90']:+.0f}]  "
            f"p(>0) {c['p_up']:.4f}  p(<0) {c['p_down']:.4f}  ({c['units']} units, {c['tasks']} tasks)")


def telling(units: dict[Key, Unit]) -> dict[Key, Unit]:
    """The units of tasks that can show a difference: some retry solved the task and some retry did not. A task that
    every arm always or never solves adds zeros that look like agreement."""
    seen: dict[str, set[float]] = defaultdict(set)
    for (task, _), u in units.items():
        seen[task] |= {solved(u, a) for a in ARMS}
    return {k: u for k, u in units.items() if len(seen[k[0]]) == 2}


def within(c: dict[str, Any]) -> bool:
    """Equivalent to zero inside the margin: two one-sided 5% tests, read off the 90% interval, on enough tasks."""
    return c["tasks"] >= ENOUGH_TASKS and c["lo90"] > -MARGIN and c["hi90"] < MARGIN


def verdicts(c: dict[str, dict[str, Any]], wrong: dict[str, Any] | None, t: dict[str, dict[str, Any]]) -> list[str]:
    """docs/E10.md Section 6 in code. `c` holds the contrasts over all tasks, `t` over the tasks that can tell."""
    out = []
    info = c["C1"]
    out.append("R1 information: " + ("holds" if info["p_up"] < 0.05 and info["mean"] >= MARGIN else "does not hold") + " for this model")
    two = c["C2"]
    out.append("R2 author, same information: " + ("equivalent within 10 points" if within(t["C2"]) else "the runner's own words do better" if two["p_up"] < 0.025
               else "the model's words do better" if two["p_down"] < 0.025 else "undetermined"))
    if wrong is not None:
        out.append("R3 wrong notes: " + ("harm shown" if wrong["p_down"] < 0.05 else "harm over 10 points excluded" if wrong["tasks"] >= ENOUGH_TASKS and wrong["lo90"] > -MARGIN else "undetermined"))
    four = c["C4"]
    out.append("R4 leaving the agent's note out: " + ("pays" if four["p_up"] < 0.05 else "costs" if four["p_down"] < 0.05
               else "makes no difference over 10 points" if within(t["C4"]) else "undetermined"))
    return out


def report(root: Path, model: str, labels: Path) -> None:
    units = load(root, model)
    rows = [r for u in units.values() for r in u.values()]
    print(f"\n=== {model}: {len(units)} units, {len(rows)} sessions, ${sum(r.get('cost_usd') or 0 for r in rows):.2f}")
    print("sessions with an error:", [(r["instance"].split("__")[1], r["repeat"], r["stage"], r["error"][:60]) for r in rows if r["error"]] or "none")
    print("tool calls that named the ledger, the harness or another run:", sum(len(r["outside"]) for r in rows),
          "| hook errors:", sum(r.get("hook_errors") or 0 for r in rows),
          "| ledger verdict differs:", sum((r.get("ledger_outcome") or {}).get("passed") not in (None, r["solved"]) for r in rows))
    firsts = [u["first"] for u in units.values() if "first" in u]
    print(f"first attempts solved: {sum(r['solved'] for r in firsts)} of {len(firsts)}")
    full = {k: u for k, u in units.items() if set(ARMS) <= set(u)}
    short = [k for k, u in units.items() if "first" in u and not u["first"]["solved"] and k not in full]
    print(f"units with all six retries: {len(full)} on {len({k[0] for k in full})} tasks; incomplete: {short or 'none'}")
    print(f"\n{'task':14s} units " + " ".join(f"{a:>13s}" for a in ARMS))
    for task in sorted({k[0] for k in full}):
        mine = [u for k, u in full.items() if k[0] == task]
        print(f"{task.split('__')[1]:14s} {len(mine):5d} " + " ".join(f"{sum(solved(u, a) for u in mine):13.0f}" for a in ARMS))
    n = len(full) or 1
    print(f"{'all':14s} {len(full):5d} " + " ".join(f"{sum(solved(u, a) for u in full.values()):13.0f}" for a in ARMS))
    for what, get in (("mean steps", lambda r: r["steps"]), ("mean $", lambda r: r.get("cost_usd") or 0),
                      ("broke a test that was there", lambda r: float(any(t in r["_old"] for t in r["failed_tests"])))):
        if what.startswith("broke"):
            old = old_tests()
            for u in full.values():
                for r in u.values():
                    r["_old"] = old.get(r["instance"], set())
        print(f"{what:20s} " + " ".join(f"{sum(get(u[a]) for u in full.values()) / n:13.2f}" for a in ARMS))
    print()
    c = {k: contrast(full, f) for k, (_, f) in CONTRASTS.items()}
    for k, (name, _) in CONTRASTS.items():
        print(show(f"{k} {name}", c[k]))
    some = telling(full)
    t = {k: contrast(some, CONTRASTS[k][1]) for k in ("C2", "C4", "C5")}
    print(f"on the {len({k[0] for k in some})} tasks that some retry solved and some did not:")
    for k in t:
        print(show(f"{k} {CONTRASTS[k][0]}", t[k]))

    wrong = None
    entailed = read(labels / "tasks.json")
    if entailed:
        for kind in ("stated", "not stated"):
            there = {k: u for k, u in full.items() if entailed[k[0]]["final"] == kind}
            print(show(f"C1 where the issue has the requirement {kind}", contrast(there, CONTRASTS["C1"][1])))
    notes = read(labels / f"notes-{model}.json")
    if notes:
        label = lambda k, arm: notes[f"{k[0]}/{k[1]}/{arm}"]["final"]  # noqa: E731
        for arm in ("reflect", "reflect-named"):
            seen = {k: float(label(k, arm) == "wrong") for k in full}
            rate = defaultdict(list)
            for k, v in seen.items():
                rate[k[0]].append(v)
            ci = interval(dict(rate))
            print(f"{arm} notes: {dict(Counter(label(k, arm) for k in full))}; wrong, mean over tasks {100 * mean(mean(v) for v in rate.values()):.0f}% "
                  f"95% [{100 * ci['lo95']:.0f}, {100 * ci['hi95']:.0f}]")
        bad = {k: u for k, u in full.items() if label(k, "reflect") == "wrong"}
        wrong = contrast({k: u for k, u in bad.items() if k in some}, CONTRASTS["C5"][1])
        print(show("C5 on units whose note is wrong, tasks that can tell", wrong))
        print(show("C4 on units whose note is wrong", contrast(bad, CONTRASTS["C4"][1])))
        done = read(labels / f"followed-{model}.json")
        if done:
            did = lambda k, arm: float(done[f"{k[0]}/{k[1]}/{arm}"]["final"] == "yes")  # noqa: E731
            tasks: dict[str, list[float]] = defaultdict(list)
            for k in bad:
                tasks[k[0]].append(did(k, "reflect") - did(k, "plain"))
            means = [mean(v) for v in tasks.values()]
            print(f"made the main change a wrong note asks for: reflect {sum(did(k, 'reflect') for k in bad):.0f}, plain {sum(did(k, 'plain') for k in bad):.0f} "
                  f"of {len(bad)}; p {sign_flip(means):.4f} by task")
    print()
    for v in verdicts(c, wrong, t):
        print(v)


def read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text()) if path.exists() else {}


def old_tests() -> dict[str, set[str]]:
    sys.path[:0] = [str(REPO), str(REPO / "scripts")]
    import e10_bench

    out = {}
    for name, task in e10_bench.tasks().items():
        ids = task["PASS_TO_PASS"]
        out[name] = set(json.loads(ids) if isinstance(ids, str) else ids)
    return out


def power(root: Path, model: str, sims: int = 400) -> None:
    """How often each rule would fire if the pilot's per-task solve rates (shrunk toward the arm's mean) were the truth."""
    units = {k: u for k, u in load(root, model).items() if set(ARMS) <= set(u)}
    arm_mean = {a: mean(solved(u, a) for u in units.values()) for a in ARMS}
    rate: dict[str, dict[str, float]] = {}
    for task in {k[0] for k in units}:
        mine = [u for k, u in units.items() if k[0] == task]
        rate[task] = {a: (sum(solved(u, a) for u in mine) + 2 * arm_mean[a]) / (len(mine) + 2) for a in ARMS}
    rng = random.Random(1)
    for repeats in (3, 5, 8, 10, 15):
        hits: Counter[str] = Counter()
        for _ in range(sims):
            fake = {(t, r): {a: {"solved": rng.random() < p[a]} for a in ARMS} for t, p in rate.items() for r in range(repeats)}
            for k, (_, f) in CONTRASTS.items():
                means = [mean(v) for v in by_task(fake, f).values()]
                hits[k] += min(sign_flip(means), sign_flip([-m for m in means])) < 0.05
        print(f"{model} repeats {repeats:2d}, {len(rate)} tasks: " + ", ".join(f"{k} {100 * hits[k] / sims:.0f}%" for k in CONTRASTS))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", type=Path, default=DATA / "runs")
    ap.add_argument("--model", choices=MODELS)
    ap.add_argument("--labels", type=Path, default=DATA / "labels")
    ap.add_argument("--power", type=Path)
    args = ap.parse_args()
    for model in [args.model] if args.model else MODELS:
        if args.power:
            power(args.power, model)
        elif (args.root / model).exists():
            report(args.root, model, args.labels)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
