"""Key-fact coverage by normalised matching. No LLM judge: the same answer always scores the same.

A fact counts as covered when either

* its letters and digits, with everything else removed, appear in the answer's (so ``1 MiB``
  matches ``1MiB`` and ``max_concurrency`` matches ``max concurrency``), or
* every content word of the fact appears in the answer (all of them for short facts, at least
  three quarters for longer ones), after lower-casing, dropping stop words and trimming a plural
  ``s``. Dotted numbers such as ``0.162.6`` stay whole and letters split from digits
  (``1MiB`` is ``1`` and ``mib``).

This is deliberately forgiving about wording and strict about the specific names, numbers and
flags that make an answer right. It cannot tell a fact that is present from one that is
contradicted ("the default is not 1 MiB"), so coverage is a floor for correct answers, not proof.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_TOKEN = re.compile(r"\d+(?:\.\d+)+|\d+|[a-z]+")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
# Negations ("not", "no") are kept as content words on purpose.
STOP_WORDS = frozenset(
    {
        *("a", "an", "the", "of", "to", "is", "are", "was", "were", "be", "been", "in", "on"),
        *("at", "for", "from", "by", "with", "as", "and", "or", "it", "its", "this", "that"),
        *("these", "those", "their", "there", "then", "than", "so", "if", "can", "will"),
        *("should", "would", "may", "must", "do", "does", "all", "you", "your", "we", "our"),
        *("they", "them", "has", "have", "had", "into", "out", "up"),
    }
)
LONG_FACT_WORDS = 4  # facts with at least this many content words may miss a quarter of them
LONG_FACT_RECALL = 0.75


def content_words(text: str) -> list[str]:
    words: list[str] = []
    for token in _TOKEN.findall(text.lower()):
        if token in STOP_WORDS:
            continue
        words.append(
            token[:-1]
            if len(token) > 3 and token.endswith("s") and not token.endswith("ss")
            else token
        )
    return words


def squash(text: str) -> str:
    return _NON_ALNUM.sub("", text.lower())


def fact_covered(fact: str, answer: str) -> bool:
    squashed = squash(fact)
    if squashed and squashed in squash(answer):
        return True
    wanted = content_words(fact)
    if not wanted:
        return False
    have = set(content_words(answer))
    found = sum(word in have for word in wanted)
    needed = len(wanted) if len(wanted) < LONG_FACT_WORDS else LONG_FACT_RECALL * len(wanted)
    return found >= needed


def coverage(facts: Sequence[str], answer: str) -> float:
    """Fraction of ``facts`` covered by ``answer``; 1.0 when there are no facts to cover."""
    if not facts:
        return 1.0
    return sum(fact_covered(fact, answer) for fact in facts) / len(facts)
