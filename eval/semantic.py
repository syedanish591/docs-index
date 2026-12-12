"""Adapter: the product's semantic search as an ``eval.run`` search function."""

from __future__ import annotations

from pathlib import Path

from docs_index.embeddings import DEFAULT_MODEL, DEFAULT_MODEL_DIR, Embedder, FastEmbedder
from docs_index.search import search
from docs_index.store import Store
from eval.run_types import Hit, SearchFn, SearchResult


def semantic_search(db: Path, embedder: Embedder | None = None) -> SearchFn:
    """A search function over the index at ``db``. No abstention yet (milestone 4+)."""
    store = Store.open(db)
    model = embedder or FastEmbedder(DEFAULT_MODEL, DEFAULT_MODEL_DIR)

    def run(query: str, k: int) -> SearchResult:
        hits = search(store, model, query, k)
        return SearchResult(hits=[Hit(h.file, h.location, h.score) for h in hits])

    return run
