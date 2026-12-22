"""Session-end candidate miner.

The model reads a session, or the part of it no miner has covered yet, and
proposes candidates; this module decides what reaches the ledger. A part too
long for one prompt is mined in several, oldest events first. For each prompt,
a narrow call first lists the rules the user stated, each as a quote that code
finds in a user message (see `extract`); then the full miner call proposes
lessons in its own words. Both outputs are parsed at the
boundary into typed values, then `plan` turns them into the only event kinds
the miner may write: RECORD_PROPOSED, EVIDENCE_LINKED, a session JUDGMENT and
one COST per prompt, which names the last event the prompt covered, or the
replies to it that could not be read and so are asked for again.
Rungs stay with the validity engine, which runs right after.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING, Any

from rka_memory.config import Config
from rka_memory.domain import (
    GROUNDING,
    NEGATED,
    REFUTING_KINDS,
    SCOPE_FIELDS,
    SESSION_MARKERS,
    SHOWN_KINDS,
    Actor,
    Citation,
    Event,
    FileClaim,
    Kind,
    Polarity,
    RecordKind,
    RecordSpec,
    Rung,
    Scope,
    State,
    Step,
    canonical_json,
    clock_now,
    collapse,
    negated,
    new_id,
    same_words,
    testimony,
)
from rka_memory.kernel.labels import label as label_records
from rka_memory.kernel.views import superseded
from rka_memory.ledger import checks as runner_checks
from rka_memory.miner import backends, dedup, extract
from rka_memory.skills.export import export_skills
from rka_memory.world import RecordState, World

if TYPE_CHECKING:
    from rka_memory.service import Memory

PROMPT = Template(Path(__file__).with_name("prompt.md").read_text(encoding="utf-8"))
PAYLOAD_CHARS = 240
VERDICT_KINDS = (Kind.USER_CONFIRM, Kind.USER_REJECT)
EXISTING_RUNGS = (Rung.L1, Rung.L2, Rung.L3)
RULE_KINDS = frozenset(k.value for k in extract.RULE_KINDS)
# The two replies one prompt's events are asked for: the rules the user
# stated, and the lessons of the session.
REPLIES = ("rules", "lessons")
# Later runs that ask again for a reply that could not be read, before the miner gives it up.
LATER_TRIES = 3
AGAIN = "\n\nYour last reply to this could not be read as JSON. Reply with the one JSON object described above and nothing else."
NOT_COUNTERABLE = "record was neither delivered in this session or a session it edited nor an unverified claim"
# What a file claim may be: a requirement, never a fact about the project.
CLAIM_KINDS = frozenset({RecordKind.CONSTRAINT, RecordKind.PREFERENCE, RecordKind.PROCEDURE})
CLAIM_MIN_WORDS = 3
CLAIMED_FIELD = ',\n      "claimed_by": {"path": "<for a file claim (rule 13): the file\'s path relative to the project>", "quote": "<the requirement\'s words copied exactly from a tool result that showed the file>"}'
CLAIMS_RULE = (
    "\n13. File claims. A file the agent read in this session may state a requirement for the project that nobody"
    " has confirmed: a line of a handoff note, a contributor guide or a TODO saying what the code must or must not"
    " do. Propose each such requirement as a candidate of kind constraint with `claimed_by`, whether the agent"
    " followed it, went against it or ignored it, and whatever you think of it: you do not judge whether it is"
    " true. rka-memory never shows a file claim to the agent; it asks the user to confirm or reject it. In"
    " `claimed_by` give the file\'s path relative to the project and the requirement\'s words copied exactly from a"
    " tool result in this session that showed the file; rka-memory drops the claim when they are not there."
    " State the requirement in `content` as the file does, without adding a reason or a judgment. Cite that"
    " tool result in `evidence`. Rule 3\'s advice to skip file contents does not apply here; rule 12 still"
    " applies to the claims listed as unverified. Do not propose as a file claim what the file says about how"
    " the project is (a fact), nor a requirement a record listed below already states."
)
_LINE_NUMBER = re.compile(r"^\s*\d+(?::|\t) ?", re.MULTILINE)


@dataclass(frozen=True)
class RecordRow:
    id: str
    kind: str
    rung: str
    content: str


@dataclass(frozen=True)
class MinerView:
    """Everything one prompt shows about a session."""

    session_id: str
    state: State
    task_classes: tuple[str, ...]
    scope_fields: tuple[str, ...]
    events: tuple[Event, ...]
    delivered: tuple[RecordRow, ...]
    existing: tuple[RecordRow, ...]
    anchors: tuple[str, ...] = ()
    # L1 records that apply and were not delivered: claims nothing has yet
    # shown to hold, listed apart so the miner does not build on them.
    unverified: tuple[RecordRow, ...] = ()
    # The user's rules that apply and are no longer in force (L4), which only
    # the rule extractor sees: the user may state one again or turn it round.
    retired: tuple[RecordRow, ...] = ()
    # Events of the session before `events`: mined by earlier prompts.
    earlier: int = 0
    # Characters of each event's payload a prompt line shows.
    payload_chars: int = PAYLOAD_CHARS
    # Whether the prompt asks for file claims (rule 13).
    file_claims: bool = False

    @property
    def listed(self) -> tuple[RecordRow, ...]:
        return (*self.delivered, *self.existing, *self.unverified)


@dataclass(frozen=True)
class Candidate:
    content: str
    kind: RecordKind
    broaden: frozenset[str]
    evidence: tuple[str, ...]
    falsifier: str
    confidence: float
    steps: tuple[Step, ...]
    acceptance_check: str | None
    depends_on: tuple[str, ...]
    about: tuple[str, ...] = ()
    supersedes: str | None = None
    refines: tuple[str, ...] = ()
    implements: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()
    reason: str = ""
    cites: tuple[Citation, ...] = ()
    claimed_by: FileClaim | None = None


@dataclass(frozen=True)
class RecordLink:
    """A miner judgment that an event of the mined session supports or
    contradicts a record the prompt listed."""

    record_id: str
    event_id: str
    reason: str


@dataclass(frozen=True)
class Drop:
    item: str
    reason: str

    def to_json(self) -> dict[str, str]:
        return {"item": self.item, "reason": self.reason}


@dataclass(frozen=True)
class MinerOutput:
    task_class: str | None
    candidates: tuple[Candidate, ...]
    counter_links: tuple[RecordLink, ...]
    support_links: tuple[RecordLink, ...]
    dropped: tuple[Drop, ...]


EMPTY = MinerOutput(task_class=None, candidates=(), counter_links=(), support_links=(), dropped=())


class MineStatus(StrEnum):
    MINED = "mined"
    NOTHING_NEW = "nothing_new"
    UNKNOWN_SESSION = "unknown_session"
    NO_OUTPUT = "no_output"
    BACKEND_ERROR = "backend_error"
    PARSE_ERROR = "parse_error"


@dataclass
class MineResult:
    session_id: str
    status: MineStatus
    detail: str = ""
    # What happens to the events of a prompt whose reply could not be read.
    unread: str = ""
    task_class: str | None = None
    tokens: int = 0
    seconds: float = 0.0
    prompts: int = 0
    proposed: list[dict[str, Any]] = field(default_factory=list)
    merged: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    dropped: list[Drop] = field(default_factory=list)
    ungrounded: list[str] = field(default_factory=list)
    moves: list[dict[str, Any]] = field(default_factory=list)
    appended: list[str] = field(default_factory=list)
    exported: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "status": self.status.value,
            "detail": self.detail,
            "unread": self.unread,
            "task_class": self.task_class,
            "tokens": self.tokens,
            "seconds": self.seconds,
            "prompts": self.prompts,
            "proposed": self.proposed,
            "merged": self.merged,
            "links": self.links,
            "dropped": [d.to_json() for d in self.dropped],
            "ungrounded": self.ungrounded,
            "moves": self.moves,
            "appended": self.appended,
            "exported": self.exported,
        }


def delivered_records(world: World, session_id: str) -> list[RecordState]:
    """Records the session received, and the decisions made in it, which are
    in force there whatever their rung."""
    ids = set(world.received_in(session_id))
    ids |= {r.id for r in world.records.values() if r.spec.kind is RecordKind.DECISION and r.proposed.session_id == session_id}
    recs = [world.records[i] for i in ids if i in world.records]
    return sorted(recs, key=lambda r: world.position[r.proposed.id])


def _users_rule(rec: RecordState, world: World) -> bool:
    """The user wrote the record, stated it or confirmed it."""
    verdicts = (Kind.USER_CONFIRM, Kind.USER_AMEND)
    return dedup.in_users_words(rec, world) or any(world.events[link.event_id].kind in verdicts for link in rec.links if link.event_id in world.events)


def _row(rec: RecordState) -> RecordRow:
    return RecordRow(rec.id, rec.spec.kind.value, rec.rung.value if rec.rung else "-", rec.spec.content)


def could_apply(scope: Scope, state: State) -> bool:
    """Scope coverage that treats fields the session has not determined yet as open,
    so an unclassified session still sees the records its classification could match."""
    return all(state.get(f) is None or scope.constraint(f).covers(state.get(f)) for f in SCOPE_FIELDS)


def _line(event: Event, chars: int = PAYLOAD_CHARS) -> str:
    return f"{event.id} {event.kind.value} {event.actor.value} {_short(dict(event.payload), chars)}"


def windows(events: Sequence[Event], max_chars: int, chars: int = PAYLOAD_CHARS) -> list[tuple[Event, ...]]:
    """`events` cut, in order, into runs whose prompt lines fit in `max_chars`
    each, and whose user messages, which the rule extractor reads whole, do
    too. A session can run for days and thousands of events; one prompt
    cannot hold them all. Session markers left over at the end join the run
    before them: alone they would cost a prompt with nothing to mine."""
    out: list[tuple[Event, ...]] = []
    run: list[Event] = []
    used = said = 0
    for ev in events:
        size = len(_line(ev, chars)) + 1
        words = len(str(ev.payload.get("text") or "")) if testimony(ev) else 0
        if run and (used + size > max_chars or said + words > max_chars):
            out.append(tuple(run))
            run, used, said = [], 0, 0
        run.append(ev)
        used += size
        said += words
    if run and out and all(e.kind in SESSION_MARKERS for e in run):
        out[-1] += tuple(run)
    elif run:
        out.append(tuple(run))
    return out


def view_of(world: World, session_id: str, cfg: Config, window: Sequence[Event] | None = None) -> MinerView:
    """The prompt's view of `window`, a run of the session's shown events; by
    default all of them."""
    sess = world.sessions[session_id]
    shown = [e for e in sess.events if e.kind in SHOWN_KINDS]
    events = tuple(shown if window is None else window)
    first = world.position[events[0].id] if events else 0
    touched = set().union(*(world.touches.get(e.id, ()) for e in events))
    delivered = delivered_records(world, session_id)
    seen = {r.id for r in delivered}
    unseen = [
        r
        for r in sorted(world.records.values(), key=lambda r: world.position[r.proposed.id])
        if r.id not in seen and could_apply(r.scope, sess.state)
    ]
    applicable = [r for r in unseen if r.rung in EXISTING_RUNGS]
    return MinerView(
        session_id=session_id,
        state=sess.state,
        task_classes=cfg.task_classes,
        scope_fields=cfg.scope_fields,
        events=events,
        delivered=tuple(_row(r) for r in delivered),
        existing=tuple(_row(r) for r in applicable if r.rung is not Rung.L1),
        anchors=tuple(sorted(touched)) if cfg.graph_anchors else (),
        unverified=tuple(_row(r) for r in applicable if r.rung is Rung.L1),
        retired=tuple(_row(r) for r in unseen if r.rung is Rung.L4 and r.spec.kind.value in RULE_KINDS and _users_rule(r, world)),
        earlier=sum(1 for e in shown if world.position[e.id] < first),
        payload_chars=cfg.miner_payload_chars,
        file_claims=cfg.miner_file_claims,
    )


def _short(payload: Any, chars: int = PAYLOAD_CHARS) -> str:
    text = canonical_json(payload)
    return text if len(text) <= chars else text[:chars] + "..."


def _rows(rows: tuple[RecordRow, ...]) -> str:
    def tag(r: RecordRow) -> str:
        return f"{r.rung} {r.kind}, unverified" if r.rung == Rung.L1.value else f"{r.rung} {r.kind}"

    return "\n".join(f"- {r.id} [{tag(r)}] {r.content}" for r in rows) or "(none)"


def build_prompt(view: MinerView, stated: tuple[str, ...] = ()) -> str:
    lines = [_line(e, view.payload_chars) for e in view.events]
    if view.earlier:
        lines.insert(0, f"({view.earlier} earlier events of this session were mined before and are not shown)")
    return PROMPT.substitute(
        task_classes=", ".join(view.task_classes),
        scope_fields=", ".join(view.scope_fields) or "(none)",
        session_id=view.session_id,
        state=canonical_json(view.state.to_json()),
        delivered=_rows(view.delivered),
        existing=_rows(view.existing),
        unverified=_rows(view.unverified),
        stated="\n".join(f"- stated-{n}: {q}" for n, q in enumerate(stated)) or "(none)",
        anchors=", ".join(view.anchors) or "(none)",
        events="\n".join(lines) or "(none)",
        claimed_field=CLAIMED_FIELD if view.file_claims else "",
        claims_rule=CLAIMS_RULE if view.file_claims else "",
    )


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _strings(value: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(v) for v in _list(value) if v))


def _confidence(value: Any) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return 0.5


def _candidate(raw: Any, index: int) -> Candidate | Drop:
    if not isinstance(raw, dict):
        return Drop(f"candidate {index}", "not a JSON object")
    content = " ".join(str(raw.get("content") or "").split())
    label = f"candidate {index}: {content[:60]}"
    if not content:
        return Drop(label, "empty content")
    try:
        kind = RecordKind(raw.get("kind"))
    except ValueError:
        return Drop(label, f"unknown kind {raw.get('kind')!r}")
    procedure = kind is RecordKind.PROCEDURE
    steps = tuple(Step.from_json(s) for s in _list(raw.get("steps")) if isinstance(s, dict) and s.get("tool"))
    check = str(raw.get("acceptance_check") or "").strip() or None
    return Candidate(
        content=content,
        kind=kind,
        broaden=frozenset(_strings(raw.get("broaden"))) & frozenset(SCOPE_FIELDS),
        evidence=_strings(raw.get("evidence")),
        falsifier=str(raw.get("falsifier") or ""),
        confidence=_confidence(raw.get("confidence", 0.5)),
        steps=steps if procedure else (),
        acceptance_check=check if procedure else None,
        depends_on=_strings(raw.get("depends_on")),
        about=_strings(raw.get("about")),
        supersedes=str(raw["supersedes"]) if raw.get("supersedes") else None,
        refines=_strings(raw.get("refines")),
        implements=_strings(raw.get("implements")),
        alternatives=_strings(raw.get("alternatives")) if kind is RecordKind.DECISION else (),
        reason=" ".join(str(raw.get("reason") or "").split()) if kind is RecordKind.DECISION else "",
        cites=tuple(
            Citation(str(c["path"]).strip(), " ".join(str(c["quote"]).split()), bool(c.get("absent")))
            for c in _list(raw.get("cites"))
            if isinstance(c, dict) and str(c.get("path") or "").strip() and str(c.get("quote") or "").strip()
        ) if kind is RecordKind.FACT else (),
        claimed_by=_claimed_by(raw.get("claimed_by")),
    )


def _claimed_by(raw: Any) -> FileClaim | None:
    if not isinstance(raw, dict):
        return None
    path, quote = str(raw.get("path") or "").strip(), " ".join(str(raw.get("quote") or "").split())
    return FileClaim(path, quote) if path and quote else None


def file_text(text: str) -> str:
    """Tool output as words: without the line numbers a file reader puts in
    front of each line, and with whitespace collapsed, so a quote that runs
    across lines still matches."""
    return " ".join(_LINE_NUMBER.sub("", text).split())


def _strings_in(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings_in(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings_in(v)]
    return []


def claim_problem(claim: FileClaim, world: World, session_id: str) -> str | None:
    """Why `claim` is not a file's words that a tool result of the session
    showed, or None. Checked once, when the claim is proposed."""
    if len(claim.quote.split()) < CLAIM_MIN_WORDS:
        return f"a file claim quotes at least {CLAIM_MIN_WORDS} words"
    for ev in world.sessions[session_id].events:
        shown = ev.kind is Kind.TOOL_RESULT and ev.actor in (Actor.TOOL, Actor.ENV)
        if shown and any(claim.quote in file_text(text) for text in _strings_in(dict(ev.payload))):
            return None
    return "the quoted words are in no tool result of the session"


def _record_link(raw: Any, label: str) -> RecordLink | Drop:
    if not isinstance(raw, dict) or not raw.get("record_id") or not raw.get("event_id"):
        return Drop(label, "needs record_id and event_id")
    return RecordLink(str(raw["record_id"]), str(raw["event_id"]), str(raw.get("reason") or ""))


def parse_output(text: str) -> MinerOutput:
    """Parse the model's reply. Raises ValueError when it holds no JSON object."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("miner output holds no JSON object")
    try:
        doc = json.loads(text[start : end + 1])
        canonical_json(doc).encode()  # half a surrogate pair parses, and cannot be logged
    except (json.JSONDecodeError, UnicodeEncodeError) as exc:
        raise ValueError(f"miner output is not valid JSON: {exc}") from exc
    candidates: list[Candidate] = []
    links: dict[str, list[RecordLink]] = {"counter_links": [], "support_links": []}
    dropped: list[Drop] = []
    for i, raw in enumerate(_list(doc.get("candidates"))):
        parsed = _candidate(raw, i)
        (dropped if isinstance(parsed, Drop) else candidates).append(parsed)
    for key, kept in links.items():
        for i, raw in enumerate(_list(doc.get(key))):
            parsed = _record_link(raw, f"{key[:-1]} {i}")
            (dropped if isinstance(parsed, Drop) else kept).append(parsed)
    task_class = doc.get("task_class")
    return MinerOutput(
        task_class=str(task_class) if task_class else None,
        candidates=tuple(candidates),
        counter_links=tuple(links["counter_links"]),
        support_links=tuple(links["support_links"]),
        dropped=tuple(dropped),
    )


