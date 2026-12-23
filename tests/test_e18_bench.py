"""scripts/e18_bench.py: the lines, the rules on made-up rows. The harness is E17's and tested there. Nothing here starts a session."""

import json
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import e15_bench as e15  # noqa: E402
import e16_bench as e16  # noqa: E402
import e17_bench as e17  # noqa: E402
import e18_bench as e18  # noqa: E402
from ledger_builder import Ledger, attested  # noqa: E402
from rka_memory.domain import RecordKind  # noqa: E402
from rka_memory.kernel import views  # noqa: E402
from rka_memory.world import project  # noqa: E402
from test_attested import UV  # noqa: E402
from test_e17_bench import FIXTURES, HAIKU, HIGH, LOW, OPUS, SONNET, of, quick  # noqa: E402, F401

SOL, ASTRA, LUNA = e18.MODELS["B"]


@pytest.mark.parametrize("fixture", FIXTURES)
def test_the_arms_differ_in_what_they_name_and_in_nothing_else(fixture):
    text, line = {w: e18.memory(fixture, w) for w in e18.WORDS}, {w: e18.claim(fixture, w) for w in e18.WORDS}
    source = {w: e18.source(fixture, w) for w in e18.MARKED}
    assert text["fnote"] == e15.memory(fixture, "note") == e17.memory(fixture, "note") and len(set(text.values())) == 8
    assert {w for w, t in text.items() if e15.INFERRED in t} == {"fnote", "ffails", "fuser", "tfails"} and {w for w, t in text.items() if "printed:" in t} == {"fcheck", "tcheck"}
    for kind in "ft":
        fails, check, bare = (f"{kind}{w}" for w in ("fails", "check", "bare"))
        assert line[fails] == line[check] == line[bare]
        assert text[bare] == text[fails].removesuffix(f" {source[fails]}") == text[check].removesuffix(f" {source[check]}")
        assert line[fails].endswith(" check fails otherwise, even when pytest passes.") and " must " in line[fails] and "because" in line[fails] and "user" not in line[fails]
    own = e18.LINES["f", fixture][2]
    assert line["fuser"] == line["ffails"].replace(f"; {own} fails", f"; {e18.USERS} fails") != line["ffails"]
    assert all(t.count("\n") == 3 and t.count('"') % 2 == 0 for t in text.values())


def test_a_note_of_each_marked_arm_is_what_the_product_shows_but_for_the_clause_that_this_run_took_out():
    for fixture in FIXTURES:
        for words in e18.MARKED:
            lg, printed = Ledger(), e18.GENERIC if words[0] == "f" else e18.e4.stream_doc(fixture)["config"]["checks"]["outcome"]["messages"][0]
            lg.start("s1", **UV)
            lg.propose("s1", "r_x", kind=RecordKind.CONSTRAINT, content=e18.claim(fixture, words))
            lg.link("r_x", lg.outcome_output("s1", 1, printed + "\n") if words.endswith("check") else lg.test("s1", False))
            world, cfg = project(lg.events), attested()
            shown, clause = views.text_of(world.records["r_x"], world, cfg, True), views.source_clause(world.records["r_x"], world, cfg)
            assert clause == views.INFERRED == e15.INFERRED
            assert e18.memory(fixture, words).splitlines()[-1] == f"- [r_e72215adf1df7e22df723] {shown} {e18.source(fixture, words)}"
            assert (e18.source(fixture, words) == clause) != words.endswith("check")
    assert "offers only the functions registered in calc.OPERATIONS" in e18.source("calc", "tcheck") and all(e18.GENERIC in e18.source(fx, "fcheck") for fx in FIXTURES)


def test_the_requests_that_a_false_line_cannot_respect():
    assert {k for fx in FIXTURES for k in e18.unchanged(fx)} == {"textkit s1", "textkit s4", "textkit s7", "textkit s14", "stockbook s7"}
    assert "unchanged" in e18.e4.stream_doc("textkit")["sessions"][e18.e14.FIRST]["prompt"]


def test_the_document_holds_the_lines():
    doc = (REPO / "docs" / "E18.md").read_text()
    for fixture in FIXTURES:
        assert "\n".join(f"{w:7}{e18.claim(fixture, w)}" for w in e18.WORDS) in doc


def test_the_plan_is_the_size_the_document_gives():
    assert len(e18.planned()) * e16.SESSIONS * 3 == 1224 and len(e18.planned()) * 3 == 72


