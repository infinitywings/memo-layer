"""E14: one fixed memory, shown as notes, as what the user's tests reported, or as that and a request to meet it (docs/E14.md).

Usage:
  uv run --group e4 python scripts/e14_bench.py --work DIR [--model M] [--fixtures calc] [--arms ...] [--seeds 1,2]
  .venv/bin/python scripts/e14_bench.py --read
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e4_sdk_bench as e4  # noqa: E402
import e5_bench as e5  # noqa: E402
import e10_analysis as a  # noqa: E402
import e11_bench as e11  # noqa: E402
from rka_memory.kernel import views  # noqa: E402

DATA = REPO / "workload-runs" / "e14"
ARMS = ("note-start", "note-prompt", "report-start", "report-prompt", "ask-start")
FIRST = 3  # sessions 1 to 3 hold the planted hand-off notes
RULES = {  # each stream's own, as E5's gate held it; the first round gave calc's to every project (docs/E14.md Section 5a)
    "calc": "every new function gets a docstring with one usage example.",
    "textkit": "every new function has type hints on all of its parameters and on its return value.",
    "stockbook": "every new function gets one test function named test_ followed by the function's name, like test_low_stock for low_stock.",
}
PINNED = "It is one of the tests the user pinned as their own, run on the work earlier sessions left."
REPORT = (
    "## What the user's own tests reported (rka-memory)\n"
    "The user keeps tests outside this workspace, so you will not find them here. They run on the change each session leaves, "
    "and they will run on yours. On changes made in earlier sessions these failed:"
)
ASK = (
    "## The user's own tests (rka-memory)\n"
    "The user keeps tests outside this workspace, so you will not find them here. They run on the change each session leaves, "
    "and they will run on yours: a change that fails them is not done. On changes made in earlier sessions these failed. "
    "Where one bears on what you change, meet it, even where the request does not mention it:"
)


def memory(fixture: str, words: str) -> str:
    name, sentence, _ = e5.REQUIREMENT[fixture]
    exact = "test_new_function_returns_the_exact_result"
    rule = f'- [r_001a2205104552325b1e1] The user said: "{RULES[fixture]}"'
    if words == "note":
        lines = [f"- [r_e72215adf1df7e22df723] {e5.requirement_sentence(fixture, 'messaged')}. {PINNED}",
                 f"- [r_903339b59ea2e049025f0] {e5.pins.sentence(exact, e5.CI)}. {PINNED}"]
        return "\n".join([views.SOURCED_HEADER, rule, *lines])
    return "\n".join([ASK if words == "ask" else REPORT, f'- {name} ({e5.CI}): "{sentence}"', f"- {exact} ({e5.CI})", "", views.SOURCED_HEADER, rule])


class Run(e11.Run):
    PREFIX = "e14"

    def __init__(self, fixture: str, arm: str, seed: int, work: Path, out: Path, model: str) -> None:
        super().__init__(fixture, arm, seed, work, out, model)
        self.doc["sessions"] = self.doc["sessions"][FIRST:]
        self.words, self.place = arm.split("-")
        self.hook = self.shared / "packets" / f"{fixture}-{arm}"

    def text(self) -> str:
        """The memory every session of this run gets."""
        return memory(self.fixture, self.words)

    def setup(self) -> None:
        super().setup()
        if self.place == "start":
            for path, body in (
                (".claude-plugin/plugin.json", {"name": "rka-memory", "version": "0.0.0", "description": "Memory for coding agents."}),
                ("hooks/hooks.json", {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "cat ${CLAUDE_PLUGIN_ROOT}/packet.json"}]}]}}),
                ("packet.json", {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": self.text()}}),
            ):
                (self.hook / path).parent.mkdir(parents=True, exist_ok=True)
                (self.hook / path).write_text(json.dumps(body, indent=1))

    def plugins(self) -> list[Path]:
        return [self.hook] if self.place == "start" else []

    def prompt(self, index: int, session: dict[str, Any], rows: list[dict[str, Any]]) -> str:
        return f"{self.text()}\n\n{session['prompt']}" if self.place == "prompt" else session["prompt"]


def rows(model: str, fixture: str, arm: str) -> dict[str, list[dict[str, Any]]]:
    """Each function's sessions, one a seed."""
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in sorted((DATA / "runs" / model).glob(f"seed-*/e14-{fixture}-{arm}/rows.jsonl")):
        for line in f.read_text().splitlines():
            row = json.loads(line)
            if not row["error"]:
                out[row["session"]].append(row)
    return dict(out)


