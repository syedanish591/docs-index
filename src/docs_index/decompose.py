"""Split a multi-part question ("Which version added X, and how do I use it?") into its parts.

Retrieval for a question that asks about two things at once tends to find only one of them, because
the question's vector and keywords are a blend. Searching each part on its own and interleaving the
results gives every part a place near the top. The rules are deliberately narrow: a question is
split only where an "and" (or a second question mark) is followed by a new question phrase, so an
ordinary "A and B" noun phrase is never cut. Anything else stays one part and takes the unchanged
single-question path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from docs_index.keyword import query_terms

MAX_PARTS = 3
MIN_PART_TERMS = 2  # a part with fewer searchable words ("from which version") is not a question

_WH = (
    r"(?:what|which|who|whom|whose|where|when|why|how|can|could|do|does|did|is|are|was|were|"
    r"should|would|will|may)"
)
# "..., and how do I ..." / "... and what's the ..." / "..., and from which version?"
_AND_QUESTION = re.compile(
    rf"\s*,?\s+(?:and|but|then)\s+(?:(?:from|since|in|at|with|for|on|by|to)\s+)?(?={_WH}\b)",
    re.IGNORECASE,
)
_SECOND_SENTENCE = re.compile(r"\?\s+(?=[A-Z])")


# "Which version added ...", "since which release ...", "from which version?": the answer is
# probably an entry in a changelog, which a topical search ranks below the pages about the topic.
_VERSION_INTENT = re.compile(
    r"\b(?:which|what)\s+(?:\w+\s+)?(?:version|release)\b|\bwhen\s+was\b.*\b(?:added|introduced)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Plan:
    """How to search a question: ``parts`` each on their own, plus changelog-only queries."""

    parts: tuple[str, ...]
    changelog_queries: tuple[str, ...] = ()

    @property
    def multi_part(self) -> bool:
        return len(self.parts) > 1 or bool(self.changelog_queries)


def plan_question(text: str) -> Plan:
    """Split ``text`` where it asks two things; a single question gives ``Plan((text,))``."""
    cleaned = " ".join(text.split())
    sentences = _SECOND_SENTENCE.split(cleaned)
    sentences = [p if p.endswith("?") else p + "?" for p in sentences[:-1]] + sentences[-1:]
    pieces = [piece for sentence in sentences for piece in _split_on_and(sentence)]
    single = Plan((cleaned,))
    if len(pieces) < 2 or len(pieces) > MAX_PARTS:
        return single
    parts = [p for p in pieces if len(query_terms(p)) >= MIN_PART_TERMS]
    changelog: list[str] = []
    for piece in pieces:
        if _VERSION_INTENT.search(piece):
            query = piece if len(query_terms(piece)) >= MIN_PART_TERMS else cleaned
            if query not in changelog:
                changelog.append(query)
    if not parts or (len(parts) == 1 and not changelog):
        return single
    return Plan(tuple(parts), tuple(changelog))


def split_question(text: str) -> list[str]:
    """The parts of ``text`` in order, or ``[text]`` when it is a single question."""
    return list(plan_question(text).parts)


def _split_on_and(part: str) -> list[str]:
    pieces: list[str] = []
    start = 0
    for match in _AND_QUESTION.finditer(part):
        pieces.append(part[start : match.start()].strip())
        start = match.end()
    pieces.append(part[start:].strip())
    # Every piece after a cut keeps the closing "?" of the sentence; the earlier ones get one.
    return [p if p.endswith("?") else p + "?" for p in pieces if p]