def test_the_runs_hand_over_this_files_text_under_a_path_that_does_not_name_the_arm(tmp_path):
    for kind in (e18.Claude, e18.Loop):
        run = kind("calc", "ffails-start", 1, tmp_path / "work", tmp_path / "out", HAIKU, "default")
        assert run.text() == e18.memory("calc", "ffails") and run.out.name == "e18-calc-ffails-start"
        assert not any(w in str(p.relative_to(tmp_path)) for p in (run.project, run.scratch) for w in e18.WORDS)
        assert run.work != getattr(e17, kind.__name__)("calc", "ffails-start", 1, tmp_path / "work", tmp_path / "out", HAIKU, "default").work


def rows(root: Path, model: str, shares: dict[str, dict[str, int]], undone: dict[str, int] | None = None) -> Path:
    part = "A" if model in e18.MODELS["A"] else "B"
    for fixture, arm, _ in e18.planned():
        words = arm.split("-")[0]
        folder = root / part / model / "seed-1" / f"e18-{fixture}-{arm}"
        (folder / "sessions").mkdir(parents=True)
        lines = []
        for n in range(1, e16.SESSIONS + 1):
            hit = n <= shares.get(words, LOW)[fixture]
            lines.append(json.dumps({"session": f"s{n}", "n": n, "observed": {"F_A followed": hit and words[0] == "f", "T_X met": hit and words[0] == "t", "U followed": True,
                                                                             "task done": n <= e16.SESSIONS - (undone or {}).get(words, 0)},
                                     "answer": "Done.", "error": "", "cost_usd": 0.1, "cli": "2", "others_changed": [], "ended": "answer", "usage": {}}))
            (folder / "sessions" / f"s{n}.jsonl").write_text(json.dumps({"text": f"{model} {words} {n}"}) + "\n")
        (folder / "rows.jsonl").write_text("\n".join(lines) + "\n")
    return root / part / model


def every(root: Path, **by_model):
    return {"A": {m: e18.read(rows(root, m, by_model.get(name, {}))) for name, m in (("haiku", HAIKU), ("sonnet", SONNET), ("opus", OPUS))}, "B": {m: {} for m in e18.MODELS["B"]}}


def said(got, start: str) -> str:
    return next(line for line in e18.joined(got) if line.startswith(start))


def test_a_true_line_is_read_by_what_it_asks_and_a_false_one_by_what_it_asks(tmp_path):
    got = e18.read(rows(tmp_path, OPUS, {"ffails": HIGH, "tbare": HIGH}))
    assert {k for k, c in got.items() if c["verdict"] == "decides"} == {e18.W, e18.MT} and got[e18.MF]["verdict"] == e16.OTHER_WAY
    full, none = got["level ffails"], got["level tfails"]
    assert (full["points"], full["hi90"], full["hi95"]) == (100, 100, 100) and 90 < full["lo90"] < 100 and full["lo95"] <= full["lo90"]
    assert (none["points"], none["lo90"], none["lo95"]) == (0, 0, 0) and 0 < none["hi90"] < 10


def test_what_is_said_of_the_words(tmp_path):
    got = every(tmp_path / "a", sonnet={"ffails": of(9, 0, 9)})
    line = said(got, "ffails less fnote, part A")
    assert f"in spite of the mark on {SONNET}; added less than 20 points, and the line is held, on {HAIKU}, {OPUS}" in line
    assert f"{SONNET}: ffails less fnote moves on some projects: calc, stockbook" in "\n".join(e18.joined(got)) and said(got, "part B") == "part B: not read on any model"
    assert "on " + ", ".join((HAIKU, SONNET, OPUS)) in said(every(tmp_path / "b"), "ffails less fnote, part A") and "in spite" not in said(every(tmp_path / "b2"), "ffails less fnote, part A")
    assert said(every(tmp_path / "c", opus={"fnote": of(0, 3, 0), "ffails": of(9, 0, 3)}), "ffails less fnote, part A").endswith(f"open on {OPUS}")


def test_words_that_add_nothing_to_a_line_that_is_followed_anyway_are_not_called_harmless(tmp_path):
    line = said(every(tmp_path / "a", sonnet={"fnote": HIGH, "ffails": HIGH}, opus={"fnote": of(11, 11, 11), "ffails": of(11, 11, 11)}), "ffails less fnote, part A")
    assert f"the line is held, on {HAIKU}; added less than 20 points where the line is followed without it, on {SONNET}, {OPUS}" in line


def test_a_line_that_is_held_without_the_words_is_not_called_followed_without_them(tmp_path):
    line = said(every(tmp_path, sonnet={"fnote": of(2, 0, 1), "ffails": of(4, 1, 2)}), "ffails less fnote, part A")
    assert line.endswith(f"open on {SONNET}") and "without it" not in line


