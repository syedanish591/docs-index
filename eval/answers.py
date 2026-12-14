"""Evaluate answers end to end: retrieval, LLM, citations, refusal.

Metrics (dev questions by default; held-out ones only with --include-held-out, appended to
eval/results-heldout.md):

* key-fact coverage      share of the question's key facts found in the answer by normalised
                         matching (eval.facts). A refused answerable question scores 0.
* citation validity      citations whose file exists and whose location resolves inside it,
                         checked by eval.corpus, independently of the code that produced them
* correct refusal        unanswerable questions the system declined to answer
* false refusal          answerable questions it declined (a refusal of any kind counts)
* latency, provider      LLM time per answered question and who answered

LLM replies are cached by prompt hash + model, so a re-run costs nothing; requests to each
provider are throttled to stay inside free-tier limits. Needs API keys (``.env``) for a first run.
Exit code: 0 ok, 1 some question got no answer because every provider failed, 2 nothing is
configured, 3 an invalid citation was returned.

    uv run python -m eval.answers                 # dev questions, updates the answers section
    uv run python -m eval.answers --limit 5       # a quick smoke run, results.md untouched
    uv run python -m eval.answers --no-cache      # ask the models again
    uv run python -m eval.answers --providers groq --out /tmp/groq.md   # one provider alone
"""

from __future__ import annotations

import argparse
import datetime
import statistics
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from docs_index.answer import Answer, EscalationPolicy, answer_question, normalise_space
from docs_index.embeddings import DEFAULT_MODEL, DEFAULT_MODEL_DIR, FastEmbedder
from docs_index.llm import DEFAULT_CACHE, AllProvidersFailed, ResponseCache, build_chain
from docs_index.rerank import FastReranker
from docs_index.settings import Settings
from docs_index.store import Store
from eval.facts import coverage
from eval.questions import Question, load_questions
from eval.run import (
    ANSWERS_END,
    ANSWERS_START,
    DEFAULT_DB,
    DEFAULT_HELDOUT_OUT,
    DEFAULT_OUT,
    append_heldout,
    citation_is_valid,
    location_matches,
)
from eval.verify_questions import DEFAULT_CORPUS, DEFAULT_QUESTIONS

AnswerFn = Callable[[str], Answer]


@dataclass
class AnswerReport:
    label: str
    answerable: int = 0
    unanswerable: int = 0
    coverage_sum: float = 0.0
    fully_covered: int = 0
    citations: int = 0
    valid_citations: int = 0
    answered: int = 0  # answerable questions that got an answer
    cited_expected_file: int = 0
    cited_expected_location: int = 0
    correct_refusals: int = 0
    false_refusals: int = 0
    refusal_reasons_unanswerable: Counter[str] = field(default_factory=lambda: Counter())
    refusal_reasons_answerable: Counter[str] = field(default_factory=lambda: Counter())
    latencies: list[float] = field(default_factory=lambda: [])
    providers: Counter[str] = field(default_factory=lambda: Counter())
    cached: int = 0
    llm_calls: int = 0  # questions where the model was asked (not refused on score alone)
    errors: list[str] = field(default_factory=lambda: [])
    wrongly_answered: list[str] = field(default_factory=lambda: [])
    wrongly_refused: list[str] = field(default_factory=lambda: [])
    incomplete: list[str] = field(default_factory=lambda: [])  # answered, but missing a fact
    invalid_citations: list[str] = field(default_factory=lambda: [])
    questions: int = 0
    llm_calls_total: int = 0  # requests made to the LLM chain over all questions
    full_answers: int = 0  # answerable questions answered with status full
    partial_answers: int = 0  # ... with status partial
    escalations: int = 0  # questions where the stronger models were asked
    escalation_rescues: int = 0  # ... and an answerable question then got an answer
    dropped_quotes: int = 0  # quotes the model gave that were not in their chunk
    unverified_quotes: int = 0  # quotes in final answers not found in the stored chunk text
    unverified: list[str] = field(default_factory=lambda: [])
    question_seconds: list[float] = field(default_factory=lambda: [])  # LLM time per question

    @property
    def calls_per_question(self) -> float:
        return _ratio(self.llm_calls_total, self.questions)

    @property
    def coverage(self) -> float:
        return _ratio(self.coverage_sum, self.answerable)

    @property
    def coverage_when_answered(self) -> float:
        return _ratio(self.coverage_sum, self.answered)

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


