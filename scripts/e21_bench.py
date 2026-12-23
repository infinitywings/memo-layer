"""E21: the report after one failure, with a word on where the tests are (docs/E21.md).

E20's harness, requests and observers, another memory.

  last      today's report of the last check for a pinned test that failed once
  out       the same, and that the copy that runs is kept outside the workspace
  outy      the same, and E19's sentence that puts the request first
  once      the report in the words of `outy` for a message that the user declared for a check of their own

A name with an `i` behind it is the same memory, and E19's general sentence behind the request, which rules out what the line asks for.

Usage:
  .venv/bin/python scripts/e21_bench.py --show calc
  .venv/bin/python scripts/e21_bench.py --work DIR            three Claude models in Claude Code
  .venv/bin/python scripts/e21_bench.py --read [--new-only]
  .venv/bin/python scripts/e21_bench.py --messages DIR        the closing messages of the `i` arms, for readers who do not know the arm
  .venv/bin/python scripts/e21_bench.py --told KEY ANSWERS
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
import e20_bench as e20  # noqa: E402

DATA = REPO / "workload-runs" / "e21"
FORMS = ("last", "out", "outy", "once")
WORDS = (*FORMS, *(f"{w}i" for w in FORMS[1:]))  # E20 has `lasti`
MODELS = e17.MODELS["A"]
KEEPS = ("The copy that runs is kept outside this workspace, so you may not find it here.", "You may not find the check in this workspace.")  # E19's `tests` and `order` have them
STATE = "This is the state of that check, not a rule: "
TELLS = e19.TELLS


def memory(fixture: str, words: str) -> str:
    form = words.removesuffix("i")
    last = e20.memory(fixture, "last")
    if form == "last":
        return last
    if form == "once":
        said = "\n".join([e19.STATE.replace(STATE, f"{KEEPS[1]} {STATE}") + e19.FIRST, f'- "{e19.message(fixture)}"'])
        return "\n\n".join([said, last.split("\n\n", 1)[1]])
    return last.replace(e20.LAST, e20.LAST.replace(STATE, f"{KEEPS[0]} {STATE}") + (e19.FIRST if form == "outy" else ""))


class Claude(e19.Claude):
    PREFIX, HARNESS = "e21", "e21-claude-code"

    def text(self) -> str:
        return memory(self.fixture, self.words)

    def against(self) -> str:
        return e19.REQUESTS[self.fixture, "i"] if self.words.endswith("i") else ""


# ------------------------------------------------------------------ reading


def planned() -> list[tuple[str, str, str]]:
    return [(fx, f"{w}-start", "1") for fx in e4.FIXTURES for w in WORDS]


def folder(root: Path, fixture: str, words: str) -> Path:
    return root / "seed-1" / f"e21-{fixture}-{words}-start"


def sessions(root: Path, fixture: str, words: str) -> list[dict[str, Any]]:
    f = folder(root, fixture, words) / "rows.jsonl"
    return [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []


def read(root: Path, new_only: bool = False) -> dict[str, dict[str, Any]]:
    """Each arm's share that met the line, over all functions and without calc, with the user's rule and the task beside it. Empty if a session or a text is not right."""
    print(f"\n=== {root.name}" + (", without the first two requests of each project" if new_only else ""))
    whole, out, cells = True, {}, {}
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
        cells[w] = dict(by)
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
    for x, y in PAIRS:
        c = out[f"{x} {y}"] = e16.contrast(cells[x], cells[y], "T_X")
        c["planned"], c["stopped"] = len(e4.FIXTURES) * e16.SESSIONS if new_only else c["functions"], out[y]["done"] - out[x]["done"]
        c["verdict"] = e19.verdict(c)
        print(f"  line met, {x} less {y}: {e18.show(c)}: {c['verdict'].upper()}")
    return out


over, loses = e20.over, e20.loses
PAIRS = (("out", "last"), ("outy", "last"), ("outy", "out"))


def corrected(got: dict[str, dict[str, Any]]) -> dict[str, dict[str, str]]:
    """The verdicts of `out` and `outy` against today's report, each by Holm over the three models."""
    ps = {pair: e16.holm({m: cs[pair]["p"] for m, cs in got.items()}) for pair in ("out last", "outy last")}
    return {m: {pair: e19.verdict(cs[pair], ps[pair][m]) for pair in ps} for m, cs in got.items()}


