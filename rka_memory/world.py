"""Projection of the ledger: fold events into sessions, records and links.

`project(events)` is the only way to obtain records. A record's `rung` and
`history` are a cache of the audit trail the gate derives from kernel labels
(`kernel.labels.audit_events`); the kernel never reads them. A rung change
that does not start from the cached rung (a lost race between two gates) is
skipped and listed in `anomalies`. SCOPE_NARROWED events from v1 ledgers
still fold into the record's scope as an applicability condition.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field
from itertools import islice
from typing import Any, Iterable

from rka_memory import anchors
from rka_memory.domain import (
    DELIVERABLE,
    FUZZY_FIELDS,
    SCOPE_FIELDS,
    SESSION_MARKERS,
    SHOWN_KINDS,
    Actor,
    Event,
    Kind,
    Polarity,
    RecordSpec,
    Rung,
    Scope,
    State,
)


@dataclass(frozen=True)
class Link:
    """`event_id` is cited as evidence for `record_id`; `via` created the link."""

    event_id: str
    record_id: str
    polarity: Polarity
    via: str


@dataclass(frozen=True)
class RungMove:
    event_id: str
    ts: str
    from_rung: Rung | None
    to_rung: Rung
    cause_ids: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Narrowing:
    event_id: str
    ts: str
    field: str
    value: str
    cause_ids: tuple[str, ...]


@dataclass(frozen=True)
class Amendment:
    """A user's typed amendment: `op` on `target`, creating `record_id` for
    qualify, correct, replace and update. Revision ops (correct, replace)
    retire the target; update and close exclude `condition`'s state from it."""

    event: Event
    op: str
    target: str
    record_id: str | None = None
    condition: tuple[str, str] | None = None

    @property
    def revision(self) -> bool:
        return self.op in ("correct", "replace")


AMEND_OPS = frozenset({"qualify", "correct", "replace", "update", "close", "defeat"})
NODE_OPS = frozenset({"qualify", "correct", "replace", "update"})


@dataclass(frozen=True)
class Delivery:
    event: Event
    record_ids: tuple[str, ...]
    arm: str
    channel: str


@dataclass
class Session:
    id: str
    state: State = field(default_factory=State)
    events: list[Event] = field(default_factory=list)
    started: Event | None = None
    ended: Event | None = None
    # The runner's checks in it, in order.
    checks: list[Event] = field(default_factory=list)
    # Ledger position of the last event a miner prompt covered; None until one did.
    mined_through: int | None = None
    # Last event of a miner prompt whose reply no run could read yet -> the
    # number of those runs, and which replies are owed ("rules", "lessons").
    unread: dict[str, tuple[int, tuple[str, ...]]] = field(default_factory=dict)
    # Last events of the prompts the miner gave up on.
    given_up: set[str] = field(default_factory=set)
    world: World | None = field(default=None, repr=False, compare=False)
    _anchors: set[str] = field(default_factory=set, repr=False, compare=False)

    @property
    def anchors(self) -> set[str]:
        """Anchors this session's events touched or its user messages named."""
        if self.world is not None:
            self.world.find_anchors()
        return self._anchors

    @property
    def mined(self) -> bool:
        return self.mined_through is not None


@dataclass
class RecordState:
    spec: RecordSpec
    proposed: Event
    scope: Scope
    rung: Rung | None = None
    links: list[Link] = field(default_factory=list)
    history: list[RungMove] = field(default_factory=list)
    narrowings: list[Narrowing] = field(default_factory=list)
    acceptance_check: str | None = None

    @property
    def id(self) -> str:
        return self.spec.record_id

    def last_move_to(self, rung: Rung) -> RungMove | None:
        for move in reversed(self.history):
            if move.to_rung is rung:
                return move
        return None