def evaluate_answers(
    questions: Sequence[Question],
    ask: AnswerFn,
    corpus: Path,
    label: str = "run",
    progress: Callable[[str], None] | None = None,
    chunk_text: Callable[[str], str | None] | None = None,
) -> AnswerReport:
    report = AnswerReport(label=label)
    for question in questions:
        try:
            answer = ask(question.question)
        except AllProvidersFailed as error:
            report.errors.append(f"{question.id}: {error}")
            if progress:
                progress(f"{question.id}  ERROR  {error}")
            continue
        report.questions += 1
        report.llm_calls_total += answer.llm_calls
        report.dropped_quotes += answer.dropped_quotes
        report.escalations += answer.escalated
        report.question_seconds.append(answer.latency_seconds)
        for evidence in answer.evidence:
            text = chunk_text(evidence.chunk_id) if chunk_text else None
            if text is None or normalise_space(evidence.quote) not in normalise_space(text):
                report.unverified_quotes += 1
                report.unverified.append(f"{question.id}: {evidence.quote[:60]}")
        if answer.provider is not None:
            report.llm_calls += 1
            report.providers[answer.provider] += 1
            report.latencies.append(answer.latency_seconds)
            report.cached += answer.cached
        for citation in answer.citations:
            report.citations += 1
            if citation_is_valid(corpus, citation.file, citation.location):
                report.valid_citations += 1
            else:
                report.invalid_citations.append(
                    f"{question.id}: {citation.file} [{citation.location}]"
                )
        if not question.answerable:
            report.unanswerable += 1
            if answer.found:
                report.wrongly_answered.append(question.id)
            else:
                report.correct_refusals += 1
                report.refusal_reasons_unanswerable[answer.reason or "?"] += 1
        else:
            report.answerable += 1
            if answer.found:
                report.answered += 1
                report.full_answers += answer.status == "full"
                report.partial_answers += answer.status == "partial"
                report.escalation_rescues += answer.escalated
                score = coverage(question.key_facts, answer.text)
                report.coverage_sum += score
                if score == 1.0:
                    report.fully_covered += 1
                else:
                    report.incomplete.append(f"{question.id} ({score:.2f})")
                cited = [(c.file, c.location) for c in answer.citations]
                report.cited_expected_file += any(f in question.expected_files for f, _ in cited)
                report.cited_expected_location += any(
                    f == expected_file and location_matches(f, location, expected_location)
                    for f, location in cited
                    for expected_file, expected_location in zip(
                        question.expected_files, question.expected_location, strict=True
                    )
                )
            else:
                report.false_refusals += 1
                report.wrongly_refused.append(question.id)
                report.refusal_reasons_answerable[answer.reason or "?"] += 1
        if progress:
            progress(_progress_line(question, answer))
    return report


def _progress_line(question: Question, answer: Answer) -> str:
    verdict = "answered" if answer.found else f"refused ({answer.reason})"
    who = f"{answer.provider}{' cached' if answer.cached else ''}" if answer.provider else "-"
    expected = "answerable" if question.answerable else "UNANSWERABLE"
    return f"{question.id}  {expected:12}  {verdict:34}  {who}  {answer.latency_seconds:.1f}s"


def _pct(numerator: float, denominator: int) -> str:
    return f"{_ratio(numerator, denominator):.3f} ({numerator:g}/{denominator})"


def _counts(counter: Counter[str]) -> str:
    return ", ".join(f"{name} {count}" for name, count in sorted(counter.items())) or "none"


