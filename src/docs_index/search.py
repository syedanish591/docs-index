"""Search: keyword (FTS5/BM25) and vector candidates fused by rank, optionally reranked.

The pipeline, each step switchable so the ablation in ``eval/ablation.py`` can measure it:

1. vector top-N (cosine) and keyword top-N (BM25 over heading path + text);
2. reciprocal rank fusion: a chunk scores the sum of ``1 / (RRF_K + rank)`` over the lists that
   contain it, so only ranks matter and the two score scales never have to be compared;
3. a per-document cap, so one long page cannot fill every slot;
4. optionally a cross-encoder rescoring of the best ``rerank_pool`` candidates.

Every hit carries its cosine ``score`` (1.0 is identical) however it was found; RRF and reranker
scores are orderings, not similarities. The refusal decision in ``answer`` uses the best vector
similarity (``Retrieval.best_similarity``), not these.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from docs_index.embeddings import Embedder
from docs_index.keyword import match_expression
from docs_index.rerank import Reranker
from docs_index.store import Filters, Store

__all__ = [
    "Filters",
    "ModelMismatchError",
    "Retrieval",
    "SearchHit",
    "SearchOptions",
    "fuse",
    "retrieve",
    "search",
]

MAX_K = 100
RRF_K = 60  # the constant from the original RRF paper; it flattens the head of each list
Mode = Literal["vector", "keyword", "hybrid"]


class ModelMismatchError(Exception):
    """The index holds no vectors from the model asked for; re-index with that model."""


@dataclass(frozen=True, slots=True)
class SearchOptions:
    """How to search. The defaults are the pipeline chosen by the ablation (ADR 0009)."""

    mode: Mode = "hybrid"
    candidates: int = 50  # taken from each of the keyword and vector lists
    per_document: int | None = 3  # at most this many hits per file (None: no cap)
    rerank_pool: int = 30  # how many of the best candidates the reranker rescores
    use_reranker: bool = True  # ignored when no reranker is passed


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: str
    file: str  # path relative to the indexed folder
    location: str  # citation: heading path, page N, or heading path + paragraph
    score: float  # cosine similarity to the query, higher is better (1.0 is identical)
    text: str
    vector_rank: int | None = None  # 1-based rank in the vector list, None if not in it
    keyword_rank: int | None = None  # 1-based rank in the keyword list, None if not in it
    rerank_score: float | None = None  # cross-encoder score, None if not reranked


@dataclass(frozen=True, slots=True)
class Retrieval:
    hits: list[SearchHit]  # best first
    best_similarity: float  # highest cosine among all vector candidates; 0.0 if none
    best_rerank: float | None  # highest cross-encoder score among reranked candidates


def fuse(rankings: Sequence[Sequence[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    """Reciprocal rank fusion of ranked id lists: ``(id, score)`` best first, ties by first list."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    order = {item: i for i, item in enumerate(dict.fromkeys(i for r in rankings for i in r))}
    return sorted(scores.items(), key=lambda pair: (-pair[1], order[pair[0]]))


def cap_per_document(ids: Sequence[str], files: Mapping[str, str], cap: int | None) -> list[str]:
    """Keep the order, but at most ``cap`` ids from any one file."""
    if cap is None:
        return list(ids)
    taken: dict[str, int] = {}
    kept: list[str] = []
    for item in ids:
        file = files[item]
        if taken.get(file, 0) < cap:
            taken[file] = taken.get(file, 0) + 1
            kept.append(item)
    return kept


def retrieve(
    store: Store,
    embedder: Embedder,
    query: str,
    k: int = 5,
    filters: Filters | None = None,
    *,
    reranker: Reranker | None = None,
    options: SearchOptions | None = None,
) -> Retrieval:
    """Run the pipeline; returns the top ``k`` hits and the scores the refusal decision needs."""
    options = options or SearchOptions()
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
    vector = embedder.embed_query(query)
    n = max(options.candidates, k)

    neighbours = store.nearest(vector, embedder.name, n, filters)
    best_similarity = 1.0 - neighbours[0].distance if neighbours else 0.0
    expression = match_expression(query) if options.mode != "vector" else None
    matches = store.keyword(expression, n, filters) if expression else []

    chunks = {m.chunk.id: (m.chunk, m.citation) for m in matches}
    chunks.update({nb.chunk.id: (nb.chunk, nb.citation) for nb in neighbours})
    similarity = {nb.chunk.id: 1.0 - nb.distance for nb in neighbours}
    vector_rank = {nb.chunk.id: i for i, nb in enumerate(neighbours, start=1)}
    keyword_rank = {m.chunk.id: i for i, m in enumerate(matches, start=1)}

    if options.mode == "vector":
        ordered = [nb.chunk.id for nb in neighbours]
    elif options.mode == "keyword":
        ordered = [m.chunk.id for m in matches]
    else:
        ordered = [item for item, _ in fuse([list(keyword_rank), list(vector_rank)])]
    files = {cid: chunk.document for cid, (chunk, _) in chunks.items()}
    ordered = cap_per_document(ordered, files, options.per_document)

    rerank_scores: dict[str, float] = {}
    if reranker is not None and options.use_reranker and ordered:
        pool = ordered[: options.rerank_pool]
        scores = reranker.score(query, [chunks[cid][0].text for cid in pool])
        rerank_scores = dict(zip(pool, scores, strict=True))
        # Reranked candidates first, best score first; the rest keep their fused order.
        pool.sort(key=lambda cid: -rerank_scores[cid])
        ordered = pool + ordered[len(pool) :]
    top = ordered[:k]

    missing = [cid for cid in top if cid not in similarity]
    similarity.update(store.similarities(vector, embedder.name, missing))
    hits = [
        SearchHit(
            cid,
            chunks[cid][0].document,
            chunks[cid][1],
            similarity.get(cid, 0.0),
            chunks[cid][0].text,
            vector_rank.get(cid),
            keyword_rank.get(cid),
            rerank_scores.get(cid),
        )
        for cid in top
    ]
    best_rerank = max(rerank_scores.values()) if rerank_scores else None
    return Retrieval(hits, best_similarity, best_rerank)


def search(
    store: Store,
    embedder: Embedder,
    query: str,
    k: int = 5,
    filters: Filters | None = None,
    *,
    reranker: Reranker | None = None,
    options: SearchOptions | None = None,
) -> list[SearchHit]:
    """The ``k`` best chunks for ``query``, best first."""
    return retrieve(store, embedder, query, k, filters, reranker=reranker, options=options).hits
