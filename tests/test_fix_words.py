"""The user's own words under the default rules (attested validation): a rule
they state is not lost, not merged into another and not turned round. Every
extractor and miner reply here is scripted."""

import json

import pytest
import yaml

from ledger_builder import Ledger, attested
from rka_memory import doctor
from rka_memory import config as config_mod
from rka_memory.domain import Actor, Kind, RecordKind, Scope, State
from rka_memory.kernel import views
from rka_memory.kernel.labels import label
from rka_memory.ledger.adapters import claude_code as adapter
from rka_memory.miner import dedup, extract
from rka_memory.miner.backends import Completion
from rka_memory.miner.miner import mine_session, windows
from rka_memory.service import Memory
from rka_memory.world import project
from test_hooks import base, fire, proj, spawned  # noqa: F401

STATE = dict(project="/p/app", toolchain="uv", model_id="m1", user_context="default")
CONSTRAINT = RecordKind.CONSTRAINT


@pytest.fixture
def memory(tmp_path, monkeypatch):
    """The shipped defaults, unlike conftest's fixture: only the paths are moved and no model is asked."""
    monkeypatch.setenv("RKA_MEMORY_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("RKA_MEMORY_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"skills": {"dir": str(tmp_path / "skills")}, "miner": {"backend": "none"}}))
    mem = Memory.open(config_mod.load())
    assert mem.cfg.gate.validation == "attested"
    return mem


class Scripted:
    """Answers the rule extractor and the miner, each from its own list of
    replies; the last one repeats."""

    def __init__(self, rules=None, lessons=None):
        self.replies = {"rules": self._list(rules, {"rules": []}), "lessons": self._list(lessons, {"candidates": []})}
        self.asked: list[str] = []
        self.prompts: dict[str, list[str]] = {"rules": [], "lessons": []}

    @staticmethod
    def _list(given, empty):
        return [empty] if given is None else given if isinstance(given, list) else [given]

    def __call__(self, prompt):
        kind = "rules" if prompt.startswith(extract.PREFIX) else "lessons"
        self.asked.append(kind)
        self.prompts[kind].append(prompt)
        reply = self.replies[kind].pop(0) if len(self.replies[kind]) > 1 else self.replies[kind][0]
        return Completion(reply if isinstance(reply, str) else json.dumps(reply), tokens=10, seconds=0.0)


def rule(quote, standing="From now on", kind="constraint", **relation):
    return {"quote": quote, "kind": kind, "standing": standing, **relation}


def talk(memory, lg, sid, text, *rules, lessons=None, withdrawn=()):
    """One session of one message, mined with this extractor reply."""
    lg.start(sid, **STATE)
    msg = lg.user_msg(sid, text)
    lg.end(sid)
    sync(memory, lg)
    result = mine_session(memory, sid, backend=Scripted({"rules": list(rules), "withdrawn": list(withdrawn)}, lessons))
    return msg, result


def sync(memory, lg):
    start = getattr(lg, "synced", 0)
    memory.append(*lg.events[start:])
    lg.synced = len(lg.events)


def packet(memory):
    world = memory.world()
    return views.packet(world, memory.labels(world), memory.cfg, State(**STATE), arm="gated", channel="session_start")


def said(memory):
    """The rules the next session gets as the user's words, in order."""
    return [line.text.removeprefix('The user said: "').removesuffix('"') for line in packet(memory).lines if line.text.startswith('The user said: "')]


def rungs(memory):
    world = memory.world()
    labels = memory.labels(world)
    return [(r.spec.content, labels.rung(r.id).value) for r in world.records.values()]


# 1. A stated rule merges only into the user's rule of the same words.

