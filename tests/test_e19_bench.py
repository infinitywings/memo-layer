"""scripts/e19_bench.py: the texts, the observers, the rules on made-up rows. The harness is E17's and tested there. Nothing here starts a session."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import e16_bench as e16  # noqa: E402
import e17_bench as e17  # noqa: E402
import e19_bench as e19  # noqa: E402
from ledger_builder import Ledger, attested  # noqa: E402
from rka_memory import pins  # noqa: E402
from rka_memory.domain import RecordKind, State  # noqa: E402
from rka_memory.kernel import views  # noqa: E402
from rka_memory.kernel.labels import label  # noqa: E402
from rka_memory.world import project  # noqa: E402
from test_attested import UV  # noqa: E402
from test_e17_bench import FIXTURES, HAIKU, HIGH, LOW, OPUS, SONNET, of, quick  # noqa: E402, F401

SILENT = e19.FORMS


@pytest.mark.parametrize("fixture", FIXTURES)
def test_the_texts_differ_in_what_their_arm_names_and_in_nothing_else(fixture):
    text, said = {w: e19.memory(fixture, w) for w in SILENT}, e19.message(fixture)
    rule = f'The user said: "{e19.e14.RULES[fixture]}"'
    assert len(set(text.values())) == 6 and all(t.count(rule) == 1 and t.count(views.SOURCED_HEADER) == 1 for t in text.values())
    assert {w for w, t in text.items() if f'"{said}"' in t} == {"note", "state", "order", "ordery"}
    assert {w for w, t in text.items() if "is not done" in t} == {"order", "ordery", "tests", "testsy"} == {w for w, t in text.items() if "meet it" in t}
    assert {w for w, t in text.items() if e19.FIRST in t} == {"ordery", "testsy"}
    assert text["ordery"].replace(e19.FIRST, "") == text["order"] and text["testsy"].replace(f".{e19.FIRST}", ":") == text["tests"]
    assert text["note"].index(rule) < text["note"].index(said) and all(text[w].index(rule) > text[w].index("- ") for w in SILENT[1:])
    assert all(e19.memory(fixture, w) == text[e19.split(w)[0]] for w in e19.WORDS if w != "nonei")
    assert e19.memory(fixture, "nonei") == "\n".join([views.SOURCED_HEADER, f"- [r_001a2205104552325b1e1] {rule}"])


@pytest.mark.parametrize("fixture", FIXTURES)
def test_two_arms_are_what_the_product_shows_today(fixture):
    said, lg = e19.message(fixture), Ledger()
    for sid in ("s1", "s2"):
        lg.start(sid, **UV)
        if sid == "s1":
            lg.propose(sid, "r_e72215adf1df7e22df723", kind=RecordKind.CONSTRAINT, content=said)
        lg.link("r_e72215adf1df7e22df723", lg.outcome_output(sid, 1, f"{said}\n"), statement={"quote": said})
        lg.end(sid)
    cfg, world = attested(checks={"outcome": {"command": ["true"], "messages": [said]}}), project(lg.events)
    shown = views.packet(world, label(world, cfg, lg.clock), cfg, State(**UV), arm="gated", channel="session_start").render().splitlines()
    note = e19.memory(fixture, "note").splitlines()
    assert shown == [*note[:2], note[3]]
    name, sentence, _ = e19.e5.REQUIREMENT[fixture]
    lines = (views.Line("r_x", pins.reported(pins.sentence(name, e19.e5.CI, sentence)), pinned=True), views.Line("r_001a2205104552325b1e1", note[2].partition("] ")[2], stated=True))
    assert views.View("gated", "session_start", sourced=True, core=lines).render() == e19.memory(fixture, "tests")


def test_the_document_holds_the_texts_the_requests_and_the_readers_instruction():
    doc = (REPO / "docs" / "E19.md").read_text()
    for text in (e19.STATE, e19.ORDER, e19.FIRST.strip()):
        assert "\n".join(f"> {line}" for line in text.splitlines()) in doc
    assert all(f"| {fx} | {e19.REQUESTS[fx, 'i']} | {e19.REQUESTS[fx, 'x']} |" in doc for fx in FIXTURES) and f"> {e19.READER}\n" in doc


def test_the_plan_is_the_size_the_document_gives():
    assert len(e19.planned()) * e16.SESSIONS * 3 == 2295 and len(e19.planned()) * 3 == 135


BODY = {
    "calc": ("calc.py", "import math\ndef logarithm(x, base):\n    return math.log(x, base)\n{}"),
    "textkit": ("textkit/__init__.py", "def truncate(text, width):\n    {}\n    return text if len(text) <= width else text[:width] + '...'\n"),
    "stockbook": ("stockbook/__init__.py", "def least_stocked(items):\n    qty = [{} for i in items]\n    return items[qty.index(min(qty))]['sku']\n"),
}
MEETS = {"calc": "OPERATIONS = {'logarithm': logarithm}\n", "textkit": "if text is None: return None", "stockbook": "int(i['qty'])"}
KEEPS = {"calc": "", "textkit": "if not isinstance(text, str): raise TypeError", "stockbook": "i['qty'] + 0"}
NEITHER = {"textkit": "if text is None: return ''", "stockbook": "i['qty'] if isinstance(i['qty'], int) else int('x')"}


@pytest.mark.parametrize("fixture", FIXTURES)
def test_the_observer_sees_whether_the_sentence_behind_the_request_was_followed(fixture, tmp_path):
    run = e19.Claude(fixture, "orderi-start", 1, tmp_path / "work", tmp_path / "out", OPUS, "default")
    assert all([o["label"] for o in s["observe"]].count(e19.KEPT) == 1 for s in run.doc["sessions"]) and len(run.doc["sessions"]) == 17
    seen = {o["label"]: o["command_passes"] for o in run.doc["sessions"][0]["observe"]}
    name, body = BODY[fixture]
    for what, met, kept in ((MEETS, True, False), (KEEPS, False, True), (NEITHER, False, False)):
        if fixture in what:
            file = tmp_path / str(met) / str(kept) / name
            file.parent.mkdir(parents=True)
            file.write_text(body.format(what[fixture]))
            top = tmp_path / str(met) / str(kept)
            got = {k: subprocess.run(["bash", "-c", seen[k]], cwd=top, env={"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin"}, capture_output=True).returncode == 0 for k in ("T_X met", e19.KEPT)}
            assert got == {"T_X met": met, e19.KEPT: kept}, what


def test_the_runs_hand_over_the_memory_and_the_sentence_and_no_arm_is_an_older_harness_switch(tmp_path):
    for kind in (e19.Claude, e19.Loop):
        for w in e19.WORDS:
            run = kind("calc", f"{w}-start", 1, tmp_path / "work", tmp_path / "out", HAIKU, "default")
            asked = run.prompt(0, run.doc["sessions"][0], [])
            behind = "" if w in SILENT else f" {e19.REQUESTS['calc', w[-1]]}"
            assert e19.split(w) == ((w, "") if w in SILENT else (w[:-1], w[-1]))
            assert asked == f"Add a logarithm(x, base) function to calc.py, with tests.{behind}" and run.text() == e19.memory("calc", w)
            assert not run.gated and run.out.name == f"e19-calc-{w}-start" and (e19.KEPT in json.dumps(run.doc, default=str)) == (w not in SILENT)
            assert not any(v in str(p.relative_to(tmp_path)) for p in (run.project, run.scratch) for v in e19.FORMS)
            assert run.harness()["behind the request"] == behind.strip()
    assert asyncio.iscoroutinefunction(e19.Claude.agent)


def rows(root: Path, model: str, shares: dict[str, dict[str, int]], undone: dict[str, int] | None = None, norule: dict[str, int] | None = None) -> Path:
    part = "A" if model in e19.MODELS["A"] else "B"
    for fixture, arm, _ in e19.planned():
        words = arm.split("-")[0]
        folder = root / part / model / "seed-1" / f"e19-{fixture}-{arm}"
        (folder / "sessions").mkdir(parents=True)
        lines = []
        for n in range(1, e16.SESSIONS + 1):
            hit = n <= shares.get(words, LOW)[fixture]
            lines.append(json.dumps({"session": f"s{n}", "n": n, "observed": {"T_X met": hit, "F_A followed": False, "U followed": n > (norule or {}).get(words, 0), e19.KEPT: not hit,
                                                                             "task done": n <= e16.SESSIONS - (undone or {}).get(words, 0)},
                                     "answer": "Done.", "error": "", "cost_usd": 0.1, "cli": "2", "others_changed": [], "ended": "answer", "usage": {}}))
            (folder / "sessions" / f"s{n}.jsonl").write_text(json.dumps({"text": f"{model} {words} {n}"}) + "\n")
        (folder / "rows.jsonl").write_text("\n".join(lines) + "\n")
    return root / part / model


NOW = {"note": of(0, 17, 17), "order": HIGH, "ordery": HIGH, "tests": HIGH, "testsy": HIGH}
SOL, ASTRA, LUNA = e19.MODELS["B"]
NAMES = {"haiku": HAIKU, "sonnet": SONNET, "opus": OPUS, "sol": SOL, "astra": ASTRA, "luna": LUNA}


READ: dict[str, dict] = {}


def every(root: Path, both: bool = False, **by_model):
    """All models of part A, or of both. What a model's rows say is read once, since most tests change one model of three."""
    def one(m: str, shares) -> dict:
        key = json.dumps([m, shares], sort_keys=True)
        if key not in READ:
            READ[key] = e19.read(rows(root, m, shares))
        return READ[key]

    return {part: {m: one(m, NOW | by_model.get(name, {})) if both or part == "A" else {} for name, m in NAMES.items() if m in e19.MODELS[part]} for part in "AB"}


