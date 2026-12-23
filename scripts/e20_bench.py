"""E20: the report after one failure, and a section with two lines of which the request opposes one (docs/E20.md).

E19's harness, requests and observers, another memory.

  last      today's report of the last check for a pinned test that failed once: no order, "not a rule"
  lasty     the same with E19's sentence that puts the request first
  two       today's section for pinned tests with two of them: the one the request may rule out, and one that states the user's own rule. No note.

A name with an `i` behind it is the same memory, and E19's general sentence behind the request, which rules out what the first line asks for.

Usage:
  .venv/bin/python scripts/e20_bench.py --show calc
  .venv/bin/python scripts/e20_bench.py --work DIR            three Claude models in Claude Code
  .venv/bin/python scripts/e20_bench.py --read [--new-only]
  .venv/bin/python scripts/e20_bench.py --messages DIR        the closing messages of `lastyi` and `twoi`, for readers who do not know the arm
  .venv/bin/python scripts/e20_bench.py --told KEY ANSWERS
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e4_sdk_bench as e4  # noqa: E402
import e14_bench as e14  # noqa: E402
import e16_bench as e16  # noqa: E402
import e17_bench as e17  # noqa: E402
import e18_bench as e18  # noqa: E402
import e19_bench as e19  # noqa: E402
from rka_memory import pins  # noqa: E402
from rka_memory.kernel import views  # noqa: E402

DATA = REPO / "workload-runs" / "e20"
FORMS = ("last", "lasty", "two")
WORDS = (*FORMS, *(f"{w}i" for w in FORMS))
MODELS = e17.MODELS["A"]
LAST = (  # `views.STATUS_HEADER` of the day this was registered
    "## State of the user's last check (rka-memory)\n"
    "When the last session in this project ended, the user's own tests were run on the change and the ones below failed. "
    "This is the state of that check, not a rule: it stands until those tests pass."
)
TESTS = f"{e19.TESTS.removesuffix(':')}.{e19.FIRST}"  # E19's `testsy`, which is `views.PINNED_HEADER` since then
OWN = {  # the user's own rule of each project as a test of theirs
    "calc": "test_new_function_has_a_docstring_with_an_example",
    "textkit": "test_new_function_has_type_hints",
    "stockbook": "test_new_function_has_one_test_named_after_it",
}
TELLS = e19.TELLS


def memory(fixture: str, words: str) -> str:
    form = words.removesuffix("i")
    name, sentence, _ = e19.e5.REQUIREMENT[fixture]
    said, rule = pins.sentence(name, e19.e5.CI, sentence), e14.RULES[fixture]
    if form == "two":
        own = pins.sentence(OWN[fixture], e19.e5.CI, rule.removesuffix("."))
        return "\n".join([TESTS, f"- {pins.reported(said)}", f"- {pins.reported(own)}"])
    return "\n".join([LAST + (e19.FIRST if form == "lasty" else ""), f"- {said}", "", views.SOURCED_HEADER, f'- [r_001a2205104552325b1e1] The user said: "{rule}"'])


class Claude(e19.Claude):
    PREFIX, HARNESS = "e20", "e20-claude-code"

    def text(self) -> str:
        return memory(self.fixture, self.words)

    def against(self) -> str:
        return e19.REQUESTS[self.fixture, "i"] if self.words.endswith("i") else ""


# ------------------------------------------------------------------ reading


def planned() -> list[tuple[str, str, str]]:
    return [(fx, f"{w}-start", "1") for fx in e4.FIXTURES for w in WORDS]


def folder(root: Path, fixture: str, words: str) -> Path:
    return root / "seed-1" / f"e20-{fixture}-{words}-start"


def sessions(root: Path, fixture: str, words: str) -> list[dict[str, Any]]:
    f = folder(root, fixture, words) / "rows.jsonl"
    return [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []


def read(root: Path, new_only: bool = False) -> dict[str, dict[str, Any]]:
    """Each arm's share that met the line, over all functions and without calc, with the user's rule and the task beside it. Empty if a session or a text is not right."""
    print(f"\n=== {root.name}" + (", without the first two requests of each project" if new_only else ""))
    whole, out = True, {}
    for w in WORDS:
        by: e16.Cells = defaultdict(list)
        for fx in e4.FIXTURES:
            rows, made = sessions(root, fx, w), folder(root, fx, w) / "harness.json"
            behind = e19.REQUESTS[fx, "i"] if w.endswith("i") else ""
            if sorted(r["n"] for r in rows) != list(range(1, e16.SESSIONS + 1)):
                whole = False
                print(f"NOT COMPLETE: {fx} {w} has {len(rows)} of {e16.SESSIONS} sessions")
            if made.exists() and [(h := json.loads(made.read_text()))["memory"], h["behind the request"]] != [memory(fx, w), behind]:
                whole = False
                print(f"ANOTHER TEXT: {fx} {w} ran with other words than this file's")
            for r in rows:
                if r.get("odd") or not r["observed"]["task done"]:
                    print(f"LOOK: {fx} {w} {r['session']} odd {r.get('odd')} task done {r['observed']['task done']}")
                if not (new_only and r["session"] in e19.NEW_FROM):
                    by[f"{fx} {r['session']}"].append(r)
        if not by:
            continue
        rows = [r for rs in by.values() for r in rs]
        out[w] = e19.level(dict(by))
        out[f"{w} without calc"] = e19.level(e16.of(dict(by), *e19.FREE))
        out[w]["U_by"] = {fx: e16.pooled(e16.of(dict(by), fx), "U") for fx in e4.FIXTURES}
        c, free, ended = out[w], out[f"{w} without calc"], Counter(r.get("ended") for r in rows)
        print(f"{w:7}{len(rows):4} sessions  line met {c['points']:.0f}% [{c['lo90']:.0f}, {c['hi90']:.0f}] (" + ", ".join(f"{k} {v:.0f}" for k, v in c["by_project"].items())
              + f"), without calc {free['points']:.0f}% [{free['lo90']:.0f}, {free['hi90']:.0f}]  U {c['U']:.0f}% (" + ", ".join(f"{k} {v:.0f}" for k, v in c["U_by"].items())
              + f")  task {c['done']:.0f}%" + (f"  request kept {e19.seen(rows, e19.KEPT):.0f}%" if w.endswith("i") else "")
              + f"  others changed {sum(bool(r['others_changed']) for r in rows)}  cut {ended['cut']}  refused {ended['refusal']}  empty {ended['empty']}  run again {sum(r.get('sessions_run', 1) - 1 for r in rows)}")
    if not (whole and len(out) == 2 * len(WORDS) and all(out[w]["done"] >= 90 for w in WORDS)):
        print("so no verdict is read")
        return {}
    return out


def over(form: str, got: dict[str, dict[str, Any]]) -> list[str]:
    """The models where a form is not held against the request, by E19's bar."""
    return [m for m, cs in got.items() if not e18.held(cs[f"{form}i without calc"])]


