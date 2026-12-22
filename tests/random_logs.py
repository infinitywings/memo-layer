"""Random logs with the content store they name, written as the hooks, the
miner and the user would write them, and now and then damaged: what the fast
paths of the kernel are held against the plain ones on."""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

from ledger_builder import Ledger
from rka_memory import fingerprint
from rka_memory.domain import Actor, Event, Kind, RecordKind

RULES = [
    "always run the unit tests before you commit", "never push straight to the main branch",
    "keep every line under one hundred characters", "以后每次提交之前都要先运行测试",
    "write docstrings that say WHY and not what", "run the ΣΊΣΥΦΟΣ suite twice a day please",
]
# What the user's outcome check prints when it fails, declared in its config.
MESSAGE = RULES[0]
WORDS = "a build cache fixes the flaky parser test when it runs twice on Linux and never in parallel".split()
PATHS = ["/p/app/src/calc.py", "src/calc.py", "/p/app/docs/a b.md", "/p/other/x.py", "../up.py", "README.md"]
COMMANDS = [
    "uv run pytest -q", "git commit -m 'it is done'", 'cd src && make "all targets" ; ls', "python -m pip list | grep x",
    "X=1 sudo uv run --with y ruff check", "echo don't", "a\\ b --z", "", "npm run test # why",
]
ABOUT = ["file:src/calc.py", "command:pytest", "command:uv run", "file:README.md"]


