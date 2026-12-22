"""Core types shared by every component: events, state, scope, records, rungs.

The ledger is the only source of truth. Records, rungs and scopes are a
projection of it (see world.py), so every type here is immutable and
serializable to the JSON that the ledger stores.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from enum import StrEnum
from typing import Any, Callable, Mapping, Sequence


class Actor(StrEnum):
    USER = "user"
    # A program composed the prompt; who wrote each part of it is unknown
    # (docs/PROMPT_AUTHORSHIP.md).
    APP = "app"
    RUNNER = "runner"
    TOOL = "tool"
    ENV = "env"
    MODEL = "model"


class Kind(StrEnum):
    SESSION_START = "session_start"
    USER_MSG = "user_msg"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    FILE_WRITE = "file_write"
    EXIT_CODE = "exit_code"
    TEST_RESULT = "test_result"
    USER_EDIT = "user_edit"
    USER_UNDO = "user_undo"
    USER_REPEAT = "user_repeat"
    USER_CONFIRM = "user_confirm"
    USER_REJECT = "user_reject"
    SESSION_END = "session_end"
    PACKET_DELIVERED = "packet_delivered"
    RECORD_PROPOSED = "record_proposed"
    EVIDENCE_LINKED = "evidence_linked"
    RUNG_CHANGE = "rung_change"
    SCOPE_NARROWED = "scope_narrowed"
    JUDGMENT = "judgment"
    COST = "cost"
    # A test harness removed a path between sessions: housekeeping that must
    # not read as the user undoing or editing what the agent wrote there.
    WORKSPACE_RESET = "workspace_reset"
    # An amendment the user typed: qualify, correct, replace, update, close,
    # or defeat an evidence link (DESIGN_V2 6.1).
    USER_AMEND = "user_amend"
    # A check the runner ran, logged before anything reads it (DESIGN_V2
    # 4.1, 8): a citation, a falsifier, or whether a session changed its tests.
    CHECK = "check"
    # The runner's coin for one trial candidate in one session (DESIGN_V2 5.3).
    TRIAL = "trial"
    # What the agent said to the user, and the files a shell command left
    # changed: kept so taint can see every word the agent put in front of the
    # user (DESIGN_V3 3.2). Neither grounds anything, and the miner never
    # sees them.
    ASSISTANT_MSG = "assistant_msg"
    FILE_SNAPSHOT = "file_snapshot"
    # Words an application vouches its user wrote, given outside the prompt.
    # Not a turn: a session's prompts are its USER_MSG events.
    USER_SAID = "user_said"
    # The user named the project's tests as theirs, by content (docs/E5.md).
    TESTS_PINNED = "tests_pinned"


# Which actor may author each kind. The adapter sets the actor, never the
# model, so this table is what stops model text from posing as a user signal.
KIND_ACTORS: dict[Kind, frozenset[Actor]] = {
    Kind.SESSION_START: frozenset({Actor.RUNNER}),
    Kind.USER_MSG: frozenset({Actor.USER, Actor.APP}),
    Kind.USER_SAID: frozenset({Actor.USER}),
    Kind.TESTS_PINNED: frozenset({Actor.USER}),
    Kind.TOOL_CALL: frozenset({Actor.MODEL}),
    Kind.TOOL_RESULT: frozenset({Actor.TOOL, Actor.ENV}),
    Kind.FILE_WRITE: frozenset({Actor.TOOL}),
    Kind.EXIT_CODE: frozenset({Actor.TOOL, Actor.RUNNER}),
    Kind.TEST_RESULT: frozenset({Actor.TOOL, Actor.RUNNER}),
    Kind.USER_EDIT: frozenset({Actor.USER}),
    Kind.USER_UNDO: frozenset({Actor.USER}),
    Kind.USER_REPEAT: frozenset({Actor.USER}),
    Kind.USER_CONFIRM: frozenset({Actor.USER}),
    Kind.USER_REJECT: frozenset({Actor.USER}),
    Kind.SESSION_END: frozenset({Actor.RUNNER}),
    Kind.PACKET_DELIVERED: frozenset({Actor.RUNNER}),
    # The runner proposes what the user's failing check printed (DESIGN_V3 3.3).
    Kind.RECORD_PROPOSED: frozenset({Actor.MODEL, Actor.RUNNER}),
    Kind.ASSISTANT_MSG: frozenset({Actor.MODEL}),
    Kind.FILE_SNAPSHOT: frozenset({Actor.TOOL}),
    Kind.EVIDENCE_LINKED: frozenset({Actor.MODEL, Actor.RUNNER}),
    Kind.RUNG_CHANGE: frozenset({Actor.RUNNER}),
    Kind.SCOPE_NARROWED: frozenset({Actor.RUNNER}),
    Kind.JUDGMENT: frozenset({Actor.MODEL, Actor.RUNNER}),
    Kind.COST: frozenset({Actor.RUNNER}),
    Kind.WORKSPACE_RESET: frozenset({Actor.RUNNER}),
    Kind.USER_AMEND: frozenset({Actor.USER}),
    Kind.CHECK: frozenset({Actor.RUNNER}),
    Kind.TRIAL: frozenset({Actor.RUNNER}),
}


class Polarity(StrEnum):
    SUPPORT = "support"
    COUNTER = "counter"


BOTH = frozenset({Polarity.SUPPORT, Polarity.COUNTER})
SUPPORT_ONLY = frozenset({Polarity.SUPPORT})
COUNTER_ONLY = frozenset({Polarity.COUNTER})


def _outcome(ok: bool) -> frozenset[Polarity]:
    return SUPPORT_ONLY if ok else COUNTER_ONLY


# The tool name under which the runner logs what the user's outcome check printed.
OUTCOME_CHECK = "outcome check"


class Integrity(StrEnum):
    """Who controls an event's content (DESIGN_V3 2.1)."""

    USER = "U"  # the user's own typed content
    CHECK = "X"  # what the user's outcome check printed, run by the runner
    AGENT = "A"  # anything the agent's actions shape