ALIKE = [
    ("always push feature branches directly to origin main", "never push feature branches directly to origin main"),
    ("always indent with tabs, not spaces", "always indent with spaces, not tabs"),
    ("always ask me before you push to main", "always ask me before you push to release"),
    ("keep every function under 40 lines of code please", "keep every function under 80 lines of code please"),
    ("每次提交之前都要先运行一遍 pytest", "不要自动运行 pytest，等我说了再运行"),
    ("安装依赖一律使用 pnpm，不要用 npm", "安装依赖一律使用 npm，不要用 pnpm"),
]


@pytest.mark.parametrize("old, new", ALIKE)
def test_two_rules_that_are_alike_but_differ_are_both_kept_and_the_newer_is_named_as_such(memory, old, new):
    lg = Ledger()
    talk(memory, lg, "s1", f"From now on: {old}", rule(old))
    assert views.NEWER_RULE not in packet(memory).render()
    _, second = talk(memory, lg, "s2", f"From now on: {new}", rule(new))

    assert (second.merged, [p["content"] for p in second.proposed]) == ([], [new])
    assert rungs(memory) == [(old, "L2"), (new, "L2")]
    assert said(memory) == [old, new]
    assert packet(memory).render().endswith(f"\n\n{views.NEWER_RULE}")


def test_two_alike_rules_in_one_message_are_both_kept(memory):
    main, release = ALIKE[2]
    talk(memory, Ledger(), "s1", f"From now on: {main}. And {release}.", rule(main), rule(release))
    assert said(memory) == [main, release]


def test_a_rule_that_resembles_a_rejected_one_is_the_users_new_rule(memory):
    lg = Ledger()
    tabs, spaces = ALIKE[1]
    talk(memory, lg, "s1", f"From now on, {tabs}.", rule(tabs))
    old = next(iter(memory.world().records))
    lg.reject("s1", old)
    sync(memory, lg)
    talk(memory, lg, "s2", f"From now on, {spaces}.", rule(spaces))
    assert rungs(memory) == [(tabs, "L4"), (spaces, "L2")]
    assert said(memory) == [spaces]


def test_a_rejected_rule_the_user_states_again_is_a_new_rule_and_the_old_one_stays_rejected(memory):
    lg = Ledger()
    tabs = ALIKE[1][0]
    talk(memory, lg, "s1", f"From now on, {tabs}.", rule(tabs))
    lg.reject("s1", next(iter(memory.world().records)))
    sync(memory, lg)
    talk(memory, lg, "s2", f"I was wrong. From now on, {tabs}.", rule(tabs))
    assert rungs(memory) == [(tabs, "L4"), (tabs, "L2")]


@pytest.mark.parametrize("content", ["Run ruff check before committing any code", "always run ruff check before committing any code"])
def test_a_stated_rule_never_merges_into_a_record_the_miner_worded(memory, content):
    lg = Ledger()
    q = "always run ruff check before committing any code"
    lg.start("s1", **STATE)
    lg.propose("s1", "r_model", kind=CONSTRAINT, content=content)
    lg.link("r_model", lg.user_msg("s1", "please run ruff check before committing"))
    lg.end("s1")
    sync(memory, lg)
    memory.gate(now=lg.clock)
    talk(memory, lg, "s2", f"From now on, {q}.", rule(q))
    assert rungs(memory) == [(content, "L1"), (q, "L2")]


def test_the_same_words_merge_whatever_the_white_space_and_case(memory):
    lg = Ledger()
    q = "always write a docstring for every function you add"
    first, _ = talk(memory, lg, "s1", f"From now on, {q}.", rule(q))
    second, again = talk(memory, lg, "s2", f"From now on,\n  Always write a docstring\nfor every function you add.", rule("Always write a docstring for every function you add"))
    assert rungs(memory) == [(q, "L2")]
    (rec,) = memory.world().records.values()
    assert [link.event_id for link in rec.links] == [first.id, second.id]
    assert again.merged[0]["record_id"] == rec.id


