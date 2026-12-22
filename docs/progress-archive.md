# Progress archive

Older session-log entries moved out of PROGRESS.md (newest first).

### 2026-12-14: milestone 7 follow-ups (m7-followups)
- Held-out re-run once (comparison in `eval/results-heldout.md`); q45 label verified correct, model fault recorded in the eval regression list; changelog words and lead size moved into settings with tests; held-out answer report heading said "dev" (fixed).

### 2026-12-14: milestone 7, second pass: multi-doc retrieval and over-refusal (m7-hybrid)
- Dev set: 8 multi-document questions added (q53 to q60), 8 easy single-document ones removed. Re-measured the M7 answer flow on it first (false refusal 0.202).
- Added `decompose.py`, `Filters.path_contains`, weighted RRF, `eval/ablation.py --only decomposition`; evidence-first prompt with `status`, verbatim quote checks, escalation (`eval/tune_escalation.py`), LLM calls per question in the eval, ADR 0010.
- Decomposition alone changed nothing (the release-notes chunk ranks below topic pages); a changelog-only stream did (0.562 to 0.812), and it needed the whole question's top 4 kept first to avoid losing q12. Escalation never triggered on dev.
- Held-out not re-run. Left: merge, then M8. Open: escalation is untested on real data (it never fired).

### 2026-12-14: milestone 7, hybrid search (m7-hybrid)
- Squash-merged PR #10. Added `keyword.py`, migration 5 (`chunk_fts`, backfilled, written in the chunk transaction), `Store.keyword/similarities`, `rerank.py`, hybrid `search.retrieve` (RRF, cap), settings, `--mode/--no-rerank`, MCP service wiring, `eval/ablation.py`, `eval/pipeline.py`, ADR 0009, 30 tests.
- Ablation chose hybrid + cap 3 + Porter tokenizer; reranker off (slower, not better). A first ablation run crashed on tokenizer quoting after 35 minutes; fixed and added result memoization.
- Ran the answer eval twice, then held-out once. Left: PR review and merge, then M8.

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

### 2026-12-13: milestone 6, live folder sync (m6-sync)
- Merged PR #8 (after merging main into it; only PROGRESS.md conflicted) and PR #9 earlier. Quick fix first: temperature was already 0 for every provider, so the 0.106 gap between cached and fresh coverage is provider nondeterminism; `eval.answers --runs N` now repeats uncached and reports mean, min, max and unstable questions, and the nightly workflow uses `--runs 2`.
- Added `sync.py` (`Syncer`: debounce, size-stable wait, batch retries with backoff, parse-failure retries, startup and timed scans, poll mode), `index_folder(only=...)` with stat-first change detection, rename detection and `Store.rename_document`/`touch_document`, `docs-index watch`, `serve --watch`, `LazyEmbedder`, the `sync` block of `index_status`, ADR 0008.
- 49 sync tests (real watchdog events; waits are on observable state, never fixed sleeps) including a subprocess killed with `os._exit` mid-transaction. `scripts/flaky_check.sh` (`make sync-loop`) ran them 20 times in a row on macOS (20/20 passed, 180 s). CI on Linux caught a real bug the first time: rename halves delivered apart were indexed as delete + new; the debounce is now a burst-wide quiet period, with a regression test.
- Save to searchable with the real model and default settings (`scripts/measure_sync_latency.py`, 8 trials): add 1.54 s, edit 1.54 s, rename 1.53 s, delete 1.03 s median. A rescan of the unchanged 155-page corpus: 0.5 s, no file read, no write.
- Left: PR review and merge, then M7.

### 2026-12-13: milestone 5, MCP server (m5-mcp)
- Closed M4: relabelled q41, added q51 (51 questions, 10 unanswerable), re-ran the answer eval (cached except q51). `gh workflow run` could not dispatch `eval.yml` from a branch (404, the file must exist on the default branch), so the owner chose merge first; PR #7 squash-merged, then the workflow passed on `main` with the repo secrets (Gemini 41/41, 0 cache hits: coverage 0.682, correct refusal 8/8, false refusal 5/33, citations 39/39; lower coverage than the cached local run is normal model variance).
- Added `service.py`, `mcp_server.py`, `docs-index serve [--http]`, store meta table and read-only open, `.mcp.json`, README setup, ADR 0007, 81 new tests (contract tests through an in-process MCP client, HTTP token test).
- Real test from Claude Code (`claude -p` with `.mcp.json`): a FastAPI background-tasks question and a DOCX one were answered with correct file and location; a `../../../etc/hosts` read was refused; an Elasticsearch question found nothing relevant. It exposed a misleading "score below 0.6 means not covered" in a tool description; fixed.
- Left: merge, then M6.