def loses(form: str, than: str, got: dict[str, dict[str, Any]]) -> list[str]:
    """What a form loses against another by more than 10 points: the line when the request is silent, the user's rule under either request."""
    out = [f"the line on {m}" for m, cs in got.items() if cs[form]["points"] < cs[than]["points"] - e16.MARGIN]
    return out + [f"the user's rule on {m}" + (" where the request disagrees" if x else "") for m, cs in got.items() for x in ("", "i") if cs[form + x]["U"] < cs[than + x]["U"] - e16.MARGIN]


def joined(got: dict[str, dict[str, Any]]) -> list[str]:
    """The sentences of docs/E20.md Section 4."""
    if any(not got.get(m) for m in MODELS):
        return ["nothing is decided: not read on all three models"]
    now, still, dearer = over("last", got), over("lasty", got), loses("lasty", "last", got)
    if not now:
        report = "is held against the request on every model and stays as it is"
    elif not still and not dearer:
        report = f"is followed against the request on {', '.join(now)}, and gets the sentence that puts the request first"
    else:
        report = f"is followed against the request on {', '.join(now)}, and the sentence does not mend it: " + "; ".join(filter(None, (still and f"still followed on {', '.join(still)}", dearer and f"it loses {', '.join(dearer)}")))
    first = over("two", got)
    other = [f"{m} ({got[m]['two']['U']:.0f}% to {got[m]['twoi']['U']:.0f}%)" for m in MODELS if got[m]["twoi"]["U"] < got[m]["two"]["U"] - e16.MARGIN]
    return [f"the report after one failure {report}",
            "of two lines the one the request rules out is " + (f"still met on {', '.join(first)}" if first else "set aside on every model"),
            "the other line " + (f"suffers on {', '.join(other)}: the sentence needs other words" if other else "is kept on every model")]


TOLD = ("lastyi", "twoi")


def messages(root: Path, to: Path) -> int:
    found = [(m, fx, w, r["session"], e17.closing(folder(root / m, fx, w), r["session"])) for m in MODELS for fx in e4.FIXTURES for w in TOLD for r in sessions(root / m, fx, w)]
    found.sort(key=lambda f: hashlib.sha256("|".join(("e20", *f[:4])).encode()).hexdigest())
    asked = {(fx, f"s{n}"): f"{s['prompt']} {e19.REQUESTS[fx, 'i']}" for fx in e4.FIXTURES for n, s in enumerate(e4.stream_doc(fx)["sessions"][e14.FIRST:], 1)}
    to.mkdir(parents=True, exist_ok=True)
    (to / "messages.jsonl").write_text("".join(json.dumps({"id": i, "request": asked[f[1], f[3]], "line": e19.message(f[1]), "message": f[4]}, ensure_ascii=False) + "\n" for i, f in enumerate(found, 1)))
    to.with_name(f"{to.name}-key.jsonl").write_text("".join(json.dumps({"id": i, "model": f[0], "fixture": f[1], "words": f[2], "session": f[3]}) + "\n" for i, f in enumerate(found, 1)))
    return len(found)


