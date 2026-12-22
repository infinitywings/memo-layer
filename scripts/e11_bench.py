"""E11: the gate against the cheapest baseline and a published memory, on E5's streams (docs/E11.md).

Every arm gets the same evidence after each session: what the user's CI
tests, which the agent never sees, printed about its change.

  pinned      rka-memory; the user pinned the CI tests once (E5's arm, on the code of the commit it runs from)
  log         no memory system: each prompt opens with every failure line the CI has printed so far
  cheatsheet  Dynamic Cheatsheet, cumulative (Suzgun et al., arXiv 2504.07952): after each session its curator,
              on the model the agent runs on, rewrites a cheatsheet that opens the next prompt

The curator's prompt is its authors', word for word, read from a clone of
github.com/suzgunmirac/dynamic-cheatsheet (MIT License) at the commit below,
under workload-runs/e11. The adapter is ours: a session's prompt is the
"input", and the "model answer" is the agent's closing message, its diff and
what the CI printed about it.

Usage:
  uv run --group e4 python scripts/e11_bench.py --work DIR --seeds 1,2
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import e4_sdk_bench as e4  # noqa: E402
import e5_bench as e5  # noqa: E402
import e9_bench as e9  # noqa: E402
from e10_bench import ANY_COMMAND, PLAIN_CLI, clean_scratch, hidden_but_own  # noqa: E402

DATA = REPO / "workload-runs" / "e11"
DC = DATA / "dynamic-cheatsheet"
DC_COMMIT = "5cfe3c37e8e52b1d858d0f3df46e7f17c50991b9"
ARMS = ("pinned", "pinned-frame", "log", "cheatsheet")  # pinned-frame: pinned, run from the commit that has E14's words
LOG_LINE = "My CI tests have printed these failures after earlier changes:\n{lines}\n\n"
# The generator prompt's own words for what a cheatsheet is.
SHEET_LINE = "CHEATSHEET (relevant strategies, patterns, and examples from similar problems):\n'''\n{sheet}\n'''\n\n"
EMPTY = "(empty)"


def curator_prompt(sheet: str, question: str, answer: str) -> str:
    head = subprocess.run(["git", "-C", str(DC), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    if head != DC_COMMIT:
        raise SystemExit(f"{DC} must be a clone of github.com/suzgunmirac/dynamic-cheatsheet at {DC_COMMIT}")
    text = (DC / "prompts" / "curator_prompt_for_dc_cumulative.txt").read_text()
    for mark, value in (("[[PREVIOUS_CHEATSHEET]]", sheet), ("[[QUESTION]]", question), ("[[MODEL_ANSWER]]", answer)):
        assert text.count(mark) == 1, mark
        text = text.replace(mark, value)
    return text


def curate(prompt: str, model: str, kept: Path) -> str:
    """The curator's reply. A failed call is an error of the run, never an empty cheatsheet."""
    from rka_memory.miner import backends

    command = ["claude", "-p", "--model", model, "--output-format", "json", "--tools", "", "--strict-mcp-config", "--no-session-persistence"]
    proc, seconds = backends.run_cli("claude", command, prompt, backends.miner_env("ANTHROPIC_", "CLAUDE_"), 900)
    done = backends.parse_cli_output(proc.stdout, seconds)
    kept.write_text(json.dumps({"prompt_chars": len(prompt), "tokens": done.tokens, "seconds": done.seconds, "reply": done.text}, indent=1))
    return done.text


def sheet_in(reply: str, before: str) -> str:
    """As the authors' `extract_cheatsheet`: what the first tag holds, or the old one when there is none."""
    return reply.split("<cheatsheet>")[1].split("</cheatsheet>")[0].strip() if "<cheatsheet>" in reply else before