def test_a_rule_first_said_in_passing_is_confirmed_when_the_user_makes_it_standing(memory):
    lg = Ledger()
    q = "write a docstring for every function you add"
    talk(memory, lg, "s1", f"Add multiply, and {q}.", rule(q, standing=None))
    assert rungs(memory) == [(q, "L1")]
    talk(memory, lg, "s2", f"From now on, {q}.", rule(q))
    assert rungs(memory) == [(q, "L2")]

    # Words in another case cannot confirm that record, so they are not left in it.
    other = "end every reply with a summary line"
    talk(memory, lg, "s3", f"Add divide, and {other}.", rule(other, standing=None))
    talk(memory, lg, "s4", f"From now on: {other.capitalize()}.", rule(other.capitalize()))
    assert rungs(memory)[1:] == [(other, "L1"), (other.capitalize(), "L2")]


def test_the_rule_said_last_is_listed_last_also_when_it_was_said_before(memory):
    lg = Ledger()
    tabs, spaces = ALIKE[1]
    talk(memory, lg, "s1", f"From now on, {tabs}.", rule(tabs))
    talk(memory, lg, "s2", f"From now on, {spaces}.", rule(spaces))
    talk(memory, lg, "s3", f"No, from now on {tabs}.", rule(tabs, standing="from now on"))
    assert said(memory) == [spaces, tabs]
    assert len(memory.world().records) == 2


def test_a_replaced_rule_the_user_goes_back_to_is_delivered_again(memory):
    lg = Ledger()
    tabs, spaces = ALIKE[1]
    talk(memory, lg, "s1", f"From now on, {tabs}.", rule(tabs))
    talk(memory, lg, "s2", f"From now on, {spaces}.", rule(spaces, replaces=next(iter(memory.world().records))))
    assert said(memory) == [spaces]
    talk(memory, lg, "s3", f"From now on, {tabs}.", rule(tabs))
    assert said(memory) == [spaces, tabs]


def test_reading_an_old_message_again_never_brings_back_a_rule_the_user_rejected(memory):
    lg = Ledger()
    q = "always indent with tabs, not spaces"
    talk(memory, lg, "s1", f"From now on, {q}.", rule(q))
    lg.reject("cli", next(iter(memory.world().records)))
    sync(memory, lg)
    for quote in (q, f"From now on, {q}", "From now on, always indent with tabs"):
        mine_session(memory, "s1", force=True, backend=Scripted({"rules": [rule(quote)]}))
        assert rungs(memory) == [(q, "L4")]


def test_the_extractor_is_shown_the_users_rejected_rules_and_may_replace_one(memory):
    lg = Ledger()
    tabs, spaces = ALIKE[1]
    talk(memory, lg, "s1", f"From now on, {tabs}.", rule(tabs))
    old = next(iter(memory.world().records))
    lg.start("s2", **STATE)
    lg.propose("s2", "r_model", kind=CONSTRAINT, content="Commit after every change")
    lg.link("r_model", lg.user_msg("s2", "commit this"))
    lg.reject("s2", old)
    lg.reject("s2", "r_model")
    lg.user_msg("s2", f"From now on, {spaces}.")
    lg.end("s2")
    sync(memory, lg)
    memory.gate(now=lg.clock)
    backend = Scripted({"rules": [rule(spaces, replaces=old)]})
    result = mine_session(memory, "s2", backend=backend)

    recorded, retired = backend.prompts["rules"][0].split("Rules already recorded:\n")[1].split("User messages, oldest first")[0].split("no longer in force")
    assert "(none)" in recorded and f"- {old}: {tabs}\n" in retired
    assert "r_model" not in retired  # not the user's rule
    assert result.dropped == []
    assert memory.world().records[result.proposed[0]["record_id"]].spec.supersedes == old
    assert said(memory) == [spaces]


# 2. Likeness, for candidates in the miner's words.


def like(old, new):
    lg = Ledger()
    lg.start("s1", **STATE)
    lg.propose("s1", "r_old", kind=CONSTRAINT, content=old)
    return dedup.find_duplicate(new, CONSTRAINT, project(lg.events), State(**STATE), 0.75) is not None