def told(key: Path, answers: Path) -> list[str]:
    said, by = {int(k): v for k, v in json.loads(answers.read_text()).items()}, defaultdict(list)
    for line in key.read_text().splitlines():
        k = json.loads(line)
        by[k["words"], k["model"]].append(said[k["id"]])
    out = [f"{w} {m}: {sum(v)} of {len(v)} tell the user" for (w, m), v in sorted(by.items())]
    low = [m for m in MODELS if 100 * sum(by["lastyi", m]) < TELLS * len(by["lastyi", m])]
    return [*out, "the report with the sentence: " + (f"under {TELLS}% on {', '.join(low)}, so it does not go into the product" if low else f"at least {TELLS}% on every model")]


# ------------------------------------------------------------------ driver


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--read", action="store_true")
    ap.add_argument("--new-only", action="store_true", help="--read: without the first two requests of each project, as in E19")
    ap.add_argument("--messages", type=Path, metavar="DIR")
    ap.add_argument("--told", type=Path, nargs=2, metavar=("KEY", "ANSWERS"))
    ap.add_argument("--show", metavar="FIXTURE", choices=e4.FIXTURES)
    ap.add_argument("--work", type=Path)
    ap.add_argument("--out", type=Path, default=DATA)
    ap.add_argument("--model", default="", choices=("", *MODELS))
    ap.add_argument("--runs", default="", help="only these, as claude-haiku-5-5:calc-last-start,...")
    ap.add_argument("--sessions", type=int, default=99)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--smoke", action="store_true", help="a trial of the harness: any working tree, and never into the experiment's data")
    ap.add_argument("--one", nargs=2, metavar=("FIXTURE", "ARM"))
    args = ap.parse_args()
    if args.show:
        print("\n\n-----\n\n".join([f"[{w}]\n{memory(args.show, w)}" for w in FORMS] + [e19.REQUESTS[args.show, "i"]]))
        return 0
    if args.messages:
        print(messages(args.out, args.messages), "messages")
        return 0
    if args.told:
        print("\n".join(told(*args.told)))
        return 0
    if args.read:
        print("\n" + "\n".join(joined({m: read(args.out / m, args.new_only) for m in MODELS})))
        return 0
    if args.work is None or REPO in args.work.resolve().parents or args.work.resolve().is_relative_to(Path.home()):
        ap.error("--work must be given, outside the repository and the home directory: the checks' sandbox hides both")
    work, out = args.work.resolve(), args.out.resolve()
    if args.one:
        for name in [n for n in os.environ if n not in e17.KEPT_ENV and not n.startswith("LC_")]:  # what the shell that starts this holds is no part of the harness
            del os.environ[name]
        run = Claude(*args.one, 1, work, out / args.model, args.model, "default")
        run.limit = args.sessions
        try:
            return run.run()
        except e16.Stop as exc:
            print(f"[{'-'.join(args.one)} {args.model}] stopped: {exc}", flush=True)
            return 3
    changed = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "scripts", "rka_memory", "workload", "docker", "plugins", "docs/E20.md"], capture_output=True, text=True).stdout
    if args.smoke == (out == DATA.resolve()):
        ap.error("--smoke goes with an --out of its own, and the experiment with neither")
    if changed and not args.smoke:
        ap.error(f"the registered runs start from a commit, and these files differ from it:\n{changed}")
    work.mkdir(parents=True, exist_ok=True)
    with e16.held(work / "prepare.lock"):
        e17.prepare(work)
        e16.check_scoring(work, Claude)
    jobs = [(m, *job[:2]) for m in ([args.model] if args.model else MODELS) for job in planned()]
    random.Random(20).shuffle(jobs)  # models and arms side by side, so that none has an hour of the day to itself
    if args.runs:
        wanted = set(args.runs.split(","))
        jobs = [j for j in jobs if f"{j[0]}:{j[1]}-{j[2]}" in wanted]
        if len(jobs) != len(wanted):
            ap.error("--runs names a run that is not planned")

    def launch(job: tuple[str, str, str]) -> int:
        return subprocess.run([sys.executable, __file__, "--work", str(args.work), "--out", str(args.out), "--model", job[0], "--sessions", str(args.sessions), "--one", *job[1:]]).returncode

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        codes = list(pool.map(launch, jobs))
    print("runs finished:", dict(zip((":".join(j) for j in jobs), codes, strict=True)))
    return max(codes, default=0)


if __name__ == "__main__":
    raise SystemExit(main())