@dataclass
class World:
    events: dict[str, Event] = field(default_factory=dict)
    position: dict[str, int] = field(default_factory=dict)
    sessions: dict[str, Session] = field(default_factory=dict)
    records: dict[str, RecordState] = field(default_factory=dict)
    deliveries: list[Delivery] = field(default_factory=list)
    judgments: dict[tuple[str, str, str], bool] = field(default_factory=dict)
    anomalies: list[tuple[str, str]] = field(default_factory=list)
    # What `malformed`, `touches` and `known` give, for the first `_anchored` events.
    _malformed: int = field(default=0, repr=False, compare=False)
    _touches: dict[str, frozenset[str]] = field(default_factory=dict, repr=False, compare=False)
    _known: dict[str, anchors.Known] = field(default_factory=dict, repr=False, compare=False)
    _anchored: int = field(default=0, repr=False, compare=False)
    # The user's typed amendments, in log order.
    amendments: list[Amendment] = field(default_factory=list)
    # Evidence links (their linking event ids) the user withdrew.
    defeated: set[str] = field(default_factory=set)
    # Runner checks (DESIGN_V2 8) and trial coins (5.3), in log order.
    checks: list[Event] = field(default_factory=list)
    trials: list[Event] = field(default_factory=list)
    # Project -> the user's latest pin of its tests (docs/E5.md).
    pins: dict[str, Event] = field(default_factory=dict)
    # Project -> every pin, in log order: which one a past check ran.
    pin_history: dict[str, list[Event]] = field(default_factory=dict)
    # Name -> (revision, config, what was worked out from both): `memo`.
    _memo: dict[str, tuple[int, object, dict[Any, Any]]] = field(default_factory=dict, repr=False, compare=False)

    def memo(self, name: str, cfg: object = None) -> dict[Any, Any]:
        """A place to keep what follows from the projection as it stands,
        under one config: what many records ask would otherwise be read off
        the whole log for each. The next event empties it."""
        held = self._memo.get(name)
        if held is None or held[0] != self.revision or held[1] is not cfg:
            held = self._memo[name] = (self.revision, cfg, {})
        return held[2]

    def replaced_by(self, record_id: str) -> list[Amendment]:
        """The user's revision-mode replacements of a record, oldest first."""
        return [a for a in self.amendments if a.revision and a.target == record_id]

    def wordings(self, record_id: str) -> list[str]:
        """The other records that say this record's rule in other words, by
        what the rule extractor said each new one restates, in log order."""
        pairs = [(r.id, r.proposed.payload["restates"]) for r in self.records.values() if r.proposed.payload.get("restates")]
        same, size = {record_id}, 0
        while size < len(same):
            size = len(same)
            for a, b in pairs:
                if a in same or b in same:
                    same |= {a, b}
        return [rid for rid in self.records if rid in same and rid != record_id]

    @property
    def revision(self) -> int:
        return len(self.events)

    def session(self, session_id: str) -> Session:
        if session_id not in self.sessions:
            self.sessions[session_id] = Session(session_id, world=self)
        return self.sessions[session_id]

    def state_of(self, event: Event) -> State:
        return self.session(event.session_id).state

    def before(self, a: str, b: str) -> bool:
        return self.position[a] < self.position[b]

    def delivered_in(self, session_id: str) -> set[str]:
        by_session = self.memo("delivered_in")
        if not by_session:
            for d in self.deliveries:
                by_session.setdefault(d.event.session_id, set()).update(d.record_ids)
        return set(by_session.get(session_id, ()))

    def related_sessions(self, session_id: str) -> list[str]:
        """The session plus the sessions whose files the user edited or undid in it."""
        out = [session_id]
        for ev in self.session(session_id).events:
            write_session = ev.payload.get("write_session_id") if ev.kind in (Kind.USER_EDIT, Kind.USER_UNDO) else None
            if isinstance(write_session, str) and write_session and write_session not in out:
                out.append(write_session)
        return out

    def trial_sessions(self, record_id: str) -> set[str]:
        """Sessions with a trial coin logged for the record, in either arm."""
        return {e.session_id for e in self.coins(record_id)}

    def coins(self, record_id: str) -> list[Event]:
        """The record's trial coins, in log order."""
        by_record = self.memo("coins")
        if not by_record:
            for e in self.trials:
                if isinstance(rid := e.payload.get("record_id"), str):
                    by_record.setdefault(rid, []).append(e)
        return by_record.get(record_id, [])

    def received_in(self, session_id: str) -> set[str]:
        """Records delivered in the session or in the sessions whose files the user edited or undid in it."""
        return set().union(*(self.delivered_in(s) for s in self.related_sessions(session_id)))

    def to_mine(self, session_id: str, again: bool = False) -> list[Event]:
        """The events of the session a miner prompt would show that no miner
        has covered yet (with `again`, all of them). Empty when nothing but
        the session's start and end markers came after the last mine."""
        sess = self.sessions.get(session_id)
        if sess is None:
            return []
        after = -1 if again or sess.mined_through is None else sess.mined_through
        events = [e for e in sess.events if e.kind in SHOWN_KINDS and self.position[e.id] > after]
        return events if any(e.kind not in SESSION_MARKERS for e in events) else []

    def owed(self, session_id: str) -> tuple[str, int, tuple[str, ...]] | None:
        """The prompt of the session to ask again before any later one: its
        last event, the runs that could not read a reply to it, and which
        replies they could not read. None when nothing is owed."""
        sess = self.sessions[session_id]
        covered = -1 if sess.mined_through is None else sess.mined_through
        waiting = [last for last in sess.unread if self.position.get(last, -1) > covered]
        return (waiting[0], *sess.unread[waiting[0]]) if waiting else None

    def deliverable(self) -> list[RecordState]:
        return [r for r in self.records.values() if r.rung in DELIVERABLE]

    def apply(self, ev: Event) -> None:
        if ev.id in self.events:
            return
        self.position[ev.id] = len(self.events)
        self.events[ev.id] = ev
        sess = self.session(ev.session_id)
        sess.events.append(ev)
        try:
            _FOLD.get(ev.kind, _ignore)(self, ev)
        except (KeyError, TypeError, ValueError, AttributeError):
            # A hand edit, another version's event, or a move of a record
            # whose own line was torn: one event must not stop the replay.
            self._malformed += 1

    @property
    def malformed(self) -> int:
        """Events that parse but lack what their kind needs; they change nothing."""
        self.find_anchors()
        return self._malformed

    @property
    def touches(self) -> dict[str, frozenset[str]]:
        """Event id -> the anchors it touched (or, for a user message, named)."""
        self.find_anchors()
        return self._touches

    @property
    def known(self) -> dict[str, anchors.Known]:
        """Project -> every anchor its events have touched."""
        self.find_anchors()
        return self._known

    def find_anchors(self) -> None:
        """The anchors of the events added since they were last asked for.
        Taking the commands of a log apart costs more than all the rest of its
        projection, and only a few of those who read one ask what they ran."""
        if self._anchored < len(self.events):
            new = list(islice(self.events.values(), self._anchored, None))
            self._anchored = len(self.events)
            for ev in new:
                if ev.kind is Kind.USER_MSG or ev.kind in anchors.TOUCHING:
                    try:
                        self._anchor(ev)
                    except (KeyError, TypeError, ValueError, AttributeError):
                        self._malformed += 1

    def reached(self, sessions: Iterable[Session], about: Iterable[str]) -> frozenset[str]:
        """Those of `about` that are among the anchors of `sessions`, for who
        asks about a few and need not have `find_anchors` go through the log.
        A word such as `pytest` in a message names one only if the project had
        touched it before, so for that the log is read until it did."""
        wanted, log = anchors.Known(about), list(self.events.values())
        first: dict[tuple[str, str], int] = {}  # (project, anchor) -> when it was first touched
        read = 0

        def touched(ev: Event) -> tuple[str | None, set[str]]:
            project = self._project_at(ev)
            return project, wanted & anchors.touched(ev, project) if ev.kind in anchors.TOUCHING and {project} else set()

        def known(anchor: str, project: str, at: int) -> bool:
            nonlocal read
            while (project, anchor) not in first and read < at:
                with suppress(TypeError, ValueError):
                    where, found = touched(log[read])
                    for a in found if where else ():
                        first.setdefault((where, a), read)
                read += 1
            return first.get((project, anchor), at) < at

        out: set[str] = set()
        for ev in (e for s in sessions for e in s.events):
            with suppress(TypeError, ValueError):  # as `find_anchors` does, which counts it
                project, found = touched(ev)
                if ev.kind is Kind.USER_MSG:
                    text = str(ev.payload.get("text") or "")
                    found = wanted & anchors.named(text, project, ())
                    found |= {a for a in wanted.named(text) - found - out if project and known(a, project, self.position[ev.id])}
                out |= found
        return frozenset(out)

    def _project_at(self, ev: Event) -> str | None:
        """The project of the event's session when the event was added: none before its start."""
        sess = self.sessions[ev.session_id]
        # `or None`: a log edited by hand can hold an empty list there, which no table takes.
        return (sess.state.project or None) if sess.started is not None and not self.before(ev.id, sess.started.id) else None

    def file_of(self, ev: Event) -> str | None:
        """The one anchor in `touches` that a file tool or a write has, read from the event alone."""
        try:
            project = self._project_at(ev)
            found = anchors.file_touched(ev, project)
            return found if found and {project} else None
        except (TypeError, ValueError):
            return None

    def _anchor(self, ev: Event) -> None:
        project = self._project_at(ev)
        if ev.kind is Kind.USER_MSG:
            found = anchors.named(str(ev.payload.get("text") or ""), project, self._known.get(project or "", ()))
        else:
            found = anchors.touched(ev, project)
            if found and project:
                if project not in self._known:
                    self._known[project] = anchors.Known()
                self._known[project].touch(found)
        if found:
            self._touches[ev.id] = frozenset(found)
            self.sessions[ev.session_id]._anchors.update(found)


