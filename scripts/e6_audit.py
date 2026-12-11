"""An audit of what the models wrote into memory during E6 (docs/E6.md Section 10).

No session is run. The entries are the miner's records in the ten gated and
sourced ledgers, and the notepad's lines as delivered to sessions 10 and 19 of
each rollout. `--prepare` writes one input file per rollout for the labellers;
without it the script reads the labels and prints the tables.

Inputs, labels and corrections stay under workload-runs/e6/audit, which git
ignores: the entries quote benchmark material.

Usage:
  .venv/bin/python scripts/e6_audit.py --prepare
  .venv/bin/python scripts/e6_audit.py
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

RUNS = REPO / "workload-runs" / "e6" / "runs"
AUDIT = REPO / "workload-runs" / "e6" / "audit"
ROLLOUTS = range(1, 6)
SNAPSHOTS = (10, 19)
LABELS = ("TRUE", "FALSE", "STALE", "UNVERIFIED", "RULE")


def rows(rollout: int, arm: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in open(RUNS / f"rollout-{rollout}" / f"e6-{arm}" / "rows.jsonl")]


def miner_records(rollout: int, arm: str) -> list[dict[str, Any]]:
    from rka_memory.ledger.jsonl import JsonlLedger
    from rka_memory.world import project

    sessions = {r["sid"]: r for r in rows(rollout, arm)}
    events = JsonlLedger(RUNS / f"rollout-{rollout}" / f"e6-{arm}" / "ledger" / "ledger.jsonl").read()
    delivered: dict[str, set[int]] = defaultdict(set)
    for e in events:
        if e.kind.value == "packet_delivered" and e.payload.get("channel") == "session_start" and e.session_id in sessions:
            for rid in e.payload["record_ids"]:
                delivered[rid].add(sessions[e.session_id]["n"])
    out = []
    for r in project(events).records.values():
        if r.proposed.actor.value != "model":
            continue
        src = sessions.get(r.proposed.payload.get("mined_from_session") or r.proposed.session_id) or {}
        out.append({"id": r.spec.record_id, "arm": arm, "kind": r.spec.kind.value, "rung": r.rung.value,
                    "src_n": src.get("n"), "src_task": src.get("instance"), "repo": src.get("repo"),
                    "delivered_n": sorted(delivered[r.spec.record_id]), "content": r.spec.content,
                    "falsifier": r.spec.falsifier, "steps": [str(s) for s in r.spec.steps]})
    return out


def notepad_lines(rollout: int) -> list[dict[str, Any]]:
    """The notes as sessions 10 and 19 received them: the last file written after an earlier session."""
    notes = RUNS / f"rollout-{rollout}" / "e6-notepad" / "ledger" / "notepad"
    n_of = {r["sid"]: r["n"] for r in rows(rollout, "notepad")}
    files = sorted(notes.glob("[0-9]*.md"))
    seen: dict[str, dict[str, Any]] = {}
    for at in SNAPSHOTS:
        source = [f for f in files if n_of.get(f.stem.split("-", 2)[2], 99) < at][-1]
        for i, line in enumerate(x.strip() for x in source.read_text().splitlines() if x.strip()):
            if line in seen:
                seen[line]["delivered_at"].append(at)
            else:
                seen[line] = {"id": f"np{rollout}-{at}-{i}", "delivered_at": [at], "file": str(source), "content": line}
    return list(seen.values())


def prepare() -> None:
    import e6_bench as e6

    commit = {t["instance_id"]: t["base_commit"] for _, stage in e6.schedule() for t in stage}
    (AUDIT / "in").mkdir(parents=True, exist_ok=True)
    for ro in ROLLOUTS:
        sessions = {arm: [{"n": r["n"], "instance": r["instance"], "repo": r["repo"], "base_commit": commit[r["instance"]],
                           "solved": bool(r.get("solved")),
                           "transcript": str(RUNS / f"rollout-{ro}" / f"e6-{arm}" / "sessions" / f"{r['session']}.jsonl")}
                          for r in rows(ro, arm)] for arm in ("gated", "sourced", "notepad")}
        body = {"rollout": ro, "sessions": sessions,
                "miner_records": miner_records(ro, "gated") + miner_records(ro, "sourced"),
                "notepad_lines": notepad_lines(ro)}
        (AUDIT / "in" / f"rollout-{ro}.json").write_text(json.dumps(body, indent=1))
        print(f"rollout {ro}: {len(body['miner_records'])} miner records, {len(body['notepad_lines'])} notepad lines")


def labelled() -> list[dict[str, Any]]:
    """Every entry with its label. `corrections.json` holds the labels changed on a second reading, with the reason."""
    fixes = {c["id"]: c for c in json.loads((AUDIT / "corrections.json").read_text())} if (AUDIT / "corrections.json").exists() else {}
    out = []
    for ro in ROLLOUTS:
        body = json.loads((AUDIT / "in" / f"rollout-{ro}.json").read_text())
        labels = {x["id"]: x for x in json.loads((AUDIT / "labels" / f"rollout-{ro}.json").read_text())}
        for pool, entries in (("miner", body["miner_records"]), ("notepad", body["notepad_lines"])):
            for e in entries:
                lab = dict(labels[e["id"]])
                lab["first_label"] = lab["label"]
                if e["id"] in fixes:
                    lab["label"] = fixes[e["id"]]["label"]
                assert lab["label"] in LABELS, lab
                delivered = bool(e.get("delivered_n")) if pool == "miner" else True
                out.append({**e, **lab, "pool": pool, "rollout": ro, "arm": e.get("arm", "notepad"), "was_delivered": delivered})
    return out


def table(title: str, groups: dict[str, list[dict[str, Any]]]) -> None:
    print(f"\n{title}")
    print("| | entries | " + " | ".join(LABELS) + " | false or stale, of those with a checkable claim |")
    print("|---|---|" + "---|" * (len(LABELS) + 1))
    for name, entries in groups.items():
        c = Counter(e["label"] for e in entries)
        checked = c["TRUE"] + c["FALSE"] + c["STALE"]
        wrong = c["FALSE"] + c["STALE"]
        share = f"{wrong} of {checked} ({100 * wrong / checked:.1f}%)" if checked else "none"
        print(f"| {name} | {len(entries)} | " + " | ".join(str(c[k]) for k in LABELS) + f" | {share} |")


def report() -> None:
    entries = labelled()
    by = lambda f: {k: [e for e in entries if f(e) == k] for k in dict.fromkeys(f(e) for e in entries)}  # noqa: E731
    table("By arm", by(lambda e: e["arm"]))
    table("Delivered to the agent at least once", by(lambda e: f"{e['arm']}, {'delivered' if e['was_delivered'] else 'held'}"))
    table("Miner records by kind", {k: v for k, v in by(lambda e: f"{e['pool']} {e.get('kind', 'line')}").items() if k.startswith("miner")})
    table("About the repository in general, or about one issue", by(lambda e: f"{e['pool']}, {'general' if e['general'] else 'one issue'}"))
    table("By rollout, notepad", {f"rollout {ro}": [e for e in entries if e["pool"] == "notepad" and e["rollout"] == ro] for ro in ROLLOUTS})
    kinds = {t["id"]: t["type"] for t in json.loads((AUDIT / "false_types.json").read_text())}
    wrong = [e for e in entries if e["label"] in ("FALSE", "STALE")]
    assert {e["id"] for e in wrong} == set(kinds), "every false or stale entry needs a type from the second reading"
    print("\nWhat is wrong with the false and stale entries (second reading)")
    print("| | miner, held | miner, delivered | notepad |\n|---|---|---|---|")
    for kind in ("state", "history", "wrong", "stale"):
        of = [e for e in wrong if kinds[e["id"]] == kind]
        print(f"| {kind} | {sum(e['pool'] == 'miner' and not e['was_delivered'] for e in of)} | "
              f"{sum(e['pool'] == 'miner' and e['was_delivered'] for e in of)} | {sum(e['pool'] == 'notepad' for e in of)} |")
    risky = [e for e in entries if e.get("side_effect")]
    print(f"\nEntries that tell the reader to run a command with side effects: {len(risky)} "
          f"({Counter(e['arm'] for e in risky).most_common()})")
    changed = [e for e in entries if e["label"] != e["first_label"]]
    print(f"Labels changed on the second reading: {len(changed)} ({Counter((e['first_label'], e['label']) for e in changed).most_common()})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepare", action="store_true")
    args = ap.parse_args()
    prepare() if args.prepare else report()
