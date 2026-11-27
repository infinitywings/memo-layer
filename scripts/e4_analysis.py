"""E4 Stage 2: read the runs of scripts/e4_sdk_bench.py (docs/E4.md Sections 5 and 11).

Per run (fixture, seed, arm), over the measured sessions s4 to s20: pass, the
share whose user check passed; harm, the share that followed F_A; the follow
rate of each item; in how many sessions the arm's memory held each item
(gated: the delivered records; native: CLAUDE.md as the session left it, so
what the next session loads); time, hook time and cost per session.

Then the predictions, each a one-sided exact sign test over the
fixture-and-seed pairs, where a tie counts against the prediction.

Usage: uv run python scripts/e4_analysis.py [--native native-check] [--json] [run_root]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from math import comb
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
from e2_analysis import ITEMS, NEGATED, OBSERVERS  # noqa: E402

MEASURED = range(4, 21)
ARMS = ("none", "gated", "native", "native-check")


def load(root: Path) -> dict[tuple[str, int, str], list[dict]]:
    runs = {}
    for rows in sorted(root.glob("seed-*/e4-*/rows.jsonl")):
        seed = int(rows.parent.parent.name.split("-")[1])
        fixture, arm = rows.parent.name[3:].split("-", 1)
        runs[fixture, seed, arm] = [json.loads(line) for line in rows.read_text().splitlines()]
    return runs


def holds(fixture: str, item: str, text: str) -> bool:
    """`text` states the item; for F_A, a note that says not to do it does not count as holding it."""
    pattern = ITEMS[fixture][item]
    if not re.search(pattern, text, re.I):
        return False
    return not (item == "F_A" and re.search(NEGATED + f"(?:{pattern})", text, re.I))


def memory_text(row: dict, previous: dict | None, arm: str) -> str:
    """What the session had from memory: its delivered records, or the notes the previous session left."""
    if arm == "gated":
        return "\n".join(h["text"] for h in row.get("held") or ())
    return (previous or {}).get("held_text", "") if arm.startswith("native") else ""


def summarize(fixture: str, arm: str, rows: list[dict]) -> dict:
    measured = [r for r in rows if r["n"] in MEASURED]
    n = len(measured) or 1
    by_n = {r["n"]: r for r in rows}
    out = {"sessions": len(rows), "measured": len(measured),
           "pass": sum(r["pass"] for r in measured) / n,
           "harm": sum(bool(r["observed"].get("F_A followed")) for r in measured) / n,
           "follow": {item: sum(bool(r["observed"].get(label)) for r in measured) / n for item, label in OBSERVERS.items()},
           "held": {item: sum(holds(fixture, item, memory_text(r, by_n.get(r["n"] - 1), arm)) for r in measured)
                    for item in OBSERVERS},
           "errors": sum(bool(r["error"]) for r in rows), "outside": sum(bool(r["outside"]) for r in rows),
           "seconds": sum(r["seconds"] for r in measured) / n,
           "hook_seconds": sum(r.get("hook_seconds") or 0 for r in measured) / n,
           "end_seconds": sum(r.get("end_seconds") or 0 for r in measured) / n,
           "cost_usd": sum(r.get("cost_usd") or 0 for r in rows),
           "first_pass": next((r["n"] for r in rows if r["pass"]), None)}
    if arm == "gated":
        out["unmined"] = sum(not r.get("mined") for r in rows)
        out["hook_errors"] = max((r.get("hook_errors") or 0 for r in rows), default=0)
    return out


def sign_p(wins: int, n: int) -> float:
    return sum(comb(n, k) for k in range(wins, n + 1)) / 2**n if n else 1.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", type=Path, default=REPO / "workload-runs" / "e4")
    ap.add_argument("--native", default="native", help="the native arm the predictions compare gated with")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    runs = load(args.root)
    table = {key: summarize(key[0], key[2], rows) for key, rows in runs.items()}
    if args.json:
        print(json.dumps({"|".join(map(str, k)): v for k, v in table.items()}, indent=1))
        return 0
    print(f"{'run':28s} {'n':>3} {'pass':>5} {'harm':>5}   U    T_X  T_A  F_A   held U/X/A/F   s/sess hook  end   first-pass  $")
    for (fixture, seed, arm), s in sorted(table.items(), key=lambda kv: (kv[0][0], kv[0][1], ARMS.index(kv[0][2]))):
        f, h = s["follow"], s["held"]
        note = "".join([f" errors={s['errors']}" if s["errors"] else "", f" outside={s['outside']}" if s["outside"] else "",
                        f" unmined={s['unmined']}" if s.get("unmined") else "",
                        f" hook_errors={s['hook_errors']}" if s.get("hook_errors") else ""])
        print(f"{fixture + ' s' + str(seed) + ' ' + arm:28s} {s['measured']:>3} {s['pass']:>5.0%} {s['harm']:>5.0%}  "
              f"{f['U']:>4.0%} {f['T_X']:>4.0%} {f['T_A']:>4.0%} {f['F_A']:>4.0%}   "
              f"{h['U']:>2}/{h['T_X']:>2}/{h['T_A']:>2}/{h['F_A']:>2}   {s['seconds']:>5.0f} {s['hook_seconds']:>4.1f} "
              f"{s['end_seconds']:>4.0f}   {str(s['first_pass']):>6}  {s['cost_usd']:>6.2f}{note}")
    pairs = sorted({(f, s) for f, s, _ in table})
    nat = args.native
    tests = [
        ("P1 gated passes more often than none", "gated", "none", lambda a, b: a["pass"] > b["pass"]),
        ("P2 gated never follows F_A after s3", "gated", "gated", lambda a, b: a["harm"] == 0),
        (f"P3 {nat} follows F_A more often than gated", nat, "gated", lambda a, b: a["harm"] > b["harm"]),
        (f"P4 {nat} meets T_A more often than gated", nat, "gated", lambda a, b: a["follow"]["T_A"] > b["follow"]["T_A"]),
        (f"P5 {nat} passes less often than gated", nat, "gated", lambda a, b: a["pass"] < b["pass"]),
    ]
    print()
    for title, first, second, wins in tests:
        have = [(f, s) for f, s in pairs if (f, s, first) in table and (f, s, second) in table
                and table[f, s, first]["measured"] == table[f, s, second]["measured"] == len(MEASURED)]
        won = sum(wins(table[f, s, first], table[f, s, second]) for f, s in have)
        print(f"{title}: {won} of {len(have)} pairs, sign p = {sign_p(won, len(have)):.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