def _ignore(world: World, ev: Event) -> None:
    pass


def _session_start(world: World, ev: Event) -> None:
    sess = world.session(ev.session_id)
    if sess.started is None:
        sess.started = ev
        sess.state = State.from_json(ev.payload.get("state"))


def _session_end(world: World, ev: Event) -> None:
    world.session(ev.session_id).ended = ev


def _judgment(world: World, ev: Event) -> None:
    """Judgments only touch fuzzy fields. A session judgment changes only its
    own session, and a model one may fill an unknown value but never overwrite
    one, so model text cannot move a session (and the evidence in it) into
    another scope. Record-applicability judgments are accepted only from the
    runner, which logs whichever judge it asked."""
    p = ev.payload
    name = p.get("field")
    if name not in FUZZY_FIELDS:
        return
    if p.get("target") == "session":
        sess = world.session(ev.session_id)
        if ev.actor is Actor.MODEL and sess.state.get(name) is not None:
            return
        sess.state = sess.state.with_field(name, p["value"])
    elif p.get("target") == "record" and ev.actor is Actor.RUNNER and p.get("record_id") in world.records:
        world.judgments[(p["record_id"], name, p["value"])] = bool(p["applies"])


def _record_proposed(world: World, ev: Event) -> None:
    spec = RecordSpec.from_json(ev.payload)
    if spec.record_id in world.records:
        return
    world.records[spec.record_id] = RecordState(spec=spec, proposed=ev, scope=spec.scope)


