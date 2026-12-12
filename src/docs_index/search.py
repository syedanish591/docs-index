"""Semantic search: embed the query, find the nearest stored chunks, return typed results."""

from __future__ import annotations

from dataclasses import dataclass

from docs_index.embeddings import Embedder
from docs_index.store import Filters, Store

__all__ = ["Filters", "ModelMismatchError", "SearchHit", "search"]

MAX_K = 100


class ModelMismatchError(Exception):
    """The index holds no vectors from the model asked for; re-index with that model."""


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: str
    file: str  # path relative to the indexed folder
    location: str  # citation: heading path, page N, or heading path + paragraph
    score: float  # cosine similarity, higher is better (1.0 is identical)
    text: str


def search(
    store: Store,
    embedder: Embedder,
    query: str,
    k: int = 5,
    filters: Filters | None = None,
) -> list[SearchHit]:
    """The ``k`` chunks most similar to ``query``, best first."""
    if not query.strip():
        raise ValueError("query is empty")
    if not 1 <= k <= MAX_K:
        raise ValueError(f"k must be between 1 and {MAX_K}")
    models = store.vector_models()
    if embedder.name not in models:
        found = ", ".join(sorted(models)) or "no vectors"
        raise ModelMismatchError(
            f"the index has {found}, not {embedder.name}; run `docs-index index` with that model"
        )
    neighbours = store.nearest(embedder.embed_query(query), embedder.name, k, filters)
    return [
        SearchHit(n.chunk.id, n.chunk.document, n.citation, 1.0 - n.distance, n.chunk.text)
        for n in neighbours
    ]
