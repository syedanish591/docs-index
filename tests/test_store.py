"""SQLite store tests: migrations, WAL, foreign keys, atomic per-document writes."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from docs_index.chunker import chunk_blocks
from docs_index.models import Document, DocumentType, Status
from docs_index.parsers.base import Block, BlockKind
from docs_index.store import MIGRATIONS, SchemaTooNew, Store


def doc(path: str = "a.md", digest: str = "h1") -> Document:
    return Document(path, digest, DocumentType.MARKDOWN, 10, 5)


def chunks_for(path: str = "a.md", text: str = "hello") -> list:  # type: ignore[type-arg]
    return chunk_blocks(path, [Block(BlockKind.PARAGRAPH, text, ("A", "B"), paragraph=1)])


def test_open_sets_version_wal_and_foreign_keys(tmp_path: Path) -> None:
    store = Store.open(tmp_path / "sub" / "i.db")
    assert store.version == len(MIGRATIONS)
    assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store._db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    store.close()


def test_reopen_does_not_remigrate(tmp_path: Path) -> None:
    path = tmp_path / "i.db"
    Store.open(path).close()
    again = Store.open(path)
    assert again.version == len(MIGRATIONS)
    again.close()


def test_database_from_the_future_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "i.db"
    connection = sqlite3.connect(path)
    connection.execute(f"PRAGMA user_version = {len(MIGRATIONS) + 1}")
    connection.close()
    with pytest.raises(SchemaTooNew):
        Store.open(path)


def test_save_roundtrip_and_replace() -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for(text="one"))
    saved = store.documents()["a.md"]
    assert saved.status is Status.READY and saved.error is None
    (chunk,) = store.chunks("a.md")
    assert chunk.text == "one"
    assert chunk.location.heading_path == ("A", "B")
    store.save_document(doc(digest="h2"), chunks_for(text="two"))
    assert [c.text for c in store.chunks()] == ["two"]
    assert store.documents()["a.md"].sha256 == "h2"


def test_failed_save_rolls_back_and_keeps_previous_version() -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for(text="old"))
    bad = chunks_for(text="new") * 2  # duplicate chunk id: violates the primary key
    with pytest.raises(sqlite3.IntegrityError):
        store.save_document(doc(digest="h2"), bad)
    assert store.documents()["a.md"].sha256 == "h1"
    assert [c.text for c in store.chunks()] == ["old"]
    store.save_document(doc(digest="h3"), chunks_for(text="fine"))  # connection still usable


def test_failure_marks_document_and_drops_chunks() -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for())
    store.save_failure(doc(digest="h2"), "broken")
    saved = store.documents()["a.md"]
    assert (saved.status, saved.error) == (Status.FAILED, "broken")
    assert store.chunks() == []


def test_delete_cascades_to_chunks() -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for())
    store.delete_document("a.md")
    assert store.documents() == {}
    assert store._db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0


def test_chunk_sizes() -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for(text="12345"))
    assert store.chunk_sizes() == [5]
