"""Keyword index, rank fusion, the per-file cap and the reranking step."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path

import pytest

from docs_index.chunker import chunk_blocks
from docs_index.indexer import index_folder
from docs_index.keyword import match_expression, query_terms
from docs_index.models import Document, DocumentType
from docs_index.parsers.base import Block, BlockKind
from docs_index.search import (
    Filters,
    SearchOptions,
    cap_per_document,
    fuse,
    retrieve,
    search,
)
from docs_index.store import MIGRATIONS, Store, VectorRecord
from tests.fake_embedder import FakeEmbedder
from tests.test_store import chunks_for, doc

# -- query building -------------------------------------------------------------------------


def test_query_terms_keep_versions_and_identifiers_and_drop_stopwords() -> None:
    assert query_terms("What did 0.162.6 change for max_part_size?") == [
        "0.162.6",
        "change",
        "max_part_size",
    ]
    assert query_terms("Use BackgroundTasks, or sub-dependencies (Python 3.10).") == [
        "use",
        "backgroundtasks",
        "sub-dependencies",
        "python",
        "3.10",
    ]
    assert query_terms("the the THE") == []


def test_match_expression_quotes_every_term() -> None:
    assert match_expression("run code after response") == '"run" OR "code" OR "after" OR "response"'
    assert match_expression("how do I?") is None
    # FTS5 operators and quotes in a question are inert once the terms are quoted.
    assert (
        match_expression('cats NOT dogs" OR NEAR(x') == '"cats" OR "not" OR "dogs" OR "near" OR "x"'
    )


def test_query_terms_are_capped() -> None:
    assert len(query_terms(" ".join(f"word{i}" for i in range(100)))) == 32


# -- the keyword index follows the chunks ---------------------------------------------------


def keyword_ids(store: Store, query: str, limit: int = 10) -> list[str]:
    expression = match_expression(query)
    assert expression is not None
    return [m.chunk.id for m in store.keyword(expression, limit)]


def test_keyword_index_is_written_replaced_and_deleted_with_the_chunks() -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for(text="alpha beta"))
    (old,) = store.chunks()
    assert keyword_ids(store, "alpha") == [old.id]
    assert keyword_ids(store, "heading B") == [old.id]  # the heading path is searchable too
    store.save_document(doc(digest="h2"), chunks_for(text="gamma delta"))
    assert keyword_ids(store, "alpha") == []
    assert len(keyword_ids(store, "gamma")) == 1
    store.delete_document("a.md")
    assert keyword_ids(store, "gamma") == []
    assert store._db.execute("SELECT count(*) FROM chunk_fts").fetchone()[0] == 0


def test_keyword_index_of_a_failed_document_is_empty() -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for(text="alpha beta"))
    store.save_failure(doc(digest="h2"), "broken")
    assert keyword_ids(store, "alpha") == []


def test_a_failed_save_leaves_the_keyword_index_untouched() -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for(text="alpha beta"))
    broken = [VectorRecord("missing", "m", [0.0])]  # wrong dimension: the insert raises
    with pytest.raises(sqlite3.Error):
        store.save_document(doc(digest="h2"), chunks_for(text="gamma"), broken)
    assert len(keyword_ids(store, "alpha")) == 1
    assert keyword_ids(store, "gamma") == []


def test_rename_keeps_the_keyword_entries_findable() -> None:
    store = Store.open(":memory:")
    store.save_document(doc("a.md"), chunks_for("a.md", text="alpha beta"))
    store.rename_document("a.md", "b.md", 7)
    (match,) = store.keyword('"alpha"', 5)
    assert match.chunk.document == "b.md"
    assert keyword_ids(store, "alpha") == [match.chunk.id]


def test_migration_backfills_the_keyword_index_of_an_older_index(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    store = Store.open(path)
    store.save_document(doc(), chunks_for(text="alpha beta"))
    store.save_document(doc("b.md", "h9"), chunks_for("b.md", text="gamma"))
    store._db.execute("DROP TABLE chunk_fts")
    store._db.execute(f"PRAGMA user_version = {len(MIGRATIONS) - 1}")
    store.close()
    upgraded = Store.open(path)  # runs the last migration over existing chunks
    assert upgraded.version == len(MIGRATIONS)
    assert len(keyword_ids(upgraded, "alpha")) == 1
    assert len(keyword_ids(upgraded, "gamma")) == 1
    # Chunks added after the backfill land in the same table.
    upgraded.save_document(doc("c.md", "h3"), chunks_for("c.md", text="omega"))
    assert len(keyword_ids(upgraded, "omega")) == 1


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("Fixed in 0.162.6 for everyone", "0.162.6"),
        ("Drop support for Python 3.10 now", "python 3.10"),
        ("Set max_part_size to a larger value", "max_part_size"),
        ("Pass BackgroundTasks as a parameter", "BackgroundTasks"),
        ("Declare sub-dependencies when needed", "sub-dependencies"),
    ],
)
def test_versions_and_identifiers_are_searchable(text: str, query: str) -> None:
    store = Store.open(":memory:")
    store.save_document(doc(), chunks_for(text=text))
    store.save_document(doc("b.md", "h2"), chunks_for("b.md", text="nothing relevant here"))
    assert [m.chunk.document for m in store.keyword(match_expression(query) or "", 5)] == ["a.md"]


def test_a_version_does_not_match_a_different_version() -> None:
    store = Store.open(":memory:")
    store.save_document(doc("a.md"), chunks_for("a.md", text="release 0.162.6 notes"))
    store.save_document(doc("b.md", "h2"), chunks_for("b.md", text="release 0.162.7 notes"))
    found = store.keyword(match_expression("0.162.6") or "", 5)
    assert [m.chunk.document for m in found] == ["a.md"]


def test_keyword_filters_apply_before_ranking() -> None:
    store = Store.open(":memory:")
    store.save_document(doc("x/a.md"), chunks_for("x/a.md", text="shared word"))
    store.save_document(doc("y/b.md", "h2"), chunks_for("y/b.md", text="shared word"))
    found = store.keyword('"shared"', 5, Filters(path_prefix="y/"))
    assert [m.chunk.document for m in found] == ["y/b.md"]
    none = store.keyword('"shared"', 5, Filters(document_types=frozenset({DocumentType.PDF})))
    assert none == []


def test_similarities_are_cosine_values_for_the_asked_chunks() -> None:
    store, embedder = Store.open(":memory:"), FakeEmbedder()
    chunks = chunks_for(text="alpha beta")
    vector = embedder.embed_documents(["alpha beta"])[0]
    store.save_document(doc(), chunks, [VectorRecord(chunks[0].id, "m", vector)])
    found = store.similarities(embedder.embed_query("alpha beta"), "m", [chunks[0].id, "nope"])
    assert found.keys() == {chunks[0].id}
    assert found[chunks[0].id] == pytest.approx(1.0, abs=1e-5)
    assert store.similarities(vector, "m", []) == {}


# -- fusion and the cap ---------------------------------------------------------------------


def test_fuse_rewards_agreement_between_lists() -> None:
    fused = fuse([["a", "b", "c"], ["c", "b", "d"]])
    assert [item for item, _ in fused] == ["c", "b", "a", "d"]
    scores = dict(fused)
    assert scores["c"] == pytest.approx(1 / 63 + 1 / 61)
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 62)
    assert scores["a"] == pytest.approx(1 / 61)


def test_fuse_breaks_ties_by_first_appearance_and_handles_empty_lists() -> None:
    assert [item for item, _ in fuse([["a"], ["b"]])] == ["a", "b"]
    assert fuse([[], []]) == []
    assert [item for item, _ in fuse([["x", "y"], []])] == ["x", "y"]


def test_cap_per_document_keeps_order_and_limits_each_file() -> None:
    files = {"1": "a", "2": "a", "3": "a", "4": "b"}
    assert cap_per_document(["1", "2", "3", "4"], files, 2) == ["1", "2", "4"]
    assert cap_per_document(["1", "2", "3", "4"], files, None) == ["1", "2", "3", "4"]


# -- the pipeline ---------------------------------------------------------------------------

PAGES = {
    "guides/tasks.md": "# Background Tasks\n\nRun work after the response using BackgroundTasks.\n",
    "guides/cors.md": "# CORS\n\nAllow a browser app on another origin to call the API.\n",
    "guides/limits.md": "# Limits\n\nSet max_part_size to bound the size of every form part.\n",
    "guides/notes.md": "# Notes\n\nThe weather is mild and the soup is warm today.\n",
}


class ReverseReranker:
    """Scores passages so the one that sorts last alphabetically wins, to prove it reorders."""

    name = "reverse"

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        self.calls.append((query, len(passages)))
        order = sorted(passages)
        return [float(order.index(p)) for p in passages]


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Store, FakeEmbedder]:
    folder = tmp_path / "docs"
    for name, text in PAGES.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    store, embedder = Store.open(":memory:"), FakeEmbedder()
    index_folder(folder, store, embedder=embedder)
    return store, embedder


def test_keyword_finds_an_identifier_and_records_the_ranks(
    indexed: tuple[Store, FakeEmbedder],
) -> None:
    store, embedder = indexed
    only = SearchOptions(mode="keyword", use_reranker=False)
    (hit,) = search(store, embedder, "max_part_size", k=3, options=only)
    assert hit.file == "guides/limits.md"
    assert hit.keyword_rank == 1 and hit.vector_rank is not None
    assert 0.0 < hit.score <= 1.0  # a cosine, even for a hit found by keyword


def test_hybrid_returns_hits_from_both_lists(indexed: tuple[Store, FakeEmbedder]) -> None:
    store, embedder = indexed
    options = SearchOptions(use_reranker=False)
    hits = search(store, embedder, "BackgroundTasks after returning", k=4, options=options)
    assert hits[0].file == "guides/tasks.md"
    assert hits[0].keyword_rank == 1
    assert {h.file for h in hits} <= set(PAGES)


def test_vector_mode_ignores_the_keyword_index(indexed: tuple[Store, FakeEmbedder]) -> None:
    store, embedder = indexed
    hits = search(store, embedder, "max_part_size", k=4, options=SearchOptions(mode="vector"))
    assert all(h.keyword_rank is None for h in hits)
    assert all(h.vector_rank is not None for h in hits)


def test_a_question_with_no_searchable_words_still_gets_vector_results(
    indexed: tuple[Store, FakeEmbedder],
) -> None:
    store, embedder = indexed
    hits = search(store, embedder, "how do I?", k=2, options=SearchOptions(use_reranker=False))
    assert len(hits) == 2 and all(h.keyword_rank is None for h in hits)


def test_reranker_reorders_the_pool_and_reports_its_best_score(
    indexed: tuple[Store, FakeEmbedder],
) -> None:
    store, embedder = indexed
    reranker = ReverseReranker()
    options = SearchOptions(per_document=None, rerank_pool=3)
    plain = retrieve(
        store, embedder, "browser app origin", 4, options=SearchOptions(use_reranker=False)
    )
    result = retrieve(store, embedder, "browser app origin", 4, reranker=reranker, options=options)
    assert reranker.calls == [("browser app origin", 3)]
    pool = [h.text for h in result.hits[:3]]
    assert pool == sorted(pool, reverse=True)
    assert [h.rerank_score is not None for h in result.hits] == [True, True, True, False]
    assert result.best_rerank == 2.0
    assert result.hits[3].chunk_id == plain.hits[3].chunk_id  # beyond the pool: fused order


def test_use_reranker_false_skips_a_given_reranker(indexed: tuple[Store, FakeEmbedder]) -> None:
    store, embedder = indexed
    reranker = ReverseReranker()
    result = retrieve(
        store, embedder, "cors", 3, reranker=reranker, options=SearchOptions(use_reranker=False)
    )
    assert reranker.calls == [] and result.best_rerank is None


def test_best_similarity_is_the_best_vector_score_whatever_the_final_order(
    indexed: tuple[Store, FakeEmbedder],
) -> None:
    store, embedder = indexed
    reranker = ReverseReranker()
    vector_only = retrieve(
        store, embedder, "browser app origin", 4, options=SearchOptions(mode="vector")
    )
    reranked = retrieve(
        store, embedder, "browser app origin", 4, reranker=reranker, options=SearchOptions()
    )
    assert reranked.best_similarity == pytest.approx(vector_only.best_similarity)
    assert reranked.best_similarity == pytest.approx(vector_only.hits[0].score)


def test_per_document_cap_limits_a_file_in_the_results(tmp_path: Path) -> None:
    store, embedder = Store.open(":memory:"), FakeEmbedder()
    blocks = [
        Block(BlockKind.PARAGRAPH, f"shared term number {i}", (f"T{i}",), paragraph=i)
        for i in range(6)
    ]
    chunks = chunk_blocks("big.md", blocks)
    vectors = [
        VectorRecord(c.id, embedder.name, embedder.embed_documents([c.text])[0]) for c in chunks
    ]
    store.save_document(Document("big.md", "h", DocumentType.MARKDOWN, 1, 1), chunks, vectors)
    other = chunk_blocks(
        "other.md", [Block(BlockKind.PARAGRAPH, "shared term elsewhere", ("O",), paragraph=1)]
    )
    store.save_document(
        Document("other.md", "h2", DocumentType.MARKDOWN, 1, 1),
        other,
        [VectorRecord(other[0].id, embedder.name, embedder.embed_documents([other[0].text])[0])],
    )
    capped = search(
        store, embedder, "shared term", 5, options=SearchOptions(per_document=1, use_reranker=False)
    )
    assert sorted(h.file for h in capped) == ["big.md", "other.md"]
    free = search(
        store,
        embedder,
        "shared term",
        5,
        options=SearchOptions(per_document=None, use_reranker=False),
    )
    assert len(free) == 5


def test_hybrid_respects_filters(indexed: tuple[Store, FakeEmbedder]) -> None:
    store, embedder = indexed
    hits = search(
        store, embedder, "max_part_size", 5, Filters(path_prefix="guides/c"),
        options=SearchOptions(use_reranker=False),
    )  # fmt: skip
    assert [h.file for h in hits] == ["guides/cors.md"]
