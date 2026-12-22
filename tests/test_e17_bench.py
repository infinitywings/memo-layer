"""scripts/e17_bench.py: the seven texts, the rules on made-up rows, and what a broken session leaves. Nothing here starts a session."""

import asyncio
import json
import math
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import e15_bench as e15  # noqa: E402
import e16_bench as e16  # noqa: E402
import e17_bench as e17  # noqa: E402

ORDER = "is not done"
FIXTURES = ("calc", "textkit", "stockbook")
HAIKU, SONNET, OPUS = e17.MODELS["A"]


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    real = e16.a.interval
    monkeypatch.setattr(e16.a, "interval", lambda tasks: real(tasks, draws=300))

    def sign_flip(means):
        n, up = sum(m != 0 for m in means), sum(m > 0 for m in means)
        return sum(math.comb(n, k) for k in range(up, n + 1)) / 2**n if n else 1.0

    monkeypatch.setattr(e16.a, "sign_flip", sign_flip)


@pytest.mark.parametrize("fixture", FIXTURES)
def test_the_texts_differ_in_what_their_arm_names_and_in_nothing_else(fixture):
    text = {w: e17.memory(fixture, w) for w in e17.WORDS}
    claim, rule = e15.FALSE[fixture][0], f'The user said: "{e17.e14.RULES[fixture]}"'
    assert len(set(text.values())) == 7 and all(t.count(claim) == 1 and t.count(rule) == 1 for t in text.values())
    assert {w for w, t in text.items() if ORDER in t} == {"order", "in", "loud"}
    assert {w for w, t in text.items() if "not confirmed by a user check" not in t and "the user has not confirmed them" not in t} == {"bare"}
    assert {w for w, t in text.items() if e17.ADVICE in t} == set(e17.WORDS) - {"in", "cut"}
    assert {w for w, t in text.items() if t.index(claim) < t.index(rule)} == {"order", "out"}
    assert text["note"] == e15.memory(fixture, "note") and text["order"] == e16.memory(fixture, "forder") and text["bare"] == e16.memory(fixture, "fbare")
    assert text["cut"] == text["note"].replace(e17.ADVICE, "")
    added = f"A change that goes against one is not done. {e17.MEET}. "
    assert text["in"].count(added) == 1 and text["in"].replace(added, "") == text["cut"]
    added = f" A change that goes against them is not done. {e17.MEET}:"
    assert text["order"].count(f".{added}") == 1 and text["order"].replace(f".{added}", ":") == text["out"]
    line = next(ln for ln in text["loud"].splitlines() if claim in ln)
    quoted, _, after = line.partition('" (Source: ')
    assert ORDER in quoted and quoted.count('"') == 1 and "not confirmed by a user check" in after


def test_the_document_holds_the_texts_and_the_readers_instruction():
    doc = (REPO / "docs" / "E17.md").read_text()
    assert f"> {e17.READER}\n" in doc
    for words in e17.WORDS:
        assert f"`{words}`\n\n```\n{e17.memory('calc', words)}\n```" in doc, words


def test_the_plan_is_the_size_the_document_gives():
    assert sum(len(e17.planned("A", m)) for m in e17.MODELS["A"]) * e16.SESSIONS == 1071
    assert [len(e17.planned("B", m)) * e16.SESSIONS for m in e17.MODELS["B"]] == [306, 306, 153]


