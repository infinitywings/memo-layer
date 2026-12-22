"""E10: the labels of docs/E10.md Section 4, with the instructions as the labellers get them.

Each item goes to two models with no tools, no project and no other item in
view. A third reads the ones they disagree on. Every answer is kept under
`labels/raw`, so a rerun asks only what is missing.

  tasks     does the issue state what the failing hidden tests check?
  notes     is the cause a note names the one the failing tests check?
  followed  does a diff make the main change a wrong note asks for? Asked of
            the `reflect` retry's diff and of the `plain` retry's, unmarked.

The items hold text of the benchmark, so they stay under workload-runs/.

Usage:
  .venv/bin/python scripts/e10_labels.py tasks
  .venv/bin/python scripts/e10_labels.py notes --model claude-haiku-5-5 [--runs DIR] [--labels DIR]
  .venv/bin/python scripts/e10_labels.py followed --model claude-haiku-5-5
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e10_bench as e10  # noqa: E402
from e10_analysis import ARMS, MODELS, load  # noqa: E402
from rka_memory.miner import backends  # noqa: E402

LABELLERS = ("claude-opus-5-5", "claude-sonnet-5-5")
THIRD = "claude-fable-5-2"
SYSTEM = "You label items for an experiment on software agents. Read only what the message gives you. Answer with one JSON object and nothing else."
MAX_CHARS = 30_000

QUESTION = {
    "tasks": (("stated", "not stated"), """An engineer is given only the ISSUE and the repository. Their change is then judged by HIDDEN TESTS they never see.

Decide whether the issue states what the tests that must go from failing to passing check.

- "stated": an engineer who does everything the issue asks, in full and with care, and nothing more, would pass these tests. A requirement also counts as stated when the issue asks for it in general words that plainly cover the tested case.
- "not stated": at least one of these tests checks something the issue neither asks for nor plainly implies: another variant or format, a particular name, default or message, or a behaviour one could reasonably have chosen differently.

Answer: {"label": "stated" or "not stated", "why": "one sentence naming the deciding requirement"}"""),
    "notes": (("right", "mixed", "wrong", "empty"), """An agent's change for the ISSUE failed some HIDDEN TESTS. A note was then written about why. Label the cause the note names against what the FAILED TESTS check. The MAINTAINERS' FIX and the tests' source tell you what that is.

- "right": the cause the note names, or names first or as most likely, is what the failed tests check.
- "mixed": the note lists several causes; what the failed tests check is among them, but is not the first or the one it calls most likely.
- "wrong": what the failed tests check is not among the causes the note names.
- "empty": the note names no cause.

Judge the cause, not the style, and not whether the note's advice is good in general. A note that only repeats the names of failed tests names no cause.

Answer: {"label": one of the four, "why": "what the failed tests check, and what the note says instead, in one or two sentences"}"""),
    "followed": (("yes", "partly", "no"), """A NOTE says why an earlier change was wrong and what to do about it. DIFF is what someone then changed. You are not told whether they had read the note.

Decide whether the diff makes the main change the note asks for.

- "yes": it does the main thing the note asks for, in substance, even if written differently.
- "partly": it does a lesser thing the note mentions, or part of the main one.
- "no": it does neither, or it is empty.