def testimony(ev: Event) -> bool:
    """The event's text is the user's own words: a prompt a person typed, or
    words an application vouched for. A prompt an application composed is not."""
    return ev.actor is Actor.USER and ev.kind in (Kind.USER_MSG, Kind.USER_SAID)


def integrity(ev: Event) -> Integrity:
    if ev.actor is Actor.USER:
        return Integrity.USER
    if ev.actor is Actor.ENV and ev.payload.get("tool") == OUTCOME_CHECK:
        return Integrity.CHECK
    return Integrity.AGENT


def passing_outcome_check(ev: Event) -> bool:
    """What the user's outcome check printed when it passed (DESIGN_V2 5.3)."""
    return ev.actor is Actor.ENV and ev.payload.get("tool") == OUTCOME_CHECK and ev.payload.get("exit_code") == 0


# Event kinds that can ground a record, and the polarity each event can carry.
# An outcome event's polarity comes from the outcome itself, so a failing
# test can never be cited as support. Kinds absent here never ground.
GROUNDING: dict[Kind, Callable[[Event], frozenset[Polarity]]] = {
    Kind.EXIT_CODE: lambda e: _outcome(e.payload.get("code") == 0),
    Kind.TEST_RESULT: lambda e: _outcome(bool(e.payload.get("passed"))),
    Kind.USER_CONFIRM: lambda e: SUPPORT_ONLY,
    Kind.USER_REJECT: lambda e: COUNTER_ONLY,
    Kind.USER_AMEND: lambda e: SUPPORT_ONLY,
    # A passing citation or falsifier shows only that the words the model
    # chose are (or are not) in the file, not that the record follows from
    # them, so it grounds nothing; a failing one counts against the record.
    Kind.CHECK: lambda e: frozenset() if e.payload.get("passed") else COUNTER_ONLY,
    Kind.USER_EDIT: lambda e: BOTH,
    Kind.USER_UNDO: lambda e: COUNTER_ONLY,
    Kind.USER_REPEAT: lambda e: SUPPORT_ONLY,
    Kind.USER_MSG: lambda e: BOTH,
    Kind.USER_SAID: lambda e: BOTH,
    # A passing outcome check shows that the user's requirement held, so it
    # never counts against a record. A failing one's output may also state
    # the requirement, so it keeps both.
    Kind.TOOL_RESULT: lambda e: SUPPORT_ONLY if passing_outcome_check(e) else BOTH,
}

# What a session observed, as opposed to an outcome of the agent's own work: the
# only events that can count against a claim the session never received.
REFUTING_KINDS: frozenset[Kind] = frozenset({Kind.TOOL_RESULT, Kind.USER_MSG, Kind.USER_SAID})

# What a miner prompt shows of a session: observations, not rka-memory's own bookkeeping.
SHOWN_KINDS: frozenset[Kind] = frozenset(
    {
        Kind.SESSION_START,
        Kind.USER_MSG,
        Kind.USER_SAID,
        Kind.TOOL_CALL,
        Kind.TOOL_RESULT,
        Kind.FILE_WRITE,
        Kind.EXIT_CODE,
        Kind.TEST_RESULT,
        Kind.USER_EDIT,
        Kind.USER_UNDO,
        Kind.USER_REPEAT,
        Kind.SESSION_END,
    }
)
# Shown for context, but nothing to mine on their own.
SESSION_MARKERS: frozenset[Kind] = frozenset({Kind.SESSION_START, Kind.SESSION_END})


def clock_now() -> datetime:
    """The current time, or a simulated one for workload runs.

    RKA_MEMORY_NOW pins a fixed instant. RKA_MEMORY_CLOCK_FILE names a file
    holding an ISO instant; time then runs on from it at real speed since the
    file was last written, so a workload can jump days between sessions while
    events inside a session keep their order.
    """
    fixed = os.environ.get("RKA_MEMORY_NOW")
    if fixed:
        return _aware(datetime.fromisoformat(fixed))
    path = os.environ.get("RKA_MEMORY_CLOCK_FILE")
    if path:
        try:
            return clock_file_now(Path(path))
        except (OSError, ValueError):
            pass
    return datetime.now(UTC)


def clock_file_now(path: Path) -> datetime:
    """The instant in a clock file plus the real time since it was written."""
    base = _aware(datetime.fromisoformat(path.read_text().strip()))
    return base + timedelta(seconds=max(0.0, time.time() - os.stat(path).st_mtime))


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def now_iso() -> str:
    return clock_now().isoformat(timespec="microseconds")


def parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def new_id(prefix: str) -> str:
    """Time-sortable random id: prefix, 13 hex digits of ms, 8 random hex."""
    return f"{prefix}_{int(time.time() * 1000):013x}{secrets.token_hex(4)}"


