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

A quote may start or stop inside a word of the file, so its outer words are
matched by their last and first `EDGE` letters next to their neighbour. Marks
for more letters would find less by mistake and give a key away: whoever reads
the store could guess it letter by letter.
"""

from __future__ import annotations

import hashlib
import re

from rka_memory.domain import collapse

MARK_BYTES = 4
EDGE = 3
# Runs of ASCII letters and digits are words; any other character, such as a Chinese one, is a word of its own.
_WORD = re.compile(r"[a-z0-9_]+|[^\sa-z0-9_]")
_LETTERS = re.compile(r"[a-z0-9_]")


def _words(text: str) -> list[str]:
    # Every number reads as 0, so a log whose times and counts change keeps the same marks.
    return _WORD.findall(re.sub(r"[0-9]+", "0", collapse(text).lower()))


def _edge(a: str, b: str) -> str:
    """Where two neighbours meet: the end of one and the beginning of the next."""
    return f"{a[-EDGE:]}\n{b[:EDGE]}"


def _marks(runs: set[str]) -> set[bytes]:
    return {hashlib.sha256(run.encode("utf-8", errors="replace")).digest()[:MARK_BYTES] for run in runs}


def of(text: str) -> bytes:
    words = _words(text)
    pairs = set(zip(words, words[1:]))
    return b"".join(sorted(_marks({*words, *(f"{a} {b}" for a, b in pairs), *(_edge(a, b) for a, b in pairs)})))


def read(data: bytes) -> frozenset[bytes]:
    return frozenset(data[i : i + MARK_BYTES] for i in range(0, len(data), MARK_BYTES))


def may_hold(marks: frozenset[bytes], quote: str) -> bool:
    """False only when the marked text did not hold `quote`. The first and the
    last word, if made of letters, may be parts of longer ones there: they are
    looked up by the edge they share with their neighbour, when it is long
    enough to tell. A quote of one such word may always be in it."""
    words = _words(quote)
    whole = [0 < i < len(words) - 1 or not _LETTERS.match(w) for i, w in enumerate(words)]
    told = [sure or len(w) >= EDGE for sure, w in zip(whole, words)]
    needed = {w for sure, w in zip(whole, words) if sure}
    for i, (a, b) in enumerate(zip(words, words[1:])):
        if whole[i] and whole[i + 1]:
            needed.add(f"{a} {b}")
        elif told[i] and told[i + 1]:
            needed.add(_edge(a, b))
    return _marks(needed) <= marks
