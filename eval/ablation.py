"""Ablation of the retrieval pipeline on the dev questions (never touches held-out ones).

Every row is the product's own ``retrieve`` with different options over the same index, so the
rows differ only in the component being tested. Tokenizer rows run over a temporary copy of the
index whose keyword table was rebuilt with another tokenizer. Latency is the whole query (embed the
question, search, fuse, rerank) on this machine, p50 and p95 over the dev questions after a warm-up.

    uv run python -m eval.ablation            # prints tables and writes them into eval/results.md
    uv run python -m eval.ablation --no-write
"""

from __future__ import annotations

import argparse
import contextlib
import sqlite3
import statistics
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from docs_index import store as store_module
from docs_index.embeddings import DEFAULT_MODEL, DEFAULT_MODEL_DIR, Embedder, FastEmbedder
from docs_index.rerank import DEFAULT_RERANK_MODEL, FastReranker, Reranker
from docs_index.search import SearchOptions
from docs_index.store import Store
from eval.pipeline import pipeline_search
from eval.questions import Question, load_questions
from eval.run import (
    ABLATION_END,
    ABLATION_START,
    DEFAULT_DB,
    DEFAULT_OUT,
    Report,
    evaluate,
    first_expected_rank,
    replace_section,
)
from eval.run_types import SearchResult
from eval.verify_questions import DEFAULT_CORPUS, DEFAULT_QUESTIONS

DIRECT, PARAPHRASE = "direct (source wording)", "paraphrase (plain wording)"
TRACKED = "q52"


@dataclass
class Row:
    label: str
    report: Report
    tracked_rank: int | None  # rank of the expected file for the tracked question (k=50)
    p50_ms: float
    p95_ms: float


def _style(report: Report, name: str) -> str:
    hits, total = report.by_style.get(name, (0, 0))
    return f"{hits / total:.3f}" if total else "-"


def run_config(
    label: str,
    store: Store,
    embedder: Embedder,
    reranker: Reranker | None,
    options: SearchOptions,
    questions: Sequence[Question],
    corpus: Path,
) -> Row:
    search = pipeline_search(store, embedder, reranker, options)
    for question in questions[:3]:  # warm-up: model loading and caches stay out of the timings
        search(question.question, 10)
    timings: list[float] = []

    def timed(query: str, k: int) -> SearchResult:
        start = time.perf_counter()
        result = search(query, k)
        timings.append((time.perf_counter() - start) * 1000)
        return result

    report = evaluate(questions, timed, corpus, label)
    tracked = next((q for q in questions if q.id == TRACKED), None)
    rank = (
        first_expected_rank(search(tracked.question, 50), tracked.expected_files, 50)
        if tracked
        else None
    )
    timings.sort()
    return Row(
        label,
        report,
        rank,
        statistics.median(timings),
        timings[int(0.95 * (len(timings) - 1))],
    )


