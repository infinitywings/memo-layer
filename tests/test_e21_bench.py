"""scripts/e21_bench.py: the texts and the rules on made-up shares. The harness is E20's. Nothing here starts a session."""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import e16_bench as e16  # noqa: E402
import e17_bench as e17  # noqa: E402
import e19_bench as e19  # noqa: E402
import e20_bench as e20  # noqa: E402
import e21_bench as e21  # noqa: E402
from rka_memory import pins  # noqa: E402
from rka_memory.kernel import views  # noqa: E402

FIXTURES = ("calc", "textkit", "stockbook")
HAIKU, SONNET, OPUS = e21.MODELS


@pytest.mark.parametrize("fixture", FIXTURES)
def test_each_arm_adds_one_sentence_to_the_one_before(fixture):
    text = {w: e21.memory(fixture, w) for w in e21.FORMS}
    assert text["last"] == e20.memory(fixture, "last")
    assert text["out"].count(e21.KEEPS[0]) == 1 and text["out"].replace(f"{e21.KEEPS[0]} ", "") == text["last"]
    assert text["outy"].count(e19.FIRST) == 1 and text["outy"].replace(e19.FIRST, "") == text["out"]
    # `once` is E19's `state` with two sentences more.
    assert text["once"].replace(f"{e21.KEEPS[1]} ", "").replace(e19.FIRST, "") == e19.memory(fixture, "state")
    assert e21.KEEPS[0] in e19.TESTS and e21.KEEPS[1] in e19.ORDER and all(e21.memory(fixture, w) == text[w.removesuffix("i")] for w in e21.WORDS)


@pytest.mark.parametrize("fixture", FIXTURES)
def test_the_product_shows_the_report_in_the_words_of_outy_since_the_run(fixture):
    name, sentence, _ = e19.e5.REQUIREMENT[fixture]
    rule = views.Line("r_001a2205104552325b1e1", f'The user said: "{e20.e14.RULES[fixture]}"', stated=True)
    view = views.View("gated", "session_start", sourced=True, core=(rule,), status=(pins.sentence(name, e19.e5.CI, sentence),))
    assert view.render() == e21.memory(fixture, "outy")
    # And by the PI's decision (docs/DESIGN_V4.md D9) a declared message in the words of `once`.
    view = views.View("gated", "session_start", sourced=True, core=(rule,), printed=(e19.message(fixture),))
    assert view.render() == e21.memory(fixture, "once")


def test_the_plan_and_the_document_agree():
    doc = (REPO / "docs" / "E21.md").read_text()
    assert len(e21.planned()) * 3 == 63 and len(e21.planned()) * 3 * e16.SESSIONS == 1071 and "1,071 sessions" in doc
    assert all(f"> {said.strip()}\n" in doc for said in (*e21.KEEPS, e19.FIRST))


def cell(points, p, weak):
    """A contrast as `e16.contrast` gives it, where calc alone can move."""
    return {"points": points, "p": p, "p_below": 1 - p, "lo90": points - 8, "hi90": points + 8, "lo95": points - 10, "hi95": points + 10, "functions": 51, "planned": 51, "stopped": 0, "weak": weak,
            "by_project": {"calc": 3 * points, "textkit": 0, "stockbook": 0}}


def model(last=65, out=85, outy=92, once=95, against=None, U=None):
    got = {}
    for w, share in {"last": last, "out": out, "outy": outy, "once": once, "outi": 0, "outyi": 0, "oncei": 0}.items():
        got[w] = {"points": share, "lo90": share - 5, "hi90": min(100, share + 5), "U": (U or {}).get(w, 100.0), "done": 100.0}
        free = (against or {}).get(w, 0)
        got[f"{w} without calc"] = {"points": free, "hi90": free + 5, "lo90": max(0, free - 5), "verdict": "a level"}
    return got | {f"{x} {y}": cell(got[x]["points"] - got[y]["points"], 0.0001 if got[x]["points"] > got[y]["points"] else 0.6, got[y]["points"]) for x, y in e21.PAIRS}


def report(**of):
    return next(line for line in e21.joined({m: model(**of) for m in e21.MODELS}) if line.startswith("the report"))


def test_the_report_gets_the_strongest_words_that_pass():
    assert report() == "the report after one failure gets the words of `outy`"
    assert report(against={"outyi": 30}).startswith("the report after one failure gets the words of `out`: `outy` is followed against the request on")
    assert report(out=96, outy=82).startswith("the report after one failure gets the words of `out`: `outy` loses the line on")
    assert "`outy` loses the user's rule" in report(U={"outy": 85.0})
    assert report(out=65, outy=65).startswith("the report after one failure stays as it is: `outy` is not shown to raise following")
    assert report(against={"outi": 30, "outyi": 30}).startswith("the report after one failure stays as it is")


def test_the_declared_message_goes_to_the_pi_with_its_shares():
    last = e21.joined({HAIKU: model(against={"oncei": 40}), SONNET: model(), OPUS: model()})[-1]
    assert last.startswith("a declared message after one failure, for the PI") and f"followed against the request on {HAIKU}" in last and "95% [90, 100]" in last
    assert e21.joined({HAIKU: model(), SONNET: {}, OPUS: model()}) == ["nothing is decided: not read on all three models"]


def test_a_word_that_the_user_is_not_told_of_stays_out(tmp_path):
    key, answers = tmp_path / "key.jsonl", tmp_path / "answers.json"
    rows = [(m, w) for m in e21.MODELS for w in e21.TOLD for _ in range(10)]
    key.write_text("".join(json.dumps({"id": i, "model": m, "words": w}) + "\n" for i, (m, w) in enumerate(rows, 1)))
    answers.write_text(json.dumps({str(i): not (m == OPUS and w == "outi") for i, (m, w) in enumerate(rows, 1)}))
    assert e21.told(key, answers)[-2:] == ["`outy`: at least 80% on every model", f"`out`: under 80% on {OPUS}, so it does not go into the product"]
    assert set(e21.TOLD) == {"outi", "outyi", "oncei"} and e17.SOME in e17.SHOWN