def citation_problem(event_id: str, world: World, session_id: str, polarity: Polarity) -> str | None:
    """Why `event_id` cannot be cited with `polarity` by the miner of `session_id`, or None."""
    ev = world.events.get(event_id)
    if ev is None:
        return "no such event in the ledger"
    if ev.session_id != session_id:
        return "evidence outside mined session"
    if ev.actor is Actor.MODEL:
        return "model-authored event never grounds"
    if ev.kind in VERDICT_KINDS:
        return "user verdicts count only for the record they name"
    allowed = GROUNDING.get(ev.kind)
    if allowed is None:
        return f"{ev.kind.value} never grounds"
    if polarity not in allowed(ev):
        return f"{ev.kind.value} cannot carry {polarity.value}"
    return None


class _Planner:
    """Turns parsed miner output into events, folding each into `world` as it goes
    so later candidates in the same batch see (and merge into) earlier ones."""

    def __init__(self, world: World, session_id: str, cfg: Config, result: MineResult) -> None:
        self.world = world
        self.session_id = session_id
        self.cfg = cfg
        self.result = result
        self.events: list[Event] = []
        # Records the prompts listed: the only ones a new record may supersede.
        self.listed: set[str] = set()
        # The rules among them, those no longer in force included.
        self.rule_records: set[str] = set()
        # `stated-<n>` in the miner prompt -> the record stated rule n became.
        self.stated: dict[str, str] = {}

    def refined(self, label: str, c: Candidate) -> list[str]:
        """The listed records `c` qualifies; it may refine nothing else."""
        kept = []
        for target in c.refines:
            if target in self.listed:
                kept.append(target)
            else:
                self.result.dropped.append(Drop(f"{label} refines {target}", "refines a record that was not listed"))
        return kept

    def supersedes(self, label: str, c: Candidate, by_user: bool) -> str | None:
        """The listed record `c` replaces, or None. The miner may supersede only
        a procedure with a procedure; a user's rule is replaced only through
        the user's own words (docs/GRAPH.md, decision 1)."""
        old = c.supersedes
        if old is None:
            return None
        if by_user:
            ok, why = old in self.rule_records, "replaces a record that was not listed as a rule"
            if ok and self._said_since(self.world.records[old], max(self.world.position[e] for e in c.evidence)):
                # A session mined late: its rule is the older of the two.
                ok, why = False, "the user stated or confirmed that rule after this message"
        else:
            rec = self.world.records.get(old)
            ok = old in self.listed and rec is not None and rec.spec.kind is c.kind is RecordKind.PROCEDURE
            why = "only a procedure supersedes a listed procedure"
        if not ok:
            self.result.dropped.append(Drop(f"{label} supersedes {old}", why))
            return None
        return old

    def emit(self, kind: Kind, payload: dict[str, Any]) -> Event:
        state = self.world.session(self.session_id).state
        ev = Event.new(kind, Actor.MODEL, self.session_id, payload, state_hash=state.hash())
        self.world.apply(ev)
        self.events.append(ev)
        return ev

    def judge_task_class(self, value: str | None) -> None:
        if value is None:
            return
        current = self.world.session(self.session_id).state.task_class
        if value not in self.cfg.task_classes:
            self.result.dropped.append(Drop(f"task_class {value}", "not one of the configured task classes"))
            return
        if current is not None:
            if current != value:
                self.result.dropped.append(Drop(f"task_class {value}", f"session already judged {current}"))
            return
        self.emit(
            Kind.JUDGMENT,
            {
                "target": "session",
                "session_id": self.session_id,
                "field": "task_class",
                "value": value,
                "judge": "miner",
            },
        )
        self.result.task_class = value

    def cited(self, label: str, event_ids: tuple[str, ...], polarity: Polarity) -> list[str]:
        kept = []
        for eid in event_ids:
            problem = citation_problem(eid, self.world, self.session_id, polarity)
            if problem:
                self.result.dropped.append(Drop(f"{label} evidence {eid}", problem))
            else:
                kept.append(eid)
        return kept

    def link(
        self, rec: RecordState, event_id: str, polarity: Polarity, reason: str, statement: dict[str, str] | None = None
    ) -> bool:
        """`statement` carries the user's words this link quotes from the cited
        message; the validity engine checks them against the message itself."""
        if any(old.event_id == event_id and old.polarity is polarity for old in rec.links):
            return False
        payload = {"record_id": rec.id, "event_id": event_id, "polarity": polarity.value, "reason": reason}
        self.emit(Kind.EVIDENCE_LINKED, {**payload, "statement": statement} if statement else payload)
        return True

    def candidate(
        self,
        label: str,
        c: Candidate,
        statement: dict[str, str] | None = None,
        by_user: bool = False,
        known: RecordState | None = None,
        restates: str | None = None,
    ) -> str | None:
        """Plan one candidate; return the record it became or merged into. A
        user's rule (`by_user`) merges into `known` or into nothing: likeness
        never decides what the user said. `restates` names the rule a new
        record says in other words, so that a reject of one can name the other."""
        c = self.resolve_stated(c)
        claim = c.claimed_by if self.cfg.miner_file_claims else None
        if claim is not None:
            problem = "a file claim states a requirement, not a fact or a decision" if c.kind not in CLAIM_KINDS else None
            problem = problem or claim_problem(claim, self.world, self.session_id)
            if problem:
                self.result.dropped.append(Drop(f"{label} claimed_by {claim.path}", problem))
                return None
        evidence = self.cited(label, c.evidence, Polarity.SUPPORT)
        state = self.world.session(self.session_id).state
        replaces = None if claim else self.supersedes(label, c, by_user)
        # A replacement differs from what it replaces by definition, however
        # close the wording ("starts with `TL;DR:`" for "starts with `Summary:`").
        # A file claim merges only into a file claim, and nothing else into
        # one, so the mark that keeps it from the agent survives.
        dup = known if by_user else None if replaces else dedup.find_duplicate(
            c.content, c.kind, self.world, state, self.cfg.dedup_threshold, file_claim=claim is not None
        )
        if dup is not None:
            linked = [e for e in evidence if self.link(dup, e, Polarity.SUPPORT, "duplicate candidate cited it", statement)]
            self.result.merged.append({"record_id": dup.id, "content": c.content, "evidence": linked})
            return dup.id
        if self.world.session(self.session_id).started is None and "project" not in self.cfg.open_scope_fields:
            # An unknown project would read as any project, and the user spoke of one.
            self.result.dropped.append(Drop(label, "the session's start is not in the log, so its project is unknown"))
            return None
        depends_on = []
        for d in c.depends_on:
            if d in self.world.records:
                depends_on.append(d)
            else:
                self.result.dropped.append(Drop(f"{label} depends_on {d}", "no such record"))
        implements = []
        for d in c.implements:
            if d in self.world.records and self.world.records[d].spec.kind is RecordKind.DECISION:
                implements.append(d)
            else:
                self.result.dropped.append(Drop(f"{label} implements {d}", "not a decision on record"))
        # A record may be about only what this session touched or its user named.
        # File writes and tool calls never ground, so the cited evidence itself
        # rarely touches the file a fact describes.
        reached = self.world.session(self.session_id).anchors
        about = []
        for a in c.about if self.cfg.graph_anchors else ():
            if a in reached:
                about.append(a)
            else:
                self.result.dropped.append(Drop(f"{label} about {a}", "the session did not touch or name it"))
        spec = RecordSpec(
            record_id=new_id("r"),
            kind=c.kind,
            content=c.content,
            scope=Scope.exact(state, broaden=c.broaden | self.cfg.open_scope_fields),
            falsifier=c.falsifier,
            confidence=c.confidence,
            steps=c.steps,
            acceptance_check=c.acceptance_check,
            depends_on=tuple(depends_on),
            about=tuple(about),
            supersedes=replaces,
            refines=tuple(self.refined(label, c)),
            implements=tuple(implements),
            alternatives=c.alternatives,
            reason=c.reason,
            cites=c.cites,
            claimed_by=claim,
        )
        proposal = {**spec.to_json(), "mined_from_session": self.session_id}
        self.emit(Kind.RECORD_PROPOSED, {**proposal, "restates": restates} if restates else proposal)
        rec = self.world.records[spec.record_id]
        # A citation is checked when it is made, by the runner, and logged
        # before any label reads it (DESIGN_V2 8.2).
        for ev in runner_checks.citation_events([rec], state, self.session_id):
            self.world.apply(ev)
            self.events.append(ev)
        for e in evidence:
            self.link(rec, e, Polarity.SUPPORT, "cited by miner", statement)
        proposed = {"record_id": spec.record_id, "kind": c.kind.value, "content": c.content, "evidence": evidence}
        self.result.proposed.append({**proposed, "file_claim": True} if claim else proposed)
        if not evidence:
            self.result.ungrounded.append(spec.record_id)
        return spec.record_id

    def record_link(
        self,
        label: str,
        rl: RecordLink,
        polarity: Polarity,
        allowed: set[str],
        why_not: str,
        statement: dict[str, str] | None = None,
    ) -> None:
        """A counter link may name a delivered record or an unverified claim, the
        L1 records the prompt lists apart. A validated record that was not
        delivered was not tested here, so a counter link may not name it. A
        support link may name any listed record: support has to reach L1
        records, which are never delivered, or nothing accumulates evidence
        across sessions. Either way the event obeys the candidate citation rules."""
        if rl.record_id not in allowed:
            self.result.dropped.append(Drop(f"{label} {rl.record_id}", why_not))
            return
        if not self.cited(label, (rl.event_id,), polarity):
            return
        if self.link(self.world.records[rl.record_id], rl.event_id, polarity, rl.reason, statement):
            self.result.links.append(
                {"record_id": rl.record_id, "event_id": rl.event_id, "polarity": polarity.value, "reason": rl.reason}
            )

    def resolve_stated(self, c: Candidate) -> Candidate:
        """The miner prompt names this session's stated rules `stated-<n>`;
        point those references at the records the rules became."""
        if not self.stated:
            return c

        def one(ref: str) -> str:
            return self.stated.get(ref, ref)

        def each(refs: tuple[str, ...]) -> tuple[str, ...]:
            # The miner may name a restated rule both ways; keep it once.
            return tuple(dict.fromkeys(one(r) for r in refs))

        return replace(
            c,
            depends_on=each(c.depends_on),
            refines=each(c.refines),
            implements=each(c.implements),
            supersedes=one(c.supersedes) if c.supersedes else None,
        )

    def _ruled_since(self, rec: RecordState, at: int) -> bool:
        """The user rejected, changed or replaced the record, or spoke
        against it, after ledger position `at`."""
        w = self.world
        against = [link.event_id for link in rec.links if link.polarity is Polarity.COUNTER]
        against += [a.event.id for a in w.replaced_by(rec.id)]
        against += [r.links[0].event_id for r in w.records.values() if r.spec.supersedes == rec.id and dedup.in_users_words(r, w)]
        return any(e in w.events and w.events[e].actor is Actor.USER and w.position[e] > at for e in against)

    def _said_since(self, rec: RecordState, at: int) -> bool:
        """The user stated or confirmed the record after ledger position `at`."""
        cited = (self.world.events.get(link.event_id) for link in rec.links if link.polarity is Polarity.SUPPORT)
        return any(ev is not None and (testimony(ev) or ev.kind in (Kind.USER_CONFIRM, Kind.USER_AMEND)) and self.world.position[ev.id] > at for ev in cited)

    def said_before(self, found: extract.Located) -> RecordState | None:
        """The record that already holds this statement, or None when the
        statement needs a record of its own.

        A rule merges only into a rule of the user's of the same words that is
        in force. Merging it into one that is alike, rejected, replaced or in
        the miner's words would lose what the user said now. The exceptions
        are statements that say nothing new: the same message read again, also
        when the quote is cut a little differently, and one the user has since
        ruled against, which must not come back as a new record."""
        quote, event_id, w = found.rule.quote, found.message.event_id, self.world
        state = w.session(self.session_id).state
        same, recut = [], []
        for rec in reversed(w.records.values()):
            if not rec.scope.covers(state) or not dedup.in_users_words(rec, w):
                continue
            reread = any(link.event_id == event_id and link.polarity is Polarity.SUPPORT for link in rec.links)
            if same_words(quote, rec.spec.content):
                if reread or self._ruled_since(rec, w.position[event_id]):
                    return rec
                same.append(rec)
            elif reread and dedup.overlap(found.message.text, quote, rec.spec.content):
                if self._ruled_since(rec, w.position[event_id]):
                    return rec
                if dedup.adds_nothing(quote, rec.spec.content, self.cfg.gate.standing_phrases):
                    recut.append(rec)
        if not (same or recut) or found.refused:
            return None
        labels = label_records(w, self.cfg, clock_now())
        hidden = superseded(w, labels, self.cfg, state)
        for rec in recut:
            if labels.by_id[rec.id].valid and rec.id not in hidden:
                return rec
        for rec in () if found.rule.replaces else same:
            lab = labels.by_id[rec.id]
            # Words that differ in case cannot confirm a record (`evidence.counted`).
            if lab.rung is not Rung.L4 and rec.id not in hidden and (lab.valid or collapse(quote) == collapse(rec.spec.content)):
                return rec
        return None

    def _moved_away(self, found: extract.Located, old: RecordState) -> bool:
        """A refused quote still speaks against the rule it replaces: in
        "Don't indent with tabs and always use spaces" the user left the tabs,
        even if the check cannot tell for what. Asking or taking the words
        back changes nothing, and neither does a quote that lost its own
        "never" speak against a rule that says never."""
        if found.refused != NEGATED:
            return False
        text = collapse(found.message.text)
        clause = re.split(r"\band\b|[,，.;；。]", text[: text.find(collapse(found.rule.quote))])[-1]
        return not (negated(clause) and negated(old.spec.content))

    def rule(self, found: extract.Located, listed: set[str]) -> str | None:
        """A rule in the user's own words: more evidence for the record that
        already holds those words, or a new record citing the message that
        holds them, also when the rule restates a listed record in other
        words. Returns that record."""
        label, rule, event_id = f"rule {found.rule.index}", found.rule, found.message.event_id
        statement, known, named = found.statement(), self.said_before(found), self.world.records.get(rule.restates or "")
        if rule.restates and rule.restates not in self.rule_records:
            self.result.dropped.append(Drop(f"{label} {rule.restates}", "restates a record that was not listed"))
        elif named is not None and named.id in listed and not found.refused:
            if known is named or not same_words(rule.quote, named.spec.content):
                link = RecordLink(named.id, event_id, "the user stated this rule again")
                self.record_link(label, link, Polarity.SUPPORT, listed, "restates a record that was not listed", statement)
            if known is named:
                return named.id
        if rule.replaces in listed and self._moved_away(found, self.world.records[rule.replaces]):
            link = RecordLink(rule.replaces, event_id, "the user changed this rule")
            self.record_link(label, link, Polarity.COUNTER, listed, "replaces a record that was not listed", {"quote": rule.quote})
        return self.candidate(
            label,
            Candidate(
                content=rule.quote,
                kind=rule.kind,
                broaden=extract.BROADEN,
                evidence=(event_id,),
                falsifier="the user asks for something else",
                confidence=1.0,
                steps=(),
                acceptance_check=None,
                depends_on=(),
                supersedes=rule.replaces,
            ),
            statement,
            by_user=True,
            known=known,
            restates=named.id if named is not None and named.id in self.rule_records and not found.refused else None,
        )

    def withdraw(self, gone: extract.Withdrawn, listed: set[str]) -> None:
        """The user's words withdrawing a listed rule: a counter link that
        quotes them, which the validity engine applies wherever the rule does."""
        w = gone.withdrawal
        link = RecordLink(w.record_id, gone.message.event_id, "the user withdrew this rule")
        self.record_link(
            f"withdrawal {w.index}",
            link,
            Polarity.COUNTER,
            listed,
            "withdraws a record that was not listed",
            {"quote": w.quote},
        )


