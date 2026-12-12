# Progress

Read this first at the start of every session. Rules for keeping it current are in CLAUDE.md
("Progress tracking"). Dates are the local dates in `git log`.

Last updated: 2026-12-13

## Current status

- **Milestone:** 2 (parsing + storage) is next; nothing for it is written yet. Milestones 0 and 1 are merged.
- **Branch:** `chore-progress-log` (this file and the CLAUDE.md section) until it is merged, then `main`.
- **Next concrete step:** branch `m2-parsing-storage` from `main`. Start with parsers and tests for
  Markdown, PDF (pypdf), DOCX (python-docx) and plain text, each producing units that carry the
  location format in `eval/corpus.py` (heading path, `page N`, heading path + `¶N`). Then the SQLite
  schema (documents, chunks, FTS5, sqlite-vec), one transaction per document, embedding model name
  stored with every vector.
- **Before starting M2:** the "done when" check for milestone 2 is in the owner's Build plan, which
  is not in the repo. Ask for it. `pypdf` and `python-docx` are dev dependencies today and must
  become runtime dependencies; `openpyxl` and `sqlite-vec` are new (all small, under the 50 MB limit).
- **Blockers:** none.

## Milestones

| # | Milestone | Status | PR | Date |
|---|---|---|---|---|
| 0 | Setup + CI | done | [#1](https://github.com/syedanish591/docs-index/pull/1) | 2026-12-13 |
| 1 | Demo corpus + evaluation set | done | [#2](https://github.com/syedanish591/docs-index/pull/2) | 2026-12-13 |
| 2 | Parsing + storage | not started | | |
| 3 | Search | not started | | |
| 4 | Answers (LLM providers) | not started | | |
| 5 | MCP server | not started | | |
| 6 | Folder sync | not started | | |
| 7 | Hybrid search + rerank | not started | | |
| 8 | Security + logging | not started | | |
| 9 | UI + deploy | not started | | |
| 10 | Polish | not started | | |

## Latest evaluation

Baseline only: file-level BM25 in `eval/baseline.py`, no chunking, no embeddings, cites files not
locations. The real retriever does not exist yet.

- Date: 2026-12-13. Commit: `2cb95a2` (merge of PR #2). Command: `make eval`.
- Scope: dev questions only (40: 32 answerable, 8 unanswerable). The 10 held-out questions have
  never been scored and must not be used for tuning.

| Slice (answerable dev questions) | n | Hit rate @5 | MRR @10 |
|---|---|---|---|
| Overall | 32 | 0.781 | 0.610 |
| Direct (source wording) | 21 | 0.857 | 0.735 |
| Paraphrase (plain wording) | 11 | 0.636 | 0.371 |

Other baseline metrics: multi-document (all files in top 5) 0.250, citation validity 0.000,
correct refusal 0.000, false refusal 0.000. The last three are expected for a baseline that never
cites a location and never refuses. Direct and paraphrase MRR are not in `eval/results.md`; they
were computed from the same run.

## Decisions log

- Python 3.12 only, uv, hatchling, ruff, pyright strict on `src/`, 85% coverage gate: [ADR 0001](docs/adr/0001-architecture.md), [PR #1](https://github.com/syedanish591/docs-index/pull/1)
- Architecture (SQLite + FTS5 + sqlite-vec, fastembed, pypdf, no LangChain, read-only MCP, LLM fallback chain, Cloud Run): [ADR 0001](docs/adr/0001-architecture.md)
- Pre-commit runs ruff and pyright through `uv run`, so versions match `uv.lock`: [PR #1](https://github.com/syedanish591/docs-index/pull/1)
- CI actions: `checkout@v7`, `setup-uv@v10.4.2` (setup-uv has no floating major tag since v8): [PR #1](https://github.com/syedanish591/docs-index/pull/1)
- Demo corpus is the English FastAPI docs at tag 0.168.0 (MIT): [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md), [PR #2](https://github.com/syedanish591/docs-index/pull/2)
- Sources for the 5 PDF/DOCX fixtures live in `scripts/fixture_sources/`, outside `corpus/`, so text is not indexed twice: [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)
- Ruff and pre-commit skip `corpus/` so upstream pages stay verbatim: [PR #2](https://github.com/syedanish591/docs-index/pull/2)
- Fixture libraries (reportlab, python-docx, pypdf) are dev-only: [PR #2](https://github.com/syedanish591/docs-index/pull/2)
- Every eval question quotes its source and is machine-verified; unanswerable ones list terms that must be absent: [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)
- Citation validity is strict (file exists and location resolves); false refusal is reported beside correct refusal: [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)
- Held-out questions are excluded unless `--include-held-out` is passed: [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)
- `paraphrase` flag; word overlap with source must be at most 0.8 for any question and 0.35 for paraphrase ones: [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)
- Location formats: heading path (Markdown), `page N` (PDF), heading path + `¶N` (DOCX): [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)

## Open issues and known limitations

- No retriever, parser or index exists in `src/` yet; `make index`, `serve`, `app`, `docker` are stubs that exit 1.
- Eval hit rate is file-level only. Add a location-level metric in M3 using `expected_location`.
- Word overlap is a rough guide to question independence, checked only against the quoted text.
- The 10 held-out questions are unused; score them once at the end of the retrieval work, not during tuning.
- `eval/`, `scripts/` and `tests/` are not in the coverage gate (it covers `src/` only).
- Corpus: 22 `reference/` pages are mkdocstrings stubs; pages that include `docs_src/` code show the
  directive, not the code; PDF page breaks come from the fixture generator.
- `reportlab` and `python-docx` pull in compiled Pillow and lxml (dev only, about 13 MB).
- CI is one job; GitHub Actions are pinned to tags, not commit SHAs (consider SHA pinning in M8).

## Session log (newest first)

### 2026-12-13: progress log
- Added PROGRESS.md and the "Progress tracking" rules in CLAUDE.md, reconstructed from git log, merged PRs, `eval/results.md` and the ADRs.
- Left: start milestone 2 on a new branch after this PR is merged.
- Blockers: none. Need the M2 "done when" check from the owner.

### 2026-12-13: milestone 1 review round (PR #2)
- Reworded 10 questions that echoed the docs, added 12 plain-wording `paraphrase` questions and the overlap checks.
- Replaced q41 (the release notes mention "rate limits"); made q34 and q38 rely on explicit text only.
- Baseline hit rate @5 moved from 0.906 to 0.781 because the questions got harder. Merged.

### 2026-12-13: milestone 1, corpus and evaluation set (PR #2)
- Added 150 FastAPI doc pages, 5 generated PDF/DOCX files, 50 verified questions, the metrics runner and a BM25 baseline.
- The verifier caught a question I had marked unanswerable that the release notes answer.
- Reviewed and fixed in the next entry.

### 2026-12-13: milestone 0, setup and CI (PR #1)
- Added pyproject (uv, ruff, pyright, pytest), Makefile, pre-commit, GitHub Actions CI, ADR 0001 and README.
- Fixed `setup-uv` pinning after finding it has no floating major tag. Merged.
