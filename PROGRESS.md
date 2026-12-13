# Progress

Read this first at the start of every session. Rules for keeping it current are in CLAUDE.md
("Progress tracking"). Dates are the local dates in `git log`.

Last updated: 2026-12-13

## Current status

- **Milestone:** 5 (MCP server) is complete on branch `m5-mcp`; PR [#8](https://github.com/syedanish591/docs-index/pull/8) is
  open and not merged. Milestone 4 was squash-merged as PR
  [#7](https://github.com/syedanish591/docs-index/pull/7) (q41 relabelled, see the eval changelog).
- **Next concrete step:** after the PR is merged, branch `m6-sync` from `main` and start milestone 6
  (folder sync: watch the folder, re-index changed files, remove deleted ones).
- **Owner decisions needed:** none.
- **Blockers:** none.

## Milestones

| # | Milestone | Status | PR | Date |
|---|---|---|---|---|
| 0 | Setup + CI | done | [#1](https://github.com/syedanish591/docs-index/pull/1) | 2026-12-13 |
| 1 | Demo corpus + evaluation set | done | [#2](https://github.com/syedanish591/docs-index/pull/2) | 2026-12-13 |
| 2 | Parsing + storage | done | [#4](https://github.com/syedanish591/docs-index/pull/4), follow-up in M2 session log | 2026-12-13 |
| 3 | Search | done | [#6](https://github.com/syedanish591/docs-index/pull/6) | 2026-12-13 |
| 4 | Answers (LLM providers) | done | [#7](https://github.com/syedanish591/docs-index/pull/7) | 2026-12-13 |
| 5 | MCP server | in review | [#8](https://github.com/syedanish591/docs-index/pull/8) (open, not merged) | 2026-12-13 |
| 6 | Folder sync | not started | | |
| 7 | Hybrid search + rerank | not started | | |
| 8 | Security + logging | not started | | |
| 9 | UI + deploy | not started | | |
| 10 | Polish | not started | | |

## Latest evaluation

Date 2026-12-13, branch `m4-answers`, `make eval`. bge-small-en-v1.5, 300-token chunks, dev
questions only: 41 (33 answerable, 8 unanswerable). q41 was relabelled answerable and q51 added (eval changelog in `eval/results.md`).

Retrieval (unchanged since M3, plus the new location metric):

| Search | Hit @5 (file) | Location hit @5 | MRR @10 | Multi-doc (files / locations) |
|---|---|---|---|---|
| M3 semantic | 0.909 (30/33) | 0.727 (24/33) | 0.849 | 0.875 / 0.375 |

Answers (Gemini -> Groq -> Ollama; Gemini answered all 41; refusal threshold 0.66):

| Coverage | Every fact | Citation validity | Correct refusal | False refusal | Latency med / p95 |
|---|---|---|---|---|---|
| 0.758 | 23/33 | 1.000 (42/42) | 1.000 (8/8) | 0.121 (4/33) | 0.8 s / 1.2 s |

Groq alone: coverage 0.594, 6/8 refused correctly, 6/32 false refusals. Ollama phi3:mini alone:
0.534, 4/8, 2/29 (3 questions failed), 13 s median. Citations valid in all three. Details and
reasoning: [ADR 0006](docs/adr/0006-answers-providers-and-refusal.md). Held-out scores live in
`eval/results-heldout.md` (append-only); only the M3 run is recorded, M4 answers were not scored on it.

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
- One OpenAI-compatible httpx client for Gemini, Groq and Ollama; models, URLs, timeouts and threshold are pydantic-settings; fallback Gemini -> Groq -> Ollama; cache by prompt hash + model: [ADR 0006](docs/adr/0006-answers-providers-and-refusal.md)
- Citations are validated against the chunks the model was shown; none valid means "Not found in the documents."; refusal = score floor 0.66 (dev-tuned) + model found=false: ADR 0006
- Real-LLM eval runs locally and in the nightly/manual `Answer evaluation` workflow, never on PRs: [PR #7](https://github.com/syedanish591/docs-index/pull/7)
- Held-out results go to `eval/results-heldout.md` (append-only), location-level metric added: [PR #7](https://github.com/syedanish591/docs-index/pull/7)
- MCP: `mcp` 2.3 (`MCPServer`, the renamed FastMCP), service layer without MCP types, five read-only tools, 8,000-char cap, paths confined to the indexed root, bearer token required for HTTP: [ADR 0007](docs/adr/0007-mcp-tool-design.md)
- `meta` table (migration 4); a run that changes nothing still writes nothing, so `last_indexed_at` means "content last changed": ADR 0007
- Location formats: heading path (Markdown), `page N` (PDF), heading path + `¶N` (DOCX): [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)

## Open issues and known limitations

- `make app` and `make docker` are stubs that exit 1. The quota-exhausted path (long Retry-After) is unit-tested only.
- Chunk-size ablation done in M3 (ADR 0005); differences between chunk settings are at most one
  question. Embedding the heading path with the text was not ablated.
- vec0 dimension is fixed at 384 in migration 3; another model size needs a migration.
- The retrieval score alone cannot refuse FastAPI-adjacent questions (0.72-0.78 vs answerable 0.68-0.89); the model's found=false does it. FTS5 and hybrid ranking arrive in M7 and should fix the 4 false refusals (release-notes sections).
- Groq free tier is limited by tokens per minute (8,000): about 3 prompts a minute; it is a fallback, not a workhorse. phi3:mini aborts on 3 dev questions (token repeat) and is over 10x slower.
- Key-fact matcher is lenient on plurals (ADR 0006). Model names change often (gemini-2.5-flash is already gone for new users).
- Comparison index times were measured on a busy laptop and are rough.
- Included code samples repeat near-identical variants on some pages (ADR 0003).
- Chunk size is estimated as 4 characters per token (ADR 0004); revisit with real embeddings.
- Failed files are retried on every run; XLSX cached formula values are empty if never computed.
- Word overlap is a rough guide to question independence, checked only against the quoted text.
- Held-out: only the M3 summary survives (seeded in results-heldout.md from PROGRESS.md); the DOCX location metric compares heading path only.
- `eval/`, `scripts/` and `tests/` are not in the coverage gate (it covers `src/` only).
- Corpus: 22 `reference/` pages are mkdocstrings stubs; pages that include `docs_src/` code show the
  directive, not the code; PDF page breaks come from the fixture generator.
- `reportlab` and `python-docx` pull in compiled Pillow and lxml (dev only, about 13 MB).
- CI is one job; GitHub Actions are pinned to tags, not commit SHAs (consider SHA pinning in M8).

## Session log (newest first)

### 2026-12-13: milestone 5, MCP server (m5-mcp)
- Closed M4: relabelled q41, added q51 (51 questions, 10 unanswerable), re-ran the answer eval (cached except q51). `gh workflow run` could not dispatch `eval.yml` from a branch (404, the file must exist on the default branch), so the owner chose merge first; PR #7 squash-merged, then the workflow passed on `main` with the repo secrets (Gemini 41/41, 0 cache hits: coverage 0.682, correct refusal 8/8, false refusal 5/33, citations 39/39; lower coverage than the cached local run is normal model variance).
- Added `service.py`, `mcp_server.py`, `docs-index serve [--http]`, store meta table and read-only open, `.mcp.json`, README setup, ADR 0007, 81 new tests (contract tests through an in-process MCP client, HTTP token test).
- Real test from Claude Code (`claude -p` with `.mcp.json`): a FastAPI background-tasks question and a DOCX one were answered with correct file and location; a `../../../etc/hosts` read was refused; an Elasticsearch question found nothing relevant. It exposed a misleading "score below 0.6 means not covered" in a tool description; fixed.
- Left: merge, then M6.

### 2026-12-13: eval change (branch eval-bg-question)
- Added dev question q52 ("How do I run code after returning a response?", background-tasks) after a manual Claude Desktop test ranked the page 4th or lower; removed easy lookup q04 to keep 51 questions and the other counts. q52 misses the top 5 (hit@5 0.909, 30/33) and the answer has no key fact (coverage 0.758): a case for hybrid search in M7. Details in the eval changelog.

### 2026-12-13: milestone 4, answers with citations (m4-answers)
- Squash-merged PR #6; local main had diverged only by a commit already inside the squash, reset to origin.
- Fixed eval: held-out to `results-heldout.md`, location-level metric (24/32 vs 30/32 file-level).
- Added settings, `llm.py` (one httpx client, retries, throttle, fallback, cache), `answer.py`, `docs-index ask`, `eval/answers.py`, `eval/facts.py`, `eval/tune_threshold.py`, nightly workflow, ADR 0006.
- Real runs found: Gemini 2.5 flash retired for new users, Groq TPM limit, error bodies leaking an org id (now scrubbed), empty key counted as set, duplicate source lines (merged).
- Left: PR review and merge, then M5.

### 2026-12-13: milestone 3, semantic search (m3-search)
- Added Embedder + fastembed, embedding cache, migration 3 (vec0), `search()`, `docs-index search`, CI model cache, fake-embedder tests plus one slow real-model test.
- Compared 3 models then 3 chunk settings on dev only; chose bge-small-en-v1.5 at 300 tokens (hit@5 0.844 to 0.938, MRR 0.773 to 0.876). Held-out scored once: hit@5 8/8.
- Left: PR review and merge, then M4.

Older entries (milestones 0 to 2) are in [docs/progress-archive.md](docs/progress-archive.md).