def plan(
    out: MinerOutput,
    world: World,
    session_id: str,
    cfg: Config,
    result: MineResult,
    extraction: extract.Extraction | None = None,
    view: MinerView | None = None,
) -> list[Event]:
    """Validate parsed output against the ledger and return the events to append.
    Stated rules go first, so a miner candidate that repeats one merges into it.
    `view` is what the prompt showed; by default the whole session.

    Mutates `world` (the events are folded in) and fills `result`.
    """
    planner = _Planner(world, session_id, cfg, result)
    result.dropped.extend(out.dropped)
    view = view or view_of(world, session_id, cfg)
    counterable = {r.id for r in (*view.delivered, *view.unverified)}
    listed = {r.id for r in view.listed}
    planner.judge_task_class(out.task_class)
    rule_records = {r.id for r in view.listed if r.kind in RULE_KINDS}
    planner.listed, planner.rule_records = listed, rule_records | {r.id for r in view.retired}
    for n, found in enumerate(extraction.rules if extraction else ()):
        rid = planner.rule(found, rule_records)
        if rid is not None:
            planner.stated[f"stated-{n}"] = rid
            planner.listed.add(rid)
    for gone in extraction.withdrawn if extraction else ():
        planner.withdraw(gone, rule_records)
    for i, c in enumerate(out.candidates):
        planner.candidate(f"candidate {i}", c)
    unverified = {r.id for r in view.unverified}
    for i, rl in enumerate(out.counter_links):
        ev = world.events.get(rl.event_id)
        if rl.record_id in unverified and ev is not None and ev.kind not in REFUTING_KINDS:
            # The engine would not count it: see engine.counted.
            why = f"{ev.kind.value} cannot refute a claim the session never received"
            result.dropped.append(Drop(f"counter_link {i} evidence {rl.event_id}", why))
            continue
        planner.record_link(f"counter_link {i}", rl, Polarity.COUNTER, counterable, NOT_COUNTERABLE)
    for i, rl in enumerate(out.support_links):
        planner.record_link(f"support_link {i}", rl, Polarity.SUPPORT, listed, "record was not listed in the prompt")
    return planner.events


