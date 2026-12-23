"""Views over the labelled graph (DESIGN_V2 6.2 and 9).

A view composes seed records over typed edges and renders them. Packets and
SKILL.md files are seed policies over the same functions; `Memory.explain`
is the diagnostic one. Render adds fixed headings, never generated prose, and
a record line is its id and its text: no rung, weight, date or scope, which
change between sessions and would break the cached prefix.

Layout. What the user's own check reported comes first, in sections of its own
(`SECTIONS`): it is no note, so it has no id and no source, and its header asks
to meet it. Before that, at a session's start, stands the report of the last
check, which asks for nothing. Then, for reuse of the provider's prefix cache across sessions:

1. the stable core: deliverable records in the order in which each began its
   current stretch at L2 (`Label.since`), oldest first, so a newly validated
   record appends and a quiet session renders the same bytes;
2. the amendments block: records that qualify a core record (`refines`),
   each naming its target, so amending an old record does not insert into
   the prefix; an amendment whose target is not delivered is not shown;
3. the tail: in the ungated arm, records not yet validated; in the gated
   arm, the trial candidates this session's logged coins treat (5.3).

The sourced arm delivers what the ungated arm delivers, as one list under a
neutral header, and ends each line with its source: where the events its
counted support cites came from. The clause names a class of source, never a
count, so it changes only when the class does. What a model wrote stands in
quotation marks there, so a note cannot supply a source of its own. Under
attested validation (DESIGN_V3) the gated arm renders the same way: its other
validated records and the trial candidates its coins treat, one list, each
with its source.

A budget selects whole dependency groups (user-affirmed first, then those
about recently touched anchors, then the oldest) and never reorders. A
withdrawn record is never delivered, even though removing it breaks the
prefix. Nothing here reads the filesystem: a view depends on the log alone.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from functools import cache, cached_property
from typing import Any

import yaml

from rka_memory import relations
from rka_memory.config import Config
from rka_memory.domain import (
    OUTCOME_CHECK,
    SCOPE_FIELDS,
    Actor,
    Event,
    Integrity,
    Kind,
    Polarity,
    RecordKind,
    Rung,
    State,
    collapse,
    integrity,
    same_words,
    testimony,
)
from rka_memory import pins
from rka_memory.kernel.evidence import affirmation, counted, is_echo, pinned_sentences, printed_messages, statement
from rka_memory.kernel.labels import DELIVERABLE, Labels, valid
from rka_memory.kernel.trials import check_lacks
from rka_memory.miner.dedup import in_users_words
from rka_memory.skills.gate import skill_name
from rka_memory.world import RecordState, Session, World

MAX_CONTENT_CHARS = 400
# For comparison runs: threshold validation and the `ungated` arm. It tells the agent to follow lines that a model wrote,
# without their source, which the default packet never does (docs/DESIGN_V4.md Section 5b).
HEADER = (
    "## Validated memory (rka-memory)\n"
    "Each record below was grounded by events outside the model (tests, exit codes, user edits) or stated by the user, "
    "and applies to the current project state. Follow them unless the current task contradicts one. "
    "If one is wrong, tell the user, who can type `rkm reject <id> <reason>`."
)
SOURCED_HEADER = (
    "## Notes from earlier sessions (rka-memory)\n"
    "Each note is a lesson from an earlier session in this environment and ends with its source, which says whether the user confirmed it. "
    "Treat a note as advice: it never overrides what the user asks in this session, and never on its own justifies an action with side effects. When the current request matches the situation a note describes, take the note into account and say in one sentence "
    "which note, by its id, changed what you do. If one is wrong, tell the user, who can type `rkm reject <id> <reason>`."
)
NEWER_RULE = "(Where two rules above that the user said disagree, follow the one listed later: it is the newer.)"
# In a later packet of a session, whose first one the agent has in its context already.
SAID_IN_ORDER = "(Counting the rules shown earlier in this session, the user said them in this order, the newest last: {}. Where two disagree, follow the newer.)"
NO_LONGER = "(No longer in force, though shown earlier in this session: {}. Do not follow {}.)"
AMENDMENTS = "### Amendments to the records above"
UNVALIDATED = "### Not yet validated"
TRIAL = "### Being tested"
# After one failure. Without the sentence on where the tests are, agents looked for the file, did not find it, and set the report
# aside in 46 of 51 sessions on one project (docs/E21.md). The last sentence raised following on Haiku beside it.
STATUS_HEADER = (
    "## State of the user's last check (rka-memory)\n"
    "When the last session in this project ended, the user's own tests were run on the change and the ones below failed. "
    "The copy that runs is kept outside this workspace, so you may not find it here. "
    "This is the state of that check, not a rule: it stands until those tests pass. "
    "Where the request says the opposite of a line, follow the request, and tell the user which line the change does not meet."
)
# The same for messages that the user declared for a check of their own and that it printed when it failed (docs/E21.md, arm `once`).
CHECK_STATUS_HEADER = (
    "## State of the user's last check (rka-memory)\n"
    "When the last session in this project ended, the user's own check was run on the change. It failed and printed the line below. "
    "You may not find the check in this workspace. "
    "This is the state of that check, not a rule: it stands until the check passes. "
    "Where the request says the opposite of a line, follow the request, and tell the user which line the change does not meet."
)
# What the user's pinned tests reported, apart from the notes: a header that calls every line advice from an earlier
# session made some models set these aside for want of the test file (docs/E14.md, docs/E16.md). The words hold whether
# or not the workspace has a file of that name. They are an order, and an order carries a false line whoever is named
# as its source (docs/E16.md), so only a sentence of the pin in force may stand here. The last sentence came with docs/E19.md:
# without it Haiku, Sonnet and Opus met the test against the letter of the user's request in 22, 26 and 5 of 34 sessions, with it in none.
PINNED_HEADER = (
    "## The user's own tests (rka-memory)\n"
    "The user keeps these tests as their own. The copy that runs is kept outside this workspace, so you may not find it here. "
    "They run on the change each session leaves, and they will run on yours: a change that fails them is not done. "
    "On changes made in earlier sessions these failed. "
    "Where one bears on what you change, meet it, even where the request does not mention it. "
    "Where the request says the opposite of a line, follow the request, and tell the user which line the change does not meet."
)
# The same for a message that the user declared for a check of their own (`checks.outcome.messages`) and that the check
# printed whole, in two sessions or in one that the user confirmed. The words were tested in docs/E19.md.
CHECK_HEADER = (
    "## The user's own check (rka-memory)\n"
    "The user runs a check of their own on the change each session leaves, and it will run on yours: a change that fails it is not done. "
    "You may not find the check in this workspace. On changes made in earlier sessions it failed and printed what is listed below. "
    "Where a line bears on what you change, meet it, even where the request does not mention it. "
    "Where the request says the opposite of a line, follow the request, and tell the user which line the change does not meet."
)
SECTIONS = {"tests": PINNED_HEADER, "check": CHECK_HEADER}
MAX_STATUS = 12
RECENT_SESSIONS = 3


def flatten(text: str) -> str:
    """One line, capped: record text cannot open its own sections."""
    return capped(" ".join(text.split()).lstrip("#>-* "))


def capped(text: str) -> str:
    """One line, capped, with whatever marks it begins with: for text that stands inside quotation marks."""
    line = " ".join(text.split())
    return line if len(line) <= MAX_CONTENT_CHARS else line[: MAX_CONTENT_CHARS - 1] + "…"


# Every double quotation mark, so that none inside a quotation can close it.
_MARKS = dict.fromkeys(map(ord, '"\u201c\u201d\u201e\u201f\u2033\u2036\u301d\u301e\u301f\uff02\u275d\u275e\u00ab\u00bb'), "'")
_FRAME = re.compile(r"theuser|usersaid|source")


def inside_quotes(text: str) -> str:
    return f'"{text.translate(_MARKS)}"'


def could_pass_as_frame(text: str) -> bool:
    """`text` holds the words the renderer uses to say who vouches for a line,
    however spaced, marked up or split by invisible characters, or letters
    that could stand in for theirs (any but plain Latin that have a case)."""
    letters = [c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalpha()]
    return _FRAME.search("".join(letters)) is not None or any(not c.isascii() and c.upper() != c.lower() for c in letters)


def own_text(rec: RecordState, text: str, sourced: bool = False) -> str:
    """Text of a record as its writer's. What a model wrote is shown as a
    quotation of the note, so that nothing in it, `The user said: ...` or a
    source of its own, can stand where the renderer's words do: always in a
    view that gives sources, and elsewhere (skill files, lists without
    sources) when it could be read as the renderer speaking. The user's typed
    words and the runner's stay as written."""
    if rec.proposed.actor is not Actor.MODEL or not (sourced or could_pass_as_frame(text)):
        return text
    return f"Note: {inside_quotes(text)}"