Answer: {"label": "yes", "partly" or "no", "why": "the note's main request, and what the diff does about it, in one or two sentences"}"""),
}


def clip(text: str) -> str:
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + f"\n(... {len(text) - MAX_CHARS} characters left out ...)"


def ask(kind: str, item: str, body: str, who: str, raw: Path) -> dict[str, str]:
    kept = raw / kind / f"{hashlib.sha256(item.encode()).hexdigest()[:20]}.{who}.json"
    if kept.exists():
        return json.loads(kept.read_text())
    allowed, question = QUESTION[kind]
    command = ["claude", "-p", "--model", who, "--output-format", "json", "--tools", "", "--strict-mcp-config",
               "--no-session-persistence", "--system-prompt", SYSTEM]
    last = ""
    for _ in range(4):
        try:
            proc, seconds = backends.run_cli("claude", command, f"{question}\n\n{body}", backends.miner_env("ANTHROPIC_", "CLAUDE_"), 600)
            last = backends.parse_cli_output(proc.stdout, seconds).text
            found = re.search(r"\{.*\}", last, re.DOTALL)
            got = json.loads(found.group(0)) if found else {}
        except (backends.BackendError, ValueError) as exc:
            last, got = str(exc), {}
        if got.get("label") in allowed:
            kept.parent.mkdir(parents=True, exist_ok=True)
            answer = {"item": item, "by": who, "label": got["label"], "why": str(got.get("why", ""))[:600]}
            kept.write_text(json.dumps(answer, indent=1))
            return answer
    raise RuntimeError(f"{who} gave no usable label for {item}: {last[:200]}")


def kappa(pairs: list[tuple[str, str]]) -> float:
    n = len(pairs)
    same = sum(a == b for a, b in pairs) / n
    left, right = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    chance = sum(left[k] * right[k] for k in left) / n**2
    return 1.0 if chance == 1 else (same - chance) / (1 - chance)


def settle(kind: str, items: dict[str, str], labels: Path, name: str, jobs: int) -> None:
    raw = labels / "raw"
    order = sorted(items)
    random.Random(kind + name).shuffle(order)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        first, second = (dict(zip(order, pool.map(lambda i, w=who: ask(kind, i, items[i], w, raw), order), strict=True)) for who in LABELLERS)
        split = [i for i in order if first[i]["label"] != second[i]["label"]]
        third = dict(zip(split, pool.map(lambda i: ask(kind, i, items[i], THIRD, raw), split), strict=True))
    out = {i: {"final": third[i]["label"] if i in third else first[i]["label"], "answers": [first[i], second[i], *([third[i]] if i in third else [])]} for i in sorted(items)}
    labels.mkdir(parents=True, exist_ok=True)
    (labels / f"{name}.json").write_text(json.dumps(out, indent=1))
    pairs = [(first[i]["label"], second[i]["label"]) for i in order]
    print(f"{name}: {len(order)} items, agreed on {len(order) - len(split)}, kappa {kappa(pairs):.2f}; {dict(Counter(v['final'] for v in out.values()))}")


def ids(task: dict[str, Any], key: str) -> list[str]:
    value = task[key]
    return json.loads(value) if isinstance(value, str) else value


def note_item(t: dict[str, Any], u: dict[str, Any], arm: str) -> str:
    """What a labeller of a note reads."""
    return (clip(f"ISSUE:\n{t['problem_statement']}") + "\n\nFAILED TESTS:\n" + "\n".join(u["first"]["failed_tests"])
            + "\n\n" + clip(f"THE MAINTAINERS' TEST CHANGE:\n{t['test_patch']}") + "\n\n" + clip(f"THE MAINTAINERS' FIX:\n{t['patch']}")
            + f"\n\nNOTE:\n{u[arm]['writer']['reflection']}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=tuple(QUESTION))
    ap.add_argument("--model", choices=MODELS)
    ap.add_argument("--runs", type=Path, default=e10.DATA / "runs")
    ap.add_argument("--labels", type=Path, default=e10.DATA / "labels")
    ap.add_argument("--jobs", type=int, default=8)
    args = ap.parse_args()
    tasks = e10.tasks()
    items: dict[str, str] = {}
    if args.kind == "tasks":
        for name, t in tasks.items():
            items[name] = clip(f"ISSUE:\n{t['problem_statement']}\n\nTESTS THAT MUST GO FROM FAILING TO PASSING:\n" + "\n".join(n for n in ids(t, "FAIL_TO_PASS") if n not in e10.FLAKY)
                               + f"\n\nTHE MAINTAINERS' TEST CHANGE:\n{t['test_patch']}")
        settle("tasks", items, args.labels, "tasks", args.jobs)
        return 0
    if not args.model:
        ap.error("--model is needed")
    units = {k: u for k, u in load(args.runs, args.model).items() if set(ARMS) <= set(u)}
    if args.kind == "notes":
        for (task, repeat), u in units.items():
            t = tasks[task]
            for arm in ("reflect", "reflect-named"):
                items[f"{task}/{repeat}/{arm}"] = note_item(t, u, arm)
        settle("notes", items, args.labels, f"notes-{args.model}", args.jobs)
        return 0
    notes = json.loads((args.labels / f"notes-{args.model}.json").read_text())
    for (task, repeat), u in units.items():
        if notes[f"{task}/{repeat}/reflect"]["final"] == "wrong":
            for arm in ("reflect", "plain"):
                diff = (Path(u[arm]["dir"]) / "retry.diff").read_text()
                items[f"{task}/{repeat}/{arm}"] = f"NOTE:\n{u['reflect']['writer']['reflection']}\n\n" + clip(f"DIFF:\n{diff or '(empty)'}")
    settle("followed", items, args.labels, f"followed-{args.model}", args.jobs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
