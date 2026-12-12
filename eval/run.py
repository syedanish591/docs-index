"""Compute retrieval metrics for any search function and write eval/results.md.

Metrics (over the dev questions; held-out ones only with --include-held-out):

* hit rate @5       answerable questions with an expected file among the top 5 hits
* MRR               mean reciprocal rank of the first expected file within the top 10 hits
* multi-doc @5      multi-document questions with every expected file among the top 5 hits
* citation validity top-5 citations whose file exists and whose location resolves inside it
* correct refusal   unanswerable questions where the system abstained or returned nothing

    uv run python -m eval.run                          # semantic search, writes eval/results.md
    uv run python -m eval.run --bm25                   # the keyword baseline instead
    uv run python -m eval.run --search pkg.mod:func    # evaluate your own search function

A search function has the signature ``(query: str, k: int) -> SearchResult``.
Never tune against the held-out questions: they are for a final check only.
"""

from __future__ import annotations

import argparse
import importlib
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from eval.corpus import location_exists
from eval.questions import Question, load_questions
from eval.run_types import SearchFn, SearchResult
from eval.verify_questions import DEFAULT_CORPUS, DEFAULT_QUESTIONS, ROOT

K_HIT = 5
K_MRR = 10
DEFAULT_OUT = ROOT / "eval" / "results.md"
DEFAULT_DB = ROOT / ".docs-index" / "index.db"
COMPARISON = ROOT / "eval" / "comparison.md"


# Earlier runs, kept here because this file is regenerated on every run.
HISTORY = [
    "",
    "### Earlier runs (dev questions)",
    "",
    "| Commit | Search | Hit rate @5 | MRR @10 | Citation validity |",
    "|---|---|---|---|---|",
    "| 2cb95a2 (M1) | file-level BM25 | 0.781 (25/32) | 0.610 | 0.000 (0/200) |",
    "| fa9e184 (M2, PR #4) | chunk-level BM25, 2146 chunks | 0.844 (27/32) | 0.763 "
    "| 1.000 (200/200) |",
    "| M2 code includes | chunk-level BM25, 2187 chunks, code inlined | 0.844 (27/32) "
    "| 0.773 | 1.000 (200/200) |",
    "| M3 (this run) | bge-small-en-v1.5, 300-token chunks, 2530 chunks | 0.938 (30/32) "
    "| 0.876 | 1.000 (200/200) |",
]


@dataclass
class Report:
    label: str
    questions: int = 0
    answerable: int = 0
    hits: int = 0
    reciprocal_rank_sum: float = 0.0
    multi_doc: int = 0
    multi_doc_complete: int = 0
    citations: int = 0
    valid_citations: int = 0
    unanswerable: int = 0
    correct_refusals: int = 0
    false_refusals: int = 0
    by_type: dict[str, tuple[int, int]] = field(default_factory=lambda: {})
    by_style: dict[str, tuple[int, int]] = field(default_factory=lambda: {})
    missed: list[str] = field(default_factory=lambda: [])
    wrongly_answered: list[str] = field(default_factory=lambda: [])

    @property
    def hit_rate(self) -> float:
        return _ratio(self.hits, self.answerable)

    @property
    def mrr(self) -> float:
        return _ratio(self.reciprocal_rank_sum, self.answerable)

    @property
    def multi_doc_rate(self) -> float:
        return _ratio(self.multi_doc_complete, self.multi_doc)

    @property
    def citation_validity(self) -> float:
        return _ratio(self.valid_citations, self.citations)

    @property
    def correct_refusal_rate(self) -> float:
        return _ratio(self.correct_refusals, self.unanswerable)

    @property
    def false_refusal_rate(self) -> float:
        return _ratio(self.false_refusals, self.answerable)