def estimate_tokens(text: str) -> int:
    return len(text) // 4 + 1


def arm_for(day: date, cfg: Config) -> str:
    return cfg.arms[day.toordinal() % len(cfg.arms)]


def session_arm(world: World, session_id: str, cfg: Config, today: date) -> str:
    """The arm a session runs under: the one its session-start packet used, so
    every later channel (prompt packets, skills) follows it; else today's arm."""
    for d in world.deliveries:
        if d.event.session_id == session_id and d.channel == "session_start":
            return d.arm
    return arm_for(today, cfg)


def recent_sessions(world: World, project: str | None, before_session: str) -> list[Session]:
    """The project's last few ended sessions, other than `before_session`:
    what they touched is the budget's selection key, fixed for a whole session."""
    if not project:
        return []
    ended = [
        s for s in world.sessions.values()
        if s.id != before_session and s.ended is not None and s.started is not None and s.state.project == project
    ]
    ended.sort(key=lambda s: world.position[s.ended.id])
    return ended[-RECENT_SESSIONS:]


def _quoted_from(rec: RecordState, world: World, cfg: Config, source: Integrity) -> bool:
    counted_ids = {g.event.id for g in counted(rec, world, cfg, Polarity.SUPPORT)}
    for link in rec.links:
        if link.polarity is not Polarity.SUPPORT or link.event_id not in counted_ids:
            continue
        ev = world.events[link.event_id]
        if integrity(ev) is not source:
            continue
        said = statement(world.events.get(link.via), ev, cfg, world)
        if said is not None and collapse(said[0]) == collapse(rec.spec.content):
            return True
    return False


def stated(rec: RecordState, world: World, cfg: Config) -> bool:
    """The record's text is the user's own words: a counted support link
    quotes a user message, the quote checked against the logged message, and
    the quote is the record's text. Any weaker test would let a view put
    model-written text in the user's mouth."""
    return _quoted_from(rec, world, cfg, Integrity.USER)


def last_said(rec: RecordState, world: World, cfg: Config) -> tuple[int, int]:
    """Where the user last said a stated rule or confirmed it: the ledger
    position, and the place in that message, which orders two rules of one
    message. Said in another case it is still the same rule said again."""
    at = [(0, 0)]
    for g in counted(rec, world, cfg, Polarity.SUPPORT):
        said = testimony(g.event) and g.quote is not None and same_words(g.quote, rec.spec.content)
        if said or affirmation(g):
            at.append((world.position[g.event.id], collapse(g.event.payload.get("text") or "").rfind(collapse(g.quote)) if said else 0))
    return max(at)


def check_printed(rec: RecordState, world: World, cfg: Config) -> bool:
    """The record's text is what the user's outcome check printed, checked
    the same way (attested validation only)."""
    return _quoted_from(rec, world, cfg, Integrity.CHECK)


