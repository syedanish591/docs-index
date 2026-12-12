# ADR 0002: Demo corpus and evaluation design

Status: accepted

## Context

Milestone 1 needs a redistributable demo corpus and a question set that can measure retrieval and
refusal before any retrieval code exists. The numbers in `eval/results.md` are the project's main
evidence, so the question set has to be checkable, and it has to resist being tuned against.

## Decisions

**Corpus: the English FastAPI docs at tag 0.168.0.** The repository is MIT-licensed with no
separate documentation licence, so the pages can be redistributed with the licence text
(`corpus/LICENSE-fastapi.txt`). The pages are copied verbatim and pinned to a tag and commit
(`corpus/SOURCES.md`). Ruff and pre-commit skip `corpus/` so they never rewrite upstream text.
The release notes are included on purpose: they are one very large page full of near-duplicate
entries, which is a hard retrieval case and the basis of the "what changed in version X" questions.
The docs also describe features newer than most model training data, so a correct answer has to
come from retrieval, not from memory.

**Binary fixtures: 5 pages converted, sources kept outside the corpus.** Three pages become PDFs
and two become DOCX files with `scripts/make_binary_fixtures.py` (reportlab and python-docx, dev
dependencies only; the output is deterministic and committed). The verbatim Markdown sources live in
`scripts/fixture_sources/` rather than `corpus/`. If both copies were indexed, a question aimed at a
PDF would have two equally correct answers and the evaluation could not tell whether the PDF parser
works. This leaves 150 Markdown pages plus 5 binary files. reportlab and python-docx bring in
compiled dependencies (Pillow, lxml), so "pure Python" holds for the converter code, not the
whole install; they are never runtime dependencies.

**Questions are verified, not trusted.** Each answerable question quotes its supporting text in a
`comment` field, and `eval.verify_questions` checks, for every question, that the quote exists
verbatim (whitespace-insensitive) in the expected file, that the stated location is where the
quote actually sits, and that every key fact appears in the expected files. PDF and DOCX text
is extracted with pypdf and python-docx. Unanswerable questions list terms that must be absent
from the whole corpus, and the check enforces it. It already paid off: one question written as
unanswerable was answerable, and another named a term that only appeared in passing. The check
runs in the test suite and in `make eval`.

**Questions must not echo the docs.** A question that repeats the page's own sentence tests
string matching, not retrieval. Twelve answerable questions are flagged `paraphrase`: they are
written the way a user would ask, with little vocabulary shared with the source (for example, "My
React app on another domain can't call my API - how do I allow it?" for the CORS page). The
verifier measures word overlap between each question and its quoted source plus heading path.
It rejects any question above 0.8, and any `paraphrase` question above 0.35. Overlap is a rough
guide, not a proof, and it is only checked against the quoted text, but it removed the worst
cases (two questions sat at 1.0 before the review). `eval/results.md` reports hit rate for
paraphrase and direct questions separately, so a retriever that only matches keywords shows up.

**Locations are typed strings.** Markdown cites the heading path, PDF cites `page N`, DOCX cites the
heading path plus `¶N`, matching the DOCX rule in CLAUDE.md.

**Metrics.** Hit rate at 5 and MRR use the expected file (any one, for multi-document questions;
a separate figure requires all of them). Citation validity is strict: a cited file must exist and
its location must resolve inside it, so a search that cites only files scores 0. Correct refusal is
the share of unanswerable questions where the system abstains or returns nothing; false refusal on
answerable questions is reported next to it so a system cannot score well by refusing everything.

**Held-out questions.** Ten questions are marked `held_out`. `eval.run` excludes them unless
`--include-held-out` is passed, and the results file says when they were not scored.

**Baseline.** `make eval` runs a naive file-level BM25 search until the real retriever exists. It
shows the floor to beat and confirms the questions are findable without being trivial.

## Consequences

- Questions can be added or edited without silently breaking the link to the corpus, because the
  verifier fails on any quote, location or absence claim that no longer holds.
- Changing the corpus version means re-verifying every question, which is the intent.
- Pages that include code through `{* ../../docs_src/... *}` directives have no code in the
  corpus; the questions avoid depending on those samples.
- Hit rate is measured at file level for now. A chunk- or location-level hit metric can be added
  in milestone 3 using the `expected_location` field, without changing the question file.
- The evaluation code under `eval/` is not part of the coverage gate on `src/`, but it has its own
  tests, including tests that the verifier rejects bad questions.