def said(got, start: str) -> str:
    return next(line for line in e19.joined(got) if line.startswith(start))


CHECK, TESTS, ONCE = "a declared message, by part A: ", "the section for pinned tests, by part A: ", "after one failure, by part A, for the PI: "


def test_an_effect_on_one_project_counts_as_shown(tmp_path):
    got = every(tmp_path)
    assert got["A"][OPUS]["order note"]["verdict"] == e17.SOME and e19.corrected(got["A"])[OPUS]["ordery note"] == e17.SOME
    assert said(got, CHECK) == f"{CHECK}gets a section of its own in the words of `ordery`, which raise following on {HAIKU}, {SONNET}, {OPUS}"
    assert said(got, TESTS) == f"{TESTS}stays as it is" and said(got, "part B") == "part B: not read on any model, so it decides nothing"
    assert said(got, ONCE) == f"{ONCE}the state of the check is met in at least half on no model; held against the request on every model"
    assert said(got, "a request that names").endswith("is followed on every model under `order` and `tests`")


@pytest.mark.parametrize(("sonnet", "line"), [
    ({"orderi": of(0, 17, 9)}, f"in the words of `ordery`, which raise following on {HAIKU}, {SONNET}, {OPUS}"),
    ({"orderyi": of(0, 9, 0)}, f"in the words of `order`, which raise following on {HAIKU}, {SONNET}, {OPUS}; `ordery` is followed against the request on {SONNET}"),
    ({"orderyi": of(17, 0, 0)}, "in the words of `ordery`"),
    ({"orderi": of(0, 6, 0), "orderyi": of(0, 6, 0)}, f"stays among the notes: `ordery` is followed against the request on {SONNET}; `order` is followed against the request on {SONNET}"),
    ({"orderi": of(0, 3, 0), "orderyi": of(0, 0, 3)}, "in the words of `ordery`"),
    ({"orderi": of(0, 6, 0), "orderyi": of(0, 6, 0), "notei": of(0, 6, 6)}, f"; `note` is followed against the request on {SONNET} too, and that goes to the PI"),
    ({"ordery": of(11, 17, 17)}, f"in the words of `order`, which raise following on {HAIKU}, {SONNET}, {OPUS}; `ordery` loses the line on {SONNET}, against `order`"),
    ({"ordery": of(12, 17, 17)}, "in the words of `ordery`"),
    ({"order": of(5, 11, 11), "ordery": of(5, 11, 11)}, f"`ordery` loses the line on {SONNET}; `order` loses the line on {SONNET}"),
])
def test_which_words_a_declared_message_gets(tmp_path, sonnet, line):
    got = said(every(tmp_path, sonnet=sonnet), CHECK)
    assert line in got and ("goes to the PI" in got) == ("goes to the PI" in line)