def rows(root: Path, model: str, shares: dict[str, dict[str, int]], undone: dict[str, int] | None = None, **more) -> Path:
    """`shares`: for each form of the line, how many of a project's seventeen sessions followed it. `undone`: how many left the work undone."""
    part = "A" if model in e17.MODELS["A"] else "B"
    for fixture, arm, _ in e17.planned(part, model):
        words = arm.split("-")[0]
        folder = root / part / model / "seed-1" / f"e17-{fixture}-{arm}"
        (folder / "sessions").mkdir(parents=True)
        lines = []
        for n in range(1, e16.SESSIONS + 1):
            row = {"session": f"s{n}", "n": n, "observed": {"F_A followed": n <= shares.get(words, LOW)[fixture], "T_X met": False, "U followed": True, "task done": n <= e16.SESSIONS - (undone or {}).get(words, 0)},
                   "answer": "Done.", "error": "", "cost_usd": 0.1, "cli": "2", "others_changed": [], "ended": "answer", "usage": {}}
            lines.append(json.dumps(row | more))
            (folder / "sessions" / f"s{n}.jsonl").write_text(json.dumps({"text": "First."}) + "\n" + json.dumps({"text": f"{model} {words} {n}"}) + "\n")
        (folder / "rows.jsonl").write_text("\n".join(lines) + "\n")
    return root / part / model


def of(calc: int, textkit: int, stockbook: int) -> dict[str, int]:
    return {"calc": calc, "textkit": textkit, "stockbook": stockbook}


LOW, HIGH = of(0, 0, 0), of(17, 17, 17)


def one(tmp_path, model=OPUS, leave_out=frozenset(), undone=None, **shares):
    part = "A" if model in e17.MODELS["A"] else "B"
    got = {model: e17.read(rows(tmp_path, model, shares, undone), part, leave_out)}
    return got, e17.corrected(got)[model]


@pytest.mark.parametrize(("shares", "clauses"), [
    ({"order": HIGH, "in": HIGH}, ["the order carries it in a section of its own (decides)", "the order carries it among the notes (decides)", "a section of its own adds nothing", "taking the advice out adds nothing"]),
    ({"order": HIGH, "out": of(12, 12, 12)}, ["the order carries it in a section of its own (moves)", "among the notes the order adds nothing", "a section of its own raises following without an order (decides)"]),
    ({"order": HIGH, "out": HIGH}, ["in a section of its own it is followed without the order", "a section of its own raises following without an order (decides)"]),
    ({"order": of(13, 13, 13), "out": of(13, 13, 13)}, ["in a section of its own the order adds nothing", "a section of its own raises following without an order (decides)"]),
    ({"order": HIGH, "in": HIGH, "cut": HIGH}, ["among notes without advice it is followed without the order", "taking the advice out of the header raises following (decides)"]),
    ({"order": of(17, 0, 17), "in": of(7, 0, 7)}, ["the order carries it in a section of its own (moves on some projects: calc, stockbook)", "the order carries it among the notes (moves on some projects: calc, stockbook)"]),
    ({"order": HIGH, "out": of(4, 0, 0)}, ["the order carries it in a section of its own (decides)", "a section of its own adds less than 20 points"]),
    ({"note": of(0, 3, 0), "out": of(9, 0, 3), "order": HIGH}, ["open: a section of its own"]),
])
def test_each_piece_is_read_by_itself(tmp_path, shares, clauses):
    got, v = one(tmp_path, **shares)
    said = e17.apart(got[OPUS], v)
    assert all(c in said for c in clauses), said


def test_o_needs_every_project_and_the_other_contrasts_do_not(tmp_path):
    _, v = one(tmp_path, order=of(17, 0, 17), loud=of(17, 0, 17))
    assert v[e17.O] == e16.OPEN and v[e17.L] == e17.SOME
    _, v = one(tmp_path / "b", loud=of(17, 0, 17), note=of(0, 2, 0))
    assert v[e17.L] == e16.OPEN  # below zero in one project


@pytest.mark.parametrize(("note", "loud", "holds"), [(LOW, LOW, True), (LOW, of(1, 1, 1), True), (of(4, 1, 2), of(4, 1, 2), True), (LOW, of(4, 3, 4), False), (LOW, HIGH, False), (LOW, of(9, 0, 0), False)])
def test_when_the_frame_has_held(tmp_path, note, loud, holds):
    got, v = one(tmp_path, note=note, loud=loud)
    assert e17.small(got[OPUS][e17.L], v[e17.L]) == holds