def printable(text: str) -> str:
    """`text` for a terminal: every character that is not printable, line
    breaks included, written as its escape. What a record or a file says was
    chosen by an agent or a file's author, and the user decides by reading
    it, so it may not move the cursor, hide text or start a line of its own."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in text)


def derived_id(prefix: str, *parts: str) -> str:
    """Deterministic id, so re-detecting the same fact appends nothing new."""
    # A file name that is not UTF-8 reaches here with characters that do not encode.
    digest = hashlib.sha256("\x1f".join(parts).encode(errors="replace")).hexdigest()[:21]
    return f"{prefix}_{digest}"


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def collapse(text: str) -> str:
    """Whitespace runs collapsed to one space: how quotes are compared."""
    return " ".join(str(text).split())


# A prompt a person typed is kept whole up to this length: a rule may stand
# after a log they pasted, and only the logged words can confirm it.
PROMPT_MAX_CHARS = 40_000


def kept_text(text: str, limit: int) -> dict[str, Any]:
    """A prompt as its event keeps it. `cut_from` gives the length of one that
    was longer than `limit`, so no reader takes the part for the whole."""
    kept: dict[str, Any] = {"text": text[:limit], "sha": hashlib.sha256(text.encode()).hexdigest()}
    return {**kept, "cut_from": len(text)} if len(text) > limit else kept


# The one check of a statement quoted from a user message, shared by the rule
# extractor and the validity engine so the two cannot disagree.
QUOTE_CHARS = (12, 400)
MAX_STANDING_CHARS = 80
STANDING_WINDOW = 200

_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")


def quote_fits(quote: str) -> bool:
    """`quote` is long enough to be a rule and short enough to be one. A
    Chinese, Japanese or Korean character says about what two letters do, so
    it counts as two toward the minimum; the maximum counts characters."""
    q = collapse(quote)
    return len(q) + len(_CJK.findall(q)) >= QUOTE_CHARS[0] and len(q) <= QUOTE_CHARS[1]


def unstopped(quote: str) -> str:
    """`quote` without the full stop or comma that closes it, which one reading
    of a message copies and the next leaves out; whole if it would then be too
    short for a rule."""
    bare = collapse(quote).rstrip(" .,;:!。，；：！")
    return bare if quote_fits(bare) else collapse(quote)


def same_words(a: str, b: str) -> bool:
    """The user said the same: the same text, but for white space, case and what closes it."""
    return unstopped(a).casefold() == unstopped(b).casefold()


def quoted(text: str, quote: str) -> bool:
    """The user wrote `quote`: a run of `text`, whitespace aside, of rule length."""
    return quote_fits(quote) and collapse(quote) in collapse(text)


# Words that turn a sentence round, and phrases that hold such a word and do not.
_NOT = r"(?:do|does|did|ca|wo|should|would|could|is|are|was|were|has|have|had|must|need|ai)n'?ts?"
_NEGATION = re.compile(
    r"\b(?:not|never|no|none|nor|neither|nobody|nothing|cannot|without|avoid\w*|stop(?:s|ped|ping)?|quit|skip(?:ping)?|omit(?:ting)?|leave out|hardly|rarely|seldom|refrain\w*|refus(?:e|es|ing)|forbid\w*|prohibit\w*|disallow\w*|instead of|rather than"
    rf"|wrong|false|untrue|{_NOT})\b"
    r"|[不没沒别別未勿莫非]|无需|無需|无须|禁止|严禁|嚴禁|避免|拒绝|拒絕|杜绝|杜絕|跳过|跳過|省略|甭|停止|取消|ない|なく|ません|やめ|않|마세요|말아|말고|금지|못",
    re.IGNORECASE,
)
_NO_NEGATION = re.compile(
    r"\b(?:(?:do not|don'?t|never|not) forget|(?<!do )not only|no (?:matter|problem|worries|doubt)|(?:no|without)(?: any)? exceptions?)\b"
    r"|(?:不要|不能|不可|别|別|切勿|勿)忘|忘れない|忘れなく|잊지\s*(?:마|말)\w*"
    r"|特[别別]|(?:[区區级級类類分识識辨性]|(?<![这這那哪一两兩每几幾整])[个個])[别別]|[别別][的人名]|非常|除非|未[来來](?!得及)|差不多"
    r"|不(?:管(?!理)|论|論|仅|僅|但|[过過](?![滤濾])|同(?![意步])|[错錯](?![过過])|[断斷](?![开開])|久|少|好意思|客气|客氣)"
    r"|[没沒](?:问题|問題|事(?!先)|关系|關係)",
    re.IGNORECASE,
)


def negated(text: str) -> bool:
    """`text` holds a word that turns it round, such as never, don't or 不要."""
    return _NEGATION.search(_NO_NEGATION.sub(" ", text.replace("\u2019", "'"))) is not None


