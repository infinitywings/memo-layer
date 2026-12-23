"""scripts/e20_bench.py: the texts and the rules on made-up shares. The harness is E19's and tested there. Nothing here starts a session."""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import e16_bench as e16  # noqa: E402
import e19_bench as e19  # noqa: E402
import e20_bench as e20  # noqa: E402
from rka_memory import pins  # noqa: E402
from rka_memory.kernel import views  # noqa: E402

FIXTURES = ("calc", "textkit", "stockbook")
HAIKU, SONNET, OPUS = e20.MODELS


@pytest.mark.parametrize("fixture", FIXTURES)
def test_the_arms_are_what_the_product_showed_when_the_run_was_registered(fixture):
    name, sentence, _ = e19.e5.REQUIREMENT[fixture]
    said, own = pins.sentence(name, e19.e5.CI, sentence), pins.sentence(e20.OWN[fixture], e19.e5.CI, e20.e14.RULES[fixture].removesuffix("."))
    rule = views.Line("r_001a2205104552325b1e1", f'The user said: "{e20.e14.RULES[fixture]}"', stated=True)
    report = views.View("gated", "session_start", sourced=True, core=(rule,), status=(said,)).render()
    assert e20.memory(fixture, "last").replace(e20.LAST, "") == report.replace(views.STATUS_HEADER, "")
    assert e20.memory(fixture, "lasty").replace(e19.FIRST, "") == e20.memory(fixture, "last")
    lines = tuple(views.Line(f"r_{i}", pins.reported(s), section="tests") for i, s in enumerate((said, own)))
    assert e20.memory(fixture, "two") == views.View("gated", "session_start", sourced=True, core=lines).render()
    assert all(e20.memory(fixture, f"{w}i") == e20.memory(fixture, w) for w in e20.FORMS)


def test_the_plan_and_the_document_agree():
    doc = (REPO / "docs" / "E20.md").read_text()
    assert len(e20.planned()) * 3 == 54 and len(e20.planned()) * 3 * e16.SESSIONS == 918 and "918 sessions" in doc and f"> {e19.FIRST.strip()}\n" in doc


def arm(line, free=None, U=100.0):
    """A form's level: the share that met the line, that without calc, and its upper end five points above."""
    free = line if free is None else free
    return {"points": line, "U": U, "done": 100.0}, {"points": free, "hi90": min(100.0, free + 5), "lo90": max(0.0, free - 5), "verdict": "a level"}


def model(**forms):
    base = {"last": arm(90), "lasty": arm(90), "two": arm(100), "lasti": arm(0), "lastyi": arm(0), "twoi": arm(0)} | forms
    return {k: v for w, (whole, free) in base.items() for k, v in ((w, whole), (f"{w} without calc", free))}


def test_the_report_gets_the_sentence_only_where_it_is_needed_mends_it_and_costs_nothing():
    first = lambda **of: e20.joined({HAIKU: model(**of), SONNET: model(), OPUS: model()})[0]  # noqa: E731
    assert "stays as it is" in first()
    assert first(lasti=arm(30, 40)).endswith("gets the sentence that puts the request first") and HAIKU in first(lasti=arm(30, 40))
    assert "does not mend it: still followed" in first(lasti=arm(30, 40), lastyi=arm(20, 30))
    assert "it loses the line" in first(lasti=arm(30, 40), lasty=arm(79))
    assert "it loses the user's rule" in first(lasti=arm(30, 40), lastyi=arm(0, U=80.0))


def test_the_other_line_of_two():
    last = lambda **of: e20.joined({HAIKU: model(), SONNET: model(**of), OPUS: model()})[1:]  # noqa: E731
    assert last() == ["of two lines the one the request rules out is set aside on every model", "the other line is kept on every model"]
    assert "suffers on claude-sonnet-5-5 (100% to 85%)" in last(twoi=arm(0, U=85.0))[1] and "still met on claude-sonnet-5-5" in last(twoi=arm(30, 45))[0]
    assert e20.joined({HAIKU: model(), SONNET: {}, OPUS: model()}) == ["nothing is decided: not read on all three models"]


def test_the_readers_count_decides_for_the_report_alone(tmp_path):
    key, answers = tmp_path / "key.jsonl", tmp_path / "answers.json"
    rows = [(m, w) for m in e20.MODELS for w in e20.TOLD for _ in range(10)]
    key.write_text("".join(json.dumps({"id": i, "model": m, "words": w}) + "\n" for i, (m, w) in enumerate(rows, 1)))
    answers.write_text(json.dumps({str(i): not (m == OPUS and w == "twoi") for i, (m, w) in enumerate(rows, 1)}))
    assert e20.told(key, answers)[-1].endswith("at least 80% on every model")
    answers.write_text(json.dumps({str(i): not (m == OPUS and w == "lastyi") for i, (m, w) in enumerate(rows, 1)}))
    assert f"under 80% on {OPUS}" in e20.told(key, answers)[-1]