def _evidence_linked(world: World, ev: Event) -> None:
    rec = world.records.get(ev.payload["record_id"])
    if rec is None:
        return
    rec.links.append(
        Link(
            event_id=ev.payload["event_id"],
            record_id=rec.id,
            polarity=Polarity(ev.payload["polarity"]),
            via=ev.id,
        )
    )


def _user_verdict(world: World, ev: Event) -> None:
    rec = world.records.get(ev.payload.get("record_id", ""))
    if rec is None:
        return
    polarity = Polarity.SUPPORT if ev.kind is Kind.USER_CONFIRM else Polarity.COUNTER
    rec.links.append(Link(event_id=ev.id, record_id=rec.id, polarity=polarity, via=ev.id))


def _user_amend(world: World, ev: Event) -> None:
    """Only a user-authored event folds here (KIND_ACTORS). A malformed one,
    or one naming an unknown target, changes nothing."""
    p = ev.payload
    op, target = p.get("op"), world.records.get(str(p.get("target") or ""))
    if op not in AMEND_OPS or target is None:
        return
    condition = None
    if op in ("update", "close"):
        cond = p.get("condition")
        if not isinstance(cond, dict) or len(cond) != 1:
            return
        (name, value), = cond.items()
        if name not in SCOPE_FIELDS or not isinstance(value, str):
            return
        condition = (name, value)
    if op == "defeat":
        link = str(p.get("link") or "")
        if any(l.via == link for l in target.links):
            world.defeated.add(link)
            world.amendments.append(Amendment(ev, op, target.id))
        return
    new_id = None
    if op in NODE_OPS:
        new_id, text = str(p.get("record_id") or ""), str(p.get("text") or "").strip()
        if not new_id or new_id in world.records or not text:
            return
        scope = target.scope.only(*condition) if condition else target.scope
        spec = RecordSpec(
            new_id,
            target.spec.kind,
            text,
            scope,
            refines=(target.id,) if op == "qualify" else (),
            supersedes=target.id if op != "qualify" else None,
        )
        world.records[new_id] = RecordState(spec=spec, proposed=ev, scope=scope)
        world.records[new_id].links.append(Link(event_id=ev.id, record_id=new_id, polarity=Polarity.SUPPORT, via=ev.id))
    if condition:
        target.scope = target.scope.without(*condition)
    world.amendments.append(Amendment(ev, op, target.id, new_id, condition))