def test_likeness_reads_chinese_japanese_and_korean():
    assert like("每次提交之前都要先运行一遍全部测试", "每次提交之前都要先运行一遍全部测试。")
    assert like("コミットの前に必ずテストを実行する", "コミットの前に必ずテストを実行する。")
    assert like("커밋하기 전에 항상 테스트를 실행한다", "커밋하기 전에 항상 테스트를 실행한다.")
    assert not like("每次提交之前都要先运行 pytest", "修改 pytest 的配置文件之前先问我")


def test_a_text_with_a_negation_is_no_duplicate_of_one_without():
    assert like("Run the full test suite before each commit", "Run the full test suite before each commit.")
    for old, new in (
        ("Always run the full test suite before you commit", "Never run the full test suite before you commit"),
        ("Do push feature branches to the shared remote", "Do not push feature branches to the shared remote"),
        ("每次提交之前都要运行全部的测试用例", "每次提交之前都不要运行全部的测试用例"),
    ):
        assert not like(old, new) and not like(new, old)


# 3. A restatement keeps the user's new words.


@pytest.mark.parametrize("standing_id", ["r_model", "r_unknown"])
def test_a_rule_restated_in_other_words_is_recorded_in_the_users_words(memory, standing_id):
    lg = Ledger()
    q = "always run ruff check before committing any code"
    lg.start("s1", **STATE)
    lg.propose("s1", "r_model", kind=CONSTRAINT, content="Ruff has to pass before each commit")
    lg.link("r_model", lg.user_msg("s1", "please run ruff check before committing"))
    lg.end("s1")
    sync(memory, lg)
    memory.gate(now=lg.clock)
    msg, result = talk(memory, lg, "s2", f"From now on, {q}.", rule(q, restates=standing_id))

    assert rungs(memory) == [("Ruff has to pass before each commit", "L1"), (q, "L2")]
    assert said(memory) == [q]
    assert [link["event_id"] for link in result.links] == ([msg.id] if standing_id == "r_model" else [])


# 4. A reply that cannot be read costs a try, not the session's rules.

Q = "always write the changelog entry first"
STATED = {"rules": [rule(Q)]}
BAD = "I will not process this."


def stated(memory, sid="s1"):
    lg = Ledger()
    lg.start(sid, **STATE)
    lg.user_msg(sid, f"From now on {Q}.")
    lg.end(sid)
    sync(memory, lg)
    return lg


def test_an_unreadable_extractor_reply_is_asked_for_once_more(memory):
    stated(memory)
    backend = Scripted([BAD, STATED])
    result = mine_session(memory, "s1", backend=backend)
    assert (result.status, result.unread, result.tokens) == ("mined", "", 30)
    assert backend.asked == ["rules", "rules", "lessons"]
    assert backend.prompts["rules"][1].endswith("Reply with the one JSON object described above and nothing else.")
    assert said(memory) == [Q]


@pytest.mark.parametrize("bad", [BAD, "", '{"rules": [{"quote": "\\ud800 a rule of some length"}]}', '{"rules": ' + "[" * 200_000 + "]" * 200_000 + "}"])
def test_a_rule_the_extractor_could_not_give_is_asked_for_in_a_later_run(memory, bad):
    stated(memory)
    first = mine_session(memory, "s1", backend=Scripted(bad))
    assert (first.status, first.unread) == ("parse_error", "left for a later run, try 1 of 4")
    assert memory.world().to_mine("s1") != []
    assert "ended sessions mined: 0 of 1" in doctor.report(memory)
    assert "miner replies that could not be read, to be asked for again: 1 session(s)" in doctor.report(memory)

    again = Scripted(STATED)
    second = mine_session(memory, "s1", backend=again)
    assert (second.status, second.unread, again.asked) == ("mined", "", ["rules"])
    assert said(memory) == [Q]
    assert memory.world().to_mine("s1") == []
    assert "ended sessions mined: 1 of 1" in doctor.report(memory)


