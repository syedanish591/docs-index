"""Choose when a "none" answer deserves one retry with the stronger models.

Retrieval confidence is two numbers per question: the best vector similarity, and the share of the
question's searchable words found in the sources the model is shown. A retry is wasted (and risks
a made-up answer) on an unanswerable question, so the rule is: among the (similarity, coverage)
pairs that flag none of the unanswerable dev questions, take the one that flags the most
answerable ones; ties go to the stricter pair. Dev questions only, retrieval only: no API key and
no cost.

    uv run python -m eval.tune_escalation
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from docs_index.answer import RETRIEVE_K, keyword_coverage, select_context
from docs_index.embeddings import DEFAULT_MODEL, DEFAULT_MODEL_DIR, FastEmbedder
from docs_index.search import retrieve
from docs_index.settings import Settings
from docs_index.store import Store
from eval.questions import Question, load_questions
from eval.verify_questions import DEFAULT_QUESTIONS, ROOT


@dataclass(frozen=True)
class Confidence:
    question: Question
    similarity: float
    coverage: float


@dataclass(frozen=True)
class Cell:
    similarity: float
    coverage: float
    answerable_flagged: int
    answerable: int
    unanswerable_flagged: int
    unanswerable: int


def grid(rows: Sequence[Confidence], sims: Sequence[float], covs: Sequence[float]) -> list[Cell]:
    answerable = [r for r in rows if r.question.answerable]
    unanswerable = [r for r in rows if not r.question.answerable]
    return [
        Cell(
            s,
            c,
            sum(r.similarity >= s and r.coverage >= c for r in answerable),
            len(answerable),
            sum(r.similarity >= s and r.coverage >= c for r in unanswerable),
            len(unanswerable),
        )
        for s in sims
        for c in covs
    ]


def pick(cells: Sequence[Cell], max_unanswerable: int = 0) -> Cell:
    allowed = [c for c in cells if c.unanswerable_flagged <= max_unanswerable]
    return max(allowed, key=lambda c: (c.answerable_flagged, c.similarity, c.coverage))


def render(cells: Sequence[Cell], chosen: Cell, rows: Sequence[Confidence]) -> str:
    sims = sorted({c.similarity for c in cells})
    covs = sorted({c.coverage for c in cells})
    by = {(c.similarity, c.coverage): c for c in cells}
    lines = [
        "Answerable questions flagged / unanswerable flagged, by minimum similarity (rows) and "
        "minimum keyword coverage (columns):",
        "",
        "| similarity \\ coverage | " + " | ".join(f"{c:.1f}" for c in covs) + " |",
        "|---|" + "---|" * len(covs),
    ]
    for s in sims:
        cells_text = []
        for c in covs:
            cell = by[(s, c)]
            mark = "**" if cell == chosen else ""
            cells_text.append(f"{mark}{cell.answerable_flagged}/{cell.unanswerable_flagged}{mark}")
        lines.append(f"| {s:.2f} | " + " | ".join(cells_text) + " |")
    lines += ["", "Per question (similarity, coverage):", ""]
    for kind, answerable in (("unanswerable", False), ("answerable", True)):
        items = sorted(
            (r for r in rows if r.question.answerable == answerable),
            key=lambda r: (r.similarity, r.coverage),
        )
        lines.append(
            f"- {kind}: "
            + ", ".join(f"{r.question.id} ({r.similarity:.2f}, {r.coverage:.2f})" for r in items)
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else "")
    parser.add_argument("--db", type=Path, default=ROOT / ".docs-index" / "index.db")
    parser.add_argument("--questions", type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument("--max-unanswerable", type=int, default=0)
    args = parser.parse_args(argv)

    dev = [q for q in load_questions(args.questions) if not q.held_out]
    store, embedder = Store.open(args.db), FastEmbedder(DEFAULT_MODEL, DEFAULT_MODEL_DIR)
    options = Settings().search_options()
    rows: list[Confidence] = []
    for q in dev:
        found = retrieve(store, embedder, q.question, RETRIEVE_K, options=options)
        context = select_context(found.hits)
        rows.append(Confidence(q, found.best_similarity, keyword_coverage(q.question, context)))
    sims = [round(0.66 + 0.02 * i, 2) for i in range(13)]
    covs = [round(0.1 * i, 1) for i in range(11)]
    cells = grid(rows, sims, covs)
    chosen = pick(cells, args.max_unanswerable)
    print(render(cells, chosen, rows))
    print(
        f"\nchosen: similarity >= {chosen.similarity:.2f} and coverage >= {chosen.coverage:.1f} "
        f"flags {chosen.answerable_flagged}/{chosen.answerable} answerable and "
        f"{chosen.unanswerable_flagged}/{chosen.unanswerable} unanswerable"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
