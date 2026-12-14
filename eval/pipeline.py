"""Adapter: the product's search pipeline as an ``eval.run`` search function."""

from __future__ import annotations

from pathlib import Path

from docs_index.embeddings import DEFAULT_MODEL, DEFAULT_MODEL_DIR, Embedder, FastEmbedder
from docs_index.rerank import FastReranker, Reranker
from docs_index.search import SearchOptions, retrieve
from docs_index.settings import Settings
from docs_index.store import Store
from eval.run_types import Hit, SearchFn, SearchResult


def pipeline_search(
    store: Store,
    embedder: Embedder,
    reranker: Reranker | None,
    options: SearchOptions,
) -> SearchFn:
    """A search function running ``options`` over an open store. No abstention (see answers)."""

    def run(query: str, k: int) -> SearchResult:
        found = retrieve(store, embedder, query, k, reranker=reranker, options=options)
        return SearchResult(hits=[Hit(h.file, h.location, h.score) for h in found.hits])

    return run


def default_search(db: Path) -> SearchFn:
    """The pipeline users get: ``SearchOptions()`` and the reranker only if settings enable it."""
    settings = Settings()
    options = SearchOptions()
    reranker = (
        FastReranker(settings.rerank_model, DEFAULT_MODEL_DIR) if settings.rerank_enabled else None
    )
    return pipeline_search(
        Store.open(db), FastEmbedder(DEFAULT_MODEL, DEFAULT_MODEL_DIR), reranker, options
    )
