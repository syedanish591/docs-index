"""Keyword search support: turn a natural-language question into an FTS5 MATCH expression.

FTS5 treats a bare question as an AND of its words, which finds nothing for a sentence. Here every
term is quoted (so FTS5 syntax characters in a query are inert) and the terms are OR-ed; BM25
ranking then puts chunks that contain more, and rarer, terms first. Quoting a term as a phrase
also makes the query follow whatever tokenizer the index uses: ``"0.162.6"`` is one token when the
tokenizer keeps dots inside tokens and the phrase ``0 162 6`` when it does not.
"""

from __future__ import annotations

import re

# Words that carry no topic. Dropping them keeps a long question from matching on "the" and "how".
STOPWORDS = frozenset(
    (
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "did",
        "for",
        "from",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "so",
        "that",
        "the",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
        "my",
        "our",
        "me",
        "should",
        "would",
        "could",
        "there",
        "their",
        "them",
        "they",
        "these",
        "those",
        "than",
        "then",
        "into",
        "about",
    )
)

# A term is word characters, optionally joined by dots or hyphens: 0.162.6, max_part_size, sub-app.
_TERM = re.compile(r"\w+(?:[.\-]\w+)*")
MAX_TERMS = 32


def query_terms(text: str) -> list[str]:
    """The distinct, lower-cased search terms of ``text`` in order, without stopwords."""
    seen: dict[str, None] = {}
    for match in _TERM.finditer(text.lower()):
        term = match.group(0)
        if term not in STOPWORDS:
            seen.setdefault(term)
    return list(seen)[:MAX_TERMS]


def match_expression(text: str) -> str | None:
    """An FTS5 MATCH expression for ``text``, or None when nothing searchable is left."""
    terms = query_terms(text)
    if not terms:
        return None
    return " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
