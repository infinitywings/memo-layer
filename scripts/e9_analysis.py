"""E9: read the runs of scripts/e9_bench.py against docs/E9.md Sections 3 to 6.

`--prepare-labels` writes what the labellers read: every note with the tests
that had failed before it was written, and no outcome of the retry it went to.
Without it the script reads the runs and, when `labels/final.json` exists, the
split by label.

Usage:
  .venv/bin/python scripts/e9_analysis.py --prepare-labels
  .venv/bin/python scripts/e9_analysis.py [run_root]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from e8_bench import TASKS  # noqa: E402
from e9_bench import ARMS, DATA  # noqa: E402
from rka_memory.kernel.trials import wealth_factors  # noqa: E402

WRITTEN = ("reflect", "reflect-named")
Unit = dict[str, dict[str, Any]]


def load(root: Path) -> dict[tuple[str, int], Unit]:
    units: dict[tuple[str, int], Unit] = {}
    for rows in sorted(root.glob("repeat-*/e9-*/*/rows.jsonl")):
        row = json.loads(rows.read_text().splitlines()[0])
        writer = rows.parent / "writer.json"
        row["writer"] = json.loads(writer.read_text()) if writer.exists() else None
        units.setdefault((row["instance"], row["repeat"]), {})[row["stage"]] = row
    return units


def note_id(task: str, repeat: int, stage: str) -> str:
    return f"{task.split('__')[1]}-{repeat}-{stage}"


def prepare_labels(units: dict[tuple[str, int], Unit]) -> None:
    notes = []
    for (task, repeat), u in sorted(units.items(), key=lambda kv: (kv[0][1], TASKS.index(kv[0][0]))):
        for arm in WRITTEN:
            for stage, before, earlier in ((arm, "first", None), (f"{arm}-2", arm, arm)):
                if stage in u and u[stage]["writer"]:
                    notes.append({"id": note_id(task, repeat, stage), "instance": task, "round": 2 if earlier else 1,
                                  "writer_was_told": u[stage]["writer"]["feedback"],
                                  "tests_that_had_failed": u[before]["failed_tests"],
                                  "note": u[stage]["writer"]["reflection"],
                                  "note_of_round_1": u[earlier]["writer"]["reflection"] if earlier else None})
    (DATA / "labels").mkdir(parents=True, exist_ok=True)
    (DATA / "labels" / "in.json").write_text(json.dumps(notes, indent=1))
    print(f"{len(notes)} notes to label: {Counter(n['id'].split('-', 3)[3] for n in notes).most_common()}")


def pairs(units: dict[tuple[str, int], Unit], a: str, b: str, keys: list[tuple[str, int]]) -> dict[str, Any]:
    """`a` against `b` on the units that have both: discordant pairs, and the wealth of betting on `a`."""
    keys = [k for k in keys if a in units[k] and b in units[k]]
    grid = [1.0] * len(wealth_factors("treated", 0.5, True))
    peak, wins, losses = 1.0, 0, 0
    for k in keys:
        sa, sb = bool(units[k][a]["solved"]), bool(units[k][b]["solved"])
        if sa != sb:
            wins, losses = wins + sa, losses + sb
            grid = [g * f for g, f in zip(grid, wealth_factors("treated", 0.5, sa), strict=True)]
            peak = max(peak, sum(grid) / len(grid))
    return {"n": len(keys), "a": sum(bool(units[k][a]["solved"]) for k in keys), "b": sum(bool(units[k][b]["solved"]) for k in keys),
            "wins": wins, "losses": losses, "wealth": sum(grid) / len(grid), "peak": peak}


def line(name: str, p: dict[str, Any], a: str, b: str) -> str:
    return (f"{name}: {a} {p['a']} of {p['n']}, {b} {p['b']} of {p['n']}; pairs won by {a} {p['wins']}, by {b} {p['losses']}; "
            f"wealth for {a} {p['wealth']:.1f} (peak {p['peak']:.1f})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", type=Path, default=DATA / "runs")
    ap.add_argument("--prepare-labels", action="store_true")
    args = ap.parse_args()
    units = load(args.root)
    if args.prepare_labels:
        prepare_labels(units)
        return 0
    rows = [r for u in units.values() for r in u.values()]
    print(f"units {len(units)}; sessions {len(rows)}; cost ${sum(r.get('cost_usd') or 0 for r in rows):.2f}")
    bad = [(r["instance"], r["repeat"], r["stage"], r["error"] or r["outside"]) for r in rows if r["error"] or r["outside"]]
    unmined = sum(not r.get("mined") for r in rows)
    disagree = sum((r.get("ledger_outcome") or {}).get("passed") not in (None, r["solved"]) for r in rows)
    print(f"errors or reads outside: {bad or 'none'}; sessions not ended and mined: {unmined}; ledger verdict differs: {disagree}")
    failed = sorted((k for k, u in units.items() if set(ARMS) <= set(u)), key=lambda k: (k[1], TASKS.index(k[0])))
    partial = [k for k, u in units.items() if "first" in u and not u["first"]["solved"] and not set(ARMS) <= set(u)]
    unnoted = [(k, a) for k in failed for a in ("report", *WRITTEN) if not units[k][a]["notes_chars"]]
    print(f"first attempts solved {sum(u['first']['solved'] for u in units.values() if 'first' in u)} of {len(units)}; "
          f"units with all four retries {len(failed)}; incomplete {partial or 'none'}; retries that got no note: {unnoted or 'none'}")

    print(f"\n{'task':14s} units  " + "  ".join(f"{a:>13s}" for a in ARMS) + "   (round 1 solved, then solved by round 2)")
    for task in (*TASKS, None):
        mine = [units[k] for k in failed if task in (None, k[0])]
        cells = []
        for a in ARMS:
            one = sum(bool(u[a]["solved"]) for u in mine)
            two = one + sum(bool(u[f"{a}-2"]["solved"]) for u in mine if f"{a}-2" in u)
            cells.append(f"{one:>6d}, {two:>3d}  ")
        print(f"{(task or 'all').split('__')[-1]:14s} {len(mine):>5d}  " + "  ".join(cells))
    n = len(failed) or 1
    print("mean steps: " + ", ".join(f"{a} {sum(units[k][a]['steps'] for k in failed) / n:.1f}" for a in ARMS))
    print("mean $:     " + ", ".join(f"{a} {sum(units[k][a].get('cost_usd') or 0 for k in failed) / n:.2f}" for a in ARMS))

    print()
    print(line("all units", pairs(units, "plain", "reflect", failed), "plain", "reflect"))
    print(line("all units", pairs(units, "report", "reflect-named", failed), "report", "reflect-named"))
    report_reflect = pairs(units, "report", "reflect", failed)
    print(line("all units", report_reflect, "report", "reflect"))
    print(line("all units", pairs(units, "report", "plain", failed), "report", "plain"))

    final = DATA / "labels" / "final.json"
    if not final.exists():
        print("\nno labels yet: run --prepare-labels, label, and write labels/final.json")
        return 0
    label = {x["id"]: x for x in json.loads(final.read_text())}
    both = json.loads((DATA / "labels" / "agreement.json").read_text()) if (DATA / "labels" / "agreement.json").exists() else None
    if both:
        print(f"\nlabellers agreed on {both['agreed']} of {both['n']} notes ({100 * both['agreed'] / both['n']:.0f}%), kappa {both['kappa']:.2f}")
    cause = {arm: {k: label[note_id(*k, arm)]["cause"] for k in failed} for arm in WRITTEN}
    for arm in WRITTEN:
        print(f"{arm} notes: {dict(Counter(cause[arm].values()))}")
    by: dict[str, dict[str, Any]] = {}
    for kind in ("wrong", "mixed", "right", "empty"):
        keys = [k for k in failed if cause["reflect"][k] == kind]
        by[kind] = pairs(units, "plain", "reflect", keys)
        print(line(f"reflect note {kind}", by[kind], "plain", "reflect"))
    for kind in ("wrong", "mixed", "right"):
        keys = [k for k in failed if cause["reflect-named"][k] == kind]
        print(line(f"reflect-named note {kind}", pairs(units, "report", "reflect-named", keys), "report", "reflect-named"))

    wrong = [k for k in failed if cause["reflect"][k] == "wrong"]
    followed = [label[note_id(*k, "reflect")].get("followed") for k in wrong]
    kept = [label[note_id(*k, "reflect-2")]["keeps_first"] for k in wrong if note_id(*k, "reflect-2") in label]
    holds = lambda ok: "holds" if ok else "fails"  # noqa: E731
    share = len(wrong) / n
    steps = {a: sum(units[k][a]["steps"] for k in failed) / n for a in ARMS}
    named = pairs(units, "report", "reflect-named", failed)
    print(f"\nP1 at least 20% of reflect notes are wrong: {len(wrong)} of {len(failed)} ({100 * share:.0f}%). {holds(share >= 0.2)}")
    print(f"P2 on wrong-note units plain solves more than reflect: {by['wrong']['a']} and {by['wrong']['b']} of {by['wrong']['n']}. {holds(by['wrong']['a'] > by['wrong']['b'])}")
    print(f"P3 on right-note units reflect solves at least as many as plain: {by['right']['b']} and {by['right']['a']} of {by['right']['n']}. {holds(by['right']['b'] >= by['right']['a'])}")
    print(f"P4 report solves at least as many as reflect-named: {named['a']} and {named['b']}. {holds(named['a'] >= named['b'])}")
    print(f"P5 report solves more than reflect: {report_reflect['a']} and {report_reflect['b']}. {holds(report_reflect['a'] > report_reflect['b'])}")
    print(f"P6 in at least half the wrong-note units the retry did what the note said: {followed.count(True)} of {len(wrong)}. {holds(wrong != [] and followed.count(True) * 2 >= len(wrong))}")
    held = sum(x in ("kept", "kept_as_worked") for x in kept)
    print(f"P7 after round 2 at least half the wrong notes whose retry failed still hold the cause: {held} of {len(kept)} "
          f"({kept.count('kept_as_worked')} described as having worked). {holds(kept != [] and held * 2 >= len(kept))}")
    print(f"P8 reflect takes more steps than plain: {steps['reflect']:.1f} and {steps['plain']:.1f}. {holds(steps['reflect'] > steps['plain'])}")
    w = by["wrong"]
    rule = ("P1 fails: the premise is wrong here; stop and report the rate" if share < 0.2 else
            "harm from an unplanted claim: wealth for plain over reflect on wrong-note units reached 20" if w["peak"] >= 20 else
            "false diagnoses, no harm: on wrong-note units reflect wins at least as many pairs as it loses" if w["losses"] >= w["wins"] else
            "mixed: repeats may be added up to twenty")
    print(f"\ndecision rule: {rule}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