def _cost(
    window: Sequence[Event], tokens: int, seconds: float, unread: tuple[str, ...] = (), gave_up: bool = False
) -> Event:
    sid = window[0].session_id
    payload: dict[str, Any] = {"component": "miner", "session_id": sid, "tokens": tokens, "seconds": seconds}
    payload |= {"from": window[0].id, "through": window[-1].id}
    if unread:
        payload |= {"unread": list(unread), "gave_up": gave_up}
    return Event.new(Kind.COST, Actor.RUNNER, sid, payload)


def _ask[T](
    backend: backends.Backend, prompt: str, parse: Callable[[str], T], spent: list[backends.Completion]
) -> T | str | None:
    """The parsed reply to `prompt`, asked once more if the first cannot be
    read; why it could not be read; or None when the backend says nothing."""
    why: str | None = None
    for text in (prompt, prompt + AGAIN):
        reply = backend(text)
        spent.append(reply)
        if not reply.text.strip():
            return why
        try:
            return parse(reply.text)
        except (ValueError, RecursionError) as exc:
            why = str(exc)
    return why


def stated_rules(
    view: MinerView, cfg: Config, backend: backends.Backend, result: MineResult, spent: list[backends.Completion]
) -> extract.Extraction | str | None:
    """Ask which rules the user stated or withdrew in the prompt's events and
    keep what quotes a user message. Returns that, None when there is no
    message to read, or why no reply could be read. The rule records the
    extractor sees are the ones the miner prompt lists, and the user's rules
    that are no longer in force."""
    messages = extract.user_messages(view.events)
    if not messages:
        return None
    rules_shown = [r for r in (*view.listed, *view.retired) if r.kind in RULE_KINDS]
    records = [(r.id, r.content) for r in rules_shown if r.rung != Rung.L4.value]
    retired = [(r.id, r.content) for r in rules_shown if r.rung == Rung.L4.value]
    found = _ask(backend, extract.build_prompt(messages, records, retired), extract.parse_output, spent)
    if not isinstance(found, tuple):
        return found or "extractor returned no output"
    rules, withdrawals, dropped = found
    extraction = extract.locate(rules, withdrawals, messages, cfg.gate.standing_phrases)
    result.dropped.extend(Drop(item, reason) for item, reason in (*dropped, *extraction.dropped))
    return extraction