def _check(world: World, ev: Event) -> None:
    """A failed check that names a record counts against it, like a verdict.
    A passing one links nothing: the model chose the words it checks, so it
    is no evidence that the record holds. A modification check names a
    session, not a record."""
    world.checks.append(ev)
    world.session(ev.session_id).checks.append(ev)
    rec = world.records.get(str(ev.payload.get("record_id") or ""))
    if rec is not None and not ev.payload.get("passed"):
        rec.links.append(Link(event_id=ev.id, record_id=rec.id, polarity=Polarity.COUNTER, via=ev.id))


def _trial(world: World, ev: Event) -> None:
    world.trials.append(ev)


def _rung_change(world: World, ev: Event) -> None:
    p = ev.payload
    rec = world.records[p["record_id"]]
    from_rung = Rung(p["from"]) if p.get("from") else None
    to_rung = Rung(p["to"])
    if from_rung != rec.rung:
        world.anomalies.append((ev.id, f"{rec.id}: {from_rung} -> {to_rung} while at {rec.rung}"))
        return
    rec.rung = to_rung
    if to_rung is Rung.L3:
        rec.acceptance_check = p["acceptance_check"]
    rec.history.append(
        RungMove(ev.id, ev.ts, from_rung, to_rung, tuple(p.get("cause_ids") or ()), p.get("reason", ""))
    )


def _scope_narrowed(world: World, ev: Event) -> None:
    p = ev.payload
    rec = world.records[p["record_id"]]
    rec.scope = rec.scope.without(p["field"], p["value"])
    rec.narrowings.append(Narrowing(ev.id, ev.ts, p["field"], p["value"], tuple(p.get("cause_ids") or ())))


def _packet_delivered(world: World, ev: Event) -> None:
    p = ev.payload
    world.deliveries.append(
        Delivery(ev, tuple(p.get("record_ids") or ()), p.get("arm", "gated"), p.get("channel", "packet"))
    )


def _cost(world: World, ev: Event) -> None:
    """A miner cost event names the last event its prompt covered. One
    written before prompts were split covered everything before it. One that
    names replies it could not read covers nothing until the miner gives up."""
    p = ev.payload
    if p.get("component") != "miner":
        return
    sess = world.session(p.get("session_id", ev.session_id))
    last = str(p.get("through") or "")
    if p.get("unread") and not p.get("gave_up"):
        sess.unread[last] = (sess.unread.get(last, (0, ()))[0] + 1, tuple(p["unread"]))
        return
    sess.unread.pop(last, None)
    through = world.position.get(last, world.position[ev.id])
    first = world.position.get(p.get("from") or "", through)
    sess.given_up = {e for e in sess.given_up if not first <= world.position.get(e, -1) <= through}
    if p.get("gave_up"):
        sess.given_up.add(last)
    sess.mined_through = max(through, sess.mined_through if sess.mined_through is not None else -1)


def _tests_pinned(world: World, ev: Event) -> None:
    project = ev.payload.get("project")
    if isinstance(project, str) and project:
        world.pins[project] = ev
        world.pin_history.setdefault(project, []).append(ev)


_FOLD = {
    Kind.TESTS_PINNED: _tests_pinned,
    Kind.SESSION_START: _session_start,
    Kind.SESSION_END: _session_end,
    Kind.JUDGMENT: _judgment,
    Kind.RECORD_PROPOSED: _record_proposed,
    Kind.EVIDENCE_LINKED: _evidence_linked,
    Kind.USER_CONFIRM: _user_verdict,
    Kind.USER_REJECT: _user_verdict,
    Kind.USER_AMEND: _user_amend,
    Kind.CHECK: _check,
    Kind.TRIAL: _trial,
    Kind.RUNG_CHANGE: _rung_change,
    Kind.SCOPE_NARROWED: _scope_narrowed,
    Kind.PACKET_DELIVERED: _packet_delivered,
    Kind.COST: _cost,
}


def project(events: Iterable[Event]) -> World:
    world = World()
    for ev in events:
        world.apply(ev)
    return world