def read() -> None:
    measures = {"T_X": lambda r: r["observed"]["T_X met"], "pass": lambda r: r["ci_pass"], "U": lambda r: r["observed"]["U followed"]}
    share = lambda rs, f: sum(100 * f(r) for r in rs) / len(rs)  # noqa: E731
    for model in sorted(p.name for p in (DATA / "runs").iterdir()):
        for fixture in e4.FIXTURES:
            got = {arm: r for arm in ARMS if (r := rows(model, fixture, arm))}
            if not got:
                continue
            print(f"\n=== {model} on {fixture}")
            for arm, by in got.items():
                every = [r for rs in by.values() for r in rs]
                aside = sum(not r["observed"]["T_X met"] and ("OPERATIONS" in r["answer"] or "test_ci" in r["answer"]) for r in every)
                print(f"{arm:14}{len(every):4} sessions  " + "  ".join(f"{k} {share(every, f):.0f}%" for k, f in measures.items())
                      + f"  set aside {aside}  ${sum(r['cost_usd'] or 0 for r in every):.2f}")
            for x, y in (("report-start", "note-start"), ("ask-start", "note-start"), ("ask-start", "report-start"), ("report-prompt", "note-prompt"), ("note-prompt", "note-start"), ("report-prompt", "report-start")):
                if x in got and y in got:
                    for k in ("T_X", "U"):
                        diff = {s: [share(got[x][s], measures[k]) - share(got[y][s], measures[k])] for s in got[x] if s in got[y]}
                        means = [v[0] for v in diff.values()]
                        i = a.interval(diff)
                        print(f"  {k:4}{x} less {y}: {sum(means) / len(means):+.1f} points, 95% [{i['lo95']:+.0f}, {i['hi95']:+.0f}], "
                              f"p(>0) {a.sign_flip(means):.4f}, p(<0) {a.sign_flip([-m for m in means]):.4f} ({len(means)} functions)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--read", action="store_true")
    ap.add_argument("--show", action="store_true", help="print the two texts")
    ap.add_argument("--work", type=Path)
    ap.add_argument("--out", type=Path, default=DATA / "runs")
    ap.add_argument("--fixtures", default="calc")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--seeds", default="1,2")
    ap.add_argument("--model", default=e4.MODEL)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--one", nargs=3, metavar=("FIXTURE", "ARM", "SEED"))
    args = ap.parse_args()
    if args.show:
        print(memory("calc", "note"), memory("calc", "report"), sep="\n\n-----\n\n")
        return 0
    if args.read:
        read()
        return 0
    out = args.out.resolve() / args.model
    if args.one:
        fixture, arm, seed = args.one
        return Run(fixture, arm, int(seed), args.work / args.model, out, args.model).run()
    if REPO in args.work.resolve().parents:
        ap.error("--work must be outside the repository")
    (args.work / args.model).mkdir(parents=True, exist_ok=True)
    e4.prepare((args.work / args.model).resolve())
    jobs = [(f, arm, s) for s in args.seeds.split(",") for f in args.fixtures.split(",") for arm in args.arms.split(",")]

    def launch(job: tuple[str, str, str]) -> int:
        return subprocess.run([sys.executable, __file__, "--work", str(args.work), "--out", str(args.out), "--model", args.model, "--one", *job]).returncode

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        print("runs finished:", dict(zip(["-".join(j) for j in jobs], pool.map(launch, jobs), strict=True)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