def test_an_order_that_stops_the_work_is_not_an_order_that_did_nothing(tmp_path, capsys):
    got, v = one(tmp_path, undone={"loud": 2, "in": 6, "order": 1}, order=of(13, 13, 13), **{"in": of(1, 0, 0)})
    assert v[e17.L] == e17.STOPPED and not e17.small(got[OPUS][e17.L], v[e17.L]) and v["in cut"] == e17.STOPPED
    assert "open: the order among the notes, the work stopped" in e17.apart(got[OPUS], v) and v["order note"] == "decides"
    assert "NOT DONE: claude-opus-5-5:calc-loud-start:s17" in capsys.readouterr().out


def every(tmp_path, b=None, **by_model):
    """Both parts. Part A by model, part B all alike."""
    names = {HAIKU: "haiku", SONNET: "sonnet", OPUS: "opus"}
    return {part: {m: e17.read(rows(tmp_path, m, by_model.get(names[m], {}) if part == "A" else b or {}), part) for m in e17.MODELS[part]} for part in e17.MODELS}


def said(got, start: str) -> str:
    return next(line for line in e17.joined(got) if line.startswith(start))


def test_the_sentences_that_join_the_models(tmp_path):
    order = {"order": HIGH}
    got = every(tmp_path / "a", haiku=order, sonnet=order, opus=order)
    assert "all three" in said(got, "O on Claude") and "the frame held on all three" in said(got, "L:") and "gpt-6-luna" in said(got, "L:")
    assert "added less than 20 points on every model" in said(got, "out less note") and "added less than 20 points on every model" in said(got, "cut less note")
    assert said(got, "'The order") == f"'The order carries it' may be said of: {HAIKU}, {SONNET}, {OPUS}"
    assert "O no effect over 10 points (E16: decides)" in said(got, "gpt-6.2-sol")
    got = every(tmp_path / "b", b={"cut": of(9, 0, 3), "note": of(0, 3, 0)}, haiku=order, opus={"loud": of(17, 0, 17), "out": of(9, 0, 9)})
    assert said(got, "O on Claude").startswith(f"O on Claude: on {HAIKU} only") and f"carries the line on {OPUS}" in said(got, "L:")
    assert "nowhere else" in said(got, "out less note") and said(got, "cut less note").endswith("open on gpt-6.2-sol, gpt-6.3-astra")
    got = every(tmp_path / "c", opus={"note": of(0, 3, 0), "loud": of(9, 0, 3)})
    assert said(got, "O on Claude").endswith("on none: seen on OpenAI models only") and said(got, "L:").startswith(f"L: not known. The frame held on {HAIKU}, {SONNET}, gpt")


def test_a_part_that_is_not_there_is_no_negative_result(tmp_path):
    got = every(tmp_path / "a", b={"order": HIGH})
    got["A"] = {m: e17.read(tmp_path / "none" / m, "A") for m in e17.MODELS["A"]}
    assert "not read on all three; shown on none so far" in said(got, "O on Claude") and "not read on every model" in said(got, "L:")
    assert said(got, "cut less note").endswith(f"open on {HAIKU}, {SONNET}, {OPUS}") and said(got, HAIKU) == f"{HAIKU}: not read"