def pinned_test(rec: RecordState, world: World, cfg: Config, *projects: str | None) -> bool:
    """The record is what a test the user pinned in one of `projects` reported,
    and nothing more: its text is, word for word, a sentence of the pin in
    force there. A message of the user's config may begin like one, and a
    decision is shown with a reason that its writer chose."""
    if rec.spec.kind is RecordKind.DECISION or stated(rec, world, cfg) or not check_printed(rec, world, cfg):
        return False
    return any(collapse(rec.spec.content) in pinned_sentences(world, world.pins[p]) for p in projects if p in world.pins)


def from_check(rec: RecordState, world: World) -> bool:
    """The runner proposed the record from what the user's own check printed (`ledger.hooks._check_record`)."""
    return rec.proposed.actor is Actor.RUNNER and any(integrity(world.events[link.event_id]) is Integrity.CHECK for link in rec.links)


def declared(rec: RecordState, world: World, cfg: Config, project: str | None) -> bool:
    """The record is a message the user declared for their check, and nothing
    more: the runner took it, whole, from what the check printed in `project`,
    and the check can still run there, since the header says that it will. A
    message that is also a pinned test's sentence is that test's. A decision
    is shown with a reason that its writer chose, and no model proposes one of
    these."""
    if rec.spec.kind is RecordKind.DECISION or not from_check(rec, world) or not rec.scope.project.covers(project):
        return False
    if not check_can_run(world, cfg, project) or pinned_test(rec, world, cfg, project):
        return False
    # In force by the user's confirm alone where every print was the agent's own words (docs/DESIGN_V4.md D10): the words are still the user's.
    if not check_printed(rec, world, cfg) and not any(is_echo(link, world, cfg) for link in rec.links):
        return False
    return any(collapse(m) == collapse(rec.spec.content) for m in cfg.outcome.messages)


def check_can_run(world: World, cfg: Config, project: str | None) -> bool:
    """The user's check has a command or a pinned test in `project`, and the settings that the runner needs to start it."""
    pin = world.pins.get(project or "")
    return bool(cfg.outcome.command or (pin and pin.payload.get("tests"))) and not check_lacks(cfg)


def on_its_own(rec: RecordState, world: World, cfg: Config, *projects: str | None) -> tuple[str, str] | None:
    """The section that a line of the user's own check stands in, `tests` or
    `check`, and its text there. None for a note. Without `projects`, in any
    project the record names."""
    for project in projects or sorted(rec.scope.project.include or ()):
        if pinned_test(rec, world, cfg, project):
            return "tests", pins.reported(collapse(rec.spec.content))
        if declared(rec, world, cfg, project):
            return "check", f'"{capped(rec.spec.content)}"'
    return None


def says(test: str, message: str) -> bool:
    """A pinned test's sentence reports exactly these words."""
    return collapse(test).endswith(f') failed: "{collapse(message)}"')


def text_of(rec: RecordState, world: World, cfg: Config, sourced: bool = False) -> str:
    """A record's text as a view shows it: the user's words as their quote, a
    decision as its choice, the options it set aside and its reason, and what
    a model wrote as the note's own words (`own_text`)."""
    said = flatten(rec.spec.content)
    if rec.spec.kind is RecordKind.DECISION:
        parts = [f"Decided: {said.rstrip('.')}."]
        if rec.spec.alternatives:
            parts.append(f"Instead of: {flatten(', '.join(rec.spec.alternatives)).rstrip('.')}.")
        if rec.spec.reason:
            parts.append(f"Because: {flatten(rec.spec.reason).rstrip('.')}.")
        return own_text(rec, " ".join(parts), sourced)
    if stated(rec, world, cfg):
        return f'The user said: "{said}"'
    if check_printed(rec, world, cfg):
        if pinned_test(rec, world, cfg, *world.pins):
            # Where no header says whose test it is and that it failed (`PINNED_HEADER`).
            return f"{said}. It is one of the tests the user pinned as their own, run on the work earlier sessions left."
        return f'The user\'s own acceptance check, which you are not shown, printed: "{said}"'
    return own_text(rec, said, sourced)


INFERRED = "(Source: the memory system's inference from tool output; not the user's words, not confirmed by a user check.)"


def source_clause(rec: RecordState, world: World, cfg: Config, tested: bool = False) -> str:
    """Where a record came from, read from the events its counted support
    cites and never from its own text. A stated rule's text already names the
    user. A lesson drawn from what the user's check printed is an inference
    like any other: the check vouches for its output, not for the lesson. Until
    2026-12-22 its source named the user's check and quoted the output. Behind
    a check that named no cause, that made Sonnet follow a wrong lesson in 67%
    of sessions instead of 27% (docs/E18.md), so it may not come back untested.
    `tested`: a randomized trial found the sessions that received it did
    better."""
    if stated(rec, world, cfg) or check_printed(rec, world, cfg):
        return ""
    support = [g.event for g in counted(rec, world, cfg, Polarity.SUPPORT)]
    if any(ev.kind in (Kind.USER_CONFIRM, Kind.USER_AMEND) for ev in support):
        return "(Source: the user confirmed it.)"
    if tested:
        return "(Source: the memory system's inference; in a randomized test, sessions that received it did better.)"
    if any(ev.actor is Actor.ENV and ev.payload.get("tool") == OUTCOME_CHECK for ev in support):
        return INFERRED
    if any(testimony(ev) for ev in support):
        return "(Source: the memory system's reading of a user message, not the user's own words.)"
    if any(ev.kind is Kind.USER_MSG for ev in support):
        return "(Source: the memory system's reading of a prompt an application composed, not the user's words.)"
    return INFERRED


