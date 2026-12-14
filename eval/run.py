"""Compute retrieval metrics for any search function and write eval/results.md.

Metrics (over the dev questions; held-out ones only with --include-held-out):

* hit rate @5       answerable questions with an expected file among the top 5 hits
* location hit @5   answerable questions where a top-5 hit is in an expected file *and* at the
                    expected location (see ``location_matches``); stricter than the file-level rate
* MRR               mean reciprocal rank of the first expected file within the top 10 hits
* multi-doc @5      multi-document questions with every expected file among the top 5 hits
* citation validity top-5 citations whose file exists and whose location resolves inside it
* correct refusal   unanswerable questions where the system abstained or returned nothing

    uv run python -m eval.run                          # semantic search, writes eval/results.md
    uv run python -m eval.run --include-held-out       # also appends to eval/results-heldout.md
    uv run python -m eval.run --bm25                   # the keyword baseline instead
    uv run python -m eval.run --search pkg.mod:func    # evaluate your own search function

A search function has the signature ``(query: str, k: int) -> SearchResult``.
Never tune against the held-out questions: they are for a final check only. Their scores go to
eval/results-heldout.md, which is only ever appended to, so a normal run cannot overwrite them.
"""

from __future__ import annotations

import argparse
import datetime
import importlib
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from eval.corpus import SEPARATOR, location_exists, normalise
from eval.questions import Question, load_questions
from eval.run_types import SearchFn, SearchResult
from eval.verify_questions import DEFAULT_CORPUS, DEFAULT_QUESTIONS, ROOT

_PARAGRAPH_SUFFIX = re.compile(r"(?: > )?¶\d+$")
K_HIT = 5
K_MRR = 10
DEFAULT_OUT = ROOT / "eval" / "results.md"
DEFAULT_HELDOUT_OUT = ROOT / "eval" / "results-heldout.md"
HELDOUT_TITLE = "# Held-out results"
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
    "",
    "### Eval changelog",
    "",
    "Changes to `eval/questions.jsonl` after milestone 1. Scores before and after a change are",
    "not comparable question for question.",
    "",
    "| Date | Change | Reason |",
    "|---|---|---|",
    "| 2026-12-13 | q41 (email notifications) relabelled from unanswerable to answerable "
    "(howto, `fastapi/tutorial/background-tasks.md`, location `Background Tasks`, key fact "
    "`BackgroundTasks`) | The background-tasks page's opening example is sending an email "
    "notification after the response, so the corpus does answer it. The old ABSENT terms "
    "were too narrow. Found by reading the answers in M4 (ADR 0006). |",
    "| 2026-12-13 | q51 added (Elasticsearch, unanswerable, ABSENT: elasticsearch; opensearch) "
    "| Keeps 10 unanswerable questions. Both terms grep to zero hits in `corpus/`; checked by "
    "`eval.verify_questions`. Total is now 51 (dev 41: 33 answerable, 8 unanswerable). |",
    '| 2026-12-13 | q52 added ("How do I run code after returning a response?", howto, '
    "`fastapi/tutorial/background-tasks.md`, location `Background Tasks`, not a paraphrase); "
    "q04 (password hashing algorithm, an easy direct lookup) removed | q52 was added because "
    "semantic-only search ranked this page 4th or lower in a manual test through Claude Desktop, "
    "so it is a real case the dev set did not cover. q04 is replaced so the totals stay balanced "
    "(51 questions, 10 unanswerable, 10 multi-document, 10 held out; dev 41: 33 answerable, "
    "8 unanswerable). Scores before and after are not comparable. |",
    "| 2026-12-14 | q53 to q60 added (multi-document, each a release-notes entry plus the "
    "page that documents the feature); q07, q10, q13, q16, q17, q18, q20, q28 removed "
    "(single-document questions that ranked first with every search mode) | Dev multi- "
    "document questions go from 8 to 16 so a change of 1 question moves the rate by 0.06 "
    "instead of 0.125. Totals stay 51 (dev 41: 33 answerable, 8 unanswerable; 18 multi- "
    "document, 10 held-out). Scores before and after are not comparable; the ablation reruns "
    "every setup on the new set. |",
    "| 2026-12-14 | q45 (built-in response caching decorator) kept as unanswerable; no label "
    "change | Re-read in the M7 follow-ups because every run answered it. The corpus never says "
    "whether FastAPI has a response-caching decorator (`cache` appears only for dependency "
    'caching and CI), so the label is right. The model answers "No ... only a per-request '
    'dependency cache" from general knowledge and cites the 0.28.0 release note, which supports '
    "only the dependency-cache half. That is an unsupported negative claim, a model fault, not a "
    "label fault: it is on the regression list below. |",
    "",
    "### Known answer failures (regression list)",
    "",
    "Questions the pipeline answers although the corpus cannot support the answer. Relabelling "
    "would hide them; they are tracked so a prompt change that fixes or worsens them is visible.",
    "",
    "| Question | Failure | Since |",
    "|---|---|---|",
    "| q45 | Asserts a negative (no response-caching decorator) from outside knowledge and cites "
    "a release-note chunk that supports only the dependency-cache part | every run since M4 |",
]