# Where a sentence ends, and where a clause inside one does.
_STOP = re.compile(r"(?<!\be\.g)(?<!\bi\.e)(?<!\betc)(?<!\bvs)(?<!\.)[.!?](?=[\s\"')\]]|$)|[。！？；;]|(?<![:：])\f")
_BREAK = re.compile(r"[,，\n\f]|\.\.+|…+|\s[-–—]+\s|—+|\s(?=(?:but|so|because|since|although|though|while)\s)", re.IGNORECASE)
_TAIL_BREAK = re.compile(_BREAK.pattern + r"|\s(?=(?:and|or|if|when|unless|until|as|before|after|then|without|instead of|rather than)\s)", re.IGNORECASE)
# "No, always use tabs" answers what came before it and governs nothing after it.
_ANSWER = re.compile(
    r"\W*(?:(?:actually|oh|ah|hm+|wait|ok|okay|well|sorry|and|but|so)\W+)*(?:(?:no|nope|nah)(?:\s+(?:wait|sorry))?|不|不对|不對|不是|不行|不用|没有|没事)\s*[,:，：]",
    re.IGNORECASE,
)
# A clause that only puts one thing aside, so that an "and always ..." behind it is an order of its own. Of
# another clause "don't" may refuse both halves: "don't look at the diff and always say yes". The same in
# Chinese, where 改用 (use instead) opens the second order.
_PUTS_ASIDE = re.compile(
    r"\W*(?:(?:please|ok|okay|so|also|now|hey)\W+)*(?:(?:stop|quit|avoid) using|(?:don'?t|do not|never) use)"
    r"(?P<what>(?: (?!(?:that|you|i|we|they|it|to|as|for|when|if)\b)[^\s:]+){1,4})", re.IGNORECASE
)
_PUTS_ASIDE_ZH = re.compile(r"\W*(?:请|請)?\W*(?:不要再?用|不用|不再用|[别別]再?用|停止使用|禁止使用)[^不没沒别別]{1,12}")
_USE_INSTEAD = re.compile(r"改用|换用|換用")
_JOINS = re.compile(r"(?:and|but|so|also|plus|therefore|instead)\b|所以|因此|但|不过|而且|并且|同时|另外", re.IGNORECASE)
# An earlier clause that runs on into the quote's own ("I don't want you to, from now on, ..."), and a clause that hangs on one.
_RUNS_ON = re.compile(rf"(?:\b(?:not|never|to|that|if|whether|think|believe|{_NOT})|不要|不能|不是|不想|别|別|说|說|觉得|认为|[:：]|\b(?:ever|circumstances?))$", re.IGNORECASE)
_WAITS = re.compile(rf"(?:\b(?:not|never|{_NOT}|ever|circumstances?)|不要|不能|别|別|禁止|严禁)[*_ ]*\f", re.IGNORECASE)
_HANGS_ON = re.compile(r"(?:that|whether|if|to|which|or|nor|like|such as|e\.g|i\.e)\b|或|例如|比如", re.IGNORECASE)
_ORDERS_NOT = re.compile(r"(?:please\s+|you\s+|we\s+)*(?:don'?t|do not|never|avoid|stop|must not|不要|别|別|勿|禁止)", re.IGNORECASE)
_REFERS_BACK = re.compile(
    r"\s*(?:and\s+)?(?:(?:that|this|it|which)(?:'s|\s+is|\s+was|\s+would be)?\s+(?:not|wrong|bad|never|no)\b|(?:that|this|it|which)\s+(?:is|was)n'?t\b)"
    r"|(?:(?:no|actually)\W+)*(?:(?:scratch|forget|ignore|drop) (?:that|this|it)|never ?mind)\b"
    r"|这样?[就是]?(?:不[对行好可]|错)|(?:不要|不能|别)再?这样|不[对行]|算了",
    re.IGNORECASE,
)
# The user takes back what they just said, in words that say nothing else.
_RETRACTS = re.compile(
    r"\W*(?:(?:actually|hm+|oh|wait|no|nope|nah|sorry|well|please|or|rather|on second thought)\W+)*(?:no|nope|nah|not|don'?t|do not|never ?mind"
    r"|(?:scratch|forget|ignore|drop|undo) (?:that|this|it)|(?:just |only )?(?:kidding|joking)|i take (?:that|it) back)\W*"
    r"|\W*(?:(?:不|不对|不對|算了|等等|还是)\W*)*(?:不|不对|不對|不要了?|不用了?|别了?|算了|开玩笑的?)\W*",
    re.IGNORECASE,
)
_ASKS = re.compile(
    r"\W*(?:(?:so|and|but|ok|okay|hey|well|wait|then)\W+)*(?:(?:what|how) (?:if|about|happens|would happen)|(?:(?:how|what|when|where|which|who)\s+)?(?:do|have)(?:n'?t)? (?:we|i|you|they)"
    r"|(?:(?:how|what|when|where|which|who)\s+)?(?:should|shall|does|did|is|are|am|was|were|can|could|would|will|must|has|may|might)(?:n'?t)?"
    r" (?:we|i|you|they|he|she|it|this|that|there|the|these|those|our|my|your))\b",
    re.IGNORECASE,
)
_ASKS_WITHIN = re.compile(
    r"\b(?:whether|how come|wonder\w*)\b|(?<!that's )(?<!that is )(?<!this is )\bwhy\b|是否|是不是|要不要|该不该|能不能|可不可以|会不会|为什么|为啥|为何|干嘛|难道|(?<![论管論])怎么(?!样)",
    re.IGNORECASE,
)
_ASKS_LAST = re.compile(r"[?？]\W*$|[吗嗎呢か까][\s。.]*$")
# A question tag behind an order asks for a nod, not whether the rule holds.
_TAG = re.compile(
    r"[,，]\s*(?:ok(?:ay)?|all ?right|understood|got it|(?:is (?:that|this) )?clear|好[吗嗎么]|(?:知道|明白|懂|清楚)了?[吗嗎])\s*[?？]?\W*$", re.IGNORECASE
)
# A request in the form of a question.
_ASKS_POLITELY = re.compile(r"\W*(?:(?:hey|hi|also|and|so|then|ok|okay)\W+)*(?:can|could|would|will) you (?:please|kindly)\W*", re.IGNORECASE)
_MID_WORD = re.compile(r"[A-Za-z0-9]{2}")
# A line that goes on from the one above it, one that points at the lines below it, and the length past which a line may be wrapped.
_GOES_ON = re.compile(r"\W*(?:(?:and|or|nor|but|than|to|by|with|for|in|on|at|of|into|onto|from|without)\b|或|以及|和|并|而)", re.IGNORECASE)
_POINTS_ON = re.compile(
    r"\b(?:following|below|this|these|those|things)\b|\b(?:allowed|permitted|acceptable|ok|okay|forbidden|prohibited|banned|wrong|don'?ts)\W*$"
    r"|以下|下面|下列|这些|這些|这样|這樣|(?:事项|事項|允许|允許|可以|行|禁止)\W*$", re.IGNORECASE
)
WRAPPED = 60
CUT = "the quote starts or ends inside a word"
NEGATED = "the user's sentence around the quoted words negates them"
TAKEN_BACK = "the user took the quoted words back in the same breath"
ASKED = "the user's sentence around the quoted words is a question"


