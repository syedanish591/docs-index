# Progress

Read this first at the start of every session. Rules for keeping it current are in CLAUDE.md
("Progress tracking"). Dates are the local dates in `git log`.

Last updated: 2026-12-13

## Current status

- **Milestone:** 2 (parsing + storage) is implemented on branch `m2-parse-store`; PR "Milestone 2:
  parsing and storage" is open, CI must be green, not merged. Milestones 0 and 1 are merged.
- **Done when (from the owner):** indexing the corpus twice gives identical chunk ids and zero new
  work the second time; every file type has fixture tests (empty file, PDF page with no text,
  password-protected PDF, malformed DOCX); `make check` passes. All met locally.
- **Next concrete step:** after the owner merges M2, branch `m3-search` from `main`: add the FTS5
  keyword index and sqlite-vec vectors as migrations 2 and 3, embed with fastembed (store the model
  name with every vector), implement search and a location-level eval metric.
- **Blockers:** none.

## Milestones

| # | Milestone | Status | PR | Date |
|---|---|---|---|---|
| 0 | Setup + CI | done | [#1](https://github.com/syedanish591/docs-index/pull/1) | 2026-12-13 |
| 1 | Demo corpus + evaluation set | done | [#2](https://github.com/syedanish591/docs-index/pull/2) | 2026-12-13 |
| 2 | Parsing + storage | PR open | M2 PR (see session log) | 2026-12-13 |
| 3 | Search | not started | | |
| 4 | Answers (LLM providers) | not started | | |
| 5 | MCP server | not started | | |
| 6 | Folder sync | not started | | |
| 7 | Hybrid search + rerank | not started | | |
| 8 | Security + logging | not started | | |
| 9 | UI + deploy | not started | | |
| 10 | Polish | not started | | |

## Latest evaluation

Still a keyword baseline: BM25 over the stored chunks (heading path + text), no embeddings, no
abstention. The real retriever arrives in M3.

- Date: 2026-12-13. Branch `m2-parse-store`. Command: `make eval` (runs `make index` first).
- Scope: dev questions only (40: 32 answerable, 8 unanswerable). The 10 held-out questions have
  never been scored and must not be used for tuning.

| Search | Hit rate @5 | MRR @10 | Multi-doc | Citation validity |
|---|---|---|---|---|
| M1: file-level BM25 | 0.781 (25/32) | 0.610 | 0.250 | 0.000 (0/200) |
| M2: chunk-level BM25 | 0.844 (27/32) | 0.763 | 0.750 | 1.000 (200/200) |

Chunk hits are not de-duplicated by file, so the top 5 can hold several chunks of one page. Direct
wording hit rate is 0.952, paraphrase 0.636 (unchanged). Correct refusal is still 0 (no abstention).
The corpus index holds 2146 chunks from 155 files (`SOURCES.md` and `LICENSE*` are ignored by default).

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
- Markdown dialect handling (front matter, admonitions, tabs, code includes, mkdocstrings, HTML): [ADR 0003](docs/adr/0003-markdown-dialect.md)
- Chunking (about 500 tokens, overlap, whole code blocks), ordinal-independent chunk ids, schema and one transaction per document: [ADR 0004](docs/adr/0004-chunking-ids-and-storage.md)
- `.docsindexignore` (gitignore syntax, via `pathspec`) plus defaults `SOURCES.md`, `LICENSE*`, hidden files, so corpus metadata is never indexed: [PR #4](https://github.com/syedanish591/docs-index/pull/4)
- pypdf, python-docx, openpyxl and pathspec are runtime dependencies; `types-openpyxl` is dev-only
- Location formats: heading path (Markdown), `page N` (PDF), heading path + `¶N` (DOCX): [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)

## Open issues and known limitations

- `make serve`, `app`, `docker` are stubs that exit 1. There is no retriever yet (M3).
- Pages whose example code comes from `{* docs_src/... *}` includes have no code in their chunks
  (the files are not in the corpus): ADR 0003.
- Chunk size is estimated as 4 characters per token; 53 of 2146 chunks are under 100 characters
  (short sections). Revisit when real embeddings exist (ADR 0004).
- Failed files are retried on every run; XLSX cached formula values are empty if never computed.
- Eval hit rate is file-level only. Add a location-level metric in M3 using `expected_location`.
- Word overlap is a rough guide to question independence, checked only against the quoted text.
- The 10 held-out questions are unused; score them once at the end of the retrieval work, not during tuning.
- `eval/`, `scripts/` and `tests/` are not in the coverage gate (it covers `src/` only).
- Corpus: 22 `reference/` pages are mkdocstrings stubs; pages that include `docs_src/` code show the
  directive, not the code; PDF page breaks come from the fixture generator.
- `reportlab` and `python-docx` pull in compiled Pillow and lxml (dev only, about 13 MB).
- CI is one job; GitHub Actions are pinned to tags, not commit SHAs (consider SHA pinning in M8).

## Session log (newest first)

### 2026-12-13: milestone 2, parsing and storage
- Added models, five parsers (bytes in, blocks out), chunker, SQLite store with migrations, indexer and `docs-index index`; wired `make index`; `make eval` now indexes first.
- Corpus indexes to 2146 chunks, 0 failures; second run reports 155 unchanged and writes nothing.
- Pointed the eval baseline at the stored chunks: hit rate @5 0.781 to 0.844, citation validity 0 to 1.0.
- Left: PR review and merge, then M3.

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