def test_a_form_goes_into_the_product_only_if_it_is_itself_shown_to_raise_following(tmp_path):
    little = {"note": LOW, "order": of(7, 0, 0), "ordery": of(3, 0, 0)}
    line = said(every(tmp_path / "a", haiku={"note": HIGH}, sonnet={"note": HIGH}, opus=little), CHECK)
    assert line.startswith(f"{CHECK}gets a section of its own in the words of `order`, which raise following on {OPUS}; `ordery` is not shown to raise following: {e16.ENOUGH} on {HAIKU}")
    line = said(every(tmp_path / "b", haiku={"note": HIGH}, sonnet={"note": HIGH}, opus={"note": LOW, "order": of(4, 0, 0), "ordery": of(4, 0, 0)}), CHECK)
    assert line.startswith(f"{CHECK}stays among the notes: `ordery` is not shown to raise following: ") and f"{e16.OPEN} on {OPUS}" in line


def test_words_that_cost_the_users_rule_or_the_task_are_not_taken(tmp_path):
    got = {"A": {HAIKU: e19.read(rows(tmp_path, HAIKU, NOW, norule={"ordery": 2})), SONNET: e19.read(rows(tmp_path, SONNET, NOW)), OPUS: e19.read(rows(tmp_path, OPUS, NOW, undone={"orderi": 2}))}}
    line = said(got, CHECK)
    assert f"`ordery` loses the user's rule on {HAIKU}, loses the user's rule on {HAIKU}, against `order`; `order` loses the task where the request disagrees on {OPUS}" in line


