"""Whether words a user typed had reached them from the agent (DESIGN_V3 3.2),
and whether words the user's check printed had been written by the agent
(`wrote`, docs/DESIGN_V4.md D10).

To say that words are not taint, everything the agent put in front of the
user before them has to be read: its calls, outputs, replies and files, in
the log and in the content store. No other question a label asks costs as
much. So all the quotes in the log are looked for in one pass over it, and
the answers are kept: an answer rests only on the log up to the message, on
the files that part of the log names, and on where its sessions ran, and
none of that changes when the log grows. `ledger/recall.py` carries the
answers from one process to the next, and throws them away when any of it
did change.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from rka_memory import fingerprint
from rka_memory.domain import Event, Integrity, Kind, collapse, integrity, testimony
from rka_memory.world import World

# What the agent's actions put in the log. The memory system's own events
# (proposals, links, deliveries) quote records by design and are not here.
AGENT_CONTENT = frozenset({
    Kind.TOOL_CALL, Kind.TOOL_RESULT, Kind.FILE_WRITE, Kind.EXIT_CODE, Kind.TEST_RESULT, Kind.ASSISTANT_MSG, Kind.FILE_SNAPSHOT,
})
# Payload fields naming text kept whole in the content store: a written
# file, a file a shell command changed, a clipped tool input, output or reply.
STORED_TEXT = ("post_hash", "hash", "full_hash")
# The field naming the marks of a file whose content may not be copied.
MARKS = ("marks",)


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    return []


def _read(blobs: Path, digest: str, unread: list[str]) -> bytes | None:
    """A file of the content store, or None without one. `unread` gets the
    name of one that is there and could not be read."""
    path = os.path.join(blobs, digest)
    try:
        with open(path, "rb", buffering=0) as fh:
            return fh.read()
    except (OSError, ValueError):
        if os.path.isfile(path):
            unread.append(digest)
        return None


def named(ev: Event, fields: tuple[str, ...]) -> list[str]:
    """The files of the content store that these fields of the event name."""
    return [digest for name in fields if (digest := ev.payload.get(name)) and isinstance(digest, str)]


def _text(ev: Event, blobs: Path | None, unread: list[str]) -> str:
    """Every string of the event and every text it keeps in the content
    store, by the hashes the log names. Content-addressed, so a label stays a
    function of the log and the store it points to."""
    out = _strings(ev.payload)
    if blobs is not None:
        kept = [_read(blobs, digest, unread) for digest in named(ev, STORED_TEXT)]
        out += [data.decode("utf-8", errors="replace") for data in kept if data is not None]
    return " ".join(out)


def _marks(ev: Event, blobs: Path | None, unread: list[str]) -> frozenset[bytes] | None:
    """The marks of a file whose content may not be copied, or None when the
    event names none that can be read."""
    digests = named(ev, MARKS)
    data = _read(blobs, digests[0], unread) if blobs is not None and digests else None
    return None if data is None else fingerprint.read(data)


def _project(world: World, ev: Event) -> str | None:
    session = world.sessions.get(ev.session_id)
    project = session.state.project if session is not None else None
    # A log edited by hand can hold anything there, and one odd start must not stop every label.
    return project if project is None or isinstance(project, str) else repr(project)


class Recall(Protocol):
    """Where the answers of earlier processes are (`ledger/recall.py`)."""

    def load(self, world: World) -> dict[str, bool]:
        """Those that hold for `world`, by `key_of`."""

    def look(self, world: World) -> None:
        """The content store is about to be read."""


@dataclass
class Answers:
    """What is known of taint in one projection."""

    blobs: Path | None = None
    # (collapsed quote in lower case, id of the message quoted) -> taint.
    found: dict[tuple[str, str], bool] = field(default_factory=dict)
    # Sessions with events and no start yet. Where they run, and so what their
    # events taint, is known only once they start.
    unplaced: frozenset[str] = frozenset()
    recall: Recall | None = None
    # What it gave; None until the first question.
    recalled: dict[str, bool] | None = None
    # The log was searched here, so there is something new to keep.
    searched: bool = False
    # Files of the content store that are there and could not be read: what was
    # answered without them holds for this process alone.
    unread: list[str] = field(default_factory=list)

    def all(self) -> dict[str, bool]:
        return (self.recalled or {}) | {key_of(*key): tainted for key, tainted in self.found.items()}


def key_of(words: str, message_id: str) -> str:
    """How an answer is named outside this process: it does not show the words."""
    return hashlib.sha256(f"{words}\x1f{message_id}".encode(errors="replace")).hexdigest()[:32]


def unplaced(world: World) -> frozenset[str]:
    return frozenset(s.id for s in world.sessions.values() if s.started is None and s.events)


def answers(world: World, blobs: Path | None) -> Answers:
    """The answers known for the log as `world` holds it. They outlive the
    events added to it, but not the start of a session that had none."""
    held: Answers | None = world.__dict__.get("_taint")
    if held is None or held.blobs != blobs or any(world.sessions[s].started is not None for s in held.unplaced):
        held = world.__dict__["_taint"] = Answers(blobs, recall=held.recall if held is not None and held.blobs == blobs else None)
    return held


def taint(world: World, quote: str, before: Event, blobs: Path | None = None) -> bool:
    """The quoted words reached the user from the agent (DESIGN_V3 3.2): they
    occur, before `before` and in the same project, in what the agent's
    actions put in the log or the content store, including its replies and
    the files its commands changed. Fail-closed: an earlier agent event whose
    content could not be kept makes every later quote in its project taint,
    or every later quote at all when its project is unknown, which the hooks
    never leave it (a session's project falls back to its directory). The
    user's typed confirm still validates there."""
    return _answer(world, quote, before, blobs, "")


def wrote(world: World, quote: str, before: Event, blobs: Path | None = None) -> bool:
    """The agent had typed these words into a file, an edit or a command,
    before `before` and in the same project. A check that runs the agent's code
    can print them back. What it only said does not count, since no check
    prints a reply, and neither does what a tool gave it or what it searched
    for. A call that was not kept, or cannot be read, is passed over: unlike
    `taint`, this asks what the agent is known to have written."""
    return _answer(world, quote, before, blobs, WROTE)


# Before the words, in the name of an answer about `wrote`.
WROTE = "\x1d"
# Tools whose input goes into no file of the project.
NOT_WRITING = frozenset({
    "read", "glob", "grep", "ls", "notebookread", "webfetch", "websearch", "todowrite", "decide", "task", "agent", "askuserquestion", "exitplanmode", "skill",
})
_BREAKS, _LITERAL = re.compile(r"\\[nrt]"), str.maketrans("", "", "\"'`\\+")


def _plain(text: str, about: str) -> str:
    """As words are compared. What the agent typed may be a string of its code: escaped, or in several pieces side by side."""
    return collapse(_BREAKS.sub(" ", text).translate(_LITERAL) if about else text).lower()


def _answer(world: World, quote: str, before: Event, blobs: Path | None, about: str) -> bool:
    words = _plain(quote, about)
    if not words:
        return False
    held, key = answers(world, blobs), (about + words, before.id)
    if key not in held.found:
        if held.recalled is None:
            held.recalled, held.unplaced = held.recall.load(world) if held.recall is not None else {}, unplaced(world)
        known = held.recalled.get(key_of(*key))
        if known is not None:
            held.found[key] = known
        else:
            if held.recall is not None:
                held.recall.look(world)
            alike = ((k, ev) for k, ev in _quoted(world, about) if (about + k[0], k[1]) not in held.found and key_of(about + k[0], k[1]) not in held.recalled)
            asked = {(words, before.id): before} | dict(alike)
            found = _search(world, asked, blobs, held.unread, about)
            held.found |= {(about + w, at): answer for (w, at), answer in found.items()}
            held.unplaced, held.searched = unplaced(world), True
    return held.found[key]


def _quoted(world: World, about: str) -> Iterable[tuple[tuple[str, str], Event]]:
    """Every quote of the user's words, or of what the user's check printed,
    that a link of the log makes: what the labels are about to ask."""
    for rec in world.records.values():
        for link in rec.links:
            made_by = world.events.get(link.via)
            said = made_by.payload.get("statement") if made_by is not None else None
            quote = said.get("quote") if isinstance(said, dict) else None
            if not isinstance(quote, str) or not (words := _plain(quote, about)):
                continue
            ev = world.events.get(link.event_id)
            if ev is not None and (integrity(ev) is Integrity.CHECK if about else testimony(ev)):
                yield (words, ev.id), ev


def _inner_word(words: str) -> str | None:
    """The longest word of a quote with another on either side. A text that
    holds the quote has it as a whole word; the outer two may be parts of
    longer ones there."""
    return max(words.split(" ")[1:-1], key=len, default=None)


def _search(
    world: World, asked: dict[tuple[str, str], Event], blobs: Path | None, unread: list[str], about: str
) -> dict[tuple[str, str], bool]:
    """Taint for each quote, or whether the agent wrote it, in one pass over
    what the agent did: a text is read once, and held only against the quotes
    that share a word with it. Content nobody can know is taint, and is not
    known to have been written."""
    shown = []  # (position, project, event) of what may hold the agent's words
    unknown: dict[str | None, int] = {}  # project -> the first event whose content nobody can know
    marked = []  # (position, project, marks)
    for ev in world.events.values():
        if ev.kind not in AGENT_CONTENT or integrity(ev) is not Integrity.AGENT:
            continue
        if about and (ev.kind is not Kind.TOOL_CALL or str(ev.payload.get("tool")).lower() in NOT_WRITING):
            continue
        at, project = world.position[ev.id], _project(world, ev)
        marks = _marks(ev, blobs, unread)
        if not about and (ev.payload.get("unstored") or (marks is None and MARKS[0] in ev.payload)):
            unknown.setdefault(project, at)
        if marks is not None:
            marked.append((at, project, marks))
        shown.append((at, project, ev))

    out = {}
    where: dict[str, list[tuple[int, str | None, tuple[str, str]]]] = {}  # quote -> the messages that hold it, not yet known to be taint
    until: dict[str | None, int] = {}  # project -> the last position a quote of it asks about
    for key, before in asked.items():
        at, here = world.position[before.id], _project(world, before)
        firsts = unknown.values() if here is None else [unknown[p] for p in (here, None) if p in unknown]
        out[key] = any(first < at for first in firsts)
        if not out[key]:
            where.setdefault(key[0], []).append((at, here, key))
            until[here] = max(until.get(here, -1), at)

    def found(words: str, at: int, project: str | None) -> None:
        for message_at, here, key in where[words]:
            if at < message_at and (project is None or here is None or project == here):
                out[key] = True

    for at, project, marks in marked:
        for words in where:
            if fingerprint.may_hold(marks, words):
                found(words, at, project)

    by_word: dict[str, list[str]] = {}
    short = []
    for words in where:
        inner = _inner_word(words)
        short.append(words) if inner is None else by_word.setdefault(inner, []).append(words)
    telling = frozenset(by_word)
    anywhere, everywhere = until.get(None, -1), max(until.values(), default=-1)
    for at, project, ev in shown:
        if at >= (everywhere if project is None else max(until.get(project, -1), anywhere)):
            continue
        parts = _plain(_text(ev, blobs, unread), about).split(" ")
        close = [words for word in telling.intersection(parts) for words in by_word[word]]
        if close or short:
            text = " ".join(parts)
            for words in (*close, *short):
                if words in text:
                    found(words, at, project)
    return out
