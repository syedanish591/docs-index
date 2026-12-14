"""Search: keyword (FTS5/BM25) and vector candidates fused by rank, optionally reranked.

The pipeline, each step switchable so the ablation in ``eval/ablation.py`` can measure it:

1. vector top-N (cosine) and keyword top-N (BM25 over heading path + text);
2. reciprocal rank fusion: a chunk scores the sum of ``1 / (RRF_K + rank)`` over the lists that
   contain it, so only ranks matter and the two score scales never have to be compared;
3. a per-document cap, so one long page cannot fill every slot;
4. optionally a cross-encoder rescoring of the best ``rerank_pool`` candidates.

A question with several parts ("Which version added X, and how do I use it?") is split first
(``decompose``); steps 1 and 2 run for each part and the per-part rankings are interleaved
round-robin before the cap, so every part gets a slot near the top. A single-part question takes
exactly the path above.

Every hit carries its cosine ``score`` (1.0 is identical) however it was found; RRF and reranker
scores are orderings, not similarities. The refusal decision in ``answer`` uses the best vector
similarity (``Retrieval.best_similarity``), not these.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from docs_index.decompose import Plan, plan_question
from docs_index.embeddings import Embedder
from docs_index.keyword import match_expression
from docs_index.models import Chunk
from docs_index.rerank import Reranker
from docs_index.store import Filters, Store

__all__ = [
    "MAX_K",
    "MAX_QUERY_CHARS",
    "Filters",
    "ModelMismatchError",
    "Retrieval",
    "SearchHit",
    "SearchOptions",
    "fuse",
    "interleave",
    "retrieve",
    "search",
]

MAX_K = 100
MAX_QUERY_CHARS = 1_000  # every entry point (CLI, answers, MCP) shares this limit
# Default words that mark a changelog document: a path containing any of them (case-insensitive)
# belongs to the changelog stream. The defaults fit most projects' docs ("release-notes.md",
# "CHANGELOG.md", "whats-new/"); override with CHANGELOG_PATH_PATTERNS for another layout, or set it
# to [] to switch the stream off.
CHANGELOG_WORDS = ("release", "changelog", "changes", "history", "whats-new")
CHANGELOG_DEPTH = 3  # chunks a changelog-only stream contributes
DEFAULT_WHOLE_LEAD = 4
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
    decompose: bool = True  # search each part of a multi-part question separately
    vector_weight: float = 1.0  # weight of the vector list in RRF; the keyword list has 1.0
    part_cap: int | None = None  # per-file cap inside each part's ranking (multi-part only)
    keep_whole: bool = True  # a multi-part question's whole text is searched too
    # with keep_whole: its best N hits come before the interleaved parts (chosen on the dev set)
    whole_lead: int = DEFAULT_WHOLE_LEAD
    changelog_stream: bool = True  # "which version" parts also search changelog documents alone
    changelog_paths: tuple[str, ...] = CHANGELOG_WORDS  # path words that mark a changelog document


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


def fuse(
    rankings: Sequence[Sequence[str]],
    k: int = RRF_K,
    weights: Sequence[float] | None = None,
) -> list[tuple[str, float]]:
    """Reciprocal rank fusion of ranked id lists: ``(id, score)`` best first, ties by first list.

    ``weights`` scales each list's contribution (default 1.0 each).
    """
    scores: dict[str, float] = {}
    for position, ranking in enumerate(rankings):
        weight = weights[position] if weights is not None else 1.0
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + weight / (k + rank)
    order = {item: i for i, item in enumerate(dict.fromkeys(i for r in rankings for i in r))}
    return sorted(scores.items(), key=lambda pair: (-pair[1], order[pair[0]]))


def interleave(rankings: Sequence[Sequence[str]]) -> list[str]:
    """Round-robin merge: the best of each list, then the second best of each, and so on."""
    merged: dict[str, None] = {}
    for rank in range(max((len(r) for r in rankings), default=0)):
        for ranking in rankings:
            if rank < len(ranking):
                merged.setdefault(ranking[rank])
    return list(merged)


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
    if len(query) > MAX_QUERY_CHARS:
        raise ValueError(f"query is longer than {MAX_QUERY_CHARS} characters")
    if not 1 <= k <= MAX_K:
        raise ValueError(f"k must be between 1 and {MAX_K}")
    models = store.vector_models()
    if embedder.name not in models:
        found = ", ".join(sorted(models)) or "no vectors"
        raise ModelMismatchError(
            f"the index has {found}, not {embedder.name}; run `docs-index index` with that model"
        )
    plan = plan_question(query) if options.decompose else Plan((query,))
    parts = list(plan.parts)
    n = max(options.candidates, k)
    chunks: dict[str, tuple[Chunk, str]] = {}
    similarity: dict[str, float] = {}
    vector_rank: dict[str, int] = {}
    keyword_rank: dict[str, int] = {}
    rankings: list[list[str]] = []
    best_similarity = 0.0
    vectors: dict[str, list[float]] = {}
    searched = [query, *parts] if plan.multi_part and options.keep_whole else parts
    streams = [(part, filters, None) for part in searched]
    if (
        plan.multi_part
        and options.changelog_stream
        and options.changelog_paths
        and options.mode != "vector"
    ):
        # A "which version ..." part also searches the changelog documents alone, and only the
        # best few of them join the merge, so one stream cannot flood the results.
        only_changelogs = replace(filters or Filters(), path_contains=options.changelog_paths)
        streams += [(q, only_changelogs, CHANGELOG_DEPTH) for q in plan.changelog_queries]
    for part, stream_filters, depth in streams:
        vector = embedder.embed_query(part)
        vectors[part] = vector
        neighbours = store.nearest(vector, embedder.name, n, stream_filters)
        if neighbours and depth is None:
            best_similarity = max(best_similarity, 1.0 - neighbours[0].distance)
        expression = match_expression(part) if options.mode != "vector" else None
        matches = store.keyword(expression, n, stream_filters) if expression else []
        chunks.update({m.chunk.id: (m.chunk, m.citation) for m in matches})
        chunks.update({nb.chunk.id: (nb.chunk, nb.citation) for nb in neighbours})
        similarity.update({nb.chunk.id: 1.0 - nb.distance for nb in neighbours})
        for i, nb in enumerate(neighbours, start=1):
            vector_rank[nb.chunk.id] = min(i, vector_rank.get(nb.chunk.id, i))
        for i, m in enumerate(matches, start=1):
            keyword_rank[m.chunk.id] = min(i, keyword_rank.get(m.chunk.id, i))
        by_vector = [nb.chunk.id for nb in neighbours]
        by_keyword = [m.chunk.id for m in matches]
        if options.mode == "vector":
            rankings.append(by_vector)
        elif options.mode == "keyword":
            rankings.append(by_keyword)
        else:
            fused = fuse([by_keyword, by_vector], weights=[1.0, options.vector_weight])
            rankings.append([item for item, _ in fused])
        if depth is not None:
            rankings[-1] = rankings[-1][:depth]
        if len(parts) > 1 and options.part_cap is not None:
            files = {cid: chunk.document for cid, (chunk, _) in chunks.items()}
            rankings[-1] = cap_per_document(rankings[-1], files, options.part_cap)
    if plan.multi_part and options.keep_whole and options.whole_lead > 0:
        lead = rankings[0][: options.whole_lead]
        ordered = list(dict.fromkeys(lead + interleave(rankings[1:])))
    else:
        ordered = interleave(rankings)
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
    # A hit found only by keyword gets its cosine to the query it was found for (any part will do).
    for vector in vectors.values():
        similarity.update(store.similarities(vector, embedder.name, missing))
        missing = [cid for cid in missing if cid not in similarity]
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
