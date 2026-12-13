# Progress archive

Older session-log entries moved out of PROGRESS.md (newest first).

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