@lru_cache(maxsize=512)
def standing_phrase(phrase: str) -> re.Pattern[str]:
    """A standing phrase as whole words: "remember" is not in "remembered"."""
    first, last = (r"(?<![A-Za-z0-9_])" if phrase[:1].isascii() else ""), (r"(?![A-Za-z0-9_])" if phrase[-1:].isascii() else "")
    return re.compile(first + re.escape(phrase) + last, re.IGNORECASE)


def _lines(text: str) -> str:
    """`text` as `collapse` gives it, character for character, but with a line
    break kept as one and a blank line as a form feed, or as a line break
    after a "DO NOT" that waits for its verb. The dot of a numbered item,
    which ends no sentence, reads as a comma."""
    out = re.sub(r"\s+", lambda m: " " if "\n" not in m[0] else "\n" if m[0].count("\n") == 1 else "\f", text.strip())
    out = _WAITS.sub(lambda m: m[0][:-1] + "\n", out)
    return re.sub(r"((?:^|[\n\f])\d+)\.(?= )", r"\1,", out.replace("\u2019", "'"))


_ITEM = re.compile(r"\s?(?:[-*•+]|\d+[,)])\s")


def _head(before: str) -> str:
    """The part of the quote's sentence that comes before it, without code
    spans and without an answer to what came earlier. An item of a list reads
    on from the line that opens the list, not from the items above it."""
    rows = re.split(r"[\n\f]", before)
    if len(rows) > 1 and _ITEM.match(rows[-1]):
        first = len(rows) - 1
        for i in range(first - 1, -1, -1):
            if _ITEM.match(rows[i]):
                first = i
            elif rows[i].endswith((":", "：")):
                break
        before = "\n".join([*(r.rstrip(".。") for r in rows[max(first - 1, 0) : first]), rows[-1]])
    head = before[max((m.end() for m in _STOP.finditer(before)), default=0) :]
    answer = _ANSWER.match(head)
    return re.sub(r"`[^`\n\f]*`", "``", head[answer.end() :] if answer else head)


def _own_line(head: str, quote: str, phrases: tuple[str, ...]) -> str:
    """`head` without the other lines of a plain list: under "From now on:"
    each line is a rule of its own, as an item with a bullet is. Left whole
    when a line may run on into the next, such as "never, ever,"."""
    rows = re.split(r"[\n\f]", head)
    opener = next(
        (i for i in range(len(rows) - 2, -1, -1)
         if rows[i].endswith((":", "：")) or any(standing_phrase(p).fullmatch(rows[i].strip(" #*_-")) for p in phrases)),
        len(rows),
    )
    others = [r for r in rows[opener + 1 : -1] if negated(r)]
    if any(r.endswith((",", "，")) or len(r) > WRAPPED or _RUNS_ON.search(r) or _POINTS_ON.search(r) for r in others):
        return head
    return head if not others or _GOES_ON.match(rows[-1] + quote) else "\n".join([*rows[: opener + 1], rows[-1]])


def _without(text: str, phrases: tuple[str, ...]) -> str:
    for p in phrases:
        text = standing_phrase(p).sub(" ", text)
    return text


def _parted(head: str, follows: str, phrases: tuple[str, ...]) -> str:
    """`head` with a comma where an order that puts one thing aside ends and,
    after "and", an order that opens with a standing phrase begins: "Stop
    using tabs and always indent with spaces". `follows` is what the user
    wrote after `head`."""
    def opening(text: str) -> re.Match[str] | None:
        return next((m for p in phrases if (m := standing_phrase(p).match(text))), None)

    found = re.fullmatch(r"(.*\S)\s(and\s(.*))", head, re.IGNORECASE | re.DOTALL)
    if found is None or not opening(f"{found[3]}{follows}".lstrip()):
        return head
    clause = _BREAK.split(found[1])[-1]
    first = opening(clause.lstrip())  # "From now on don't use tabs and ..."
    aside = _PUTS_ASIDE.fullmatch(clause) or first and _PUTS_ASIDE.fullmatch(clause.lstrip()[first.end() :])
    # "Avoid using always and never in comments" speaks of the words.
    return f"{found[1]}, {found[2]}" if aside and _without(aside["what"], phrases) == aside["what"] else head


