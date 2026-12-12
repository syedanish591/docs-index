# Progress

Read this first at the start of every session. Rules for keeping it current are in CLAUDE.md
("Progress tracking"). Dates are the local dates in `git log`.

Last updated: 2026-12-13

## Current status

- **Milestone:** 3 (semantic search) is complete on branch `m3-search`; PR "Milestone 3: semantic
  search" is open and not merged.
- **Next concrete step:** after the PR is merged, branch `m4-answers` from `main` and start
  milestone 4 (LLM providers and answers). The FTS5 keyword index and hybrid ranking belong to
  milestone 7; the held-out set has been scored once (see below) and must not be used for tuning.
- **Blockers:** none.

## Milestones

| # | Milestone | Status | PR | Date |
|---|---|---|---|---|
| 0 | Setup + CI | done | [#1](https://github.com/syedanish591/docs-index/pull/1) | 2026-12-13 |
| 1 | Demo corpus + evaluation set | done | [#2](https://github.com/syedanish591/docs-index/pull/2) | 2026-12-13 |
| 2 | Parsing + storage | done | [#4](https://github.com/syedanish591/docs-index/pull/4), follow-up in M2 session log | 2026-12-13 |
| 3 | Search | in review | PR "Milestone 3: semantic search" | 2026-12-13 |
| 4 | Answers (LLM providers) | not started | | |
| 5 | MCP server | not started | | |
| 6 | Folder sync | not started | | |
| 7 | Hybrid search + rerank | not started | | |
| 8 | Security + logging | not started | | |
| 9 | UI + deploy | not started | | |
| 10 | Polish | not started | | |

## Latest evaluation

- Date: 2026-12-13. Branch `m3-search`. `make eval`: bge-small-en-v1.5, 300-token chunks (2530),
  semantic search, no abstention. Dev questions: 40 (32 answerable, 8 unanswerable).

| Search | Hit rate @5 | MRR @10 | Multi-doc | Paraphrase hit @5 | Citation validity |
|---|---|---|---|---|---|
| M2 follow-up: chunk BM25, 2187 chunks | 0.844 (27/32) | 0.773 | 0.625 | 0.636 | 1.000 |
| M3: bge-small-en-v1.5, 300 tokens, min 200 chars | 0.938 (30/32) | 0.876 | 0.875 | 0.818 | 1.000 (200/200) |

Held-out (scored once, 2026-12-13, after the defaults were chosen): hit@5 1.000 (8/8), MRR 0.854,
multi-doc 1/2, citation validity 50/50. Do not score again for tuning. Full comparison table
(3 models, 3 chunk settings, BM25 alongside, latency, DB size) is in `eval/results.md`; reasoning
in [ADR 0005](docs/adr/0005-embedding-model-and-search-defaults.md). Correct refusal is still 0.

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
- Code includes are inlined from `corpus/includes/` (305 files at the pinned commit, `scripts/fetch_includes.py`); a page's `inputs_sha256` covers its includes and the chunk settings: ADR 0003, `corpus/SOURCES.md`
- Embeddings: bge-small-en-v1.5 via fastembed, vec0 table keyed by chunk id with model per vector, cache by text hash + model, chunk target now 300 tokens: [ADR 0005](docs/adr/0005-embedding-model-and-search-defaults.md)
- Chunk target/minimum configurable (`ChunkConfig`, `--chunk-tokens`, `--min-chunk-chars`); small chunks merge into a neighbour in the same section: ADR 0004
- Markdown dialect handling (front matter, admonitions, tabs, code includes, mkdocstrings, HTML): [ADR 0003](docs/adr/0003-markdown-dialect.md)
- Chunking (about 500 tokens, overlap, whole code blocks), ordinal-independent chunk ids, schema and one transaction per document: [ADR 0004](docs/adr/0004-chunking-ids-and-storage.md)
- `.docsindexignore` (gitignore syntax, via `pathspec`) plus defaults `SOURCES.md`, `LICENSE*`, hidden files, so corpus metadata is never indexed: [PR #4](https://github.com/syedanish591/docs-index/pull/4)
- pypdf, python-docx, openpyxl and pathspec are runtime dependencies; `types-openpyxl` is dev-only
- Location formats: heading path (Markdown), `page N` (PDF), heading path + `¶N` (DOCX): [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)

## Open issues and known limitations

- `make serve`, `app`, `docker` are stubs that exit 1.
- Chunk-size ablation done in M3 (ADR 0005); differences between chunk settings are at most one
  question. Embedding the heading path with the text was not ablated.
- vec0 dimension is fixed at 384 in migration 3; another model size needs a migration.
- No abstention or score threshold yet (correct refusal 0); FTS5 and hybrid ranking arrive in M7.
- Comparison index times were measured on a busy laptop and are rough.
- Included code samples repeat near-identical variants on some pages (ADR 0003).
- Chunk size is estimated as 4 characters per token (ADR 0004); revisit with real embeddings.
- Failed files are retried on every run; XLSX cached formula values are empty if never computed.
- Eval hit rate is file-level only. A location-level metric using `expected_location` is still to do.
- Word overlap is a rough guide to question independence, checked only against the quoted text.
- Held-out questions were scored once at the end of M3; a later `make eval` rewrites results.md without that section.
- `eval/`, `scripts/` and `tests/` are not in the coverage gate (it covers `src/` only).
- Corpus: 22 `reference/` pages are mkdocstrings stubs; pages that include `docs_src/` code show the
  directive, not the code; PDF page breaks come from the fixture generator.
- `reportlab` and `python-docx` pull in compiled Pillow and lxml (dev only, about 13 MB).
- CI is one job; GitHub Actions are pinned to tags, not commit SHAs (consider SHA pinning in M8).

## Session log (newest first)

### 2026-12-13: milestone 3, semantic search (m3-search)
- Added Embedder + fastembed, embedding cache, migration 3 (vec0), `search()`, `docs-index search`, CI model cache, fake-embedder tests plus one slow real-model test.
- Compared 3 models then 3 chunk settings on dev only; chose bge-small-en-v1.5 at 300 tokens (hit@5 0.844 to 0.938, MRR 0.773 to 0.876). Held-out scored once: hit@5 8/8.
- Left: PR review and merge, then M4.

### 2026-12-13: milestone 2 follow-up (m2-code-includes)
- Merged PR #4 after adding `.docsindexignore` and default ignores (`SOURCES.md`, `LICENSE*`, hidden files).
- Fetched the 305 included code files, inlined them (with `ln[...]` ranges), made chunk sizes configurable and merged small chunks; schema migration 2 adds `inputs_sha256`.
- Eval: MRR 0.763 to 0.773, hit rate unchanged, multi-doc 0.750 to 0.625.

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