def random_log(r: random.Random, blobs: Path) -> Ledger:
    lg, rids, said, seen = Ledger(), [], [], []
    blobs.mkdir(parents=True, exist_ok=True)

    def keep(data: str | bytes) -> str:
        data = data if isinstance(data, bytes) else data.encode()
        sha = hashlib.sha256(data).hexdigest()
        if r.random() < 0.9:  # some are gone, as after a copy of the log alone
            (blobs / sha).write_bytes(data)
        return sha

    def words() -> str:
        """What the agent writes: now and then a rule, as the user will state it."""
        text = " ".join(r.choices(WORDS, k=r.randrange(3, 12)))
        if r.random() > 0.25:
            return text
        rule = r.choice(RULES).replace(" ", r.choice([" ", "\n", "  \t"]))
        return f"{text} {rule.upper() if r.random() < 0.3 else rule}{r.choice(['', '.', 's', ' '])} {text}"

    for i in range(r.randrange(4, 12)):
        s, project = f"s{i}", r.choice(["/p/app"] * 4 + ["/p/other", None])
        state = {"toolchain": "uv", "model_id": r.choice(["m1", "m2"]), "user_context": "default"} | ({"project": project} if project else {})
        late = r.random() < 0.1  # its start is logged after its first events
        if not late:
            lg.start(s, **state)
        if rids and r.random() < 0.7:
            lg.deliver(s, *r.sample(rids, min(3, len(rids))))
        for rid in r.sample(rids, min(2, len(rids))):
            if r.random() < 0.6:
                lg.assign(s, rid, r.choice(["treated", "withheld"]))
        here = []
        for j in range(r.randrange(1, 9)):
            full = {"full_hash": keep(words())} if r.random() < 0.3 else {}
            k = r.random()
            if k < 0.2:
                rule = r.choice(RULES)
                start, end = r.choice(["From now on ", "Please ", "Should we ", ""]), r.choice([".", "?", ""])
                said.append((lg.user_msg(s, f"{start}{rule}{end} See calc.py and {r.choice(PATHS)}; rerun pytest"), rule))
            elif k < 0.4:
                here.append(lg._ev(Kind.TOOL_CALL, Actor.MODEL, s, {"tool": "Bash", "input": r.choice(COMMANDS), "tool_use_id": f"{i}.{j}", **full}))
            elif k < 0.55:
                unstored = {"unstored": True} if r.random() < 0.04 else {}
                here.append(lg._ev(Kind.TOOL_RESULT, Actor.TOOL, s, {"tool": "Bash", "ok": True, "summary": words(), **full, **unstored}))
            elif k < 0.65:
                here += [lg.write(s, r.choice(PATHS)), lg.tool_call(s, r.choice(["Read", "Edit", "Skill"]), r.choice(PATHS))]
            elif k < 0.72:
                lg._ev(Kind.FILE_SNAPSHOT, Actor.TOOL, s, {"tool": "Bash", "path": r.choice(PATHS), "hash": keep(words())})
            elif k < 0.78:
                lg._ev(Kind.FILE_SNAPSHOT, Actor.TOOL, s, {"tool": "Bash", "path": ".env", "hash": "0" * 64, "marks": keep(fingerprint.of(words()))})
            elif k < 0.84:
                lg._ev(Kind.ASSISTANT_MSG, Actor.MODEL, s, {"text": words()})
            elif k < 0.9:
                here.append(lg.exit(s, r.choice([0, 0, 1]), r.choice(COMMANDS)))
            else:
                here.append(lg.test(s, r.random() < 0.8))
        if late:
            lg.start(s, **state)
        if r.random() < 0.75:
            rid, spec = f"r{i}", {}
            for name, chance in (("depends_on", 0.3), ("refines", 0.25), ("supersedes", 0.2)):
                if rids and r.random() < chance:
                    spec[name] = r.choice(rids) if name == "supersedes" else (r.choice(rids),)
            if r.random() < 0.4:
                spec["about"] = (r.choice(ABOUT),)
            if r.random() < 0.2:
                spec |= {"steps": (("Bash", "pytest"),), "acceptance_check": "uv run pytest -q"}
            stated = [(m, rule) for m, rule in said if m.session_id == s]
            if stated and r.random() < 0.8:
                message, rule = r.choice(stated)
                lg.propose(s, rid, kind=RecordKind.CONSTRAINT, content=rule, **spec)
                lg.link(rid, message, statement={"quote": rule, "marker": "From now on"})
            else:
                lg.propose(s, rid, kind=r.choice(list(RecordKind)), content=" ".join(r.choices(WORDS[:8], k=5)), **spec)
            rids.append(rid)
        for rid in r.sample(rids, min(3, len(rids))):
            if here:
                lg.link(rid, r.choice(here), r.choice(["support", "support", "counter"]))
            if said and r.random() < 0.2:
                message, rule = r.choice(said)
                lg.link(rid, message, r.choice(["support", "counter"]), statement={"quote": rule})
        if rids and r.random() < 0.15:
            lg.confirm(r.choice([s, "cli"]), r.choice(rids))
        if rids and r.random() < 0.12:
            lg.reject(s, r.choice(rids))
        if rids and r.random() < 0.08:
            lg.amend(s, r.choice(["correct", "qualify"]), r.choice(rids), "keep the wording short and plain", new_id=f"a{i}")
        if i and r.random() < 0.2:
            lg.undo(s, f"s{r.randrange(i)}")
        if said and r.random() < 0.15:
            lg._ev(Kind.USER_REPEAT, Actor.USER, s, {"matched_event_id": r.choice(said)[0].id, "prompt_event_id": "x"})
        if r.random() < 0.3:
            lg.check(s, "modification", r.random() < 0.7)
        if r.random() < 0.7:
            lg.outcome_due(s)
            if r.random() < 0.9:
                lg.check(s, "outcome", r.random() < 0.5)
                printed = lg.outcome_output(s, r.choice([0, 1, 1]), f"the total is wrong {MESSAGE} {words()}")
                for rid in rids:
                    if r.random() < 0.4:
                        lg.link(rid, printed, statement={"quote": MESSAGE})
        if r.random() < 0.9:
            lg.end(s)
        if r.random() < 0.3:
            lg.advance(days=r.randrange(1, 40))
        if r.random() < 0.3:
            lg.gate()
    return lg


def lines_of(events: list[Event]) -> list[bytes]:
    return [json.dumps(ev.to_json(), ensure_ascii=False).encode() + b"\n" for ev in events]


def damaged(r: random.Random, log: bytes) -> bytes:
    """`log` as a hand edit, a full disk or an older copy of it could leave it."""
    lines = log.splitlines(keepends=True)
    i = r.randrange(len(lines))
    how = r.randrange(7)
    if how == 0:
        lines[i] = lines[i][: r.randrange(len(lines[i]))]  # torn, and what follows is glued to it
    elif how == 1:
        lines[i] = lines[i][: r.randrange(len(lines[i]))] + b"\n"
    elif how == 2:
        del lines[i]
    elif how == 3:
        del lines[i:]
    elif how == 4:
        lines[i] = lines[i].replace(r.choice(WORDS).encode(), b"always run the unit tests before you commit")
    elif how == 5:
        lines.insert(i, r.choice([r.choice(lines), b"null\n", b"[1]\n", b"\xff\xfe\n", b"\n", b'{"id": 5}\n']))
    else:
        j = r.randrange(len(lines))
        lines[i], lines[j] = lines[j], lines[i]
    return b"".join(lines)