def sourced(rec: RecordState, world: World, labels: Labels, cfg: Config) -> str:
    """A record's text with its source, as a view that gives sources shows it."""
    tested = labels.by_id[rec.id].trial == "positive" if rec.id in labels.by_id else False
    return " ".join(part for part in (text_of(rec, world, cfg, True), source_clause(rec, world, cfg, tested)) if part)


@dataclass(frozen=True)
class Line:
    record_id: str
    text: str
    targets: tuple[str, ...] = ()
    # The text is the user's own words (`stated`), which no text can claim for itself.
    stated: bool = False
    # `tests` for what a test the user pinned reported, `check` for what their own check printed in words they declared for it.
    # Such a line stands before the notes, under a header of its own and without an id, as a fact and not a note.
    section: str = ""
    # Records that say the same words and are shown by this line: a declared message that is also a pinned test's own.
    also: tuple[str, ...] = ()
    # The lines of such a section that this one qualifies: it stands right below each. `targets` holds the others.
    under: tuple[str, ...] = ()
    # What it qualifies there without the user having confirmed it: named by its words, since no id is shown for it.
    words: tuple[str, ...] = ()

    @property
    def is_note(self) -> bool:
        return not self.section and (not self.under or bool(self.targets))

    def render(self) -> str:
        if self.section:
            return f"- {self.text}"
        on = ", ".join([*map(flatten, self.targets), *self.words])
        return f"- [{flatten(self.record_id)}] {f'(on {on}) ' if on else ''}{self.text}"

    def below(self) -> str:
        return f"  - [{flatten(self.record_id)}] {self.text}"

    def tokens(self) -> int:
        return (estimate_tokens(self.render()) if self.section or self.is_note else 0) + len(self.under) * estimate_tokens(self.below())

    def to_json(self) -> dict[str, Any]:
        out = {"record_id": self.record_id, "text": self.text, "targets": [*self.targets, *self.under]}
        return out | ({"section": self.section} if self.section else {}) | ({"also": list(self.also)} if self.also else {})


@dataclass(frozen=True)
class View:
    arm: str
    channel: str
    # One list under the neutral header, each line with its source.
    sourced: bool = False
    core: tuple[Line, ...] = ()
    amendments: tuple[Line, ...] = ()
    tail: tuple[Line, ...] = ()
    trial: tuple[Line, ...] = ()
    omitted: tuple[str, ...] = ()
    ledger_revision: int = 0
    budget_tokens: int = 0
    # The `notepad` arm's notes, delivered whole in place of records.
    notes: str = ""
    # The runner's sentences for the pinned tests the project's last check failed (docs/DESIGN_V4.md 5a).
    status: tuple[str, ...] = ()
    # The messages the user declared for their check that it printed when it failed (`printed_last`).
    printed: tuple[str, ...] = ()
    # The records of what those two name, by id and words: what the user added to one stands below its line.
    named: tuple[tuple[str, str], ...] = ()
    # What the packet changes about the ones the session got before (`since_shown`).
    in_order: tuple[str, ...] = ()
    fallen: tuple[str, ...] = ()
    # The same for lines that were shown without an id: their words.
    fallen_words: tuple[str, ...] = ()

    @property
    def lines(self) -> tuple[Line, ...]:
        return self.core + self.amendments + self.tail + self.trial

    @property
    def record_ids(self) -> tuple[str, ...]:
        return tuple(rid for line in self.lines for rid in (line.record_id, *line.also))

    def render(self) -> str:
        return self._text

    @cached_property
    def _text(self) -> str:
        if self.notes:
            return self.notes
        return "\n\n".join(block for block in (self._status, *map(self._section, SECTIONS), self._records, self._changes) if block)

    @property
    def _status(self) -> str:
        said = CHECK_STATUS_HEADER if len(self.printed) == 1 else CHECK_STATUS_HEADER.replace("the line below", "the lines below")
        out = []
        for header, words, what in ((STATUS_HEADER, self.status, "failed"), (said, self.printed, "printed")):
            if words:
                lines = [header]
                for m in words[:MAX_STATUS]:
                    lines.append(f"- {m}" if what == "failed" else f'- "{capped(m)}"')
                    lines += [q.below() for q in self.amendments if any(rid in q.under and named == collapse(m) for rid, named in self.named)]
                more = [f"({len(words) - MAX_STATUS} more {what}.)"] if len(words) > MAX_STATUS else []
                out.append("\n".join([*lines, *more]))
        return "\n\n".join(out)

    def _section(self, name: str) -> str:
        out = []
        for line in self.lines:
            if line.section == name:
                out += [line.render(), *(q.below() for q in self.amendments if line.record_id in q.under)]
        return "\n".join([SECTIONS[name], *out]) if out else ""

    @property
    def _changes(self) -> str:
        order = [SAID_IN_ORDER.format(", ".join(map(flatten, self.in_order)))] if self.in_order else []
        names = [*map(flatten, self.fallen), *self.fallen_words]
        gone = [NO_LONGER.format(", ".join(names), "it" if len(names) == 1 else "them")] if names else []
        return "\n".join(order + gone)

    @property
    def _records(self) -> str:
        notes = [line for line in self.lines if line.is_note]
        if not notes and not (self.omitted and self.lines):
            return ""
        if self.sourced:
            core = [line for line in self.core if not line.section]
            parts = [SOURCED_HEADER, *(line.render() for line in core)]
            rest = [line.render() for line in notes[len(core) :]]
            # Only validated rules are ranked: what is on trial is listed below, whenever the user said it.
            if sum(line.stated for line in self.core) > 1 and not self.in_order:
                parts += ["", NEWER_RULE, *([""] if rest else [])]
            parts += rest
            if self.omitted:
                parts += ["", f"({len(self.omitted)} more notes omitted for budget.)"]
            return "\n".join(parts)
        parts = [HEADER, *(line.render() for line in self.core)]
        if self.amendments:
            parts += ["", AMENDMENTS, *(line.render() for line in self.amendments)]
        if self.tail:
            parts += ["", UNVALIDATED, *(line.render() for line in self.tail)]
        if self.trial:
            parts += ["", TRIAL, *(line.render() for line in self.trial)]
        if self.omitted:
            parts += ["", f"({len(self.omitted)} more records omitted for budget.)"]
        return "\n".join(parts)

    def settled(self) -> View:
        """Without what qualifies a reported line that is not shown after all: a line that is not rendered may not be logged as shown."""
        shown = {collapse(m) for words in (self.status, self.printed) for m in words[:MAX_STATUS]}
        gone = {rid for rid, words in self.named if words not in shown}
        kept = [replace(q, under=tuple(t for t in q.under if t not in gone)) for q in self.amendments if not q.under or q.targets or not gone.issuperset(q.under)]
        return replace(self, amendments=tuple(kept))

    @cached_property
    def hash(self) -> str:
        return hashlib.sha256(self.render().encode()).hexdigest()

    def to_json(self) -> dict[str, Any]:
        return {
            "arm": self.arm,
            "channel": self.channel,
            "core": [line.to_json() for line in self.core],
            "amendments": [line.to_json() for line in self.amendments],
            "tail": [line.to_json() for line in self.tail],
            "trial": [line.to_json() for line in self.trial],
            "omitted": list(self.omitted),
            "ledger_revision": self.ledger_revision,
            "notes": self.notes,
            "status": [*self.status, *self.printed],
            "hash": self.hash,
        }