def render_answers(report: AnswerReport, threshold: float, scope: str = "dev") -> str:
    latencies = sorted(report.latencies)
    p95 = latencies[int(0.95 * (len(latencies) - 1))] if latencies else 0.0
    median = statistics.median(latencies) if latencies else 0.0
    rows = [
        ("Key-fact coverage (answerable; a refusal scores 0)", f"{report.coverage:.3f}"),
        ("Key-fact coverage, answered questions only", f"{report.coverage_when_answered:.3f}"),
        ("Answers with every key fact", _pct(report.fully_covered, report.answerable)),
        (
            "Answerable questions answered: full / partial",
            f"{report.full_answers} / {report.partial_answers} of {report.answerable}",
        ),
        ("Citation validity", _pct(report.valid_citations, report.citations)),
        (
            "Quotes not found in their chunk: dropped by the check / left in final answers",
            f"{report.dropped_quotes} / {report.unverified_quotes}",
        ),
        (
            "Answers citing an expected file",
            _pct(report.cited_expected_file, report.answered),
        ),
        (
            "Answers citing an expected page/section",
            _pct(report.cited_expected_location, report.answered),
        ),
        (
            "Correct refusal (unanswerable questions)",
            _pct(report.correct_refusals, report.unanswerable),
        ),
        ("False refusal (answerable questions)", _pct(report.false_refusals, report.answerable)),
        ("LLM latency per question, median / p95", f"{median:.1f}s / {p95:.1f}s"),
        ("LLM calls per question", f"{report.calls_per_question:.2f}"),
        (
            "Escalations to the stronger models (answered afterwards, answerable)",
            f"{report.escalations} ({report.escalation_rescues})",
        ),
        ("Answered by", _counts(report.providers)),
        ("Replies served from the cache", f"{report.cached}/{report.llm_calls}"),
    ]
    lines = [
        f"## Answer evaluation ({scope} questions: {report.answerable} answerable, "
        f"{report.unanswerable} unanswerable)",
        "",
        f"System under test: **{report.label}**, refusal threshold {threshold:.2f} on the best "
        "retrieval score. Key facts are matched by normalised text (`eval/facts.py`), with no LLM "
        "judge. Latency is the LLM time only; a cached reply keeps the latency it was first "
        "measured with.",
        "",
        "| Metric | Value |",
        "|---|---|",
        *[f"| {name} | {value} |" for name, value in rows],
        "",
        "| Refusal reasons | Unanswerable (correct) | Answerable (false) |",
        "|---|---|---|",
    ]
    reasons = sorted(
        set(report.refusal_reasons_unanswerable) | set(report.refusal_reasons_answerable)
    )
    lines += [
        f"| {reason} | {report.refusal_reasons_unanswerable[reason]} "
        f"| {report.refusal_reasons_answerable[reason]} |"
        for reason in reasons
    ] or ["| (none) | 0 | 0 |"]
    if report.invalid_citations:
        lines += ["", "Invalid citations: " + "; ".join(report.invalid_citations)]
    if report.unverified:
        lines += ["", "Unverified quotes in final answers: " + "; ".join(report.unverified)]
    if report.wrongly_answered:
        lines += ["", "Answered but should refuse: " + ", ".join(report.wrongly_answered)]
    if report.wrongly_refused:
        lines += ["", "Refused but answerable: " + ", ".join(report.wrongly_refused)]
    if report.incomplete:
        lines += ["", "Answered but missing a key fact: " + ", ".join(report.incomplete)]
    if report.errors:
        lines += ["", "**Errors (every provider failed; not counted above):**", ""]
        lines += [f"- {error}" for error in report.errors]
    return "\n".join(lines)


def render_spread(reports: Sequence[AnswerReport]) -> str:
    """Mean and spread of the headline numbers over repeated fresh runs."""
    metrics: list[tuple[str, Callable[[AnswerReport], float]]] = [
        ("Key-fact coverage", lambda r: r.coverage),
        ("Answers with every key fact", lambda r: _ratio(r.fully_covered, r.answerable)),
        ("Correct refusal", lambda r: r.correct_refusal_rate),
        ("False refusal", lambda r: r.false_refusal_rate),
        ("Citation validity", lambda r: _ratio(r.valid_citations, r.citations)),
        ("Invalid citations (count)", lambda r: float(len(r.invalid_citations))),
        ("Unverified quotes in final answers (count)", lambda r: float(r.unverified_quotes)),
        ("Partial answers (answerable)", lambda r: float(r.partial_answers)),
        ("LLM calls per question", lambda r: r.calls_per_question),
        ("Escalations", lambda r: float(r.escalations)),
        ("LLM latency per question, median (s)", lambda r: statistics.median(r.question_seconds)),
    ]
    lines = [
        f"### Mean and spread over {len(reports)} fresh runs (no cache)",
        "",
        "Temperature is 0, but providers are still not deterministic; the spread is the "
        "noise to expect between two runs of the same code.",
        "",
        "| Metric | Mean | Min | Max | Spread (max - min) |",
        "|---|---|---|---|---|",
    ]
    for name, value in metrics:
        values = [value(r) for r in reports]
        lines.append(
            f"| {name} | {statistics.mean(values):.3f} | {min(values):.3f} | {max(values):.3f} "
            f"| {max(values) - min(values):.3f} |"
        )
    flagged = [set(r.wrongly_refused) | {i.split()[0] for i in r.incomplete} for r in reports]
    unstable = sorted(set().union(*flagged) - set.intersection(*flagged))
    lines += ["", "Questions whose result changed between runs: " + (", ".join(unstable) or "none")]
    return "\n".join(lines)


