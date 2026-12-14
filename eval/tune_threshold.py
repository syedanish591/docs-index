"""Choose the retrieval-score threshold below which the system refuses without asking the LLM.

Uses the dev questions only (held-out ones are never loaded here) and retrieval only, so it costs
nothing and needs no API key. For every candidate threshold it reports how many unanswerable
questions would be refused and how many answerable ones would be wrongly refused.

The rule for the pick: the highest threshold that wrongly refuses at most ``--max-false-refusals``
answerable questions (default 0). Wrongly refusing an answerable question is the worse mistake, so
the false-refusal budget is the constraint. On this corpus the unanswerable questions are still
about the same product, so their best scores overlap the answerable ones and the threshold works as
a floor for off-topic queries; the model's own found=false has to catch the rest.

    uv run python -m eval.tune_threshold
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from docs_index.embeddings import DEFAULT_MODEL, DEFAULT_MODEL_DIR, FastEmbedder
from docs_index.search import retrieve
from docs_index.store import Store
from eval.questions import Question, load_questions
from eval.verify_questions import DEFAULT_QUESTIONS, ROOT


@dataclass(frozen=True)
class Scored:
    question: Question
    top_score: float


@dataclass(frozen=True)
class Row:
    threshold: float
    refused_unanswerable: int
    unanswerable: int
    refused_answerable: int
    answerable: int


def sweep(scored: Sequence[Scored], thresholds: Sequence[float]) -> list[Row]:
    answerable = [s.top_score for s in scored if s.question.answerable]
    unanswerable = [s.top_score for s in scored if not s.question.answerable]
    return [
        Row(
            t,
            sum(score < t for score in unanswerable),
            len(unanswerable),
            sum(score < t for score in answerable),
            len(answerable),
        )
        for t in thresholds
    ]


def pick(rows: Sequence[Row], max_false_refusals: int) -> Row:
    """The highest threshold within the false-refusal budget."""
    allowed = [row for row in rows if row.refused_answerable <= max_false_refusals]
    return max(allowed, key=lambda row: row.threshold)


def render(rows: Sequence[Row], chosen: Row, scored: Sequence[Scored]) -> str:
    lines = [
        "| Threshold | Unanswerable refused | Answerable wrongly refused |",
        "|---|---|---|",
    ]
    for row in rows:
        mark = " **(chosen)**" if row.threshold == chosen.threshold else ""
        lines.append(
            f"| {row.threshold:.2f}{mark} | {row.refused_unanswerable}/{row.unanswerable} "
            f"| {row.refused_answerable}/{row.answerable} |"
        )
    lines += ["", "Best retrieval score per dev question (lowest first):", ""]
    for kind, answerable in (("answerable", True), ("unanswerable", False)):
        values = sorted(
            (s.top_score, s.question.id) for s in scored if s.question.answerable == answerable
        )
        lines.append(f"- {kind}: " + ", ".join(f"{score:.3f} ({qid})" for score, qid in values))
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else "")
    parser.add_argument("--db", type=Path, default=ROOT / ".docs-index" / "index.db")
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--max-false-refusals", type=int, default=0)
    parser.add_argument("--step", type=float, default=0.02)
    args = parser.parse_args(argv)

    dev = [q for q in load_questions(args.questions) if not q.held_out]
    store, embedder = Store.open(args.db), FastEmbedder(DEFAULT_MODEL, DEFAULT_MODEL_DIR)
    # The signal is the best vector similarity of the full pipeline's candidates (ADR 0009).
    scored = [Scored(q, retrieve(store, embedder, q.question, 20).best_similarity) for q in dev]
    low = int(min(s.top_score for s in scored) / args.step) * args.step
    high = max(s.top_score for s in scored) + args.step
    count = round((high - low) / args.step) + 1
    thresholds = [round(low + i * args.step, 4) for i in range(count)]
    rows = sweep(scored, thresholds)
    chosen = pick(rows, args.max_false_refusals)
    print(render(rows, chosen, scored))
    print(f"\nchosen threshold: {chosen.threshold:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
