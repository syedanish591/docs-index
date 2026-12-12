"""Verify eval/questions.jsonl against the corpus.

Every answerable question must quote the supporting text, and that text must exist verbatim
(whitespace-insensitive) in an expected file, at the stated location. Every unanswerable
question lists terms that must appear nowhere in the corpus.

    uv run python -m eval.verify_questions            # verify, exit 1 on problems
    uv run python -m eval.verify_questions --suggest  # print the locations of each quote
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from eval.corpus import full_text, locate, normalise
from eval.questions import QUESTION_TYPES, Question, load_questions

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_QUESTIONS = ROOT / "eval" / "questions.jsonl"
DEFAULT_CORPUS = ROOT / "corpus"
BINARY_SUFFIXES = {".pdf", ".docx"}

EXPECTED_TOTAL = 50
EXPECTED_UNANSWERABLE = 10
EXPECTED_MULTI_DOC = 10
EXPECTED_HELD_OUT = 10
MIN_BINARY_TARGETED = 3


def corpus_files(corpus: Path) -> list[Path]:
    return sorted(
        p for p in corpus.rglob("*") if p.is_file() and p.suffix.lower() in {".md", ".pdf", ".docx"}
    )


def verify_structure(questions: Sequence[Question], corpus: Path) -> list[str]:
    problems: list[str] = []
    ids = [q.id for q in questions]
    if len(set(ids)) != len(ids):
        problems.append("duplicate question ids")
    if len(questions) != EXPECTED_TOTAL:
        problems.append(f"expected {EXPECTED_TOTAL} questions, found {len(questions)}")
    counts = {
        "unanswerable": sum(not q.answerable for q in questions),
        "multi_doc": sum(q.multi_doc for q in questions),
        "held_out": sum(q.held_out for q in questions),
    }
    expected = {
        "unanswerable": EXPECTED_UNANSWERABLE,
        "multi_doc": EXPECTED_MULTI_DOC,
        "held_out": EXPECTED_HELD_OUT,
    }
    for name, count in counts.items():
        if count != expected[name]:
            problems.append(f"expected {expected[name]} {name} questions, found {count}")
    binary = [
        q
        for q in questions
        if any(Path(f).suffix.lower() in BINARY_SUFFIXES for f in q.expected_files)
    ]
    if len(binary) < MIN_BINARY_TARGETED:
        problems.append(
            f"need at least {MIN_BINARY_TARGETED} PDF/DOCX questions, found {len(binary)}"
        )
    types = Counter(q.type for q in questions)
    for kind in ("lookup", "howto", "changes"):
        if types[kind] == 0:
            problems.append(f"no '{kind}' questions")
    for q in questions:
        problems.extend(f"{q.id}: {p}" for p in _check_question_shape(q, corpus))
    return problems


def _check_question_shape(q: Question, corpus: Path) -> list[str]:
    problems: list[str] = []
    if q.type not in QUESTION_TYPES:
        problems.append(f"unknown type '{q.type}'")
    if (q.type == "unanswerable") == q.answerable:
        problems.append("type 'unanswerable' must match answerable=false")
    if q.answerable:
        if not q.expected_files:
            problems.append("answerable question without expected_files")
        if len(q.expected_location) != len(q.expected_files):
            problems.append("expected_location must have one entry per expected file")
        if q.multi_doc != (len(q.expected_files) >= 2):
            problems.append("multi_doc must be true exactly when 2+ files are expected")
        if not q.key_facts:
            problems.append("answerable question without key_facts")
        for name in q.expected_files:
            if not (corpus / name).is_file():
                problems.append(f"expected file does not exist: {name}")
    else:
        if q.expected_files or q.expected_location or q.key_facts or q.multi_doc:
            problems.append("unanswerable question must have no files, locations or facts")
        if not q.absent_terms:
            problems.append("unanswerable question needs 'ABSENT: term; term' in comment")
    return problems


def verify_evidence(questions: Sequence[Question], corpus: Path) -> list[str]:
    """Check quotes, locations and key facts against the real files."""
    problems: list[str] = []
    everything: str | None = None
    for q in questions:
        if q.answerable:
            problems.extend(f"{q.id}: {p}" for p in _check_answerable(q, corpus))
        else:
            if everything is None:
                everything = "\n".join(full_text(p) for p in corpus_files(corpus)).lower()
            for term in q.absent_terms:
                if normalise(term).lower() in everything:
                    problems.append(f"{q.id}: term '{term}' IS in the corpus, so not unanswerable")
    return problems


def _check_answerable(q: Question, corpus: Path) -> list[str]:
    problems: list[str] = []
    paths = [corpus / name for name in q.expected_files]
    if any(not p.is_file() for p in paths):
        return []  # reported by the structure check
    first_location: dict[str, str] = {}
    for quote in q.quotes:
        found = [(name, locate(corpus / name, quote)) for name in q.expected_files]
        hits = [(name, where) for name, where in found if where is not None]
        if not hits:
            problems.append(f"quote not found in any expected file: {quote[:70]!r}")
        for name, where in hits:
            first_location.setdefault(name, where)
    for name, location in zip(q.expected_files, q.expected_location, strict=False):
        if name not in first_location:
            problems.append(f"no quote supports expected file {name}")
        elif first_location[name] != location:
            problems.append(
                f"location for {name} is {first_location[name]!r}, question says {location!r}"
            )
    text = " ".join(full_text(p) for p in paths).lower()
    for fact in q.key_facts:
        if normalise(fact).lower() not in text:
            problems.append(f"key fact not found verbatim in expected files: {fact!r}")
    return problems


def suggest(questions: Sequence[Question], corpus: Path) -> None:
    for q in questions:
        if not q.answerable:
            continue
        print(q.id)
        for name in q.expected_files:
            for quote in q.quotes:
                where = locate(corpus / name, quote)
                if where is not None:
                    print(f"  {name}: {where}")
                    break


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--suggest", action="store_true", help="print the location of each quote")
    args = parser.parse_args(argv)
    questions = load_questions(args.questions)
    if args.suggest:
        suggest(questions, args.corpus)
        return 0
    problems = verify_structure(questions, args.corpus) + verify_evidence(questions, args.corpus)
    for problem in problems:
        print(f"PROBLEM: {problem}", file=sys.stderr)
    if not problems:
        print(f"OK: {len(questions)} questions verified against {args.corpus}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