def merge_into_results(existing: str, section: str) -> str:
    """Put ``section`` between the answers markers of results.md, adding them if missing."""
    block = f"{ANSWERS_START}\n{section.strip()}\n{ANSWERS_END}"
    start, end = existing.find(ANSWERS_START), existing.find(ANSWERS_END)
    if start >= 0 and end > start:
        return existing[:start] + block + existing[end + len(ANSWERS_END) :]
    return existing.rstrip("\n") + "\n\n" + block + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate answers, citations and refusal.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--threshold", type=float, help="default: the REFUSAL_THRESHOLD setting")
    parser.add_argument(
        "--providers",
        help="comma-separated fallback order, e.g. groq or ollama (default: settings)",
    )
    parser.add_argument(
        "--no-escalation", action="store_true", help="never ask the stronger models"
    )
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--no-cache", action="store_true", help="ask the models again")
    parser.add_argument(
        "--runs",
        type=int,
        default=1,
        help="repeat N times, uncached, and report mean and spread (N > 1 skips the cache)",
    )
    parser.add_argument(
        "--limit", type=int, help="only the first N questions; results.md is not written"
    )
    parser.add_argument(
        "--include-held-out", action="store_true", help="score held-out instead of dev"
    )
    parser.add_argument("--heldout-out", type=Path, default=DEFAULT_HELDOUT_OUT)
    args = parser.parse_args(argv)

    settings = Settings()
    if args.providers:
        settings = settings.model_copy(update={"llm_providers": args.providers.split(",")})
    threshold = settings.refusal_threshold if args.threshold is None else args.threshold
    questions = [q for q in load_questions(args.questions) if q.held_out == args.include_held_out]
    if args.limit:
        questions = questions[: args.limit]
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    cache = None if args.no_cache or args.runs > 1 else ResponseCache(args.cache)
    chain = build_chain(settings, cache)
    if not chain.providers:
        print(
            "error: no LLM provider configured (set GEMINI_API_KEY or GROQ_API_KEY)",
            file=sys.stderr,
        )
        return 2
    store, embedder = Store.open(args.db), FastEmbedder(DEFAULT_MODEL, DEFAULT_MODEL_DIR)
    strong = None
    if settings.escalation_enabled and not args.no_escalation:
        strong = build_chain(settings, cache, strong=True)
        strong = strong if strong.providers else None
    escalation = EscalationPolicy(
        settings.escalation_min_similarity, settings.escalation_min_coverage
    )
    options = settings.search_options()
    chunk_texts = {c.id: c.text for c in store.chunks()}
    reranker = (
        FastReranker(settings.rerank_model, DEFAULT_MODEL_DIR) if settings.rerank_enabled else None
    )
    label = " -> ".join(f"{p.name} ({p.model})" for p in chain.providers) + f", {DEFAULT_MODEL}"
    label += f" + {settings.rerank_model}" if reranker else ", no reranker"
    if strong is not None:
        label += f"; escalation to {', '.join(f'{p.name} ({p.model})' for p in strong.providers)}"
    reports: list[AnswerReport] = []
    try:
        for _ in range(args.runs):
            reports.append(
                evaluate_answers(
                    questions,
                    lambda text: answer_question(
                        text,
                        store,
                        embedder,
                        chain,
                        threshold=threshold,
                        reranker=reranker,
                        options=options,
                        strong_llm=strong,
                        escalation=escalation,
                    ),
                    args.corpus,
                    label,
                    progress=lambda line: print(line, file=sys.stderr, flush=True),
                    chunk_text=chunk_texts.get,
                )
            )
    finally:
        store.close()
        if cache is not None:
            cache.close()
    report = reports[-1]
    section = render_answers(report, threshold, "held-out" if args.include_held_out else "dev")
    if len(reports) > 1:
        section += "\n\n" + render_spread(reports)
    print(section)
    if args.include_held_out:
        body = section.split("\n", 1)[1]
        heading = f"## {datetime.date.today().isoformat()}: answer evaluation, held-out questions"
        append_heldout(args.heldout_out, f"{heading}\n{body}\n")
        print(f"\nappended held-out run to {args.heldout_out}")
    elif not args.limit:
        existing = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        args.out.write_text(merge_into_results(existing, section), encoding="utf-8")
        print(f"\nwrote {args.out}")
    if report.invalid_citations:
        print(f"error: {len(report.invalid_citations)} invalid citation(s)", file=sys.stderr)
        return 3
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
