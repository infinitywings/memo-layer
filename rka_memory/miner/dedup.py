"""Duplicate detection: a candidate that restates an existing record merges into it.

Only a candidate in the miner's words merges by likeness. A rule in the
user's own words merges into the record of the same words alone
(`miner._Planner.said_before`)."""

from __future__ import annotations

import re
from collections.abc import Sequence

from rka_memory.domain import Polarity, RecordKind, State, collapse, negated, standing_phrase, testimony
from rka_memory.kernel import trials
from rka_memory.world import RecordState, World

_TOKEN = re.compile(r"[a-z0-9]+")
_WORD = re.compile(r"\w+")


def tokens(text: str) -> frozenset[str]:
    return frozenset(_TOKEN.findall(text.lower()))


def similarity(a: str, b: str) -> float:
    """Likeness by ASCII words alone, which `kernel.influence.Reach` groups
    paraphrases by. Two Chinese texts that share one English word score 1.0
    here, which in the kernel only makes evidence count as not independent.
    `find_duplicate` compares by `trials.similarity`, which reads CJK text."""
    return likeness(tokens(a), tokens(b))


def likeness(ta: frozenset[str], tb: frozenset[str]) -> float:
    shared = len(ta & tb)
    return shared / (len(ta) + len(tb) - shared) if ta and tb else 0.0


def find_duplicate(
    content: str, kind: RecordKind, world: World, state: State, threshold: float, file_claim: bool = False
) -> RecordState | None:
    """The most similar same-kind record whose scope covers `state`, at any
    rung, and a file claim exactly when `file_claim` (docs/E2C.md, R3). A text
    with a negation and one without are never the same, however alike.

    Retired (L4) records are included on purpose: merging refuted content into
    its retired record is what keeps it from re-entering the ladder at L1.
    """
    best: tuple[float, int, RecordState] | None = None
    for rec in world.records.values():
        if rec.spec.observed is not None or rec.spec.kind is not kind or (rec.spec.claimed_by is not None) != file_claim or not rec.scope.covers(state):
            continue
        score = trials.similarity(content, rec.spec.content)
        if score < threshold or negated(content) != negated(rec.spec.content):
            continue
        key = (score, -world.position[rec.proposed.id], rec)
        if best is None or key[:2] > best[:2]:
            best = key
    return best[2] if best else None


def overlap(text: str, a: str, b: str) -> bool:
    """`a` and `b` were cut from `text` where they share words."""
    whole = collapse(text)
    i, j = whole.find(collapse(a)), whole.find(collapse(b))
    return i >= 0 and j >= 0 and i < j + len(collapse(b)) and j < i + len(collapse(a))


def adds_nothing(new: str, old: str, phrases: Sequence[str]) -> bool:
    """`new` holds no word of a rule that `old` lacks, standing phrases such as
    "from now on" aside. A cut that holds a "never" the other left out does."""
    def bare(text: str) -> str:
        for p in phrases:
            text = text if negated(p) else standing_phrase(p).sub(" ", text)
        return " ".join(_WORD.findall(text.casefold()))

    return negated(new) == negated(old) and f" {bare(new)} " in f" {bare(old)} "


def in_users_words(rec: RecordState, world: World) -> bool:
    """The rule extractor wrote the record from a user message: the link made
    with it quotes the user, and the quote is the record's text. Holds for a
    rule the kernel does not confirm too, unlike `views.stated`."""
    if not rec.links or rec.spec.awaits_user or rec.links[0].polarity is not Polarity.SUPPORT:
        return False
    first = rec.links[0]
    ev, said = world.events.get(first.event_id), world.events[first.via].payload.get("statement")
    return ev is not None and testimony(ev) and isinstance(said, dict) and collapse(said.get("quote") or "") == collapse(rec.spec.content)