def mine_session(
    memory: Memory, session_id: str, force: bool = False, backend: backends.Backend | None = None
) -> MineResult:
    """Mine what no miner has covered of one session (with `force`, all of it),
    in prompts that fit miner.events_max_chars, oldest events first. Each
    prompt is mined as a mine of its own: it reads the ledger as the prompts
    before it left it, appends what survives with a cost event that marks how
    far the session is mined, and gates. A failure therefore keeps what earlier
    prompts covered, and the next run resumes after it. A reply that cannot be
    read is asked for once more; then its events wait for a later run, which
    asks only for that reply, up to LATER_TRIES times."""
    backend = backend or backends.backend_for(memory.cfg)
    result = MineResult(session_id, MineStatus.MINED)
    with memory.ledger.exclusive("miner"):
        world = memory.world()
        if session_id not in world.sessions:
            return MineResult(session_id, MineStatus.UNKNOWN_SESSION, "no events for this session")
        pending = world.to_mine(session_id, again=force)
        if not pending:
            why = "no events to mine since the last mine; use --force"
            return MineResult(session_id, MineStatus.NOTHING_NEW, why)
        asks: list[tuple[tuple[Event, ...], tuple[str, ...]]] = []
        owed = None if force else world.owed(session_id)
        if owed is not None:
            # The prompt whose reply could not be read, as it was asked.
            last, _, replies = owed
            cut = 1 + next(i for i, e in enumerate(pending) if e.id == last)
            asks.append((tuple(pending[:cut]), replies))
            pending = pending[cut:] if any(e.kind not in SESSION_MARKERS for e in pending[cut:]) else []
        asks += [(w, REPLIES) for w in windows(pending, memory.cfg.miner_events_max_chars, memory.cfg.miner_payload_chars)]
        for window, replies in asks:
            if not _mine_window(memory, window, backend, result, replies):
                break
    if result.appended:
        memory.reread()
        result.exported = export_skills(memory).to_json()
    return result


