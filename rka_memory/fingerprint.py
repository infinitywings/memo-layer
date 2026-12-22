"""What a private file said, kept as marks that words can be checked against
but not read back from.

Taint (docs/DESIGN_V3.md 3.2) needs to know whether words the user typed were
in a file the agent's command had written. For most files the content store
keeps a copy. A `.env` file or one that git ignores must not be copied, and
forgetting it would let the agent's words pass as the user's, so the store
keeps a mark for each word and each pair of neighbouring words in it.

The check errs one way only. Words that were in the file are always found; a
quote made of words and pairs that the file holds in other places is found
too, and then costs the user a typed confirm.
"""

from __future__ import annotations

import hashlib
import re

from rka_memory.domain import collapse

MARK_BYTES = 4
# Runs of ASCII letters and digits are words; any other character, such as a Chinese one, is a word of its own.
_WORD = re.compile(r"[a-z0-9_]+|[^\sa-z0-9_]")


def _words(text: str) -> list[str]:
    # Every number reads as 0, so a log whose times and counts change keeps the same marks.
    return _WORD.findall(re.sub(r"[0-9]+", "0", collapse(text).lower()))


def _marks(words: list[str]) -> set[bytes]:
    runs = {*words, *(f"{a} {b}" for a, b in zip(words, words[1:]))}
    return {hashlib.sha256(run.encode("utf-8", errors="replace")).digest()[:MARK_BYTES] for run in runs}


def of(text: str) -> bytes:
    return b"".join(sorted(_marks(_words(text))))


def read(data: bytes) -> frozenset[bytes]:
    return frozenset(data[i : i + MARK_BYTES] for i in range(0, len(data), MARK_BYTES))


def may_hold(marks: frozenset[bytes], quote: str) -> bool:
    """False only when the marked text did not hold `quote`. The first and the
    last word may be parts of longer ones there, so only those between them
    are looked up; a quote with none between them may always be in it."""
    inner = _words(quote)[1:-1]
    return not inner or _marks(inner) <= marks