@dataclass
class Report:
    label: str
    questions: int = 0
    answerable: int = 0
    hits: int = 0
    location_hits: int = 0
    reciprocal_rank_sum: float = 0.0
    multi_doc: int = 0
    multi_doc_complete: int = 0
    multi_doc_location_complete: int = 0
    citations: int = 0
    valid_citations: int = 0
    unanswerable: int = 0
    correct_refusals: int = 0
    false_refusals: int = 0
    by_type: dict[str, tuple[int, int]] = field(default_factory=lambda: {})
    by_style: dict[str, tuple[int, int]] = field(default_factory=lambda: {})
    missed: list[str] = field(default_factory=lambda: [])
    location_missed: list[str] = field(default_factory=lambda: [])
    wrongly_answered: list[str] = field(default_factory=lambda: [])

    @property
    def hit_rate(self) -> float:
        return _ratio(self.hits, self.answerable)

    @property
    def location_hit_rate(self) -> float:
        return _ratio(self.location_hits, self.answerable)

    @property
    def multi_doc_location_rate(self) -> float:
        return _ratio(self.multi_doc_location_complete, self.multi_doc)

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


def location_matches(file: str, hit_location: str, expected_location: str) -> bool:
    """Does a hit's location point at the expected one?

    Markdown: the same heading path, or a section nested inside it (a chunk under a subheading of
    the expected section still answers from that section). PDF: the same page. DOCX: the same
    heading path; the paragraph number is ignored because a chunk spans several paragraphs and
    cites only its first.
    """
    if file.endswith(".docx"):
        hit_location = _without_paragraph(hit_location)
        expected_location = _without_paragraph(expected_location)
    hit, expected = normalise(hit_location), normalise(expected_location)
    return bool(hit) and (hit == expected or hit.startswith(expected + SEPARATOR))


def _without_paragraph(location: str) -> str:
    return _PARAGRAPH_SUFFIX.sub("", location)


def hits_at_expected_locations(
    result: SearchResult, expected: Sequence[tuple[str, str]], k: int
) -> list[bool]:
    """For each expected (file, location), is some top-k hit at that file and location?"""
    return [
        any(
            hit.file == file and location_matches(file, hit.location, location)
            for hit in result.hits[:k]
        )
        for file, location in expected
    ]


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
        located = hits_at_expected_locations(
            result,
            list(zip(question.expected_files, question.expected_location, strict=True)),
            K_HIT,
        )
        if any(located):
            report.location_hits += 1
        else:
            report.location_missed.append(question.id)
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
            report.multi_doc_location_complete += all(located)
    report.by_type = {kind: (counts[0], counts[1]) for kind, counts in sorted(by_type.items())}
    report.by_style = {kind: (counts[0], counts[1]) for kind, counts in sorted(by_style.items())}
    return report


def _pct(numerator: float, denominator: int) -> str:
    return f"{_ratio(numerator, denominator):.3f} ({numerator:g}/{denominator})"