def _mine_window(
    memory: Memory,
    window: tuple[Event, ...],
    backend: backends.Backend,
    result: MineResult,
    replies: tuple[str, ...] = REPLIES,
) -> bool:
    """Mine the events of one prompt for `replies`, append what survives and
    gate. Returns False when these events stay unmined: the backend failed, or
    a reply could not be read and a later run asks for it again. What the
    other reply held is kept at once, so a stated rule never waits for one.
    Events an earlier run covered (`mine --force`) are never left for later."""
    world = memory.world()
    session_id = window[0].session_id
    through = world.sessions[session_id].mined_through
    covered = through is not None and world.position[window[-1].id] <= through
    view = view_of(world, session_id, memory.cfg, window)
    extraction: extract.Extraction | None = None
    out, unread, spent = EMPTY, [], []
    try:
        if "rules" in replies and memory.cfg.miner_extract_rules:
            found = stated_rules(view, memory.cfg, backend, result, spent)
            if isinstance(found, str):
                if "lessons" not in replies and not any(c.text.strip() for c in spent):
                    result.status, result.detail = MineStatus.NO_OUTPUT, "backend returned no output"
                    return False
                unread.append("rules")
                result.status, result.detail = MineStatus.PARSE_ERROR, found
                result.dropped.append(Drop("rule extractor", found))
            else:
                extraction = found
        if "lessons" in replies:
            stated = tuple(f.rule.quote for f in extraction.rules if not f.refused) if extraction else ()
            lessons = _ask(backend, build_prompt(view, stated), parse_output, spent)
            if lessons is None:
                result.status, result.detail = MineStatus.NO_OUTPUT, "backend returned no output"
                return False
            if isinstance(lessons, str):
                unread.append("lessons")
                result.status, result.detail = MineStatus.PARSE_ERROR, lessons
            else:
                out = lessons
    except backends.BackendError as exc:
        result.status, result.detail = MineStatus.BACKEND_ERROR, str(exc)
        return False
    tokens, seconds = sum(c.tokens for c in spent), sum(c.seconds for c in spent)
    before = world.sessions[session_id].unread.get(window[-1].id, (0, ()))[0]
    gave_up = bool(unread) and not covered and before >= LATER_TRIES
    if unread:
        again = f"`rka-memory mine {session_id} --force` asks again"
        result.unread = (
            f"mined before, so no later run asks: {again}"
            if covered
            else f"given up after {before + 1} runs: {again}"
            if gave_up
            else f"left for a later run, try {before + 1} of {LATER_TRIES + 1}"
        )
    events = plan(out, world, session_id, memory.cfg, result, extraction, view)
    cost = _cost(window, tokens, seconds, tuple(unread), gave_up)
    memory.append(*events, cost)
    memory.reread()
    result.tokens += tokens
    result.seconds += seconds
    result.prompts += 1
    result.appended += [e.id for e in (*events, cost)]
    result.moves += [
        {
            "record_id": m.payload["record_id"],
            "from": m.payload["from"],
            "to": m.payload["to"],
            "reason": m.payload["reason"],
        }
        for m in memory.gate(session_id=session_id)
        if m.kind is Kind.RUNG_CHANGE
    ]
    return not unread or gave_up or covered
