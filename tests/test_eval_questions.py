"""The committed question set must verify against the committed corpus, and the verifier must
actually catch bad questions."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from eval.questions import Question, load_questions, parse_question
from eval.verify_questions import (
    main,
    verify_evidence,
    verify_structure,
)

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "corpus"
QUESTIONS_FILE = ROOT / "eval" / "questions.jsonl"
QUESTIONS = load_questions(QUESTIONS_FILE)


def by_id(question_id: str) -> Question:
    return next(q for q in QUESTIONS if q.id == question_id)


def test_committed_questions_verify() -> None:
    assert verify_structure(QUESTIONS, CORPUS) == []
    assert verify_evidence(QUESTIONS, CORPUS) == []


def test_question_mix() -> None:
    kinds = {q.type for q in QUESTIONS}
    assert kinds == {"lookup", "howto", "changes", "unanswerable"}
    assert sum(not q.answerable for q in QUESTIONS) == 10
    assert sum(q.multi_doc for q in QUESTIONS) == 10
    assert sum(q.held_out for q in QUESTIONS) == 10
    binary = [q for q in QUESTIONS if any(f.endswith((".pdf", ".docx")) for f in q.expected_files)]
    assert len(binary) >= 3


def test_every_corpus_document_type_is_targeted() -> None:
    suffixes = {Path(f).suffix for q in QUESTIONS for f in q.expected_files}
    assert suffixes == {".md", ".pdf", ".docx"}


def test_cli_ok_and_suggest(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "OK: 50 questions verified" in capsys.readouterr().out
    assert main(["--suggest"]) == 0
    assert "binary/security-concepts.docx: Security > OpenAPI > ¶50" in capsys.readouterr().out


def test_wrong_quote_is_caught() -> None:
    bad = replace(by_id("q03"), comment="`max_age` defaults to ten minutes.")
    problems = verify_evidence([bad], CORPUS)
    assert any("quote not found" in p for p in problems)
    assert any("no quote supports expected file" in p for p in problems)


def test_quote_in_the_wrong_file_is_caught() -> None:
    bad = replace(by_id("q03"), expected_files=("fastapi/tutorial/testing.md",))
    assert any("quote not found" in p for p in verify_evidence([bad], CORPUS))


def test_wrong_location_is_caught() -> None:
    bad = replace(by_id("q06"), expected_location=("page 1",))
    assert any("question says 'page 1'" in p for p in verify_evidence([bad], CORPUS))


def test_missing_key_fact_is_caught() -> None:
    bad = replace(by_id("q03"), key_facts=("Defaults to `700`",))
    assert any("key fact not found" in p for p in verify_evidence([bad], CORPUS))


def test_unanswerable_with_a_term_that_exists_is_caught() -> None:
    bad = replace(by_id("q45"), comment="ABSENT: lifespan dependencies")
    assert any("IS in the corpus" in p for p in verify_evidence([bad], CORPUS))


def test_structure_rules_are_enforced() -> None:
    assert any("expected 50 questions" in p for p in verify_structure(QUESTIONS[:-1], CORPUS))
    duplicate = [*QUESTIONS[:-1], replace(QUESTIONS[-1], id="q01")]
    assert any("duplicate" in p for p in verify_structure(duplicate, CORPUS))
    broken = replace(by_id("q03"), multi_doc=True, expected_location=())
    problems = verify_structure([broken], CORPUS)
    assert any("one entry per expected file" in p for p in problems)
    assert any("multi_doc must be true" in p for p in problems)
    ghost = replace(by_id("q03"), expected_files=("fastapi/ghost.md",))
    assert any("does not exist" in p for p in verify_structure([ghost], CORPUS))
    sneaky = replace(by_id("q41"), expected_files=("fastapi/index.md",), comment="no terms")
    problems = verify_structure([sneaky], CORPUS)
    assert any("no files, locations or facts" in p for p in problems)
    assert any("ABSENT" in p for p in problems)


def test_parse_question_validates_fields() -> None:
    raw = json.loads(QUESTIONS_FILE.read_text(encoding="utf-8").splitlines()[0])
    assert parse_question(raw).id == "q01"
    with pytest.raises(KeyError):
        parse_question({k: v for k, v in raw.items() if k != "comment"})
    with pytest.raises(ValueError, match="must be a boolean"):
        parse_question({**raw, "held_out": "yes"})
    with pytest.raises(ValueError, match="list of strings"):
        parse_question({**raw, "key_facts": "not a list"})
    with pytest.raises(ValueError, match="non-empty string"):
        parse_question({**raw, "question": ""})


def test_load_questions_reports_line_numbers(tmp_path: Path) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "x"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"bad.jsonl:1"):
        load_questions(bad)