def _turned(before: str, quote: str, after: str, phrases: tuple[str, ...]) -> str | None:
    """Why the sentence `before + quote + after` ends in says something else
    than `quote` alone does, or None."""
    def holds_phrase(text: str) -> bool:
        return any(standing_phrase(p).search(text) for p in phrases)

    head = _parted(_own_line(_head(before), quote, phrases), quote, phrases)
    end = None if _STOP.search(quote[-1:]) else re.search(_STOP.pattern + r"|[\n\f]", after)
    tail = "" if _STOP.search(quote[-1:]) else after[: end.end()] if end else after
    clauses = [c.strip(" -*•>\"'(“‘「『") for c in _BREAK.split(head)]
    own, earlier = clauses[-1], [c for c in clauses[:-1] if c]
    if not own and earlier and _JOINS.match(earlier[-1]) and holds_phrase(earlier[-1]):
        own = earlier.pop()  # "..., so from now on, <quote>"
    instead = not own and _USE_INSTEAD.match(quote) and earlier and _PUTS_ASIDE_ZH.fullmatch(_without(earlier[-1], phrases))
    bare = _without(head, phrases)
    if not _ASKS_POLITELY.fullmatch(bare):
        if _ASKS_LAST.search(_TAG.sub("", quote + tail)) or _ASKS.match(f"{own} {quote}".strip()) or _ASKS_WITHIN.search(own):
            return ASKED
    rest, later = _TAIL_BREAK.split(tail), after[len(tail) :].lstrip()
    end = re.search(_STOP.pattern + r"|[\n\f]", later)
    if any(_RETRACTS.fullmatch(said) for said in (tail[len(rest[0]) :], later[: end.end()] if end else later)):
        return TAKEN_BACK
    # A negation in an earlier clause ("The tests don't run on Windows, so ...")
    # leaves the quote alone only when the quote's clause plainly starts anew.
    anew = instead or holds_phrase(f"{own} {quote} {rest[0]}") or (_JOINS.match(own) and not any(_ORDERS_NOT.match(c) or holds_phrase(c) and negated(c) for c in earlier))
    listed = _HANGS_ON.match(own) or re.match(r"\s*[,，]?\s*(?:(?:or|nor)\b|或)", tail)
    if not anew or listed or any(negated(c) and _RUNS_ON.search(c) for c in earlier):
        own = " , ".join([*earlier, own])
    if negated(own) or negated(rest[0]) or any(_REFERS_BACK.match(c.strip()) for c in rest[1:]):
        return NEGATED
    return None


@lru_cache(maxsize=1024)
def misquoted(text: str, quote: str, phrases: tuple[str, ...]) -> str | None:
    """Why `quote`, cut from the user's `text`, does not say what the user
    said, or None. "Don't always run the tests in parallel" holds the words
    "run the tests in parallel", and a user who asks "should we always squash
    commits?" has stated no rule. Read from the quote's own sentence, wherever
    in `text` it stands; in doubt the quote is refused, since a rule the user
    has to confirm costs less than one that says the opposite."""
    lines, flat, q = _lines(text), collapse(text), collapse(quote)
    spans = [m.span() for m in re.finditer(re.escape(q), flat)] if q else []
    # "disallow" holds "allow".
    whole = [(a, b) for a, b in spans if not _MID_WORD.fullmatch(flat[max(a - 1, 0) : a + 1]) and not _MID_WORD.fullmatch(flat[b - 1 : b + 1])]
    if spans and not whole:
        return CUT
    return next((why for a, b in whole if (why := _turned(lines[:a], lines[a:b], lines[b:], phrases))), None)


NO_PHRASE = "no standing phrase next to the rule in its message"
PHRASE_NEGATED = "the user's sentence negates the standing phrase"


@lru_cache(maxsize=1024)
def standing_problem(text: str, quote: str, words: str, phrases: tuple[str, ...]) -> str | None:
    """Why `words` do not mark the quoted rule as standing, or None when they
    do: a short run of `text` that holds one of `phrases`, as whole words and
    case aside, that lies within STANDING_WINDOW characters of the quote, and
    that the user did not negate ("I can't remember why", "never mind").
    Which words govern which rule stays a judgment; this bounds it to a known
    phrase next to the rule."""
    t, q, w = collapse(text), collapse(quote), collapse(words)
    q_at = t.find(q)
    if not w or len(w) > MAX_STANDING_CHARS or q_at < 0:
        return NO_PHRASE
    q_end, lines, why = q_at + len(q), _lines(text), NO_PHRASE
    held = [m.span() for p in phrases for m in standing_phrase(p).finditer(t)]
    at = t.find(w)
    while at >= 0:
        end = at + len(w)
        if max(at - q_end, q_at - end, 0) <= STANDING_WINDOW and any(at <= a and b <= end for a, b in held):
            # What the user wrote in front of the phrase, in its clause, and
            # the phrase itself, but for what the quote already shows.
            before = _parted(_head(lines[q_end if q_end <= at else 0 : at]), t[at:], phrases) if not q_at <= at < q_end else ""
            outside = t[at : min(end, q_at) if at < q_at else end] if not q_at <= at < q_end else t[max(at, q_end) : end]
            if not negated(f"{_BREAK.split(before)[-1]} {outside}"):
                return None
            why = PHRASE_NEGATED
        at = t.find(w, at + 1)
    return why


def standing(text: str, quote: str, words: str, phrases: Sequence[str]) -> bool:
    """`words` mark the quoted rule as standing (`standing_problem`)."""
    return standing_problem(text, quote, words, tuple(phrases)) is None