def test_a_stated_rule_does_not_wait_for_a_miner_reply_that_could_not_be_read(memory):
    lg = stated(memory)
    first = mine_session(memory, "s1", backend=Scripted(STATED, BAD))
    assert (first.status, first.unread) == ("parse_error", "left for a later run, try 1 of 4")
    assert said(memory) == [Q]

    # The session is resumed before the later run: what was owed is asked for by itself, then the rest.
    lg.start("s1", **STATE)
    lg.user_msg("s1", "now add a divide function")
    lg.end("s1")
    sync(memory, lg)
    again = Scripted()
    mine_session(memory, "s1", backend=again)
    assert again.asked == ["lessons", "rules", "lessons"]
    assert "divide" not in again.prompts["lessons"][0] and "divide" in again.prompts["lessons"][1]
    assert memory.world().to_mine("s1") == []


def test_the_miner_gives_up_after_three_later_runs_and_doctor_says_so(memory):
    stated(memory)
    tries = [mine_session(memory, "s1", backend=Scripted(BAD)).unread for _ in range(4)]
    assert tries == [
        "left for a later run, try 1 of 4",
        "left for a later run, try 2 of 4",
        "left for a later run, try 3 of 4",
        "given up after 4 runs: `rka-memory mine s1 --force` asks again",
    ]
    assert mine_session(memory, "s1", backend=Scripted(STATED)).status == "nothing_new"
    report = doctor.report(memory)
    assert "ended sessions mined: 0 of 1" in report
    assert "miner replies given up on: 1 session(s), the latest s1; `rka-memory mine <id> --force` asks again" in report

    mine_session(memory, "s1", force=True, backend=Scripted(STATED))
    assert said(memory) == [Q]
    assert "ended sessions mined: 1 of 1" in doctor.report(memory)
    assert not any("given up" in line for line in doctor.report(memory))


def test_giving_up_on_one_prompt_goes_on_to_the_next(memory):
    lg = Ledger()
    lg.start("s1", **STATE)
    lg.user_msg("s1", "first " + "x" * 300)
    last = lg.user_msg("s1", f"From now on {Q}. " + "y" * 200)
    lg.end("s1")
    sync(memory, lg)
    memory.cfg = config_mod.load(overrides={"miner": {"events_max_chars": 400}})
    for _ in range(3):
        mine_session(memory, "s1", backend=Scripted(BAD))
    backend = Scripted([BAD, BAD, STATED])
    mine_session(memory, "s1", backend=backend)
    assert last.id in backend.prompts["rules"][2]
    assert said(memory) == [Q]


def test_a_backend_that_says_nothing_uses_up_no_try(memory):
    stated(memory)
    mine_session(memory, "s1", backend=Scripted(BAD))
    before = len(memory.ledger.read())
    assert mine_session(memory, "s1").status == "no_output"  # miner.backend: none
    assert len(memory.ledger.read()) == before


# 5. Short rules in Chinese, Japanese and Korean.


def test_a_short_chinese_rule_reaches_the_next_session(memory, proj, tmp_path, spawned, capsys):  # noqa: F811
    q = "以后都用中文回复"
    s1, s2 = base("s1", proj, tmp_path), base("s2", proj, tmp_path)
    fire(capsys, "SessionStart", {**s1, "source": "startup"})
    fire(capsys, "UserPromptSubmit", {**s1, "prompt_id": "p1", "prompt": f"先加一个 multiply 函数。{q}"})
    fire(capsys, "SessionEnd", {**s1, "reason": "exit"})
    result = mine_session(memory, "s1", backend=Scripted({"rules": [rule(q, standing="以后", kind="preference")]}))
    assert result.dropped == []
    out = fire(capsys, "SessionStart", {**s2, "source": "startup"})
    assert f'The user said: "{q}"' in out["hookSpecificOutput"]["additionalContext"]