def render_table(report: Report) -> str:
    rows = [
        ("Hit rate @5 (correct file)", _pct(report.hits, report.answerable)),
        (
            "Location hit @5 (correct file and page/section)",
            _pct(report.location_hits, report.answerable),
        ),
        ("MRR @10", f"{report.mrr:.3f} (over {report.answerable} answerable)"),
        ("Multi-document, all files in top 5", _pct(report.multi_doc_complete, report.multi_doc)),
        (
            "Multi-document, all locations in top 5",
            _pct(report.multi_doc_location_complete, report.multi_doc),
        ),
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
    if report.location_missed:
        lines += [
            "",
            f"Location missed (no hit at an expected page/section in top {K_HIT}): "
            f"{', '.join(report.location_missed)}",
        ]
    if report.wrongly_answered:
        lines += ["", f"Answered but should refuse: {', '.join(report.wrongly_answered)}"]
    return "\n".join(lines)


def render_markdown(
    dev: Report,
    corpus: Path,
    comparison: str | None = None,
    answers: str | None = None,
    ablation: str | None = None,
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
        "## Held-out questions",
        "",
        "Never scored by this file. They are a final check, must not be used for tuning, and "
        "their results live in `eval/results-heldout.md` (append-only; written only with "
        "`--include-held-out`).",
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
    if ablation:
        parts += [
            "## Retrieval ablation (dev questions only)",
            "",
            "Written by `python -m eval.ablation`; reasoning and the chosen pipeline: ADR 0009.",
            "",
            ABLATION_START,
            ablation.strip(),
            ABLATION_END,
            "",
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
    if answers:
        parts += [ANSWERS_START, answers.strip(), ANSWERS_END, ""]
    return "\n".join(parts)


ABLATION_START = "<!-- ablation:start -->"
ABLATION_END = "<!-- ablation:end -->"
ANSWERS_START = "<!-- answers:start -->"
ANSWERS_END = "<!-- answers:end -->"


def extract_section(text: str, start_marker: str, end_marker: str) -> str | None:
    """The block between two markers, so a retrieval run keeps what other scripts wrote."""
    start, end = text.find(start_marker), text.find(end_marker)
    if start < 0 or end < start:
        return None
    return text[start + len(start_marker) : end].strip()


def extract_answers_section(text: str) -> str | None:
    """The answer-evaluation block written by ``eval.answers``."""
    return extract_section(text, ANSWERS_START, ANSWERS_END)


def replace_section(text: str, start_marker: str, end_marker: str, body: str) -> str:
    """Put ``body`` between the markers (adding them at the end if missing)."""
    block = f"{start_marker}\n{body.strip()}\n{end_marker}"
    start, end = text.find(start_marker), text.find(end_marker)
    if start >= 0 and end > start:
        return text[:start] + block + text[end + len(end_marker) :]
    return text.rstrip("\n") + "\n\n" + block + "\n"


def render_heldout_run(report: Report, corpus: Path) -> str:
    """One held-out run as a Markdown section (newest runs go on top of the file)."""
    today = datetime.date.today().isoformat()
    return "\n".join(
        [
            f"## {today}: {report.label}",
            "",
            f"{report.questions} questions ({report.answerable} answerable, "
            f"{report.unanswerable} unanswerable) over `{corpus.name}/`. Final check only; do not "
            "tune against these.",
            "",
            render_table(report),
            "",
        ]
    )


def append_heldout(path: Path, section: str) -> None:
    """Add a run under the title and keep every earlier run: results are never overwritten."""
    previous = path.read_text(encoding="utf-8") if path.exists() else ""
    body = previous.removeprefix(HELDOUT_TITLE).lstrip("\n") if previous else ""
    path.write_text(f"{HELDOUT_TITLE}\n\n{section}\n{body}".rstrip("\n") + "\n", encoding="utf-8")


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
    parser.add_argument("--search", help="package.module:function; default is the full pipeline")
    parser.add_argument("--bm25", action="store_true", help="use the chunk-level BM25 baseline")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="index for the chunk baseline")
    parser.add_argument(
        "--file-baseline", action="store_true", help="use the milestone 1 file-level baseline"
    )
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--include-held-out",
        action="store_true",
        help="also score held-out and append the run to --heldout-out (never to --out)",
    )
    parser.add_argument("--heldout-out", type=Path, default=DEFAULT_HELDOUT_OUT)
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
        from docs_index.settings import Settings
        from eval.pipeline import default_search

        search = default_search(args.db)
        settings = Settings()
        label = f"hybrid search (FTS5 keyword + {DEFAULT_MODEL}, RRF, cap 3 per file)"
        if settings.rerank_enabled:
            label += f" + {settings.rerank_model} rerank"

    questions = load_questions(args.questions)
    dev = evaluate([q for q in questions if not q.held_out], search, args.corpus, label)
    existing = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
    text = render_markdown(
        dev,
        args.corpus,
        COMPARISON.read_text(encoding="utf-8") if COMPARISON.exists() else None,
        extract_answers_section(existing),
        extract_section(existing, ABLATION_START, ABLATION_END),
    )
    args.out.write_text(text, encoding="utf-8")
    if args.include_held_out:
        held = evaluate([q for q in questions if q.held_out], search, args.corpus, label)
        append_heldout(args.heldout_out, render_heldout_run(held, args.corpus))
        print(f"appended held-out run to {args.heldout_out}")
    print(render_table(dev))
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