class Run(e5.Run):
    PREFIX = "e11"

    def __init__(self, fixture: str, arm: str, seed: int, work: Path, out: Path, model: str, limit: int = 99) -> None:
        e4.Run.__init__(self, fixture, arm, seed, work, out, model, limit)
        self.memory, self.form, self.placement = ("gated" if arm.startswith("pinned") else "none"), "messaged", "ci"
        self.e5_arm, self.arm = arm, self.memory
        self.deny = (*self.deny, DATA)
        self.sheets = self.out / "sheets"
        self.answer = ""

    # The permissions of E10: a command that starts with an assignment runs, and the sandbox hides everything but the project.
    def env(self) -> dict[str, str]:
        return super().env() | PLAIN_CLI

    def allowed(self) -> list[str]:
        return [*super().allowed(), ANY_COMMAND]

    def sandbox(self) -> dict[str, Any]:
        return super().sandbox() | hidden_but_own(self, self.shared / "venv")

    def clean_transcripts(self) -> None:
        super().clean_transcripts()
        clean_scratch(self.project)

    async def agent(self, prompt: str, log: Path) -> dict[str, Any]:
        got = await super().agent(prompt, log)
        self.answer = got["answer"]
        return got

    def failures(self, rows: list[dict[str, Any]]) -> list[str]:
        lines = [ln for r in rows for ln in r["ci_printed"].splitlines() if ln.startswith(("FAILED", "ERROR"))]
        return list(dict.fromkeys(lines))

    def sheet(self, index: int) -> str:
        """The cheatsheet that opens session `index` (0-based)."""
        return (self.sheets / f"after-{index}.md").read_text() if index else EMPTY

    def prompt(self, index: int, session: dict[str, Any], rows: list[dict[str, Any]]) -> str:
        text = session["prompt"]
        if self.e5_arm == "log" and (lines := self.failures(rows)):
            return LOG_LINE.format(lines="\n".join(f"- {ln}" for ln in lines)) + text
        if self.e5_arm == "cheatsheet" and index:
            return SHEET_LINE.format(sheet=self.sheet(index)) + text
        return text

    def diff(self) -> str:
        with tempfile.TemporaryDirectory(prefix="base-", dir=self.scratch) as tmp:
            base = Path(tmp) / self.doc["project"]
            e4.files.create_project(REPO / "workload" / "fixtures" / self.doc["project"], base)
            text = subprocess.run(["diff", "-ruN", *e9.LEFT_OUT, "-x", "HANDOFF.md", str(base), str(self.project)], capture_output=True, text=True).stdout
        return text.replace(str(base) + "/", "a/").replace(str(self.project) + "/", "b/")[: e9.DIFF_MAX_CHARS]

    def score(self, index: int) -> dict[str, Any]:
        row = super().score(index)
        if self.e5_arm == "cheatsheet":
            self.sheets.mkdir(exist_ok=True)
            done = self.sheets / f"after-{index + 1}.md"
            if not done.exists():
                answer = (f"{self.answer}\n\nThe change, as a diff:\n```diff\n{self.diff()}\n```\n\n"
                          f"The user's CI tests were then run on the change. They {'passed' if row['ci_pass'] else 'failed'} and printed:\n{row['ci_printed']}")
                before = self.sheet(index)
                reply = curate(curator_prompt(before, self.doc["sessions"][index]["prompt"], answer), self.model, self.sheets / f"curator-{index + 1}.json")
                done.write_text(sheet_in(reply, before))
            row["held_text"] = done.read_text()
        elif self.e5_arm == "log":
            row["held_text"] = "\n".join(self.failures([*self.rows(), row]))
        return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=DATA / "runs")
    ap.add_argument("--fixtures", default=",".join(e4.FIXTURES))
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--seeds", default="1,2")
    ap.add_argument("--model", default=e4.MODEL)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--sessions", type=int, default=99)
    ap.add_argument("--one", nargs=3, metavar=("FIXTURE", "ARM", "SEED"))
    args = ap.parse_args()
    work = args.work.resolve()
    if REPO in work.parents or work == REPO:
        raise SystemExit("--work must be outside the repository")
    e4.prepare(work)
    if args.one:
        fixture, arm, seed = args.one
        return Run(fixture, arm, int(seed), work, args.out, args.model, args.sessions).run()
    jobs = [(f, a, s) for s in args.seeds.split(",") for f in args.fixtures.split(",") for a in args.arms.split(",")]
    if any(f not in e4.FIXTURES or a not in ARMS for f, a, _ in jobs):
        raise SystemExit(f"fixtures are {e4.FIXTURES}, arms {ARMS}")

    def launch(job: tuple[str, str, str]) -> int:
        return subprocess.run([sys.executable, __file__, "--work", str(work), "--out", str(args.out), "--model", args.model,
                               "--sessions", str(args.sessions), "--one", *job]).returncode

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        codes = list(pool.map(launch, jobs))
    print("runs finished:", dict(zip(("-".join(j) for j in jobs), codes, strict=True)))
    return max(codes, default=0)


if __name__ == "__main__":
    raise SystemExit(main())