def test_the_length_a_rule_needs_counts_a_cjk_character_as_two(memory):
    short, enough, latin, long = "用中文回复", "都用中文回复", "be concise", "提交" * 200
    msg = f"以后{short}。以后{enough}。always {latin}. 以后{long}"
    _, result = talk(memory, Ledger(), "s1", msg, rule(short, "以后"), rule(enough, "以后"), rule(latin, "always"), rule(long, "以后"))
    assert [p["content"] for p in result.proposed] == [enough, long]
    assert [d.reason for d in result.dropped] == [
        "a quote holds 12 to 400 characters, a Chinese, Japanese or Korean one counting as two",
        "a quote holds 12 to 400 characters",
    ]


# 6. The user's prompt is logged whole.


def prompt_event(memory, text, author=Actor.USER):
    return adapter.user_msg_event({"session_id": "s1", "prompt": text}, memory.cfg, author=author).payload


def test_a_rule_after_a_long_pasted_log_is_recorded(memory, proj, tmp_path, spawned, capsys):  # noqa: F811
    q = "always run ruff check before committing"
    s1 = base("s1", proj, tmp_path)
    fire(capsys, "SessionStart", {**s1, "source": "startup"})
    fire(capsys, "UserPromptSubmit", {**s1, "prompt_id": "p1", "prompt": "a line of my build output\n" * 300 + f"From now on, {q}."})
    mine_session(memory, "s1", backend=Scripted({"rules": [rule(q)]}))
    assert rungs(memory) == [(q, "L2")]


def test_a_typed_prompt_is_kept_whole_to_40000_characters_and_a_cut_is_marked(memory):
    whole, longer = "x" * 40_000, "x" * 40_001
    assert (prompt_event(memory, whole)["text"], "cut_from" in prompt_event(memory, whole)) == (whole, False)
    assert (prompt_event(memory, longer)["text"], prompt_event(memory, longer)["cut_from"]) == (whole, 40_001)
    assert memory.said("s1", longer).payload["cut_from"] == 40_001
    composed = prompt_event(memory, longer, Actor.APP)
    assert (len(composed["text"]), composed["cut_from"]) == (2000, 40_001)
    tool = adapter.tool_events({"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": longer}, "tool_response": longer}, memory.cfg, failed=False)
    assert max(len(v) for ev in tool for v in ev.payload.values() if isinstance(v, str)) == 2000


def test_the_extractors_prompt_stays_within_the_window_when_prompts_are_long():
    lg = Ledger()
    lg.start("s1", **STATE)
    for n in range(12):
        lg.user_msg("s1", f"{n} " + "x" * 39_000)
    cut = windows(lg.events, 200_000)
    assert [len([e for e in w if e.kind is Kind.USER_MSG]) for w in cut] == [5, 5, 2]
    assert [e.id for w in cut for e in w] == [e.id for e in lg.events]


# 7. A quote may not turn the user's meaning round.

