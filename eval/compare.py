"""Dev-set comparison of embedding models and chunk settings (never touches held-out questions).

    uv run python -m eval.compare stage1 --cell bge:BAAI/bge-small-en-v1.5:500:200 ...

Each ``--cell label:model:chunk_tokens:min_chunk_chars`` builds a fresh index and a fresh embedding
cache (so index time is cold), scores the dev questions with semantic search and with the BM25
baseline over the same chunks, and stores the row in ``eval/comparison.json``. Re-running a label
replaces its row. ``--render`` rewrites ``eval/comparison.md`` from the JSON.
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from docs_index.chunker import ChunkConfig
from docs_index.embeddings import DEFAULT_MODEL_DIR, CachedEmbedder, FastEmbedder
from docs_index.indexer import index_folder
from docs_index.store import Store
from eval.baseline import ChunkBM25
from eval.questions import load_questions
from eval.run import Report, evaluate
from eval.run_types import SearchFn, SearchResult
from eval.semantic import semantic_search
from eval.verify_questions import DEFAULT_CORPUS, DEFAULT_QUESTIONS, ROOT

WORK = ROOT / ".docs-index" / "compare"
JSON_PATH = ROOT / "eval" / "comparison.json"
MD_PATH = ROOT / "eval" / "comparison.md"
DIRECT, PARAPHRASE = "direct (source wording)", "paraphrase (plain wording)"


@dataclass
class Row:
    label: str
    model: str
    chunk_tokens: int
    min_chunk_chars: int
    chunks: int
    index_seconds: float
    db_mb: float
    p50_ms: float
    p95_ms: float
    hit5: float
    mrr: float
    direct_hit5: float
    paraphrase_hit5: float
    multi_doc: float
    bm25_hit5: float
    bm25_mrr: float
    bm25_direct_hit5: float
    bm25_paraphrase_hit5: float
    bm25_multi_doc: float


def _style(report: Report, style: str) -> float:
    hits, total = report.by_style.get(style, (0, 0))
    return hits / total if total else 0.0


def run_cell(spec: str) -> Row:
    label, model, tokens, min_chars = spec.split(":")
    config = ChunkConfig(
        target_tokens=int(tokens),
        max_tokens=max(800, int(tokens)),
        overlap_tokens=50,
        min_chars=int(min_chars),
    )
    work = WORK / label
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    db = work / "index.db"

    embedder = CachedEmbedder(FastEmbedder(model, DEFAULT_MODEL_DIR), work / "cache.db")
    store = Store.open(db)
    started = time.perf_counter()
    report = index_folder(DEFAULT_CORPUS, store, config, embedder)
    seconds = time.perf_counter() - started
    if report.failed:
        raise RuntimeError(f"indexing failures: {report.failures}")
    chunks, db_bytes = len(store.chunk_sizes()), store.database_bytes()
    store.close()

    questions = [q for q in load_questions(DEFAULT_QUESTIONS) if not q.held_out]
    inner = semantic_search(db, embedder)
    timings: list[float] = []

    def timed(query: str, k: int) -> SearchResult:
        start = time.perf_counter()
        result = inner(query, k)
        timings.append((time.perf_counter() - start) * 1000)
        return result

    semantic = evaluate(questions, timed, DEFAULT_CORPUS, label)
    bm25_fn: SearchFn = ChunkBM25(db)
    bm25 = evaluate(questions, bm25_fn, DEFAULT_CORPUS, label)
    cuts = statistics.quantiles(timings, n=100, method="inclusive")
    embedder.close()
    return Row(
        label, model, int(tokens), int(min_chars), chunks, round(seconds, 1),
        round(db_bytes / 1e6, 1), round(statistics.median(timings), 1), round(cuts[94], 1),
        semantic.hit_rate, semantic.mrr, _style(semantic, DIRECT), _style(semantic, PARAPHRASE),
        semantic.multi_doc_rate, bm25.hit_rate, bm25.mrr, _style(bm25, DIRECT),
        _style(bm25, PARAPHRASE), bm25.multi_doc_rate,
    )  # fmt: skip


def render(rows: Sequence[Row]) -> str:
    head = (
        "| Setup | Model | Chunk tokens / min chars | Chunks | Hit@5 | MRR@10 | Direct hit@5 "
        "| Paraphrase hit@5 | Multi-doc | Index time | Query p50 / p95 | DB size |"
    )
    lines = [head, "|" + "---|" * 12]
    for r in rows:
        lines.append(
            f"| {r.label} | {r.model.split('/')[-1]} | {r.chunk_tokens} / {r.min_chunk_chars} "
            f"| {r.chunks} | {r.hit5:.3f} | {r.mrr:.3f} | {r.direct_hit5:.3f} "
            f"| {r.paraphrase_hit5:.3f} | {r.multi_doc:.3f} | {r.index_seconds:.0f} s "
            f"| {r.p50_ms:.0f} / {r.p95_ms:.0f} ms | {r.db_mb:.0f} MB |"
        )
    lines += ["", "BM25 over the same chunks (keyword baseline):", ""]
    lines += [
        "| Setup | Chunks | Hit@5 | MRR@10 | Direct hit@5 | Paraphrase hit@5 | Multi-doc |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r.label} | {r.chunks} | {r.bm25_hit5:.3f} | {r.bm25_mrr:.3f} "
            f"| {r.bm25_direct_hit5:.3f} | {r.bm25_paraphrase_hit5:.3f} | {r.bm25_multi_doc:.3f} |"
        )
    return "\n".join(lines) + "\n"


def load_rows() -> list[Row]:
    if not JSON_PATH.exists():
        return []
    return [Row(**item) for item in json.loads(JSON_PATH.read_text(encoding="utf-8"))]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cell", action="append", default=[], help="label:model:tokens:min_chars")
    args = parser.parse_args(argv)
    rows = {r.label: r for r in load_rows()}
    for spec in args.cell:
        row = run_cell(spec)
        rows[row.label] = row
        JSON_PATH.write_text(json.dumps([asdict(r) for r in rows.values()], indent=1) + "\n")
        print(render([row]), flush=True)
    MD_PATH.write_text(render(list(rows.values())), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