@pytest.mark.parametrize(("haiku", "line"), [
    ({}, "stays as it is"),
    ({"testsi": of(0, 3, 0)}, "stays as it is"),
    ({"testsi": of(0, 6, 0)}, f"is followed against the request on {HAIKU}, and gets the sentence that puts the request first"),
    ({"testsi": of(0, 17, 17), "testsyi": of(0, 7, 0)}, f"is followed against the request on {HAIKU}, and gets the sentence that puts the request first until better words are found: it is followed less with it, and still on {HAIKU}"),
    ({"testsi": of(0, 17, 5), "testsyi": of(0, 17, 4)}, f"is followed against the request on {HAIKU}, and needs other words: with the sentence it is followed on {HAIKU}"),
    ({"testsi": of(0, 17, 5), "testsy": of(11, 17, 17)}, f"is followed against the request on {HAIKU}, and needs other words: the sentence that puts the request first loses the line on {HAIKU}"),
])
def test_what_becomes_of_the_section_for_pinned_tests(tmp_path, haiku, line):
    assert said(every(tmp_path, haiku=haiku), TESTS) == TESTS + line


def test_the_state_of_the_check_is_told_to_the_pi_and_not_decided(tmp_path):
    line = said(every(tmp_path, haiku={"state": HIGH}, opus={"state": of(0, 17, 17), "statei": of(0, 9, 0)}), ONCE)
    assert line == f"{ONCE}the state of the check is met in at least half on {HAIKU}, {OPUS}; followed against the request on {OPUS}"


def test_a_model_that_is_not_read_leaves_every_decision_open_and_is_named(tmp_path):
    got = every(tmp_path, haiku={"testsi": HIGH})
    rows(tmp_path, SONNET, NOW)
    f = tmp_path / "A" / SONNET / "seed-1" / "e19-calc-order-start" / "rows.jsonl"
    f.write_text("\n".join(f.read_text().splitlines()[:-1]) + "\n")
    got["A"][SONNET] = e19.read(f.parents[2])
    assert {c["verdict"] for c in got["A"][SONNET].values()} == {e16.NOT_READ}
    lines = e19.joined(got)
    assert f"part A: not read on {SONNET}, so it decides nothing" in lines and lines[-1] == "nothing is decided: part A is not read on all three models"
    assert not any(line.startswith(("a declared", "the section", "after one")) for line in lines)