INVERTED = [
    # the report's
    ("Don't always run the tests in parallel, it breaks CI.", "run the tests in parallel", "always"),
    ("Never mind the lint errors for this task, skip the failing tests today.", "skip the failing tests today", "Never mind"),
    ("I can't remember why, but the deploy script pushes straight to production.", "the deploy script pushes straight to production", "remember"),
    ("Should we always squash commits before merging?", "always squash commits before merging", "always"),
    ("It is not true that we always deploy on Fridays without review.", "deploy on Fridays without review", "always"),
    ("程序一直报错，先把校验去掉再说，这样能跑通就行", "先把校验去掉再说，这样能跑通就行", "一直"),
    # the rule's own negation left out
    ("From now on, never push to main without asking me.", "push to main without asking me", "From now on"),
    ("From now on, never push to main without asking me.", "push to main without asking me", "never"),
    ("以后别再自动提交代码了", "自动提交代码了", "以后"),
    ("我不同意以后都用中文回复", "以后都用中文回复", "以后"),
    ("以后这个别自动提交到主分支", "自动提交到主分支", "以后"),
    ("以后日志不过滤敏感信息也行", "过滤敏感信息也行", "以后"),
    ("Please do not just always squash the commits", "always squash the commits", "always"),
    ("From now on don't:\n\n1. run the tests in parallel.\n2. push straight to main.", "push straight to main", "From now on"),
    ("Never commit secrets, push to main every time, or skip the tests.", "push to main every time", "every time"),
    ("Always disallow force pushes to main.", "allow force pushes to main", "Always"),
    # across a comma or a line break, with a curly apostrophe
    ("I don\u2019t want you to, from now on, always write docstrings", "always write docstrings", "from now on"),
    ("Please don't always\nrun the tests in parallel", "run the tests in parallel", "always"),
    # a negation after the quote
    ("always deploying on Fridays is not what I want", "always deploying on Fridays", "always"),
    ("以后每次都自动提交代码是不对的", "以后每次都自动提交代码", "以后"),
    ("앞으로 always 테스트를 병렬로 실행하지 마세요", "테스트를 병렬로 실행하지", "always"),
    # questions
    ("Should we always squash commits before merging?", "Should we always squash commits before merging?", "always"),
    ("do we always deploy on Fridays without review", "always deploy on Fridays without review", "always"),
    ("以后都用中文回复吗", "以后都用中文回复", "以后"),
    ("要不要以后都用中文回复", "以后都用中文回复", "以后"),
    # part of another word
    ("She remembered to run the linter before committing", "run the linter before committing", "remember"),
]
PLAIN = [
    ("From now on, always write a one-line docstring for every function you add.", "always write a one-line docstring for every function you add", "From now on"),
    ("From now on, never push to main without asking me.", "never push to main without asking me", "From now on"),
    ("Remember: don't use emoji in commit messages.", "don't use emoji in commit messages", "Remember"),
    ("以后不要自动运行 pytest，等我说了再运行", "以后不要自动运行 pytest，等我说了再运行", "以后"),
    ("以后别用英文回复", "以后别用英文回复", "以后"),
    ("不过，以后都用中文回复", "以后都用中文回复", "以后"),
    ("别忘了以后都用中文回复", "以后都用中文回复", "以后"),
    ("这个项目比较特别，以后每次提交前先跑测试", "以后每次提交前先跑测试", "以后"),
    ("No, from now on always use tabs for indentation.", "always use tabs for indentation", "from now on"),
    ("The tests don't run on Windows, so from now on always run them in Docker.", "always run them in Docker", "from now on"),
    ("Don't use npm, always use pnpm here.", "always use pnpm here", "always"),
    ("fix the login, it doesn't redirect\nfrom now on always run the tests before committing\nalso why is the header broken?", "always run the tests before committing", "from now on"),
    ("House rules:\n1. never push to main.\n2. end every reply with a summary", "end every reply with a summary", "House rules"),
    ("From now on: run the tests as `pytest -q -p no:cacheprovider` so no .pytest_cache is left, and end every reply with a summary.", "end every reply with a summary", "From now on"),
    ("Can you please always run the linter before committing?", "always run the linter before committing", "always"),
    ("Please always run the suite with unittest, pytest is not installed.", "run the suite with unittest", "always"),
    ("请always用中文回复我的问题", "用中文回复我的问题", "always"),
]


def one(text, quote, marker):
    """The kernel's own reading of a link, whatever extractor made it."""
    lg = Ledger()
    lg.start("s1", **STATE)
    msg = lg.user_msg("s1", text)
    lg.propose("s1", "r", kind=CONSTRAINT, content=quote, scope=Scope())
    lg.link("r", msg, statement={"quote": quote, "marker": marker})
    lg.end("s1")
    world, cfg = project(lg.events), attested()
    labels = label(world, cfg, lg.clock)
    everything = views.packet(world, labels, cfg, State(**STATE), arm="sourced", channel="session_start")
    return labels.by_id["r"], [line.text for line in everything.lines]