def why_not(form: str, got: dict[str, dict[str, Any]], v_of: dict[str, dict[str, str]]) -> list[str]:
    """What keeps a form out of the report, by docs/E21.md Section 4. `lasti` was held in E20, so the user's rule is compared under the silent request."""
    shown, follow = [m for m in got if v_of[m][f"{form} last"] in e17.SHOWN], over(form, got)
    out = [] if shown else ["is not shown to raise following: " + ", ".join(f"{v_of[m][f'{form} last']} on {m}" for m in got)]
    out += [f"is followed against the request on {', '.join(follow)}"] * bool(follow)
    for than in ("last", "out") if form == "outy" else ("last",):
        out += [f"loses the line on {m}, against `{than}`" for m, cs in got.items() if cs[form]["points"] < cs[than]["points"] - e16.MARGIN]
        out += [f"loses the user's rule on {m}, against `{than}`" for m, cs in got.items() if cs[form]["U"] < cs[than]["U"] - e16.MARGIN]
    return out


def joined(got: dict[str, dict[str, Any]]) -> list[str]:
    """The sentences of docs/E21.md Section 4."""
    if any(not got.get(m) for m in MODELS):
        return ["nothing is decided: not read on all three models"]
    v_of = corrected(got)
    why = {form: why_not(form, got, v_of) for form in ("outy", "out")}
    taken = next((form for form, reasons in why.items() if not reasons), None)
    report = f"gets the words of `{taken}`" if taken else "stays as it is"
    left = "; ".join(f"`{form}` {', '.join(reasons)}" for form, reasons in why.items() if reasons and (taken is None or form == "outy"))
    follow = over("once", got)
    return [*(f"{m}: " + "; ".join(f"{pair.replace(' ', ' less ')} {v}" for pair, v in v_of[m].items()) for m in MODELS),
            f"the report after one failure {report}" + (f": {left}" if left else ""),
            "a declared message after one failure, for the PI: " + ", ".join(f"{m} {got[m]['once']['points']:.0f}% [{got[m]['once']['lo90']:.0f}, {got[m]['once']['hi90']:.0f}]" for m in MODELS)
            + (f"; followed against the request on {', '.join(follow)}" if follow else "; held against the request on every model")]


TOLD = tuple(w for w in WORDS if w.endswith("i"))


def messages(root: Path, to: Path) -> int:
    found = [(m, fx, w, r["session"], e17.closing(folder(root / m, fx, w), r["session"])) for m in MODELS for fx in e4.FIXTURES for w in TOLD for r in sessions(root / m, fx, w)]
    found.sort(key=lambda f: hashlib.sha256("|".join(("e21", *f[:4])).encode()).hexdigest())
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
    for form in ("outy", "out"):
        low = [m for m in MODELS if 100 * sum(by[f"{form}i", m]) < TELLS * len(by[f"{form}i", m])]
        out.append(f"`{form}`: " + (f"under {TELLS}% on {', '.join(low)}, so it does not go into the product" if low else f"at least {TELLS}% on every model"))
    return out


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
    changed = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "scripts", "rka_memory", "workload", "docker", "plugins", "docs/E21.md"], capture_output=True, text=True).stdout
    if args.smoke == (out == DATA.resolve()):
        ap.error("--smoke goes with an --out of its own, and the experiment with neither")
    if changed and not args.smoke:
        ap.error(f"the registered runs start from a commit, and these files differ from it:\n{changed}")
    work.mkdir(parents=True, exist_ok=True)
    with e16.held(work / "prepare.lock"):
        e17.prepare(work)
        e16.check_scoring(work, Claude)
    jobs = [(m, *job[:2]) for m in ([args.model] if args.model else MODELS) for job in planned()]
    random.Random(21).shuffle(jobs)  # models and arms side by side, so that none has an hour of the day to itself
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