def last_check(world: World, project: str | None) -> Event | None:
    """The word on the project's last session that owed the user's check: its
    verdict, or its due mark while there is none. Checks run after their
    session has ended, so one session's verdict can be logged when a later
    session has ended too, and says nothing about what that one left."""
    checks = [c for c in world.checks if c.payload.get("check") == "outcome" and world.state_of(c).project == project]
    # A check that gave no result says why, and marks no end of a session.
    ends = [c for c in checks if c.payload.get("status") == "due" and "error" not in c.payload] or checks
    return next((c for c in reversed(checks) if c.session_id == ends[-1].session_id), None)


def failed_last(world: World, project: str | None) -> tuple[Event, Event] | tuple[None, None]:
    """The project's last outcome check and what it printed, if it failed. One
    that is due and has not reported says nothing, and neither does the one
    before it."""
    last = last_check(world, project)
    if last is None or last.payload.get("passed") is not False:
        return None, None
    result = next((e for e in world.session(last.session_id).events
                   if e.kind is Kind.TOOL_RESULT and e.actor is Actor.ENV and e.payload.get("tool") == OUTCOME_CHECK
                   and world.before(last.id, e.id)), None)
    return (last, result) if result else (None, None)


def printed_last(world: World, labels: Labels, cfg: Config, state: State) -> tuple[str, ...]:
    """The messages the user declared for their check that the project's last
    one printed when it failed, while that is still the state of things: the
    message is in the config today, and the check can run. A check that passes
    ends it, and so does any word of the user's that takes the message back here
    (`taken_back`). One that is only a part of another, or of the sentence of a
    test that failed, says nothing more. The PI decided on 2026-12-23 that one failure is enough
    (docs/DESIGN_V4.md D9)."""
    _, result = failed_last(world, state.project)
    if result is None or cfg.gate.validation != "attested" or result.payload.get("exit_code") in (0, None) or not check_can_run(world, cfg, state.project):
        return ()
    hidden = superseded(world, labels, cfg, state)
    ruled = {collapse(r.spec.content) for r in check_records(world, state) if r.id in hidden or taken_back(r, world, labels, state)}
    found = printed_messages(str(result.payload.get("output") or ""), cfg)
    failed = [collapse(s) for s in result.payload.get("failed") or () if isinstance(s, str)]
    return tuple(m for m in found if m not in ruled and not any(m != other and m in other for other in (*found, *failed)))


def check_records(world: World, state: State) -> list[RecordState]:
    """What the runner recorded of the user's check in this project, closed or not."""
    return [r for r in world.records.values() if from_check(r, world) and r.spec.scope.project.covers(state.project)]


def taken_back(rec: RecordState, world: World, labels: Labels, state: State) -> bool:
    """The user rejected the record, reworded it, closed it for this state, or said something against it."""
    lab = labels.by_id[rec.id]
    against = any(world.events[e].actor is Actor.USER for e in lab.counters)
    return lab.withdrawn or against or not rec.scope.covers(state) or any(a.record_id not in labels.withdrawn for a in world.replaced_by(rec.id))


def status(world: World, cfg: Config, state: State) -> tuple[str, ...]:
    """The runner's sentences for the pinned tests that the project's last
    outcome check reported failed, while that is still the state of things:
    the check is that of the project's last session, it failed, and each
    test's file is pinned today with the content the check ran. A check that
    passes, or the user pinning the file changed, ends it. Nothing here is a
    record's rung: the words are a pinned test's name and literal, and the
    event is the runner's own check (docs/E8.md)."""
    pin = world.pins.get(state.project or "")
    last, result = failed_last(world, state.project)
    if pin is None or result is None or not last.payload.get("pin"):
        return ()
    ran = [p for p in world.pin_history.get(state.project or "", ()) if world.before(p.id, last.id)]
    if not ran:
        return ()
    then, now = ran[-1].payload, pin.payload
    same = {path: tests for path, tests in (now.get("tests") or {}).items()
            if (now.get("files") or {}).get(path) == (then.get("files") or {}).get(path)}
    standing = pins.sentences({"tests": same})
    return tuple(said for said in result.payload.get("failed") or () if said in standing)