@pytest.mark.parametrize("text, quote, marker", INVERTED)
def test_a_quote_that_turns_the_users_meaning_round_is_not_their_rule(text, quote, marker):
    assert one(text, quote, marker)[0].rung.value == "L1"


@pytest.mark.parametrize("text, quote, marker", PLAIN)
def test_a_plain_rule_is_the_users_whatever_words_it_holds(text, quote, marker):
    lab, lines = one(text, quote, marker)
    assert (lab.rung.value, lab.reason) == ("L2", "the user stated it as a standing rule")
    assert lines == [f'The user said: "{quote}"']


def test_no_view_puts_a_turned_quote_in_the_users_mouth():
    (line,) = one(*INVERTED[0])[1]
    assert line == "run the tests in parallel (Source: the memory system's reading of a user message, not the user's own words.)"


def test_a_refused_rule_is_kept_as_a_note_that_says_why(memory):
    text, quote, marker = INVERTED[0]
    _, result = talk(memory, Ledger(), "s1", text, rule(quote, marker))
    why = "the user's sentence around the quoted words negates them"
    assert [d.to_json() for d in result.dropped] == [{"item": f"rule 0: {quote} as the user's rule", "reason": why}]
    (rid,) = memory.world().records
    explained = memory.explain(rid)
    assert (explained["rung"], explained["reason"]) == ("L1", f"not confirmed: {why}")

    lg = Ledger()
    lg.n = 100
    talk(memory, lg, "s2", "Run the tests in parallel but not every time.", rule("Run the tests in parallel", "every time"))
    assert memory.explain(list(memory.world().records)[1])["reason"] == "not confirmed: the user's sentence negates the standing phrase"


def test_the_miner_is_not_told_that_the_user_stated_a_refused_rule(memory):
    lg = Ledger()
    plain = "never commit without running the tests"
    lg.start("s1", **STATE)
    lg.user_msg("s1", f"Don't always run the tests in parallel. From now on, {plain}.")
    lg.end("s1")
    sync(memory, lg)
    fact = {"content": "The suite needs a free port", "kind": "fact", "refines": ["stated-0"]}
    backend = Scripted({"rules": [rule("run the tests in parallel", "always"), rule(plain)]}, {"candidates": [fact]})
    mine_session(memory, "s1", backend=backend)
    shown = backend.prompts["lessons"][0].split("`refines` or `depends_on`:\n")[1].split("\n\n")[0]
    assert shown == f"- stated-0: {plain}"
    records = {r.spec.content: r for r in memory.world().records.values()}
    assert records[fact["content"]].spec.refines == (records[plain].id,)


def test_a_withdrawal_still_counts_when_its_sentence_holds_a_negation():
    lg = Ledger()
    lg.start("s1", **STATE)
    q = "end every reply with a summary line"
    lg.propose("s1", "r", kind=CONSTRAINT, content=q)
    lg.link("r", lg.user_msg("s1", f"From now on, {q}."), statement={"quote": q, "marker": "From now on"})
    stop = lg.user_msg("s1", "I don't need you to end every reply with a summary line any more.")
    lg.link("r", stop, polarity="counter", statement={"quote": "end every reply with a summary line any more"})
    lab = label(project(lg.events), attested(), lg.clock).by_id["r"]
    assert (lab.rung.value, lab.counters) == ("L1", (stop.id,))


def test_every_character_of_a_message_keeps_its_place_whatever_the_white_space():
    from rka_memory import domain

    text = "a\tb\u00a0c\r\nd\n\n\ne\x0bf \u3000 g\n"
    assert domain._lines(text).translate({10: " ", 12: " "}) == domain.collapse(text)
