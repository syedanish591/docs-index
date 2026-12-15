"""The public answer format, and the question normalisation the caches key on."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from docs_index.answer import Answer

Payload = dict[str, Any]

_TRAILING = re.compile(r"[\s?!.,;:]+$")
MAX_QUESTION_CHARS = 300  # the demo is stricter than the library's 1,000
MIN_QUESTION_CHARS = 3
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class QuestionError(ValueError):
    """The question cannot be answered as sent; the message is safe to show."""


def clean_question(raw: str) -> str:
    """Collapse whitespace and check length; raises ``QuestionError``."""
    if _CONTROL.search(raw):
        raise QuestionError("The question contains control characters.")
    question = " ".join(raw.split())
    if len(question) < MIN_QUESTION_CHARS:
        raise QuestionError("Please type a question.")
    if len(question) > MAX_QUESTION_CHARS:
        raise QuestionError(f"Please keep the question under {MAX_QUESTION_CHARS} characters.")
    return question


def normalise_question(question: str) -> str:
    """The form two phrasings of the same question share: lower case, one space, no end marks."""
    return _TRAILING.sub("", " ".join(question.lower().split()))


def question_key(question: str, fingerprint: str) -> str:
    """Cache key: the normalised question and the index it was answered from."""
    digest = hashlib.sha256(f"{fingerprint}\0{normalise_question(question)}".encode())
    return digest.hexdigest()[:32]


def to_payload(answer: Answer) -> Payload:
    """What the browser gets: status, answer, and each citation with its verified quotes."""
    quotes: dict[str, list[str]] = {}
    for item in answer.evidence:
        quotes.setdefault(item.chunk_id, []).append(item.quote)
    return {
        "question": answer.question,
        "status": answer.status if answer.found else "none",
        "found": answer.found,
        "answer": answer.text,
        "missing": answer.missing,
        "reason": answer.reason,
        "citations": [
            {
                "chunk_id": c.chunk_id,
                "file": c.file,
                "location": c.location,
                "quotes": quotes.get(c.chunk_id, []),
            }
            for c in answer.citations
        ],
        "answered_by": answer.provider,
    }


def cacheable(answer: Answer) -> bool:
    """Only replies that came from a real model verdict: not refusals by score, not broken output.

    A score refusal costs no LLM call, so there is nothing to save; broken output may not repeat.
    """
    return answer.provider is not None and answer.reason not in ("invalid_output",)