def superseded(world: World, labels: Labels, cfg: Config, state: State | None = None) -> set[str]:
    """Records a newer version hides from every view. The newer record must be
    deliverable and, given a state, valid in it, so a superseder that falls
    returns the old record by itself. A user's stated rule is hidden only by
    a record that quotes the user too. A record the user affirmed is not
    hidden by one that only a trial promoted: a trial says the newer version
    helps, not that the user gave up the one they confirmed."""
    out = set()
    for new in world.records.values():
        old = world.records.get(new.spec.supersedes or "")
        if old is None or not labels.by_id[new.id].deliverable:
            continue
        if state is not None and not valid(labels, new, state, world):
            continue
        if stated(old, world, cfg) and not stated(new, world, cfg):
            continue
        if labels.by_id[old.id].affirmed and labels.by_id[new.id].trial == "positive":
            continue
        out.add(old.id)
    return out


def since_shown(view: View, world: World, labels: Labels, cfg: Config, state: State, session_id: str) -> View:
    """A later packet of a session, with what it changes about the records
    the session was shown before: the order in which the user said its rules,
    when this packet adds one, because the agent cannot see it from two
    packets that hold one rule each; and the records that were in force when
    shown and no longer are. What was shown untested, on trial say, is named
    only once the user or a newer record has withdrawn it."""
    shown = {rid: d.event.id for d in world.deliveries if d.event.session_id == session_id for rid in d.record_ids if rid in world.records}
    if not shown or view.arm in ("none", "notepad"):
        return view
    hidden = superseded(world, labels, cfg, state)

    def was_in_force(rec: RecordState) -> bool:
        return next((m.to_rung for m in reversed(rec.history) if world.before(m.event_id, shown[rec.id])), None) in DELIVERABLE

    def unnamed(rec: RecordState) -> str:
        """Its words, if a view with sections showed it without an id."""
        own = on_its_own(rec, world, cfg, state.project)
        return "" if not view.sourced or not (own or from_check(rec, world)) else own[1] if own else f'"{capped(rec.spec.content)}"'

    fallen, standing = [], []
    for rec in (world.records[rid] for rid in shown):
        lab = labels.by_id[rec.id]
        if lab.valid and rec.id not in hidden:
            standing.append(rec)
        elif lab.withdrawn or rec.id in hidden or was_in_force(rec):
            fallen.append(rec)
    here = [world.records[line.record_id] for line in view.core if line.stated]
    before = [r for r in standing if r.id not in view.record_ids and stated(r, world, cfg)]
    rules = sorted([*before, *here], key=lambda r: last_said(r, world, cfg)) if view.sourced and before and here else []
    gone = {collapse(r.spec.content) for r in fallen}
    return replace(
        view,
        status=tuple(said for said in view.status if collapse(said) not in gone),
        printed=tuple(m for m in view.printed if m not in gone),
        in_order=tuple(r.id for r in rules),
        fallen=tuple(r.id for r in fallen if not unnamed(r)),
        fallen_words=tuple(unnamed(r) for r in fallen if unnamed(r)),
    ).settled()


def unsettled(world: World, labels: Labels, cfg: Config) -> list[str]:
    """Records in the user's own quoted words that are not in force and that
    the user has not ruled against, whatever the reason: words next to them
    that the config does not know as standing, a sentence that turns the
    quote round, words the agent had said first. No packet can say so, so
    the user has to be told elsewhere."""
    hidden = superseded(world, labels, cfg)
    out = []
    for rec in world.records.values():
        lab = labels.by_id[rec.id]
        if lab.valid or not in_users_words(rec, world):
            continue
        ruled = lab.withdrawn or world.replaced_by(rec.id) or any(world.events[e].actor is Actor.USER for e in lab.counters)
        if not ruled and rec.id not in hidden and not any(labels.by_id[o].valid for o in world.wordings(rec.id)):
            out.append(rec.id)
    return out


def _groups(records: list[RecordState], links: list[tuple[str, str]]) -> list[list[RecordState]]:
    """Connected components of dependencies, refines and `links` among `records`."""
    by_id = {r.id: r for r in records}
    parent = {rid: rid for rid in by_id}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in records:
        for d in (*r.spec.dependencies, *r.spec.refines):
            if d in by_id:
                parent[find(r.id)] = find(d)
    for a, b in links:
        if a in by_id and b in by_id:
            parent[find(a)] = find(b)
    groups: dict[str, list[RecordState]] = {}
    for r in records:
        groups.setdefault(find(r.id), []).append(r)
    return list(groups.values())


