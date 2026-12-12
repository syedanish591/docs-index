"""Stub search functions used to test eval.run (loaded via --search tests.stub_search:name)."""

from __future__ import annotations

from pathlib import Path

from eval.questions import Question, load_questions
from eval.run_types import Hit, SearchResult

_QUESTIONS = {
    q.question: q
    for q in load_questions(Path(__file__).resolve().parent.parent / "eval" / "questions.jsonl")
}


def _oracle_hits(question: Question) -> list[Hit]:
    return [
        Hit(file=file, location=location, score=1.0)
        for file, location in zip(question.expected_files, question.expected_location, strict=True)
    ]


def oracle(query: str, k: int) -> SearchResult:
    """Perfect retrieval with valid citations; abstains on unanswerable questions."""
    question = _QUESTIONS[query]
    if not question.answerable:
        return SearchResult(abstained=True)
    return SearchResult(hits=_oracle_hits(question)[:k])


def nothing(query: str, k: int) -> SearchResult:
    return SearchResult()