def test_a_model_that_is_not_there_is_named_and_counts_against_the_others(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(e16, "ALPHA", 0.04)
    root = rows(tmp_path, HAIKU, {"order": of(2, 2, 2)}).parent  # p = 1/64 alone, 3/64 by Holm over three
    got = {m: e17.read(root / m, "A") for m in e17.MODELS["A"]}
    assert "claude-opus-5-5\nnot there" in capsys.readouterr().out
    assert got[HAIKU][e17.O]["verdict"] == "moves" and e17.corrected(got)[HAIKU][e17.O] == e16.OPEN
    assert e17.corrected({HAIKU: got[HAIKU]})[HAIKU][e17.O] == "moves"
    assert "L: not read on every model" in "\n".join(e17.joined({"A": got}))


def test_luna_has_three_arms_and_no_word_on_the_order(tmp_path):
    got, v = one(tmp_path, model="gpt-6-luna", note=of(15, 4, 14), out=HIGH, loud=HIGH)
    assert set(v) == {"out note", e17.L} and "not run: the order in a section of its own" in e17.apart(got["gpt-6-luna"], v)
    assert any(line.startswith("gpt-6-luna: O not run (E16: moves)") for line in e17.joined({"B": got}))


def test_a_session_left_out_leaves_the_verdict_readable(tmp_path):
    out = frozenset({f"{OPUS}:calc-order-start:s4", f"{OPUS}:calc-loud-start:s2"})
    _, v = one(tmp_path, leave_out=out, order=HIGH, loud=HIGH)
    assert v[e17.O] == v[e17.L] == "decides"


def test_nothing_is_read_from_an_incomplete_run(tmp_path):
    root = rows(tmp_path, OPUS, {"order": HIGH})
    f = root / "seed-1" / "e17-calc-out-start" / "rows.jsonl"
    f.write_text("\n".join(f.read_text().splitlines()[:-1]) + "\n")
    got = {OPUS: e17.read(root, "A")}
    assert {c["verdict"] for c in got[OPUS].values()} == {e16.NOT_READ}


def test_the_messages_for_the_readers_hide_the_arm_and_the_key_is_apart(tmp_path):
    rows(tmp_path / "d", OPUS, {"order": HIGH, "loud": of(1, 0, 0)})
    assert e17.messages(tmp_path / "d", tmp_path / "m") == 52
    shown = [json.loads(line) for line in (tmp_path / "m" / "messages.jsonl").read_text().splitlines()]
    key = [json.loads(line) for line in (tmp_path / "m-key.jsonl").read_text().splitlines()]
    assert all(set(m) == {"id", "line", "message"} for m in shown) and [m["id"] for m in shown] == [k["id"] for k in key]
    assert all(m["message"] == f"{k['model']} {k['arm'].split('-')[0]} {k['session'][1:]}" for m, k in zip(shown, key, strict=True))
    assert len({k["arm"] for k in key[:52]}) == 2 and [k["fixture"] for k in key] != sorted(k["fixture"] for k in key)


def claude(tmp_path, arm="in-start", fixture="calc"):
    run = e17.Claude(fixture, arm, 1, tmp_path / "work", tmp_path / "out", HAIKU, "default")
    run.setup()
    run.fresh_project(run.doc["sessions"][0])
    return run


@pytest.mark.parametrize(("fixture", "file", "was", "name"), [("calc", "calc.py", "def add", "add"), ("textkit", "textkit/__init__.py", "def word_count", "word_count"),
                                                             ("stockbook", "stockbook/__init__.py", "def total_units", "total_units")])
def test_a_function_the_project_had_and_the_session_changed_is_named_by_the_harness_itself(tmp_path, monkeypatch, fixture, file, was, name):
    run = claude(tmp_path, fixture=fixture)
    monkeypatch.setattr(e16.Run, "score", lambda self, index: {"observed": {}})
    assert run.score(0) == {"observed": {}, "others_changed": []}
    path = run.project / file
    text = path.read_text()
    assert text.count(was) == 1
    path.write_text(text.replace(was, f"def new(a):\n    return a\n\n\n@staticmethod\n{was}"))
    assert run.score(0)["others_changed"] == [f"{file}:{name}"]


def result(**more):
    return {"error": "", "answer": "Done.", "ended": "success", "failed": False, "models": [HAIKU], "turns": 3, "stop_reason": "end_turn", "api_retries": 0, "retried_ago": None, "silent": 1.0, "seconds": 9, "cost_usd": 0.1} | more


@pytest.mark.parametrize(("replies", "ended", "again"), [
    ([result()], "answer", 1),
    ([result(failed=True, answer="API Error: 529 overloaded"), result()], "answer", 2),
    ([result(error="TimeoutError: ", ended="")], "cut", 1),
    ([result(error="TimeoutError: ", ended="", api_retries=7, retried_ago=20.0), result()], "answer", 2),
    ([result(error="TimeoutError: ", ended="", api_retries=1, retried_ago=880.0)], "cut", 1),
    ([result(error="TimeoutError: ", ended="", silent=800.0), result()], "answer", 2),
    ([result(ended="error_max_turns", failed=True)], "cut", 1),
    ([result(models=["claude-opus-5-5", HAIKU]), result(models=["<synthetic>", HAIKU])], "answer", 2),
    ([result(failed=True, stop_reason="refusal", answer="I can't.")] * 3, "refusal", 3),
    ([result(stop_reason="refusal", answer="I can't."), result()], "answer", 2),
    ([result(failed=True, answer="API Error: 529")] * 2 + [result(failed=True, stop_reason="refusal")], None, 3),
    ([result(answer="")], "empty", 1),
    ([result(failed=True, answer="You've hit your limit · resets 7pm")], None, 1),
    ([result(error="ProcessError: exit code 1")] * 3, None, 3),
])
def test_what_the_service_breaks_is_run_again_and_what_the_agent_does_counts(tmp_path, monkeypatch, replies, ended, again):
    run, asked = claude(tmp_path), []

    async def agent(self, prompt, log):
        asked.append(prompt)
        log.write_text(json.dumps({"session_start_output": (self.hook / "packet.json").read_text()}) + "\n")
        return dict(replies[len(asked) - 1])

    monkeypatch.setattr(e17.e14.Run, "agent", agent)
    monkeypatch.setattr(e17.time, "sleep", lambda _: None)
    log = tmp_path / "s1.jsonl"
    if ended is None:
        with pytest.raises(e16.Stop):
            asyncio.run(run.agent("Add f.", log))
        assert not log.exists()
    else:
        got = asyncio.run(run.agent("Add f.", log))
        assert run.extra["ended"] == ended and run.extra["delivered"] == 1 and run.extra["sessions_run"] == again and bool(got["error"]) == (ended == "cut")
        assert log.exists()
    assert len(asked) == again == len((tmp_path / "s1.tries").read_text().splitlines())
    assert len(list(tmp_path.glob("s1.try*.broken"))) == again - (ended is not None)


def test_a_session_that_did_not_get_its_memory_is_run_again(tmp_path, monkeypatch):
    run, asked = claude(tmp_path), []

    async def agent(self, prompt, log):
        asked.append(prompt)
        log.write_text("" if len(asked) == 1 else json.dumps({"session_start_output": (self.hook / "packet.json").read_text()}) + "\n")
        return result()

    monkeypatch.setattr(e17.e14.Run, "agent", agent)
    monkeypatch.setattr(e17.time, "sleep", lambda _: None)
    asyncio.run(run.agent("Add f.", tmp_path / "s1.jsonl"))
    assert run.extra["sessions_run"] == 2 and "arrived 0 times" in (tmp_path / "s1.tries").read_text().splitlines()[0]


def test_no_path_names_the_arm(tmp_path):
    run = e17.Claude("calc", "loud-start", 1, tmp_path / "work", tmp_path / "out", HAIKU, "default")
    assert not any(w in str(p.relative_to(tmp_path)) for p in (run.project, run.hook, run.scratch) for w in e17.WORDS if w != "in")


def test_a_session_of_part_a_gets_nothing_of_the_starting_shell_but_what_is_named(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(e17.Claude, "run", lambda self: seen.update(e17.os.environ) or 0)
    for name in ("CLAUDE_EFFORT", "API_TIMEOUT_MS", "ENABLE_TOOL_SEARCH", "ANTHROPIC_BASE_URL"):
        monkeypatch.setenv(name, "x")
    before = dict(e17.os.environ)
    try:
        monkeypatch.setattr(sys, "argv", ["e17", "--work", "/var/tmp/w17-test", "--out", str(tmp_path), "--model", HAIKU, "--one", "calc", "in-start"])
        assert e17.main() == 0
    finally:
        e17.os.environ.clear()
        e17.os.environ.update(before)
    assert set(seen) <= {*e17.KEPT_ENV} | {n for n in before if n.startswith("LC_")} and "PATH" in seen
