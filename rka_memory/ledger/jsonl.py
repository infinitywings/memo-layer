"""Local append-only spool. Hooks write here so a tool call never waits on the
network; `rka-memory sync` copies it into RKA Core, the durable store."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import time
from contextlib import contextmanager, suppress
from itertools import islice
from pathlib import Path
from typing import IO, Any, Iterable, Iterator

from rka_memory.domain import Event, parse_ts


def open_private(path: Path, mode: str = "a") -> IO[Any]:
    """Open a file of the log directory for writing; a new one is readable by its owner only."""
    return open(path, mode, encoding="utf-8", errors="replace", opener=lambda p, flags: os.open(p, flags, 0o600))


def private_dir(path: Path) -> None:
    """Create the log directory for its owner only, and close one that is
    already in use to everyone else: prompts, commands and what they printed
    are in it as they were. A directory with no log in it yet may be
    something else, and one that others own is theirs to set."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with suppress(OSError):
        found = path.stat()
        if stat.S_IMODE(found.st_mode) & 0o077 and found.st_uid == os.geteuid() and (path / "ledger.jsonl").exists():
            path.chmod(0o700)


def _event(line: bytes) -> Event:
    """The event of one line; raises one of UNREADABLE when it holds none."""
    ev = Event.from_json(json.loads(line.decode("utf-8")))
    if not (isinstance(ev.id, str) and isinstance(ev.session_id, str) and isinstance(ev.ts, str) and isinstance(ev.payload, dict)):
        raise ValueError("an event field has the wrong type")
    if parse_ts(ev.ts).tzinfo is None:
        raise ValueError("the event's time has no zone")
    return ev


# Not UTF-8, not JSON, not an object, or an object without an event's fields.
UNREADABLE = (ValueError, KeyError, TypeError, AttributeError, RecursionError)


class Follower:
    """The log as one process reads it more than once: `more` gives the events
    that were not there the last time, so that nothing is parsed twice."""

    def __init__(self, ledger: JsonlLedger) -> None:
        self.ledger = ledger
        # The log as it was last read.
        self.data = b""

    def more(self) -> tuple[bool, list[Event]]:
        """(whether these are all the events of the log, those to add if not).
        They are all when it no longer begins with the bytes already read, or
        when those ended inside a line that may since have been finished."""
        before, self.data = self.data, b""
        with suppress(FileNotFoundError):
            self.data = self.ledger.path.read_bytes()
        grown = before.endswith(b"\n") and self.data.startswith(before)
        if not grown:
            self.ledger.skipped = 0
        return not grown, list(self.ledger.events_in(self.data[len(before) if grown else 0 :].split(b"\n")))


class JsonlLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        # Lines the last read could not use.
        self.skipped = 0
        private_dir(self.path.parent)

    def append(self, events: Iterable[Event]) -> list[Event]:
        events = list(events)
        if not events:
            return []
        lines = "".join(json.dumps(e.to_json(), ensure_ascii=False) + "\n" for e in events)
        with open_private(self.path, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                size = os.fstat(fh.fileno()).st_size
                if size and os.pread(fh.fileno(), 1, size - 1) != b"\n":
                    # A full disk or a crash cut the last line short. On its
                    # own line it costs one event, not this one too.
                    lines = "\n" + lines
                fh.write(lines)
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
        return events

    def read(self) -> list[Event]:
        return list(self.iter_from(0))

    def iter_from(self, line_no: int) -> Iterator[Event]:
        """Events from `line_no` on. A line that holds no event is skipped and
        counted: a host and a container appending at once (file locks may not
        cross the Docker VM) can interleave one line, a full disk can cut one
        inside a character, and one torn event must not make the whole ledger
        unreadable."""
        self.skipped = 0
        if not self.path.exists():
            return
        with open(self.path, "rb") as fh:
            yield from self.events_in(islice(fh, line_no, None))

    def events_in(self, lines: Iterable[bytes]) -> Iterator[Event]:
        for line in lines:
            if not line.strip():
                continue
            try:
                ev = _event(line)
            except UNREADABLE:
                self.skipped += 1
                continue
            yield ev

    def events_with(self, *texts: str) -> list[Event]:
        """The events whose line holds one of `texts`, found without parsing
        another: a long log takes longer to parse than some hooks may."""
        wanted = [text.encode() for text in texts]
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return []
        wanted = [text for text in wanted if text in data]
        return list(self.events_in(line for line in data.split(b"\n") if any(text in line for text in wanted))) if wanted else []

    def follow(self) -> Follower:
        return Follower(self)

    def line_count(self) -> int:
        if not self.path.exists():
            return 0
        with open(self.path, "rb") as fh:
            return sum(1 for _ in fh)

    @contextmanager
    def exclusive(self, name: str = "gate", needed: bool = True, limit: float | None = None) -> Iterator[None]:
        """Serialize read-evaluate-append cycles across hook processes. A lock
        that is not `needed` is passed over when its file does not open, as
        one made by the root user of a container that shares the log. With a
        `limit` it raises TimeoutError once it has waited that many seconds."""
        try:
            fh = open_private(self.path.parent / f"{name}.lock", "w")
        except OSError:
            if needed:
                raise
            fh = None
        if fh is None:
            yield
            return
        with fh:
            end = None if limit is None else time.monotonic() + limit
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX if end is None else fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise TimeoutError(f"{name}.lock is held by another process") from None
                    time.sleep(0.02)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