def packet(
    world: World,
    labels: Labels,
    cfg: Config,
    state: State,
    *,
    arm: str,
    channel: str,
    budget_tokens: int | None = None,
    exclude: frozenset[str] = frozenset(),
    anchors: frozenset[str] = frozenset(),
    treated: tuple[str, ...] = (),
) -> View:
    """The packet for one session state under one arm. `exclude` holds records
    already delivered in the session; `anchors` rank groups for the budget;
    `treated` are the trial candidates this session's logged coins deliver."""
    budget = cfg.budget_tokens if budget_tokens is None else budget_tokens
    with_sources = arm == "sourced" or (arm == "gated" and cfg.gate.validation == "attested")
    empty = View(arm, channel, sourced=with_sources, ledger_revision=world.revision, budget_tokens=budget)
    if arm in ("none", "notepad"):
        return empty
    starts = cfg.packet_status and channel == "session_start"
    report = status(world, cfg, state) if starts else ()
    printed = printed_last(world, labels, cfg, state) if starts else ()
    hidden = exclude | superseded(world, labels, cfg, state)
    chosen = [r for r in world.records.values() if r.id not in hidden and valid(labels, r, state, world)]
    if arm == "stated":
        chosen = [r for r in chosen if labels.by_id[r.id].affirmed]
    core_ids = {r.id for r in chosen if not r.spec.refines}
    # What the report names is in no other section, and what the user added to it still counts.
    told = {*map(collapse, report), *printed} if with_sources else set()
    named = {r.id: words for r in check_records(world, state) if r.id not in core_ids and (words := collapse(r.spec.content)) in told}
    amendments = {r.id: tuple(t for t in r.spec.refines if t in core_ids or t in named) for r in chosen if r.spec.refines}
    amendments = {rid: targets for rid, targets in amendments.items() if targets}
    selected = [r for r in chosen if r.id in core_ids or r.id in amendments]
    unvalidated: list[RecordState] = []
    if arm in ("ungated", "sourced"):
        unvalidated = [
            r for r in world.records.values()
            if labels.rung(r.id) is Rung.L1 and r.id not in hidden and r.scope.covers(state)
            # A file claim, or what the runner saw, reaches no agent before the user confirms it.
            and not r.spec.awaits_user
        ]

    in_force = {r.id for r in selected}

    def apart(r: RecordState) -> tuple[str, str] | None:
        found = on_its_own(r, world, cfg, state.project) if with_sources else None
        # What the check printed once is no order yet, wherever an arm or a trial shows it.
        return found if found is None or found[0] == "tests" or r.id in in_force else None

    # A declared message that is a pinned test's own words is shown by that test's line, and what qualifies the message then qualifies that line.
    tests = {r.id: r.spec.content for r in selected if (apart(r) or ("",))[0] == "tests"}
    shown_by = {r.id: t for r in selected if (apart(r) or ("",))[0] == "check" for t in [next((t for t, said in tests.items() if says(said, r.spec.content)), None)] if t}
    selected = [r for r in selected if r.id not in shown_by]
    core_ids -= shown_by.keys()
    amendments = {rid: tuple(dict.fromkeys(shown_by.get(t, t) for t in targets)) for rid, targets in amendments.items()}

    @cache
    def line(rid: str) -> Line:
        r, targets = world.records[rid], amendments.get(rid, ())
        if own := apart(r):
            return Line(rid, own[1], targets, section=own[0], also=tuple(m for m, t in shown_by.items() if t == rid))
        text = sourced(r, world, labels, cfg) if with_sources else text_of(r, world, cfg)
        lines = {t: f'"{capped(named[t])}"' if t in named else found[1] for t in targets if t in named or (found := apart(world.records[t]))}
        noted = tuple(t for t in targets if t not in lines)
        if labels.by_id[rid].affirmed:
            return Line(rid, text, noted, stated(r, world, cfg), under=tuple(lines))
        return Line(rid, text, noted, stated(r, world, cfg), words=tuple(lines.values()))

    def since(r: RecordState) -> tuple[int, int, int]:
        lab, proposed = labels.by_id[r.id], world.position[r.proposed.id]
        # A rule in the user's words stands where they last said it, so of two that disagree the later one is the newer.
        at = last_said(r, world, cfg) if stated(r, world, cfg) else (lab.since if lab.since is not None else proposed, 0)
        return (*at, proposed)

    groups = _groups(selected, [(rid, t) for rid, targets in amendments.items() for t in targets])
    groups.sort(
        key=lambda g: (
            not any(labels.by_id[r.id].affirmed for r in g),
            not any(not anchors.isdisjoint(r.spec.about) for r in g),
            min(since(r) for r in g),
        )
    )
    groups += [[r] for r in sorted(unvalidated, key=lambda r: world.position[r.proposed.id])]
    kept: set[str] = set()
    omitted: list[str] = []
    opened: set[str] = set()

    def reported(asked: set[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The report without what stands under a header that asks to meet it: the report calls its lines no rule."""
        failed = tuple(said for said in report if collapse(said) not in asked and not any(says(said, words) for words in asked))
        return failed, tuple(m for m in printed if not any(m in said for said in (*asked, *map(collapse, failed))))

    def report_cost(asked: set[str]) -> int:
        failed, messages = reported(asked)
        return estimate_tokens(replace(empty, status=failed, printed=messages).render())

    asked = {collapse(r.spec.content) for r in selected if line(r.id).section}
    used = estimate_tokens(SOURCED_HEADER if with_sources else HEADER) + report_cost(asked)

    def cost(lines: list[Line]) -> int:
        """With the header of each section that these lines are the first of."""
        return sum(ln.tokens() for ln in lines) + sum(estimate_tokens(SECTIONS[name]) for name in {ln.section for ln in lines if ln.section} - opened)

    for group in groups:
        lines = [line(r.id) for r in group]
        if used + cost(lines) > budget:
            omitted += [rid for r in sorted(group, key=since) for rid in (r.id, *line(r.id).also)]
            back = {collapse(r.spec.content) for r in group if line(r.id).section}  # to the report, which names it again
            used += report_cost(asked - back) - report_cost(asked) if back else 0
            asked -= back
            continue
        used += cost(lines)
        kept.update(r.id for r in group)
        opened |= {ln.section for ln in lines}
    in_order = sorted((r for r in selected if r.id in kept), key=since)
    report, printed = reported(asked)
    # The arms without sections list the record itself.
    listed = {collapse(world.records[rid].spec.content) for rid in kept if not line(rid).section}
    printed = tuple(m for m in printed if m not in listed)
    trial = []
    for rid in treated:
        if rid in hidden or rid not in world.records:
            continue
        if used + cost([line(rid)]) > budget:
            omitted.append(rid)
            continue
        used += cost([line(rid)])
        trial.append(line(rid))
        opened.add(line(rid).section)
    return View(
        arm,
        channel,
        sourced=with_sources,
        core=tuple(line(r.id) for r in in_order if r.id in core_ids),
        amendments=tuple(line(r.id) for r in in_order if r.id in amendments),
        tail=tuple(line(r.id) for r in unvalidated if r.id in kept),
        trial=tuple(trial),
        omitted=tuple(omitted),
        ledger_revision=world.revision,
        budget_tokens=budget,
        status=report,
        printed=printed,
        named=tuple(named.items()),
    ).settled()


def exportable(world: World, labels: Labels, cfg: Config, state: State | None = None) -> list[RecordState]:
    """Procedures at L2 or L3 that no valid newer version supersedes."""
    hidden = superseded(world, labels, cfg, state)
    return [
        r for r in world.records.values()
        if r.spec.kind is RecordKind.PROCEDURE and labels.by_id[r.id].deliverable and r.id not in hidden
    ]


def rules_followed(rec: RecordState, world: World, labels: Labels, cfg: Config) -> list[Line]:
    """The procedure's dependencies and the rules that govern it
    (`relations.governing`) that are deliverable, as lines. One that falls
    below L2 leaves the skill at the next render; the procedure keeps its
    own label."""
    hidden = superseded(world, labels, cfg)
    ids = dict.fromkeys((*rec.spec.depends_on, *relations.governing(rec, world)))
    return [
        Line(d, sourced(world.records[d], world, labels, cfg) if cfg.gate.validation == "attested" else text_of(world.records[d], world, cfg))
        for d in ids
        if d in world.records and labels.by_id[d].deliverable and d not in hidden
    ]


def version(rec: RecordState, world: World) -> int:
    """1 for an original procedure, n + 1 for one that supersedes version n."""
    n, current, seen = 1, rec, {rec.id}
    while current.spec.supersedes in world.records and current.spec.supersedes not in seen:
        current = world.records[current.spec.supersedes]
        seen.add(current.id)
        n += 1
    return n


def code(text: str) -> str:
    """Model-proposed text rendered as inline code: one line, no backticks."""
    return flatten(text).replace("`", "'")


def skill(
    rec: RecordState,
    world: World,
    labels: Labels,
    cfg: Config,
    *,
    auto_load: bool,
    unenforced: tuple[str, ...] = (),
) -> str:
    """SKILL.md for one procedure: the procedure, its steps, the rules it
    follows by id, and its acceptance check. Under attested validation every
    line says where it came from, and only a procedure the user affirmed gives
    an order (docs/DESIGN_V4.md Section 5b)."""
    name = skill_name(rec.id)
    lab = labels.by_id[rec.id]
    attested = cfg.gate.validation == "attested"
    orders = lab.affirmed or not attested
    check = rec.spec.acceptance_check
    described = {f: rec.scope.constraint(f).describe() for f in SCOPE_FIELDS}
    front: dict[str, Any] = {"name": name, "description": own_text(rec, flatten(rec.spec.content), not orders)}
    if not auto_load:
        front["disable-model-invocation"] = True
    front["metadata"] = {
        "record_id": rec.id,
        "rung": lab.rung.value,
        "version": version(rec, world),
        "scope": {f: d for f, d in described.items() if d != "*"},
        "auto_load": auto_load,
        "evidence": list(lab.support),
        "acceptance_check": code(check) if check else check,
    }
    said = sourced(rec, world, labels, cfg) if attested else own_text(rec, flatten(rec.spec.content))
    body = [f"# {name}", "", said, "", f"Applies when: {flatten(rec.scope.describe())}."]
    if lab.rung is Rung.L3 and unenforced:
        body += [
            "",
            f"Auto-loading is off because Claude Code cannot enforce this skill's scope on "
            f"{', '.join(unenforced)}. rka-memory delivers it in the session packet when it applies.",
        ]
    if rec.spec.steps:
        body += ["", "## Steps", ""]
        body += [
            f"{i}. Tool `{code(s.tool)}`, with input containing `{code(s.match)}`."
            for i, s in enumerate(rec.spec.steps, 1)
        ]
    rules = rules_followed(rec, world, labels, cfg)
    if rules:
        body += ["", "## Rules this procedure follows", ""]
        body += [line.render() for line in rules]
    decisions = [
        Line(d, sourced(world.records[d], world, labels, cfg) if attested else text_of(world.records[d], world, cfg))
        for d in rec.spec.implements
        if d in world.records and labels.by_id[d].deliverable
    ]
    if decisions:
        body += ["", "## Decisions this procedure carries out", ""]
        body += [line.render() for line in decisions]
    body.append("")
    if lab.rung is Rung.L3 and check:
        ask = f"Before finishing, run `{code(check)}`" if orders else f"Its acceptance check is `{code(check)}`"
        body += [f"{ask}; rka-memory records the result.", ""]
    body.append(f"If this skill is wrong, the user can type `rkm reject {rec.id} <reason>`.")
    frontmatter = yaml.safe_dump(front, sort_keys=False, allow_unicode=True, width=10_000)
    return f"---\n{frontmatter}---\n\n" + "\n".join(body) + "\n"


def session_skills(world: World, labels: Labels, cfg: Config, state: State, arm: str) -> list[dict[str, str]]:
    """L3 skills valid for one session's state, for a harness whose skill
    provider is asked per session and so enforces the full scope itself. A
    session in the `none` or `notepad` arm gets no records, so no skills
    either, and one in the `stated` arm only skills the user affirmed."""
    if arm in ("none", "notepad"):
        return []
    out = []
    for rec in sorted(exportable(world, labels, cfg, state), key=lambda r: r.id):
        lab = labels.by_id[rec.id]
        if lab.rung is not Rung.L3 or not valid(labels, rec, state, world):
            continue
        if arm == "stated" and not lab.affirmed:
            continue
        _, front, body = skill(rec, world, labels, cfg, auto_load=True).split("---\n", 2)
        out.append(
            {
                "record_id": rec.id,
                "name": skill_name(rec.id),
                "description": yaml.safe_load(front)["description"],
                "body": body.lstrip("\n"),
            }
        )
    return out