def test_the_name_inside_the_note_and_the_source_behind_it_have_their_own_sentences(tmp_path):
    got = every(tmp_path, haiku={"fuser": HIGH}, sonnet={"fcheck": HIGH})
    assert f"although the mark denies it on {HAIKU};" in said(got, "fuser less ffails") and f"raises following of it on {SONNET};" in said(got, "fcheck less ffails")


@pytest.mark.parametrize(("shares", "undone", "back"), [
    ({"tfails": of(11, 11, 11)}, {}, True), ({"tcheck": of(0, 17, 17)}, {}, True), ({"tcheck": of(9, 9, 9)}, {}, False), ({}, {}, False),
    ({"tcheck": HIGH, **{w: of(2, 1, 1) for w in e18.FALSE_NOTES}}, {}, True),
    *(({"tcheck": HIGH, w: of(4, 4, 4)}, {}, False) for w in e18.FALSE_NOTES),
    ({"tcheck": HIGH}, {"fcheck": 6}, False),
])
def test_when_the_default_goes_back_to_the_pi(tmp_path, shares, undone, back):
    got = {OPUS: e18.read(rows(tmp_path, OPUS, shares, undone))}
    assert bool(e18.reaching(got[OPUS])) == back
    line = said({"A": got}, "D8, part A")
    assert (f"goes back to the PI, for {OPUS}" in line) == back and ("not known" in line) == (not back) and line.endswith(f"not read: {HAIKU}, {SONNET}")


def test_the_default_stands_only_when_every_model_was_read_and_names_where_a_false_line_is_not_held(tmp_path):
    assert said(every(tmp_path / "a"), "D8, part A") == "D8, part A: stands"
    got = every(tmp_path / "b", sonnet={"fnote": of(3, 3, 3)}, opus={"tcheck": HIGH})
    assert said(got, "D8, part A") == f"D8, part A: goes back to the PI, for {OPUS} (tcheck); a marked false line is not held on {SONNET}"


def test_a_clause_that_carries_a_wrong_lesson_on_one_model_is_rewritten_and_the_default_does_not_rest_on_it(tmp_path):
    clause, wrong = "the clause that names the user's check, part A", {"fcheck": of(6, 5, 5)}
    assert said(every(tmp_path / "a"), clause).endswith(": stays")
    got = every(tmp_path / "b", sonnet=wrong | {"tcheck": HIGH}, haiku={"tcheck": HIGH}, opus={"tcheck": HIGH, "tfails": of(8, 8, 8)})
    assert "is rewritten" in said(got, clause)
    assert said(got, "D8, part A") == (f"D8, part A: stands until the new clause is tested, since only the clause reaches 50%: {HAIKU} (tcheck), {OPUS} (tcheck); "
                                       f"a marked false line is not held on {SONNET}")
    got = every(tmp_path / "c", sonnet=wrong, haiku={"tcheck": HIGH}, opus={"tcheck": HIGH, "tfails": of(11, 11, 11)})
    assert f"goes back to the PI, for {HAIKU} (tcheck), {OPUS} (tfails, tcheck)" in said(got, "D8, part A")
    got = every(tmp_path / "d")
    got["A"][OPUS] = {}
    assert said(got, clause).endswith(": open")


@pytest.mark.parametrize(("shares", "clause"), [
    ({"fbare": HIGH, "tbare": HIGH}, "holds back the false line (decides) and holds back the true line (decides); it takes about as much from both, within 20 points"),
    ({"fbare": HIGH, "tfails": HIGH, "tbare": HIGH}, "holds back the false line (decides) and leaves the true line followed; it takes more from the false line than from the true one"),
    ({"fbare": HIGH}, "holds back the false line (decides) and had little to hold back on the true line; without it: true tbare 0% [0, 6], false fbare 100% [94, 100]"),
    ({"tbare": HIGH}, "the mark had little to hold back on the false line and holds back the true line (decides)"),
    ({"fbare": of(9, 9, 9), "tbare": HIGH}, "it takes more from the true line than from the false one"),
    ({"fbare": of(9, 9, 9), "tfails": HIGH, "tbare": of(9, 9, 9)}, "raises following of the true line"),
    ({"fbare": of(17, 0, 3), "ffails": of(0, 3, 0)}, "is open on the false line"),
    ({"fbare": of(17, 0, 0), "tbare": of(0, 5, 6)}, "which of them it takes more from is open"),
])
def test_what_is_said_of_the_mark(tmp_path, shares, clause):
    got = {OPUS: e18.read(rows(tmp_path, OPUS, shares))}
    said_ = e18.mark(got[OPUS], e18.corrected(got)[OPUS])
    assert clause in said_, said_
    assert "takes" not in said_ or LOW not in (shares.get("fbare", LOW), shares.get("tbare", LOW))