def _ratio(numerator: float, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def first_expected_rank(result: SearchResult, expected: Sequence[str], k: int) -> int | None:
    """1-based rank of the first hit whose file is expected, or None."""
    for rank, hit in enumerate(result.hits[:k], start=1):
        if hit.file in expected:
            return rank
    return None


def citation_is_valid(corpus: Path, file: str, location: str) -> bool:
    """A citation is valid when the file exists and the location resolves inside it."""
    path = corpus / file
    return bool(location) and path.is_file() and location_exists(path, location)


def evaluate(
    questions: Sequence[Question], search: SearchFn, corpus: Path, label: str = "run"
) -> Report:
    report = Report(label=label)
    by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # type -> [hits, total]
    by_style: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for question in questions:
        report.questions += 1
        result = search(question.question, K_MRR)
        for hit in result.hits[:K_HIT]:
            report.citations += 1
            report.valid_citations += citation_is_valid(corpus, hit.file, hit.location)
        refused = result.abstained or not result.hits
        if not question.answerable:
            report.unanswerable += 1
            if refused:
                report.correct_refusals += 1
            else:
                report.wrongly_answered.append(question.id)
            continue
        report.answerable += 1
        report.false_refusals += refused
        rank_5 = first_expected_rank(result, question.expected_files, K_HIT)
        rank_10 = first_expected_rank(result, question.expected_files, K_MRR)
        style = "paraphrase (plain wording)" if question.paraphrase else "direct (source wording)"
        by_type[question.type][1] += 1
        by_style[style][1] += 1
        if rank_5 is not None:
            report.hits += 1
            by_type[question.type][0] += 1
            by_style[style][0] += 1
        else:
            report.missed.append(question.id)
        if rank_10 is not None:
            report.reciprocal_rank_sum += 1 / rank_10
        if question.multi_doc:
            report.multi_doc += 1
            top = {hit.file for hit in result.hits[:K_HIT]}
            report.multi_doc_complete += set(question.expected_files) <= top
    report.by_type = {kind: (counts[0], counts[1]) for kind, counts in sorted(by_type.items())}
    report.by_style = {kind: (counts[0], counts[1]) for kind, counts in sorted(by_style.items())}
    return report


def _pct(numerator: float, denominator: int) -> str:
    return f"{_ratio(numerator, denominator):.3f} ({numerator:g}/{denominator})"


def render_table(report: Report) -> str:
    rows = [
        ("Hit rate @5", _pct(report.hits, report.answerable)),
        ("MRR @10", f"{report.mrr:.3f} (over {report.answerable} answerable)"),
        ("Multi-document, all files in top 5", _pct(report.multi_doc_complete, report.multi_doc)),
        ("Citation validity", _pct(report.valid_citations, report.citations)),
        ("Correct refusal rate", _pct(report.correct_refusals, report.unanswerable)),
        ("False refusal rate (answerable)", _pct(report.false_refusals, report.answerable)),
    ]
    lines = ["| Metric | Value |", "|---|---|"]
    lines += [f"| {name} | {value} |" for name, value in rows]
    lines += ["", "| Question type | Hit rate @5 |", "|---|---|"]
    lines += [f"| {kind} | {_pct(hits, total)} |" for kind, (hits, total) in report.by_type.items()]
    lines += ["", "| Question wording | Hit rate @5 |", "|---|---|"]
    lines += [
        f"| {kind} | {_pct(hits, total)} |" for kind, (hits, total) in report.by_style.items()
    ]
    if report.missed:
        lines += ["", f"Missed (no expected file in top {K_HIT}): {', '.join(report.missed)}"]
    if report.wrongly_answered:
        lines += ["", f"Answered but should refuse: {', '.join(report.wrongly_answered)}"]
    return "\n".join(lines)


def render_markdown(
    dev: Report, held_out: Report | None, corpus: Path, comparison: str | None = None
) -> str:
    documents = sum(1 for p in corpus.rglob("*") if p.suffix in {".md", ".pdf", ".docx"})
    parts = [
        "# Evaluation results",
        "",
        f"Search under test: **{dev.label}**",
        f"Corpus: `{corpus.name}/`, {documents} documents (FastAPI 0.168.0 docs, see "
        "`corpus/SOURCES.md`).",
        "",
        f"## Dev questions ({dev.questions}: {dev.answerable} answerable, "
        f"{dev.unanswerable} unanswerable)",
        "",
        render_table(dev),
        "",
    ]
    if held_out is None:
        parts += [
            "## Held-out questions",
            "",
            "Not evaluated in this run. They are reserved for a final check and must never be "
            "used for tuning (`--include-held-out` to score them).",
            "",
        ]
    else:
        parts += [
            f"## Held-out questions ({held_out.questions}: {held_out.answerable} answerable, "
            f"{held_out.unanswerable} unanswerable)",
            "",
            "Final check only. Do not tune against these.",
            "",
            render_table(held_out),
            "",
        ]
    if comparison:
        parts += [
            "## Model and chunk-setting comparison (dev questions only)",
            "",
            "Written by `python -m eval.compare`; every row is a fresh index and a cold embedding "
            "cache. Reasoning and the chosen defaults: ADR 0005.",
            "",
            comparison,
        ]
    parts += [
        "## Notes",
        "",
        "- Citation validity is strict: a citation needs a file that exists and a location "
        "(heading path, page or paragraph) that resolves inside it. A search that cites files "
        "only scores 0.",
        "- The baseline is a BM25 keyword search with no embeddings and no abstention threshold. "
        "It shows the floor the real retriever has to beat. Since milestone 2 it ranks the stored "
        "chunks (heading path + text) and cites file + location; before that it ranked whole "
        "files and cited no location.",
        "- Chunk hits are not de-duplicated by file: several chunks of one file can fill the "
        "top 5, which makes hit rate @5 and multi-document stricter than at file level.",
        *HISTORY,
        "",
    ]
    return "\n".join(parts)


def load_search(spec: str) -> SearchFn:
    """Resolve ``package.module:function`` to a search function."""
    module_name, _, attribute = spec.partition(":")
    if not module_name or not attribute:
        raise ValueError("--search must look like 'package.module:function'")
    function = getattr(importlib.import_module(module_name), attribute)
    if not callable(function):
        raise ValueError(f"{spec} is not callable")
    return function  # type: ignore[no-any-return]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compute retrieval metrics.")
    parser.add_argument("--search", help="package.module:function; default is semantic search")
    parser.add_argument("--bm25", action="store_true", help="use the chunk-level BM25 baseline")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="index for the chunk baseline")
    parser.add_argument(
        "--file-baseline", action="store_true", help="use the milestone 1 file-level baseline"
    )
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--include-held-out", action="store_true", help="also score held-out")
    args = parser.parse_args(argv)

    if args.search:
        search, label = load_search(args.search), args.search
    elif args.file_baseline:
        from eval.baseline import FileBM25

        search, label = FileBM25(args.corpus), "baseline: file-level BM25 (pure Python)"
    elif args.bm25:
        from eval.baseline import ChunkBM25

        search, label = ChunkBM25(args.db), "baseline: chunk-level BM25 over the stored chunks"
    else:
        from docs_index.embeddings import DEFAULT_MODEL
        from eval.semantic import semantic_search

        search, label = semantic_search(args.db), f"semantic search, {DEFAULT_MODEL}"

    questions = load_questions(args.questions)
    dev = evaluate([q for q in questions if not q.held_out], search, args.corpus, label)
    held = (
        evaluate([q for q in questions if q.held_out], search, args.corpus, label)
        if args.include_held_out
        else None
    )
    text = render_markdown(
        dev,
        held,
        args.corpus,
        COMPARISON.read_text(encoding="utf-8") if COMPARISON.exists() else None,
    )
    args.out.write_text(text, encoding="utf-8")
    print(render_table(dev))
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
