"""Structured logs: JSON shape, request ids, and what must never reach a log line."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest

from docs_index.answer import answer_question
from docs_index.indexer import index_folder
from docs_index.llm import Message
from docs_index.observability import (
    JsonFormatter,
    clean,
    configure_logging,
    current_request_id,
    log_event,
    new_request_id,
    register_secret,
    request_context,
    scrub,
    valid_request_id,
)
from docs_index.service import DocsService
from docs_index.store import Store
from tests.fake_embedder import FakeEmbedder
from tests.fake_llm import FakeLLM, reply_json

DOCUMENT_TEXT = "The launch code is ORCHID-4471-ZULU and must stay inside the document."


def capture(level: int = logging.INFO) -> io.StringIO:
    stream = io.StringIO()
    configure_logging("json", level, stream)
    return stream


def lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


@pytest.fixture(autouse=True)
def restore_logging() -> object:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def test_events_are_one_json_object_per_line_with_the_request_id() -> None:
    stream = capture()
    with request_context("req-abcdef123") as rid:
        log_event(logging.getLogger("t"), "thing", count=3)
        assert current_request_id() == rid
    log_event(logging.getLogger("t"), "outside")
    first, second = lines(stream)
    assert (
        first["event"] == "thing" and first["count"] == 3 and first["request_id"] == "req-abcdef123"
    )
    assert {"ts", "level", "logger"} <= set(first)
    assert "request_id" not in second
    assert current_request_id() is None


def test_nested_contexts_keep_the_outer_id_and_generated_ids_differ() -> None:
    with request_context() as outer, request_context() as inner:
        assert inner == outer
    assert new_request_id() != new_request_id()


def test_only_plain_client_request_ids_are_accepted() -> None:
    assert valid_request_id("abc-123_DEF.456") == "abc-123_DEF.456"
    for bad in (None, "", "short", "has space in it", 'quo"te12345', "x" * 65, "line\nbreak123"):
        assert valid_request_id(bad) is None


def test_fields_named_like_text_or_credentials_are_masked_whatever_the_value() -> None:
    cleaned = clean(
        {
            "text": DOCUMENT_TEXT, "chunk_text": DOCUMENT_TEXT, "prompt": "p", "api_key": "k",
            "auth_token": "t", "Authorization": "Bearer x", "content": "c",
            "prompt_tokens": 12, "chunk_ids": ["a"], "file": "a.md",
        }
    )  # fmt: skip
    for name in (
        "text",
        "chunk_text",
        "prompt",
        "api_key",
        "auth_token",
        "Authorization",
        "content",
    ):
        assert cleaned[name] == "[redacted]", name
    assert cleaned["prompt_tokens"] == 12 and cleaned["chunk_ids"] == ["a"]
    assert cleaned["file"] == "a.md"


def test_secret_shapes_and_registered_secrets_are_scrubbed_from_any_string() -> None:
    register_secret("my-very-private-token-value")
    out = scrub(
        "Bearer abc.def and AIzaSyA1234567 and gsk_abcdefghij and my-very-private-token-value ok"
    )
    for leaked in ("abc.def", "AIzaSy", "gsk_abc", "my-very-private"):
        assert leaked not in out
    assert out.endswith("ok")
    assert len(scrub("x" * 1000)) == 300
    register_secret("short")  # too short to be a secret: ignored, never masks ordinary words
    assert scrub("a short word") == "a short word"


def test_ordinary_log_records_and_exceptions_are_scrubbed_too() -> None:
    stream = capture()
    log = logging.getLogger("plain")
    log.warning("call failed with header Bearer topsecret-value")
    try:
        raise ValueError("bad key AIzaSyZZZZZZZZ")
    except ValueError:
        log.exception("boom")
    first, second = lines(stream)
    assert "topsecret" not in json.dumps(first)
    assert second["exc_type"] == "ValueError" and "AIzaSy" not in json.dumps(second)
    assert "Traceback" not in json.dumps(second)


def test_the_text_format_is_available_for_terminals() -> None:
    stream = io.StringIO()
    configure_logging("text", logging.INFO, stream)
    logging.getLogger("x").info("hello")
    assert stream.getvalue().strip() == "INFO x: hello"


def test_the_formatter_survives_unserialisable_values() -> None:
    record = logging.LogRecord("n", logging.INFO, "f", 1, "m", None, None)
    record.event, record.fields = "odd", {"thing": object(), "path": Path("a/b")}  # type: ignore[attr-defined]
    parsed = json.loads(JsonFormatter().format(record))
    assert parsed["event"] == "odd" and parsed["path"].startswith("PosixPath")


# -- what the search and answer events contain ----------------------------------------------------


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Path, Path]:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "vault.md").write_text(f"# Vault\n\n{DOCUMENT_TEXT}\n", encoding="utf-8")
    db = tmp_path / "i.db"
    store = Store.open(db)
    index_folder(folder, store, embedder=FakeEmbedder())
    store.close()
    return folder, db


def test_a_search_event_has_ids_scores_and_timings_but_no_document_text(
    indexed: tuple[Path, Path],
) -> None:
    folder, db = indexed
    stream = capture()
    with request_context("req-search-0001"):
        DocsService(db, FakeEmbedder, folder).search_documents("launch code vault", 3)
    (event,) = [e for e in lines(stream) if e["event"] == "search"]
    assert event["request_id"] == "req-search-0001"
    assert event["query"] == "launch code vault" and event["returned"] == 1
    (chosen,) = event["chosen"]  # type: ignore[misc]
    assert set(chosen) == {"chunk_id", "file", "location", "score"} and chosen["file"] == "vault.md"
    assert isinstance(event["retrieval_ms"], int)
    assert "ORCHID" not in stream.getvalue() and "launch code is" not in stream.getvalue()


def test_an_answer_event_has_provider_tokens_and_timings_but_no_text(
    indexed: tuple[Path, Path],
) -> None:
    _, db = indexed
    stream = capture()
    store = Store.open(db)

    def reply(messages: object) -> str:
        chunk_id = _chunk_id(messages)  # type: ignore[arg-type]
        return reply_json("full", "The code is secret.", evidence=[(chunk_id, "launch code is")])

    class Counting(FakeLLM):
        def complete(self, messages, *, json_mode=True):  # type: ignore[no-untyped-def]
            done = super().complete(messages, json_mode=json_mode)
            return type(done)(
                done.text, done.provider, done.model, 0.25, False, prompt_tokens=321,
                completion_tokens=45,
            )  # fmt: skip

    with request_context("req-answer-0001"):
        answer = answer_question(
            "What is the launch code?", store, FakeEmbedder(), Counting(reply), threshold=0.0
        )
    store.close()
    assert answer.prompt_tokens == 321 and answer.completion_tokens == 45
    (event,) = [e for e in lines(stream) if e["event"] == "answer"]
    assert event["request_id"] == "req-answer-0001"
    assert event["provider"] == "fake" and event["model"] == "fake-1"
    assert event["prompt_tokens"] == 321 and event["completion_tokens"] == 45
    assert event["llm_calls"] == 1 and event["found"] is True
    assert {"retrieval_ms", "llm_ms", "total_ms", "top_score"} <= set(event)
    assert event["retrieved"][0]["file"] == "vault.md"  # type: ignore[index]
    assert "ORCHID" not in stream.getvalue() and "must stay inside" not in stream.getvalue()
    assert "The code is secret" not in stream.getvalue()  # nor the answer text


def _chunk_id(messages: list[Message]) -> str:
    user = messages[1].content
    start = user.index('<chunk id="') + len('<chunk id="')
    return user[start : user.index('"', start)]
