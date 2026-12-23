"""One facade for hooks, CLI and MCP: open the ledger, project, gate, deliver."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from rka_memory import config as config_mod
from rka_memory import notepad, relations
from rka_memory.config import Config
from rka_memory.domain import (
    PROMPT_MAX_CHARS,
    Actor,
    Event,
    FieldConstraint,
    Kind,
    Polarity,
    State,
    clock_now,
    derived_id,
    kept_text,
)
from rka_memory.kernel import taint, trials, views
from rka_memory.kernel.evidence import applicable, counted, inside, statement
from rka_memory.kernel.impact import impact
from rka_memory.kernel.labels import ENGINE_SESSION, Labels, audit_events, label
from rka_memory.ledger.jsonl import Follower, JsonlLedger
from rka_memory.ledger.recall import Recall
from rka_memory.world import NODE_OPS, World, project

CLI_SESSION = "cli"
# What no label reads: the audit trail the labels themselves leave, and costs.
UNREAD_BY_LABELS = frozenset({Kind.RUNG_CHANGE, Kind.COST})


class _Shared:
    """The log as one `Memory` has read it: the projection, and the labels
    last given to it, which hold until an event that bears on them."""

    def __init__(self, log: Follower) -> None:
        self.log = log
        self.world = World()
        self.recall = Recall(log)
        self.bearing = 0
        self.labels: tuple[int, datetime, Config, Labels] | None = None


@dataclass
class Memory:
    cfg: Config
    ledger: JsonlLedger
    # What a session's start found not working, for the line that tells the user (rka_memory/ledger/health.py).
    troubles: dict[str, str] = field(default_factory=dict, repr=False, compare=False)
    _shared: _Shared | None = field(default=None, init=False, repr=False, compare=False)

    @classmethod
    def open(cls, cfg: Config | None = None) -> Memory:
        cfg = cfg or config_mod.load()
        return cls(cfg, JsonlLedger(cfg.ledger_dir / "ledger.jsonl"))

    from_user_config = False  # whether `cfg` is what the user's config file says, and may be read again

    def reread(self) -> None:
        """What the user's config says now of the records that may reach an
        agent. A mine runs for minutes, and gates and exports at its end: with
        the settings it began with it would undo a switch made meanwhile."""
        if not self.from_user_config:
            return
        now = config_mod.load_tolerant()
        fields = ("trials", "skills_export_files", "skills_dir", "skills_codex_dir")
        if not now.mistakes and any(getattr(now, f) != getattr(self.cfg, f) for f in fields):
            self.cfg = replace(self.cfg, **{f: getattr(now, f) for f in fields})

    def world(self) -> World:
        """The projection of the log, read from its first line: the caller's
        own, to fold events into that the log does not hold."""
        return project(self.ledger.read())

    def current(self) -> World:
        """The projection of the log as it now stands, for reading only.
        There is one for the life of this object, and each call adds the lines
        the log has gained: a hook asks many times, and a long log takes too
        long to read twice. Equal to `world()` on every log."""
        held = self._shared or _Shared(self.ledger.follow())
        anew, events = held.log.more()
        if anew:
            held = _Shared(held.log)
            taint.answers(held.world, self.cfg.ledger_dir / "blobs").recall = held.recall
        for ev in events:
            held.world.apply(ev)
            held.bearing += ev.kind not in UNREAD_BY_LABELS
        self._shared = held
        return held.world

    def prompts(self) -> World:
        """The projection of the sessions' starts and the prompts alone, in
        the order of the log, whose other lines are not parsed."""
        return project(self.ledger.events_with('"session_start"', '"user_msg"'))

    def append(self, *events: Event) -> None:
        self.ledger.append(events)

    def _append_to(self, world: World, events: list[Event]) -> None:
        """Append `events` and bring `world` up to them. The shared projection
        reads them back, and so holds them in the order the log does."""
        self.append(*events)
        shared = self._shared is not None and world is self._shared.world
        if not shared or self.current() is not world:
            for ev in events:
                world.apply(ev)

    def labels(self, world: World | None = None, now: datetime | None = None) -> Labels:
        """Every record's label, computed from the log alone. Those of the
        shared projection are given again until the log says more or `now`
        is another moment."""
        world, now = world or self.current(), now or clock_now()
        held = self._shared
        if held is None or world is not held.world:
            return label(world, self.cfg, now)
        if held.labels is None or held.labels[:2] != (held.bearing, now) or held.labels[2] is not self.cfg:
            held.labels = held.bearing, now, self.cfg, label(world, self.cfg, now)
            held.recall.save(world)
        return held.labels[3]

    def gate(self, *, session_id: str = ENGINE_SESSION, now: datetime | None = None) -> list[Event]:
        """Label the ledger and append the audit events that bring the
        projection's cached rungs to the labels."""
        now = now or clock_now()
        with self.ledger.exclusive():
            started = time.monotonic()
            world = self.current()
            moves = audit_events(world, self.labels(world, now), now)
            cost = Event.new(
                Kind.COST,
                Actor.RUNNER,
                ENGINE_SESSION,
                {
                    "component": "gate",
                    "session_id": session_id,
                    "seconds": round(time.monotonic() - started, 4),
                    "tokens": 0,
                    "moves": len(moves),
                },
            )
            self.ledger.append([*moves, cost])
        return moves

    def deliver(
        self,
        session_id: str,
        state: State,
        *,
        channel: str,
        now: datetime | None = None,
        budget_tokens: int | None = None,
        exclude: frozenset[str] = frozenset(),
        arm: str | None = None,
        world: World | None = None,
        on_trial: bool = True,
    ) -> views.View:
        """Render the packet for `state` and log exactly which records it
        delivered and the hash of the text the agent received. A budget ranks
        records about the project's recent anchors first; a prompt's packet
        also ranks those about what this session has touched or named.
        `on_trial` off: the caller does not know which session it serves, so
        no record on trial is delivered and no coin is tossed; one could hand
        a session the record its own coin withheld."""
        now = now or clock_now()
        world = world or self.current()
        arm = arm or views.arm_for(now.astimezone().date(), self.cfg)
        anchors = frozenset()
        about = {a for r in world.records.values() for a in r.spec.about} if self.cfg.graph_anchors else set()
        if about:
            near = views.recent_sessions(world, state.project, session_id)
            if channel != "session_start" and session_id in world.sessions:
                near.append(world.sessions[session_id])
            anchors = world.reached(near, about)
        labels = self.labels(world, now)
        treated = self._trial_arms(world, labels, state, session_id) if arm == "gated" and on_trial else ()
        view = views.packet(
            world,
            labels,
            self.cfg,
            state,
            arm=arm,
            channel=channel,
            budget_tokens=budget_tokens,
            exclude=exclude,
            anchors=anchors,
            treated=treated,
        )
        if channel != "mcp":
            view = views.since_shown(view, world, labels, self.cfg, state, session_id)
        if arm == "notepad" and channel == "session_start":
            view = replace(view, notes=notepad.render(self.cfg))
        self.append(
            Event.new(
                Kind.PACKET_DELIVERED,
                Actor.RUNNER,
                session_id,
                {
                    "record_ids": list(view.record_ids),
                    "arm": view.arm,
                    "channel": channel,
                    "omitted_count": len(view.omitted),
                    "status": len(view.status) + len(view.printed),
                    "ledger_revision": view.ledger_revision,
                    "budget_tokens": view.budget_tokens,
                    "view_hash": view.hash,
                    "tokens": views.estimate_tokens(view.render()) if view.render() else 0,
                    # A treated record the budget left out never reached the
                    # agent: its trial must count it (docs/E2B.md, Q8).
                    "trial_omitted": [rid for rid in treated if rid in view.omitted],
                },
                state_hash=state.hash(),
            )
        )
        return view

    def _trial_arms(self, world: World, labels: Labels, state: State, session_id: str) -> tuple[str, ...]:
        """Log a coin for each trial candidate that applies to the session,
        before the packet is built, and return the treated ones. A coin
        already logged in the session is reused, so every packet of one
        session sees the same arms. Under attested validation a session the
        user's check cannot judge tosses no coin and gets no candidate."""
        here = FieldConstraint(frozenset({state.project}))
        if self.cfg.gate.validation == "attested" and (not state.project or trials.cannot_test(world, self.cfg, here)):
            return ()
        logged = {
            str(ev.payload.get("record_id")): str(ev.payload.get("arm"))
            for ev in world.trials if ev.session_id == session_id
        }
        new, treated = [], []
        cfg = self.cfg
        gone = views.superseded(world, labels, cfg, state)  # no packet shows an older version, so nothing would be tested
        open_ = [rid for rid in trials.candidates(world, labels, cfg) if rid not in gone and applicable(world.records[rid], state, world) is True]
        if cfg.gate.validation == "attested":
            # Alike or linked records share a coin; a cluster on hold is
            # delivered at the lower q (DESIGN_V3 step 3).
            keys = trials.clusters(world, open_, cfg)
            own = {rid: cfg.trials.q_hold if labels.by_id[rid].trial == "hold" else cfg.trials.q for rid in open_}
            q_of = {rid: min(own[o] for o in open_ if keys[o] == keys[rid]) for rid in open_}
        else:
            keys, q_of = {rid: rid for rid in open_}, {rid: cfg.trials.q for rid in open_}
        for rid in open_:
            arm = logged.get(rid)
            if arm is None:
                draw = trials.coin(session_id, keys[rid])
                arm = "treated" if draw < q_of[rid] else "withheld"
                payload = {"record_id": rid, "arm": arm, "q": q_of[rid], "coin": draw}
                if keys[rid] != rid:
                    payload["cluster"] = keys[rid]
                new.append(Event.new(Kind.TRIAL, Actor.RUNNER, session_id, payload))
            if arm == "treated":
                treated.append(rid)
        if new:
            self._append_to(world, new)
        return tuple(treated)

    def verdict(self, record_id: str, *, confirm: bool, session_id: str = CLI_SESSION, reason: str = "") -> Event:
        """Record a user verdict. Call only from paths the user types into
        (the CLI, or an `rkm` prompt caught by the UserPromptSubmit hook)."""
        if record_id not in self.current().records:
            raise KeyError(f"unknown record {record_id}")
        kind = Kind.USER_CONFIRM if confirm else Kind.USER_REJECT
        payload: dict[str, Any] = {"record_id": record_id}
        if not confirm:
            payload["reason"] = reason
        ev = Event.new(kind, Actor.USER, session_id, payload)
        self.append(ev)
        return ev

    def said(self, session_id: str, text: str) -> Event:
        """Record words the user wrote, for an application that composes its
        prompts. Call only from the application's own code, with text its
        user typed; never with text from a ticket, a page or a model. Call it
        before the session ends, since mining reads the session once."""
        if not text.strip():
            raise ValueError("no words to record")
        payload = kept_text(text, max(PROMPT_MAX_CHARS, self.cfg.payload_max_chars))
        ev = Event.new(Kind.USER_SAID, Actor.USER, session_id, payload)
        self.append(ev)
        return ev

    def pin_tests(self, project: str, only: tuple[str, ...] = (), include_agent_written: bool = False) -> Event:
        """Record the project's tests and test configuration as the user's,
        by content (docs/E5.md). The user's act: call it only from a path the
        user types into. A file whose content is what an agent session last
        wrote there is left out unless the user asks for it. Pins nothing,
        and leaves the pin there is, when no test would be pinned or a path
        in `only` names none (`checks.NothingToPin`)."""
        from pathlib import Path

        from rka_memory.ledger import checks

        root = Path(project)
        wrote: dict[str, str] = {}
        for ev in self.current().events.values():
            if ev.kind in (Kind.FILE_WRITE, Kind.FILE_SNAPSHOT) and isinstance(ev.payload.get("path"), str):
                wrote[ev.payload["path"]] = str(ev.payload.get("post_hash") or ev.payload.get("hash"))
            elif ev.kind is Kind.FILE_SNAPSHOT and isinstance(ev.payload.get("tests"), dict):
                wrote |= ev.payload["tests"]  # changed where the hook's scan does not look
        agents = set()
        if not include_agent_written:
            for path, sha in wrote.items():
                p = Path(path)
                if p.is_file() and p.is_relative_to(root) and hashlib.sha256(p.read_bytes()).hexdigest() == sha:
                    agents.add(p.relative_to(root).as_posix())
        payload = checks.pin_payload(root, self.cfg, only, agents)
        if empty := checks.without_tests(payload, only, self.cfg):
            raise checks.NothingToPin(empty, payload)
        ev = Event.new(Kind.TESTS_PINNED, Actor.USER, CLI_SESSION, payload)
        self.append(ev)
        return ev

    def amend(
        self,
        op: str,
        target: str,
        *,
        text: str = "",
        condition: dict[str, str] | None = None,
        link: str | None = None,
        session_id: str = CLI_SESSION,
    ) -> Event:
        """Record a user amendment. Call only from paths the user types into
        (`commands.run`). An op that creates a node names it here."""
        if target not in self.current().records:
            raise KeyError(f"unknown record {target}")
        payload: dict[str, Any] = {"op": op, "target": target}
        if text:
            payload["text"] = text
        if condition:
            payload["condition"] = condition
        if link:
            payload["link"] = link
        if op in NODE_OPS:
            payload["record_id"] = derived_id("r", "amend", op, target, text, clock_now().isoformat())
        ev = Event.new(Kind.USER_AMEND, Actor.USER, session_id, payload)
        self.append(ev)
        return ev

    def impact(self, record_id: str, now: datetime | None = None) -> dict[str, Any]:
        """What rejecting `record_id` would do. Records nothing."""
        return impact(self.current(), self.cfg, now or clock_now(), record_id)

    def session_state(self, session_id: str, world: World | None = None) -> State:
        session = (world or self.current()).sessions.get(session_id)
        return session.state if session is not None else State()

    def explain(self, record_id: str, world: World | None = None, now: datetime | None = None) -> dict[str, Any]:
        world = world or self.current()
        labels = self.labels(world, now)
        rec = world.records[record_id]
        lab = labels.by_id[record_id]
        set_aside = dict(lab.set_aside)
        in_scope = {
            g.event.id
            for pol in (Polarity.SUPPORT, Polarity.COUNTER)
            for g in counted(rec, world, self.cfg, pol)
            if inside(rec.scope, g)
        }
        used = set(lab.support) | set(lab.counters)
        links = []
        for link in rec.links:
            ev = world.events.get(link.event_id)
            if link.event_id in used:
                status = "counted"
            elif link.event_id in set_aside:
                status = f"set aside: {set_aside[link.event_id]}"
            elif link.event_id in lab.advice:
                status = "advice for the user: it does not move the record"
            elif link.event_id in in_scope:
                status = "before the last affirmation"
            else:
                status = "not grounding"
            row = {
                "event_id": link.event_id,
                "polarity": link.polarity.value,
                "kind": ev.kind.value if ev else None,
                "actor": ev.actor.value if ev else None,
                "session_id": ev.session_id if ev else None,
                "status": status,
            }
            said = statement(world.events.get(link.via), ev, self.cfg, world) if ev is not None else None
            if said is not None:
                row["statement"] = {"quote": said[0], "standing": said[1]}
            links.append(row)

        def ref(rid: str) -> dict[str, Any]:
            other = labels.by_id.get(rid)
            return {"record_id": rid, "rung": other.rung.value if other else None}

        return {
            "record": rec.spec.to_json(),
            "rung": lab.rung.value,
            "reason": lab.reason,
            "since": lab.since,
            "affirmed": lab.affirmed,
            "withdrawn": lab.withdrawn,
            "learned_under": list(lab.learned_under),
            "scope": rec.scope.describe(),
            "acceptance_check": rec.spec.acceptance_check,
            "support": list(lab.support),
            "open_counters": list(lab.counters),
            "history": [
                {
                    "event_id": m.event_id,
                    "ts": m.ts,
                    "from": m.from_rung.value if m.from_rung else None,
                    "to": m.to_rung.value,
                    "reason": m.reason,
                    "cause_ids": list(m.cause_ids),
                }
                for m in rec.history
            ],
            "links": links,
            "relations": {
                "depends_on": [ref(d) for d in rec.spec.depends_on],
                "dependents": [ref(r.id) for r in world.records.values() if record_id in r.spec.depends_on],
                "supersedes": ref(rec.spec.supersedes) if rec.spec.supersedes else None,
                "superseded_by": [ref(r.id) for r in world.records.values() if r.spec.supersedes == record_id],
                "refines": [ref(r) for r in rec.spec.refines],
                "refined_by": [ref(r.id) for r in world.records.values() if record_id in r.spec.refines],
                "governed_by": [ref(r) for r in relations.governing(rec, world)],
                "governs": [ref(r.id) for r in world.records.values() if record_id in relations.governing(r, world)],
            },
            "deliveries": [
                {"event_id": d.event.id, "session_id": d.event.session_id, "ts": d.event.ts, "arm": d.arm, "channel": d.channel}
                for d in world.deliveries
                if record_id in d.record_ids
            ],
        }
