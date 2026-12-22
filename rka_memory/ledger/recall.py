"""The answers about taint, carried from one hook process to the next.

To answer that words are not taint, all the agent wrote before them must be
read (`kernel/taint.py`), and a label asks that for every rule the user
stated. A hook lives for a fraction of a second, so without this file each
one that labels the log would read the log's whole content store again.

`taint-cache.json` in the log's directory holds answers and never words. It
may be deleted at any time, and nothing depends on it but time. Its answers
are taken only while all they rest on is as it was:

- the log still begins with the very bytes they were worked out from, which a
  line edited, removed, cut short or put in anywhere among them changes. What
  was added after those bytes does not matter: taint looks only backward;
- every file of the content store those bytes name is the same file, or is
  still missing (an answer given while one that is there did not open, as
  when a process has too many files open, is never kept);
- no session that had not started by then has started since, because an event
  counts in the project its session says it runs in;
- the code that worked them out is this code.

Anything else, and the file is passed over and written anew.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
import sys
import tempfile
from itertools import islice
from pathlib import Path

from rka_memory import domain, fingerprint, world as world_module
from rka_memory.kernel import taint
from rka_memory.ledger import jsonl
from rka_memory.ledger.jsonl import Follower
from rka_memory.world import World

NAME = "taint-cache.json"
STORED = (*taint.STORED_TEXT, *taint.MARKS)
# The modules an answer rests on, beside this one.
DECIDING = (domain, fingerprint, world_module, taint, jsonl)


def _code() -> str | None:
    """The code an answer rests on, or None when it cannot be read, and then no
    answer is kept or taken. Python is part of it: what it calls a lower-case
    letter changes between versions."""
    digest = hashlib.sha256(sys.version.encode())
    try:
        for file in (__file__, *(str(module.__file__) for module in DECIDING)):
            digest.update(Path(file).read_bytes())
    except OSError:
        return None
    return digest.hexdigest()


# Read as the modules are loaded. An MCP server or a miner can outlive an
# update of rka-memory, and then the files on disk are not the code it runs.
CODE = _code()


def _store(world: World, blobs: Path, start: int = 0) -> list[str]:
    """For each event from the `start`th on, the files of the content store it
    names, by what the file system says of each. Writing to a file, or putting
    another in its place, changes its ctime, which a program cannot set back."""
    out = []
    try:
        folder = os.open(blobs, os.O_RDONLY)
    except OSError:
        folder = -1  # no content store: no file is found below
    try:
        for ev in islice(world.events.values(), start, None):
            found = []
            for digest in taint.named(ev, STORED) if ev.kind in taint.AGENT_CONTENT else ():
                try:
                    st = os.stat(digest, dir_fd=folder)
                    found.append(f"{st.st_ino}.{st.st_size}.{st.st_ctime_ns}")
                except (OSError, ValueError):
                    found.append("none")
            out.append(" ".join(found))
    finally:
        if folder >= 0:
            os.close(folder)
    return out


def _digest(store: list[str]) -> str:
    return hashlib.sha256("\n".join(store).encode()).hexdigest()


class Recall:
    """`taint.Recall` for the log a `Follower` reads: `load` when the first
    answer is needed, `save` when the labels are done."""

    def __init__(self, log: Follower) -> None:
        self.log = log
        self.dir = log.ledger.path.parent
        # The content store as it was before any of it was read here.
        self.store: list[str] = []

    def look(self, world: World) -> None:
        self.store += _store(world, self.dir / "blobs", len(self.store))

    def load(self, world: World) -> dict[str, bool]:
        self.look(world)
        if CODE is None:
            return {}
        try:
            with open(self.dir / NAME, "rb") as fh:
                st = os.fstat(fh.fileno())
                if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077:
                    return {}  # another user may have written it
                kept = json.loads(fh.read())
            size, revision, answers = kept["bytes"], kept["events"], kept["answers"]
            waited = [world.sessions.get(s) for s in kept["unplaced"]]
            holds = (
                kept["code"] == CODE
                and hashlib.sha256(memoryview(self.log.data)[:size]).hexdigest() == kept["log"]
                and _digest(self.store[:revision]) == kept["store"]
                and all(s is not None and s.started is None for s in waited)
            )
            return {key: tainted for key, tainted in answers.items() if isinstance(tainted, bool)} if holds else {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return {}

    def save(self, world: World) -> None:
        """Keep the answers of `world`, if a search of the log gave new ones.
        Best effort: a full disk costs the next hook time, and must not cost
        this one its work."""
        held = taint.answers(world, self.dir / "blobs")
        if not held.searched or held.unread or CODE is None or not self.log.data.endswith(b"\n"):
            return
        held.searched = False
        self.look(world)
        if _store(world, self.dir / "blobs") != self.store:
            return  # a file came, went or changed during the search
        with contextlib.suppress(OSError):
            kept = {
                "code": CODE,
                "bytes": len(self.log.data),
                "events": world.revision,
                "log": hashlib.sha256(self.log.data).hexdigest(),
                "store": _digest(self.store),
                "unplaced": sorted(held.unplaced),
                "answers": held.all(),
            }
            fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".tmp-")  # its owner's alone
            try:
                with os.fdopen(fd, "w") as fh:
                    json.dump(kept, fh)
                os.replace(tmp, self.dir / NAME)
            except OSError:
                os.unlink(tmp)
                raise
