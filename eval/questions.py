"""The evaluation question set: schema and loader."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

QUESTION_TYPES = ("lookup", "howto", "changes", "unanswerable")
QUOTE_SEPARATOR = " || "
ABSENT_PREFIX = "ABSENT:"


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    type: str  # lookup | howto | changes | unanswerable
    expected_files: tuple[str, ...]  # paths relative to corpus/; empty if unanswerable
    expected_location: tuple[str, ...]  # one location per expected file, same order
    key_facts: tuple[str, ...]
    answerable: bool
    multi_doc: bool
    held_out: bool
    paraphrase: bool  # plain user wording that shares few words with the source text
    comment: str  # answerable: verbatim supporting quotes joined by " || "; else "ABSENT: terms"

    @property
    def quotes(self) -> list[str]:
        if not self.answerable:
            return []
        return [part.strip() for part in self.comment.split(QUOTE_SEPARATOR) if part.strip()]

    @property
    def absent_terms(self) -> list[str]:
        if self.answerable or not self.comment.startswith(ABSENT_PREFIX):
            return []
        terms = self.comment.removeprefix(ABSENT_PREFIX).split(";")
        return [term.strip() for term in terms if term.strip()]


def parse_question(raw: dict[str, object]) -> Question:
    def strings(key: str) -> tuple[str, ...]:
        value = raw[key]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):  # pyright: ignore[reportUnknownVariableType]
            raise ValueError(f"{raw.get('id')}: '{key}' must be a list of strings")
        return tuple(value)  # pyright: ignore[reportUnknownArgumentType]

    def flag(key: str) -> bool:
        value = raw[key]
        if not isinstance(value, bool):
            raise ValueError(f"{raw.get('id')}: '{key}' must be a boolean")
        return value

    def text(key: str) -> str:
        value = raw[key]
        if not isinstance(value, str) or not value:
            raise ValueError(f"{raw.get('id')}: '{key}' must be a non-empty string")
        return value

    return Question(
        id=text("id"),
        question=text("question"),
        type=text("type"),
        expected_files=strings("expected_files"),
        expected_location=strings("expected_location"),
        key_facts=strings("key_facts"),
        answerable=flag("answerable"),
        multi_doc=flag("multi_doc"),
        held_out=flag("held_out"),
        paraphrase=flag("paraphrase"),
        comment=text("comment"),
    )


def load_questions(path: Path) -> list[Question]:
    questions: list[Question] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            questions.append(parse_question(json.loads(line)))
        except (KeyError, ValueError) as error:
            raise ValueError(f"{path}:{number}: {error}") from error
    return questions