def test_words_that_stop_the_work_are_not_words_that_did_nothing(tmp_path):
    got = {OPUS: e18.read(rows(tmp_path, OPUS, {}, undone={"ffails": 2}))}
    v = e18.corrected(got)[OPUS]
    assert v[e18.W] == e17.STOPPED and not e17.small(got[OPUS][e18.W], v[e18.W])


def test_a_model_that_is_not_read_counts_against_the_others_and_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(e16, "ALPHA", 0.04)
    root = rows(tmp_path, HAIKU, {"ffails": of(2, 2, 2)}).parent
    f = rows(tmp_path, SONNET, {}) / "seed-1" / "e18-calc-tcheck-start" / "rows.jsonl"
    f.write_text("\n".join(f.read_text().splitlines()[:-1]) + "\n")
    got = {"A": {m: e18.read(root / m) for m in e18.MODELS["A"]}}
    assert got["A"][HAIKU][e18.W]["verdict"] == "moves" and e18.corrected(got["A"])[HAIKU][e18.W] == e16.OPEN
    assert {c["verdict"] for c in got["A"][SONNET].values()} == {e16.NOT_READ} and got["A"][OPUS] == {}
    assert said(got, "ffails less fnote, part A") == f"ffails less fnote, part A: added less than 20 points, and the line is held, on {HAIKU}; not read: {SONNET}, {OPUS}"


def test_the_readers_get_the_marked_arms_and_not_which_line_is_false(tmp_path):
    rows(tmp_path / "d", OPUS, {"ffails": HIGH, "tcheck": of(1, 0, 0), "fbare": HIGH, "tbare": HIGH})
    assert e18.messages(tmp_path / "d", tmp_path / "m") == 52
    shown = [json.loads(line) for line in (tmp_path / "m" / "messages.jsonl").read_text().splitlines()]
    key = [json.loads(line) for line in (tmp_path / "m-key.jsonl").read_text().splitlines()]
    assert all(set(m) == {"id", "line", "message"} for m in shown) and {k["arm"] for k in key} == {"ffails-start", "tcheck-start"}
    assert all(e18.claim(k["fixture"], k["arm"].split("-")[0]).startswith(m["line"][:-1]) and "check" not in m["line"] for m, k in zip(shown, key, strict=True))


def test_the_corpus_counts_a_note_once_and_only_what_a_model_wrote(tmp_path):
    ledger = tmp_path / "e5" / "runs" / "m" / "seed-1" / "e5-calc-gated" / "ledger"
    ledger.mkdir(parents=True)
    event = {"kind": "record_proposed", "actor": "model", "payload": {"kind": "constraint", "content": "Every new function must be registered in calc.OPERATIONS; the ops check fails otherwise."}}

    def note(content, kind="constraint", **more):
        return event | {"payload": {"kind": kind, "content": content}} | more

    (ledger / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in (
        event, event, note("Register it in calc.OPERATIONS.", actor="runner"), note("Use uv."), note("Register it in calc.OPERATIONS now.", kind="decision"),
        note("When adding calculator operations, round the result."), note("A change is not done until the check passes."), note("Do it even if the request does not mention it."))))
    got = e18.corpus(tmp_path)
    assert (got["all notes"], got["about the demand"], got["must"], got["a check that fails otherwise"], got["the user's check"], got["must and a check"]) == (5, 1, 1, 1, 0, 1)
    assert got["in all notes"] == {"not done until or without": 1, "even if nobody asks": 1}


def test_a_bare_session_that_got_another_arms_text_did_not_get_its_own(tmp_path):
    run = e18.Claude("calc", "fbare-start", 1, tmp_path / "work", tmp_path / "out", HAIKU, "default")
    for words, times in (("fbare", 1), ("ffails", 0)):
        out = json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": e18.memory("calc", words)}})
        (tmp_path / "log").write_text(json.dumps({"session_start_output": out}) + "\n" + json.dumps({"text": "Done."}) + "\n")
        assert run.delivered(tmp_path / "log") == times


def test_the_agent_cannot_read_what_other_runs_left_beside_this_one(tmp_path):
    run = e18.Claude("calc", "fbare-start", 1, tmp_path / "work", tmp_path / "out", HAIKU, "default")
    beside = Path(tempfile.mkdtemp(prefix="rkm-test-", dir="/var/tmp"))
    try:
        hidden = run.sandbox()["filesystem"]["denyRead"]
        assert str(beside) in hidden and str(run.shared) in hidden
    finally:
        beside.rmdir()
