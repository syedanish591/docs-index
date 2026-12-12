"""Embeddings, vector storage and search, using the fake embedder."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from docs_index.cli import main
from docs_index.embeddings import CachedEmbedder, embedding_text
from docs_index.indexer import index_folder
from docs_index.models import Document, DocumentType
from docs_index.search import Filters, ModelMismatchError, search
from docs_index.store import Store, VectorRecord
from tests.fake_embedder import FakeEmbedder
from tests.test_store import chunks_for, doc

PAGES = {
    "guides/cors.md": (
        "# CORS\n\nAllow a browser app on another origin to call the API using middleware.\n"
    ),
    "guides/sql.md": "# SQL\n\nStore rows in a relational database with sessions and models.\n",
    "notes.txt": "Remember to rotate the secret signing keys every quarter.\n",
}


def make_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "docs"
    for name, text in PAGES.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def test_search_ranks_the_matching_chunk_first(tmp_path: Path) -> None:
    store, embedder = Store.open(":memory:"), FakeEmbedder()
    index_folder(make_folder(tmp_path), store, embedder=embedder)
    hits = search(store, embedder, "browser app on another origin middleware", k=3)
    assert hits[0].file == "guides/cors.md"
    assert hits[0].location == "CORS"
    assert "middleware" in hits[0].text
    assert hits[0].score > hits[-1].score
    assert len(hits) == 3


def test_filters_apply_before_ranking(tmp_path: Path) -> None:
    store, embedder = Store.open(":memory:"), FakeEmbedder()
    index_folder(make_folder(tmp_path), store, embedder=embedder)
    by_path = search(store, embedder, "middleware", k=5, filters=Filters(path_prefix="guides/s"))
    assert [h.file for h in by_path] == ["guides/sql.md"]
    by_type = search(
        store,
        embedder,
        "middleware",
        k=5,
        filters=Filters(document_types=frozenset({DocumentType.TEXT})),
    )
    assert [h.file for h in by_type] == ["notes.txt"]
    assert search(store, embedder, "x", filters=Filters(path_prefix="nope/")) == []


def test_search_rejects_bad_input_and_wrong_model(tmp_path: Path) -> None:
    store = Store.open(":memory:")
    index_folder(make_folder(tmp_path), store, embedder=FakeEmbedder())
    with pytest.raises(ValueError, match="empty"):
        search(store, FakeEmbedder(), "  ")
    with pytest.raises(ValueError, match="k must"):
        search(store, FakeEmbedder(), "x", k=0)
    with pytest.raises(ModelMismatchError, match="fake-model"):
        search(store, FakeEmbedder("other"), "x")
    with pytest.raises(ModelMismatchError, match="no vectors"):
        search(Store.open(":memory:"), FakeEmbedder(), "x")


def test_vectors_are_replaced_with_their_chunks() -> None:
    store, embedder = Store.open(":memory:"), FakeEmbedder()
    old = chunks_for(text="old text")
    store.save_document(doc(), old, [VectorRecord(old[0].id, "m", embedder.embed_query("old"))])
    new = chunks_for(text="new text")
    store.save_document(
        doc(digest="h2"), new, [VectorRecord(new[0].id, "m", embedder.embed_query("new"))]
    )
    assert store.vector_models() == {"m": 1}
    assert [n.chunk.text for n in store.nearest(embedder.embed_query("new"), "m", 5)] == [
        "new text"
    ]
    store.save_failure(Document("a.md", "h3", DocumentType.MARKDOWN, 1, 1), "boom")
    assert store.vector_models() == {}


def test_failed_save_leaves_old_vectors(tmp_path: Path) -> None:
    store, embedder = Store.open(":memory:"), FakeEmbedder()
    old = chunks_for(text="old text")
    store.save_document(doc(), old, [VectorRecord(old[0].id, "m", embedder.embed_query("old"))])
    bad = [VectorRecord("x", "m", [0.0, 1.0])]  # wrong dimension
    with pytest.raises(sqlite3.Error):
        store.save_document(doc(digest="h2"), chunks_for(text="new"), bad)
    assert [n.chunk.text for n in store.nearest(embedder.embed_query("old"), "m", 5)] == [
        "old text"
    ]


def test_deleted_files_lose_their_vectors(tmp_path: Path) -> None:
    folder, store, embedder = make_folder(tmp_path), Store.open(":memory:"), FakeEmbedder()
    index_folder(folder, store, embedder=embedder)
    before = store.vector_models()["fake-model"]
    (folder / "notes.txt").unlink()
    index_folder(folder, store, embedder=embedder)
    assert store.vector_models()["fake-model"] == before - 1


def test_unchanged_files_are_not_re_embedded_but_a_new_model_re_indexes(tmp_path: Path) -> None:
    folder, store = make_folder(tmp_path), Store.open(":memory:")
    first = FakeEmbedder()
    index_folder(folder, store, embedder=first)
    embedded = len(first.document_texts)
    assert embedded == 3
    assert index_folder(folder, store, embedder=first).unchanged == 3
    assert len(first.document_texts) == embedded
    second = FakeEmbedder("fake-model-2")
    assert index_folder(folder, store, embedder=second).updated == 3
    assert store.vector_models() == {"fake-model-2": 3}


def test_embedding_text_puts_the_heading_path_first() -> None:
    chunk = chunks_for(text="body")[0]
    assert embedding_text(chunk) == "A > B\nbody"


def test_cache_embeds_each_text_once_per_model(tmp_path: Path) -> None:
    inner = FakeEmbedder()
    cache = CachedEmbedder(inner, tmp_path / "cache.db")
    first = cache.embed_documents(["alpha", "beta", "alpha"])
    assert inner.document_texts == ["alpha", "beta"]
    assert (cache.misses, cache.hits) == (2, 1)
    again = cache.embed_documents(["beta", "gamma"])
    assert inner.document_texts == ["alpha", "beta", "gamma"]
    assert again[0] == pytest.approx(first[1], abs=1e-6)
    cache.close()
    # A new process (new wrapper, same file) still hits; another model name does not.
    reopened = CachedEmbedder(inner, tmp_path / "cache.db")
    reopened.embed_documents(["alpha"])
    assert inner.document_texts == ["alpha", "beta", "gamma"]
    other = CachedEmbedder(FakeEmbedder("elsewhere"), tmp_path / "cache.db")
    other.embed_documents(["alpha"])
    assert other.misses == 1
    assert other.embed_query("alpha") == inner.embed_query("alpha")
    assert other.dim == inner.dim


def test_cli_search_reports_missing_index_and_bad_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["search", "x", "--db", str(tmp_path / "none.db")]) == 2
    assert "no index" in capsys.readouterr().err


def test_cli_prints_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import docs_index.cli as cli

    monkeypatch.setattr(cli, "FastEmbedder", lambda model, _dir: FakeEmbedder(model))
    db, folder = tmp_path / "i.db", make_folder(tmp_path)
    cache = tmp_path / "c.db"
    assert main(["index", str(folder), "--db", str(db), "--embedding-cache", str(cache)]) == 0
    assert "embeddings: 3 computed, 0 from cache" in capsys.readouterr().out
    assert main(["search", "secret signing keys", "--db", str(db), "-k", "2"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("1. ") and "notes.txt" in out
    assert main(["search", "keys", "--db", str(db), "--type", "markdown", "--full"]) == 0
    assert "notes.txt" not in capsys.readouterr().out
    assert main(["search", "keys", "--db", str(db), "--path-prefix", "zzz"]) == 0
    assert capsys.readouterr().out.strip() == "no results"
    assert main(["search", "keys", "--db", str(db), "-k", "0"]) == 2
    assert "k must" in capsys.readouterr().err
    assert main(["index", str(folder), "--db", str(db), "--no-embed"]) == 0


@pytest.mark.slow
def test_real_model_finds_a_paraphrase(tmp_path: Path) -> None:
    from docs_index.embeddings import DEFAULT_MODEL, DEFAULT_MODEL_DIR, FastEmbedder

    embedder = FastEmbedder(DEFAULT_MODEL, DEFAULT_MODEL_DIR)
    assert embedder.dim == 384
    store = Store.open(":memory:")
    index_folder(make_folder(tmp_path), store, embedder=embedder)
    hits = search(
        store, embedder, "my frontend on a different domain cannot reach the backend", k=3
    )
    assert hits[0].file == "guides/cors.md"
    assert 0.0 < hits[0].score <= 1.0