def render_rows(rows: Sequence[Row]) -> str:
    lines = [
        "| Setup | Hit@5 | MRR@10 | Location hit@5 | Direct hit@5 | Paraphrase hit@5 "
        "| Multi-doc (files / locations) | q52 rank | Query p50 / p95 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        r = row.report
        rank = str(row.tracked_rank) if row.tracked_rank is not None else ">50"
        lines.append(
            f"| {row.label} | {r.hit_rate:.3f} ({r.hits}/{r.answerable}) | {r.mrr:.3f} "
            f"| {r.location_hit_rate:.3f} ({r.location_hits}/{r.answerable}) "
            f"| {_style(r, DIRECT)} | {_style(r, PARAPHRASE)} "
            f"| {r.multi_doc_rate:.3f} / {r.multi_doc_location_rate:.3f} | {rank} "
            f"| {row.p50_ms:.0f} / {row.p95_ms:.0f} ms |"
        )
    return "\n".join(lines)


@contextlib.contextmanager
def with_tokenizer(db: Path, tokenizer: str) -> Iterator[Store]:
    """A temporary copy of the index whose keyword table uses ``tokenizer``."""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "variant.db"
        source, target = sqlite3.connect(f"file:{db}?mode=ro", uri=True), sqlite3.connect(copy)
        source.backup(target)
        source.close()
        target.close()
        store = Store.open(copy)
        connection = store._db  # pyright: ignore[reportPrivateUsage]
        connection.execute("DROP TABLE chunk_fts")
        connection.execute(
            "CREATE VIRTUAL TABLE chunk_fts USING fts5(heading, body, tokenize = "
            f"'{tokenizer.replace(chr(39), chr(39) * 2)}')"
        )
        connection.execute(
            "INSERT INTO chunk_fts (rowid, heading, body) "
            "SELECT rowid, replace(heading_path, char(31), ' > '), text FROM chunks"
        )
        try:
            yield store
        finally:
            store.close()


@contextlib.contextmanager
def heading_weight(value: float) -> Iterator[None]:
    before = store_module.HEADING_WEIGHT
    store_module.HEADING_WEIGHT = value
    try:
        yield
    finally:
        store_module.HEADING_WEIGHT = before


def build_sections(
    db: Path, questions: Sequence[Question], corpus: Path, only: str | None = None
) -> str:
    embedder = FastEmbedder(DEFAULT_MODEL, DEFAULT_MODEL_DIR)
    small = FastReranker(DEFAULT_RERANK_MODEL, DEFAULT_MODEL_DIR)
    store = Store.open(db)
    base = SearchOptions(per_document=None, use_reranker=False, decompose=False)

    memo: dict[tuple[int, SearchOptions, str | None, float], Row] = {}

    def row(
        label: str, options: SearchOptions, reranker: Reranker | None = None, s: Store = store
    ) -> Row:
        key = (id(s), options, reranker.name if reranker else None, store_module.HEADING_WEIGHT)
        if key not in memo:
            print(f"  {label}", flush=True)
            memo[key] = run_config(label, s, embedder, reranker, options, questions, corpus)
        return replace(memo[key], label=label)

    capped = replace(base, per_document=3)
    parts = replace(capped, decompose=True, keep_whole=False, changelog_stream=False)
    chosen = replace(capped, decompose=True)  # keep_whole, whole_lead 4 and changelog on
    decomposition = [
        row("hybrid + cap 3 (milestone 7)", capped),
        row("weighted RRF, vector 1.5", replace(capped, vector_weight=1.5)),
        row("weighted RRF, vector 2", replace(capped, vector_weight=2.0)),
        row("weighted RRF, vector 3", replace(capped, vector_weight=3.0)),
        row("decomposition, parts only (round-robin)", parts),
        row("decomposition + changelog stream", replace(parts, changelog_stream=True)),
        row(
            "+ whole question as a stream",
            replace(parts, changelog_stream=True, keep_whole=True, whole_lead=0),
        ),
        row("+ whole question's best 4 first (chosen)", chosen),
        row("chosen + weighted RRF, vector 1.5", replace(chosen, vector_weight=1.5)),
        row("chosen + weighted RRF, vector 2", replace(chosen, vector_weight=2.0)),
    ]
    multi = "#### Multi-part questions: weighted RRF and decomposition (cap 3, no reranker)\n\n"
    if only == "decomposition":
        return multi + render_rows(decomposition)

    components = [
        row("vector only (milestone 3)", replace(base, mode="vector")),
        row("keyword only (FTS5 BM25)", replace(base, mode="keyword")),
        row("hybrid (RRF)", base),
        row("hybrid + cap 3 per file", replace(base, per_document=3)),
        row("vector + rerank top 30", replace(base, mode="vector", use_reranker=True), small),
        row(
            "hybrid + cap + rerank top 30", replace(base, per_document=3, use_reranker=True), small
        ),
        row(
            "hybrid + cap + rerank top 20",
            replace(base, per_document=3, rerank_pool=20, use_reranker=True),
            small,
        ),
    ]
    sections = [
        "#### Components (dev questions)",
        "",
        render_rows(components),
        "",
        multi + render_rows(decomposition),
    ]

    tokenizers = [
        ("unicode61", "unicode61"),
        ("unicode61, keeps `.` and `_` in tokens", "unicode61 tokenchars '._'"),
        ("porter + unicode61", "porter unicode61"),
        ("porter + unicode61, keeps `.` and `_`", "porter unicode61 tokenchars '._'"),
    ]
    keyword_rows: list[Row] = []
    hybrid_rows: list[Row] = []
    for name, tokenizer in tokenizers:
        with with_tokenizer(db, tokenizer) as variant:
            keyword_rows.append(
                row(f"keyword only, {name}", replace(base, mode="keyword"), s=variant)
            )
            hybrid_rows.append(row(f"hybrid, {name}", replace(base, per_document=3), s=variant))
    sections += ["", "#### FTS5 tokenizer", "", render_rows(keyword_rows + hybrid_rows)]

    with heading_weight(2.0):
        weights = [row("hybrid + cap, heading weight 2", replace(base, per_document=3))]
    weights.insert(
        0, row("hybrid + cap, heading weight 1 (default)", replace(base, per_document=3))
    )
    sections += ["", "#### Heading weight in BM25", "", render_rows(weights)]

    caps = [
        row(f"hybrid, cap {cap}" if cap else "hybrid, no cap", replace(base, per_document=cap))
        for cap in (None, 4, 3, 2, 1)
    ]
    sections += ["", "#### Per-file cap", "", render_rows(caps)]

    pools = [
        row(
            f"hybrid + cap + rerank top {pool}",
            replace(base, per_document=3, rerank_pool=pool, use_reranker=True),
            small,
        )
        for pool in (10, 20, 30, 50)
    ]
    sections += ["", "#### Rerank pool size", "", render_rows(pools)]

    models = [("Xenova/ms-marco-MiniLM-L-6-v2", small), ("Xenova/ms-marco-MiniLM-L-12-v2", None)]
    model_rows: list[Row] = []
    for name, model in models:
        reranker = model or FastReranker(name, DEFAULT_MODEL_DIR)
        model_rows.append(
            row(
                f"hybrid + cap + rerank top 30, {name.split('/')[1]}",
                replace(base, per_document=3, use_reranker=True),
                reranker,
            )
        )
    sections += ["", "#### Cross-encoder", "", render_rows(model_rows)]
    store.close()
    return "\n".join(sections)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Retrieval ablation on the dev questions.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--only", choices=["decomposition"], help="run one group, print only")
    args = parser.parse_args(argv)
    questions = [q for q in load_questions(args.questions) if not q.held_out]
    body = build_sections(args.db, questions, args.corpus, args.only)
    print(body)
    if not args.no_write and not args.only:
        text = args.out.read_text(encoding="utf-8")
        if ABLATION_START not in text:  # first run: add the section above the notes
            heading = (
                "## Retrieval ablation (dev questions only)\n\nWritten by "
                "`python -m eval.ablation`; reasoning and the chosen pipeline: ADR 0009.\n\n"
            )
            block = f"{heading}{ABLATION_START}\n{ABLATION_END}\n\n"
            text = text.replace("## Notes", block + "## Notes", 1)
        args.out.write_text(
            replace_section(text, ABLATION_START, ABLATION_END, body), encoding="utf-8"
        )
        print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