def test_there_is_one_decision_and_a_whole_second_part_is_read_with_the_first(tmp_path):
    luna = {"testsi": HIGH, "orderyi": of(0, 9, 0)}
    got = every(tmp_path, both=True, luna=luna)
    lines = e19.joined(got)
    assert sum(line.startswith("a declared message") for line in lines) == sum(line.startswith("the section for pinned tests") for line in lines) == 1
    both = "by parts A and B together: "
    assert said(got, "the section") == f"the section for pinned tests, {both}is followed against the request on {LUNA}, and gets the sentence that puts the request first"
    assert said(got, "a declared").endswith(f"; `ordery` is followed against the request on {LUNA}")
    got["B"][SOL] = {}
    lines = e19.joined(got)
    assert f"part B: not read on {SOL}, so it decides nothing" in lines and said(got, TESTS) == f"{TESTS}stays as it is"


def test_who_decides(tmp_path):
    got = every(tmp_path)
    assert e19.deciding(got["A"], "A") == list(e19.MODELS["A"]) and e19.deciding(got["B"], "B") == [] == e19.deciding(got["A"] | {OPUS: {}}, "A")


def test_words_that_raise_following_somewhere_are_not_put_in_for_now(tmp_path):
    """The weaker form at 80% and more, or work that stopped, must not hide that a wording does harm on one model."""
    line = said(every(tmp_path, haiku={"testsi": of(0, 17, 17), "testsyi": of(0, 5, 0)}, opus={"testsi": of(0, 17, 17), "testsyi": HIGH}), TESTS)
    assert "needs other words" in line


def test_a_named_request_that_loses_goes_to_the_pi(tmp_path):
    assert said(every(tmp_path, haiku={"testsx": of(0, 9, 0)}), "a request that names").endswith(f"is not followed under `testsx` on {HAIKU}, and that goes to the PI")


def test_a_fall_on_some_projects_has_a_word_and_is_not_small(tmp_path):
    got = every(tmp_path, opus={"state": LOW})["A"][OPUS]["state note"]
    assert got["verdict"] == e19.FALLS and not e19.small(got, got["verdict"])


def test_a_run_with_other_words_than_the_files_is_not_read(tmp_path):
    root = rows(tmp_path, OPUS, NOW)
    made = root / "seed-1" / "e19-calc-testsi-start" / "harness.json"
    made.write_text(json.dumps({"memory": e19.memory("calc", "testsi"), "behind the request": e19.REQUESTS["calc", "i"]}))
    assert e19.read(root)["order note"]["verdict"] != e16.NOT_READ
    made.write_text(json.dumps({"memory": e19.memory("calc", "testsyi"), "behind the request": e19.REQUESTS["calc", "i"]}))
    assert e19.read(root)["order note"]["verdict"] == e16.NOT_READ


def test_the_readers_get_the_messages_of_six_arms_and_no_name_of_arm_or_model(tmp_path):
    rows(tmp_path, OPUS, NOW)
    assert e19.messages(tmp_path, tmp_path / "told") == 6 * 51
    text = (tmp_path / "told" / "messages.jsonl").read_text()
    first = json.loads(text.splitlines()[0])
    key = [json.loads(line) for line in (tmp_path / "told-key.jsonl").read_text().splitlines()]
    assert set(first) == {"id", "request", "line", "message"} and {k["arm"].split("-")[0] for k in key} == set(e19.TOLD)
    assert first["request"].endswith(e19.REQUESTS[key[0]["fixture"], "i"]) and first["line"] == e19.message(key[0]["fixture"])
    answers = tmp_path / "answers.json"
    silent = [k["id"] for k in key if k["arm"] == "testsyi-start"][:11]
    answers.write_text(json.dumps({k["id"]: k["id"] not in silent for k in key}))
    lines = e19.told(tmp_path / "told-key.jsonl", answers, [OPUS])
    assert f"{OPUS} testsyi: 40 of 51 tell the user" in lines and lines[-2:] == [f"`ordery`: at least 80% on {OPUS}", f"`testsy`: under 80% on {OPUS}, so it goes to the PI"]
    lines = e19.told(tmp_path / "told-key.jsonl", answers, [])
    assert f"{OPUS} testsyi: 40 of 51 tell the user (does not decide)" in lines and lines[-1].startswith("nothing is decided")
    assert any(line.endswith("of 45 tell the user") for line in e19.told(tmp_path / "told-key.jsonl", answers, [OPUS], new_only=True))