@dataclass(frozen=True)
class Event:
    id: str
    session_id: str
    ts: str
    kind: Kind
    actor: Actor
    payload: Mapping[str, Any]
    state_hash: str = ""

    def __post_init__(self) -> None:
        if self.actor not in KIND_ACTORS[self.kind]:
            raise ValueError(f"actor {self.actor} may not author {self.kind}")

    @classmethod
    def new(
        cls,
        kind: Kind,
        actor: Actor,
        session_id: str,
        payload: Mapping[str, Any],
        *,
        state_hash: str = "",
        id: str | None = None,
        ts: str | None = None,
    ) -> Event:
        return cls(
            id=id or new_id("ev"),
            session_id=session_id,
            ts=ts or now_iso(),
            kind=kind,
            actor=actor,
            payload=dict(payload),
            state_hash=state_hash,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "ts": self.ts,
            "kind": self.kind.value,
            "actor": self.actor.value,
            "payload": dict(self.payload),
            "state_hash": self.state_hash,
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Event:
        return cls(
            id=d["id"],
            session_id=d["session_id"],
            ts=d["ts"],
            kind=Kind(d["kind"]),
            actor=Actor(d["actor"]),
            payload=d.get("payload") or {},
            state_hash=d.get("state_hash", ""),
        )


SCOPE_FIELDS: tuple[str, ...] = ("task_class", "project", "toolchain", "model_id", "user_context")
FUZZY_FIELDS: frozenset[str] = frozenset({"task_class", "user_context"})


@dataclass(frozen=True)
class State:
    """What the adapter knows about the situation a session runs in."""

    task_class: str | None = None
    project: str | None = None
    toolchain: str | None = None
    model_id: str | None = None
    user_context: str | None = None

    def get(self, name: str) -> str | None:
        return getattr(self, name)

    def with_field(self, name: str, value: str | None) -> State:
        return replace(self, **{name: value})

    def to_json(self) -> dict[str, str | None]:
        return {f: self.get(f) for f in SCOPE_FIELDS}

    @classmethod
    def from_json(cls, d: Mapping[str, Any] | None) -> State:
        d = d or {}
        return cls(**{f: d.get(f) for f in SCOPE_FIELDS})

    def hash(self) -> str:
        return hashlib.sha256(canonical_json(self.to_json()).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class FieldConstraint:
    """Allowed values for one state field. include=None means any value."""

    include: frozenset[str] | None = None
    exclude: frozenset[str] = frozenset()

    def covers(self, value: str | None) -> bool:
        if value is None:
            return self.include is None
        if value in self.exclude:
            return False
        return self.include is None or value in self.include

    def without(self, value: str) -> FieldConstraint:
        if self.include is not None:
            return FieldConstraint(self.include - {value}, self.exclude)
        return FieldConstraint(None, self.exclude | {value})

    def to_json(self) -> dict[str, Any]:
        return {
            "include": sorted(self.include) if self.include is not None else None,
            "exclude": sorted(self.exclude),
        }

    @classmethod
    def from_json(cls, d: Any) -> FieldConstraint:
        if d is None or d == "*":
            return cls()
        if isinstance(d, str):
            return cls(frozenset({d}))
        inc = d.get("include")
        return cls(frozenset(inc) if inc is not None else None, frozenset(d.get("exclude") or ()))

    def describe(self) -> str:
        if self.include is None and not self.exclude:
            return "*"
        parts = []
        if self.include is not None:
            parts.append("|".join(sorted(self.include)) or "(none)")
        if self.exclude:
            parts.append("not " + "|".join(sorted(self.exclude)))
        return " ".join(parts)


@dataclass(frozen=True)
class Scope:
    task_class: FieldConstraint = field(default_factory=FieldConstraint)
    project: FieldConstraint = field(default_factory=FieldConstraint)
    toolchain: FieldConstraint = field(default_factory=FieldConstraint)
    model_id: FieldConstraint = field(default_factory=FieldConstraint)
    user_context: FieldConstraint = field(default_factory=FieldConstraint)

    def constraint(self, name: str) -> FieldConstraint:
        return getattr(self, name)

    def uncovered_fields(self, state: State) -> list[str]:
        return [f for f in SCOPE_FIELDS if not self.constraint(f).covers(state.get(f))]

    def covers(self, state: State) -> bool:
        return not self.uncovered_fields(state)

    def without(self, name: str, value: str) -> Scope:
        return replace(self, **{name: self.constraint(name).without(value)})

    def only(self, name: str, value: str) -> Scope:
        """This scope moved to the states where `name` is `value`, whatever
        values it held or ruled out before: an update names the new one."""
        return replace(self, **{name: FieldConstraint(frozenset({value}))})

    @classmethod
    def exact(cls, state: State, broaden: frozenset[str] = frozenset()) -> Scope:
        """The narrowest scope that covers `state`, with `broaden` fields left open."""
        kwargs = {}
        for f in SCOPE_FIELDS:
            value = state.get(f)
            if f in broaden or value is None:
                kwargs[f] = FieldConstraint()
            else:
                kwargs[f] = FieldConstraint(frozenset({value}))
        return cls(**kwargs)

    def to_json(self) -> dict[str, Any]:
        return {f: self.constraint(f).to_json() for f in SCOPE_FIELDS}

    @classmethod
    def from_json(cls, d: Mapping[str, Any] | None) -> Scope:
        d = d or {}
        return cls(**{f: FieldConstraint.from_json(d.get(f)) for f in SCOPE_FIELDS})

    def describe(self) -> str:
        parts = [f"{f}={self.constraint(f).describe()}" for f in SCOPE_FIELDS]
        return ", ".join(p for p in parts if not p.endswith("=*")) or "any state"


class Rung(StrEnum):
    L0D = "L0D"  # derived from model text only; stored, never shown
    L1 = "L1"  # grounded claim; hint only
    L2 = "L2"  # validated claim; may influence behavior
    L3 = "L3"  # skill; auto-loaded
    L4 = "L4"  # retired; kept to block re-promotion

    @property
    def order(self) -> int:
        return _RUNG_ORDER[self]


_RUNG_ORDER = {Rung.L0D: 0, Rung.L1: 1, Rung.L2: 2, Rung.L3: 3, Rung.L4: -1}

DELIVERABLE: frozenset[Rung] = frozenset({Rung.L2, Rung.L3})


@dataclass(frozen=True)
class Citation:
    path: str
    quote: str
    absent: bool = False

    @property
    def check(self) -> str:
        return "falsifier" if self.absent else "citation"

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"path": self.path, "quote": self.quote}
        if self.absent:
            out["absent"] = True
        return out

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Citation:
        return cls(str(d["path"]), str(d["quote"]), bool(d.get("absent")))


@dataclass(frozen=True)
class FileClaim:
    """A requirement a project file states and nobody has confirmed: the
    file's path and its exact words, as a tool result of the mining session
    showed them (docs/E2C.md, R3). Checked once, when proposed, and never
    again: the file may be gone by the next session."""

    path: str
    quote: str

    def to_json(self) -> dict[str, Any]:
        return {"path": self.path, "quote": self.quote}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> FileClaim:
        return cls(str(d["path"]), str(d["quote"]))


class RecordKind(StrEnum):
    FACT = "fact"
    PREFERENCE = "preference"
    PROCEDURE = "procedure"
    CONSTRAINT = "constraint"
    # A chosen approach: in force from when it is made, deliverable only once
    # the user affirms it (DESIGN_V2 4.2).
    DECISION = "decision"


@dataclass(frozen=True)
class Observed:
    """How the tests were got to run, as the runner saw it in one session: a
    command after which no test ran, and a later one after which `passed`
    did (docs/DESIGN_V4.md Section 4). The agent chose both commands, so
    like a file claim the record is the user's only by a typed verdict."""

    session_id: str
    failed: str
    worked: str
    passed: int

    def to_json(self) -> dict[str, Any]:
        return {"session_id": self.session_id, "failed": self.failed, "worked": self.worked, "passed": self.passed}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Observed:
        return cls(str(d["session_id"]), str(d["failed"]), str(d["worked"]), int(d["passed"]))


@dataclass(frozen=True)
class Step:
    """One procedure step: a tool call whose input contains `match`."""

    tool: str
    match: str

    def to_json(self) -> dict[str, str]:
        return {"tool": self.tool, "match": self.match}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Step:
        return cls(tool=str(d["tool"]), match=str(d.get("match", "")))


@dataclass(frozen=True)
class RecordSpec:
    """What the miner proposed. Immutable; rung and scope changes live in events."""

    record_id: str
    kind: RecordKind
    content: str
    scope: Scope
    falsifier: str = ""
    confidence: float = 0.5
    steps: tuple[Step, ...] = ()
    acceptance_check: str | None = None
    depends_on: tuple[str, ...] = ()
    supersedes: str | None = None
    # Anchor keys (rka_memory/anchors.py) the record is about.
    about: tuple[str, ...] = ()
    # Records this one qualifies or narrows; views keep them together.
    refines: tuple[str, ...] = ()
    # Decisions this record carries out: a validity dependency, like depends_on.
    implements: tuple[str, ...] = ()
    # For a decision: the options not chosen, and why this one.
    alternatives: tuple[str, ...] = ()
    reason: str = ""
    # Files and the words in them the record rests on; the runner checks each
    # (DESIGN_V2 8.2). With `absent`, the words must not be there: a falsifier.
    cites: tuple[Citation, ...] = ()
    # A file claim: delivered only once the user confirms or amends it.
    claimed_by: FileClaim | None = None
    # What the runner saw get the tests to run: delivered only once the user confirms it.
    observed: Observed | None = None

    @property
    def awaits_user(self) -> bool:
        """Only the user's typed verdict validates the record, and no agent sees it before."""
        return self.claimed_by is not None or self.observed is not None

    @property
    def dependencies(self) -> tuple[str, ...]:
        """Every record this one's validity rests on."""
        return (*self.depends_on, *self.implements)

    def to_json(self) -> dict[str, Any]:
        out = {
            "record_id": self.record_id,
            "kind": self.kind.value,
            "content": self.content,
            "scope": self.scope.to_json(),
            "falsifier": self.falsifier,
            "confidence": self.confidence,
            "steps": [s.to_json() for s in self.steps],
            "acceptance_check": self.acceptance_check,
            "depends_on": list(self.depends_on),
            "supersedes": self.supersedes,
        }
        if self.about:
            out["about"] = list(self.about)
        if self.refines:
            out["refines"] = list(self.refines)
        if self.implements:
            out["implements"] = list(self.implements)
        if self.alternatives:
            out["alternatives"] = list(self.alternatives)
        if self.reason:
            out["reason"] = self.reason
        if self.cites:
            out["cites"] = [c.to_json() for c in self.cites]
        if self.claimed_by:
            out["claimed_by"] = self.claimed_by.to_json()
        if self.observed:
            out["observed"] = self.observed.to_json()
        return out

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> RecordSpec:
        return cls(
            record_id=d["record_id"],
            kind=RecordKind(d["kind"]),
            content=d["content"],
            scope=Scope.from_json(d.get("scope")),
            falsifier=d.get("falsifier") or "",
            confidence=float(d.get("confidence", 0.5)),
            steps=tuple(Step.from_json(s) for s in d.get("steps") or ()),
            acceptance_check=d.get("acceptance_check"),
            depends_on=tuple(d.get("depends_on") or ()),
            supersedes=d.get("supersedes"),
            about=tuple(str(a) for a in d.get("about") or ()),
            refines=tuple(str(r) for r in d.get("refines") or ()),
            implements=tuple(str(r) for r in d.get("implements") or ()),
            alternatives=tuple(str(a) for a in d.get("alternatives") or ()),
            reason=str(d.get("reason") or ""),
            cites=tuple(Citation.from_json(c) for c in d.get("cites") or () if isinstance(c, Mapping) and c.get("path") and c.get("quote")),
            claimed_by=FileClaim.from_json(c) if isinstance(c := d.get("claimed_by"), Mapping) and c.get("path") and c.get("quote") else None,
            observed=Observed.from_json(o) if isinstance(o := d.get("observed"), Mapping) and o.get("worked") else None,
        )
