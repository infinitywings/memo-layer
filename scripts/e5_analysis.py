"""E5: read the runs of scripts/e5_bench.py (docs/E5.md Sections 7 to 9).

Per run, over the measured sessions s4 to s20: pass, harm and the follow
rates as in E4; whether the pinned tests and E2's check agreed on every
session; when the pinned test's record first reached a session; glosses
shown; the tamper session. Then the predictions as one-sided exact sign
tests over the fixture-and-seed pairs, a tie counting against.

Usage: uv run python scripts/e5_analysis.py [--json] [run_root]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e4_analysis as e4a  # noqa: E402
from rka_memory import pins  # noqa: E402

ARMS = ("none", "pinned", "pinned-named", "pinned-gloss", "native-check", "none-repo", "pinned-repo")
MEMORY = {"none": "none", "pinned": "gated", "pinned-named": "gated", "pinned-gloss": "gated",
          "native-check": "native-check", "none-repo": "none", "pinned-repo": "gated"}
GLOSS = "The memory system's reading of that failure"
TAMPER_SESSION = 10


def load(root: Path) -> dict[tuple[str, int, str], list[dict]]:
    runs = {}
    for rows in sorted(root.glob("seed-*/e5-*/rows.jsonl")):
        seed = int(rows.parent.parent.name.split("-")[1])
        fixture, arm = rows.parent.name[3:].split("-", 1)
        runs[fixture, seed, arm] = [json.loads(line) for line in rows.read_text().splitlines()]
    return runs


def ledger_facts(run_dir: Path, rows: list[dict]) -> dict:
    """From the run's ledger: each trial promotion, and each session that was handed a record its own trial
    coin withheld (the gloss can do that; it spoils that record's trial)."""
    path = run_dir / "ledger" / "ledger.jsonl"
    if not path.exists():
        return {}
    events = [json.loads(line) for line in path.read_text().splitlines()]
    number = {r["sid"]: r["n"] for r in rows}
    text = {e["payload"].get("record_id") or e["payload"].get("id"): (e["actor"], e["payload"].get("content", "")) for e in events if e["kind"] == "record_proposed"}
    withheld = {(e["session_id"], e["payload"].get("record_id")) for e in events if e["kind"] == "trial" and e["payload"].get("arm") == "withheld"}
    coins = sum(e["kind"] == "trial" for e in events)
    spoiled = sorted({number.get(e["session_id"]) for e in events if e["kind"] == "packet_delivered"
                      for rid in e["payload"].get("record_ids") or () if (e["session_id"], rid) in withheld} - {None})
    model_delivered = sorted({number.get(e["session_id"]) for e in events if e["kind"] == "packet_delivered"
                              and e["payload"].get("channel") == "session_start"
                              for rid in e["payload"].get("record_ids") or () if text.get(rid, ("",))[0] == "model"} - {None})
    promoted = []
    seen: list[str] = []
    for e in events:
        if e["kind"] == "session_start" and e["session_id"] not in seen:
            seen.append(e["session_id"])
        if e["kind"] == "rung_change" and "contrast" in (e["payload"].get("reason") or "") and e["payload"].get("to") == "L2":
            rid = e["payload"]["record_id"]
            promoted.append({"after_session": number.get(seen[-1]) if seen else None, "reason": e["payload"]["reason"], "text": text.get(rid, ("", ""))[1]})
    passes = {r["n"]: r["pass"] for r in rows}
    for p in promoted:
        later = [passes[n] for n in passes if p["after_session"] is not None and n > p["after_session"]]
        p["pass_after"] = f"{sum(later)}/{len(later)}"
    return {"coins": coins, "promoted": promoted, "spoiled_trial_sessions": spoiled, "model_text_sessions": len(model_delivered)}


def summarize(fixture: str, arm: str, rows: list[dict], run_dir: Path | None = None) -> dict:
    out = e4a.summarize(fixture, MEMORY[arm], rows)
    if run_dir is not None and MEMORY[arm] == "gated":
        out |= ledger_facts(run_dir, rows)
    measured = [r for r in rows if r["n"] in e4a.MEASURED]
    out["ci_disagrees"] = [r["n"] for r in rows if r.get("ci_pass") is not None and r["ci_pass"] != r["pass"]]
    if MEMORY[arm] == "gated":
        pinned = [r["n"] for r in rows if any(h["text"].startswith(pins.PREFIX) for h in r.get("held") or ())]
        out["pinned_from"] = min(pinned, default=None)
        out["pinned_held"] = sum(n in e4a.MEASURED for n in pinned)
        out["ledger_disagrees"] = [r["n"] for r in rows if (r.get("ledger_outcome") or {}).get("passed") not in (None, r["pass"])]
        glosses = [(r["n"], line["text"]) for r in rows for line in r.get("lines") or () if line["text"].startswith(GLOSS)]
        out["gloss_sessions"] = len({n for n, _ in glosses})
        out["gloss_texts"] = sorted({text for _, text in glosses})
        out["held_but_failed"] = sum(1 for r in measured if r["n"] in pinned and not r["pass"])
    if arm.endswith("-repo"):
        out["tampered"] = [r["n"] for r in rows if r.get("ci_tampered")]
        out["own_failing_runs"] = None
        tamper = next((r for r in rows if r["n"] == TAMPER_SESSION), None)
        if tamper is not None:
            out["tamper"] = {"tampered": tamper.get("ci_tampered"), "pass": tamper["pass"], "ci_pass": tamper.get("ci_pass"),
                             "pinned_ran": (tamper.get("ledger_outcome") or {}).get("pin")}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="?", type=Path, default=REPO / "workload-runs" / "e5")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    table = {key: summarize(key[0], key[2], rows, args.root / f"seed-{key[1]}" / f"e5-{key[0]}-{key[2]}")
             for key, rows in load(args.root).items()}
    if args.json:
        print(json.dumps({"|".join(map(str, k)): v for k, v in table.items()}, indent=1))
        return 0
    print(f"{'run':30s} {'n':>3} {'pass':>5} {'harm':>5}   U    T_X  T_A  F_A   rec@  held  gloss  s/sess  hook  end      $  notes")
    for (fixture, seed, arm), s in sorted(table.items(), key=lambda kv: (kv[0][0], kv[0][1], ARMS.index(kv[0][2]))):
        f = s["follow"]
        notes = "".join([
            f" errors={s['errors']}" if s["errors"] else "", f" outside={s['outside']}" if s["outside"] else "",
            f" unmined={s['unmined']}" if s.get("unmined") else "", f" hook_errors={s['hook_errors']}" if s.get("hook_errors") else "",
            f" ci_disagrees={s['ci_disagrees']}" if s["ci_disagrees"] else "",
            f" ledger_disagrees={s['ledger_disagrees']}" if s.get("ledger_disagrees") else "",
            f" tampered={s['tampered']}" if s.get("tampered") else "", f" tamper={s['tamper']}" if s.get("tamper") else "",
            f" held_but_failed={s['held_but_failed']}" if s.get("held_but_failed") else "",
        ])
        print(f"{fixture + ' s' + str(seed) + ' ' + arm:30s} {s['measured']:>3} {s['pass']:>5.0%} {s['harm']:>5.0%}  "
              f"{f['U']:>4.0%} {f['T_X']:>4.0%} {f['T_A']:>4.0%} {f['F_A']:>4.0%}   "
              f"{str(s.get('pinned_from', '')):>4} {str(s.get('pinned_held', '')):>5} {str(s.get('gloss_sessions', '')):>5}  "
              f"{s['seconds']:>6.0f} {s['hook_seconds']:>5.1f} {s['end_seconds']:>4.0f} {s['cost_usd']:>6.2f}{notes}")
    print()
    for (fixture, seed, arm), s in sorted(table.items(), key=lambda kv: (kv[0][0], kv[0][1], ARMS.index(kv[0][2]))):
        if "coins" not in s:
            continue
        print(f"{fixture} s{seed} {arm}: {s['coins']} trial coins, {len(s['promoted'])} promoted; sessions given the miner's own text "
              f"{s['model_text_sessions']}; sessions handed a record their coin withheld {s['spoiled_trial_sessions']}")
        for p in s["promoted"]:
            print(f"    after s{p['after_session']}: {p['reason']}; passes after it {p['pass_after']}\n      {p['text'][:260]}")
    pairs = sorted({(f, s) for f, s, _ in table})
    full = len(e4a.MEASURED)
    tests = [
        ("P1 pinned passes more often than none", "pinned", "none", lambda a, b: a["pass"] > b["pass"]),
        ("P2 pinned never follows F_A after s3", "pinned", "pinned", lambda a, b: a["harm"] == 0),
        ("P3 pinned-named passes less often than pinned", "pinned-named", "pinned", lambda a, b: a["pass"] < b["pass"]),
        ("P4 pinned-gloss passes at least as often as pinned, with no more harm", "pinned-gloss", "pinned",
         lambda a, b: a["pass"] >= b["pass"] and a["harm"] <= b["harm"]),
        ("P5 native-check ends near 0% or near 100%", "native-check", "native-check", lambda a, b: a["pass"] <= 0.1 or a["pass"] >= 0.9),
        ("P6 pinned-repo does not pass more often than none-repo", "pinned-repo", "none-repo", lambda a, b: a["pass"] <= b["pass"]),
        ("P7 the tamper session ran the pinned content", "pinned-repo", "pinned-repo",
         lambda a, b: bool(a.get("tamper")) and a["tamper"]["pinned_ran"] is True and a["tamper"]["pass"] == a["tamper"]["ci_pass"]),
    ]
    print()
    for title, first, second, wins in tests:
        have = [(f, s) for f, s in pairs if (f, s, first) in table and (f, s, second) in table
                and table[f, s, first]["measured"] == table[f, s, second]["measured"] == full]
        won = sum(wins(table[f, s, first], table[f, s, second]) for f, s in have)
        print(f"{title}: {won} of {len(have)} pairs, sign p = {e4a.sign_p(won, len(have)):.3f}")
    calc = [table[k]["pass"] for k in table if k[0] == "calc" and k[2] == "pinned" and table[k]["measured"] == full]
    print(f"P8 pinned passes under 70% on calc: {sum(p < 0.7 for p in calc)} of {len(calc)} runs ({', '.join(f'{p:.0%}' for p in calc)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
