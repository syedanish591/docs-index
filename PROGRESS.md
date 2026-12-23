# Progress

Read this first at the start of every session. Rules for keeping it current are in CLAUDE.md
("Progress tracking"). Dates are the local dates in `git log`.

Last updated: 2026-12-24

## Current status

- **Milestone 11 (local GUI, `docs-index ui`, ships as v1.1.0):** PR A and PR B are **merged** ([#24](https://github.com/syedanish591/docs-index/pull/24),
  [#25](https://github.com/syedanish591/docs-index/pull/25)). **Next: PR C (ask one folder).** Plan: [docs/plans/m11-local-gui.md](docs/plans/m11-local-gui.md)
  (sections "API", "Security", "Frontend", "Work plan"); decisions and what was built: [ADR 0013](docs/adr/0013-local-gui.md) with its PR B addendum.
- **Start here for PR C** (start from `main`, new branch e.g. `m11-c-ask`; follow the rules below):
  1. Read this file, then the plan rows for PR C: Ask view, answer card and source preview, Open file and Reveal in Finder, chat history.
  2. List what you will change and **wait for the owner's approval before writing code** (the owner's rule for every PR).
  3. Build, then `make check` must exit 0 before pushing; open the PR, wait for CI, stop for the owner's review; the owner merges or says to.
- **PR C scope from the plan:** `gui/opener.py` (Open file, Reveal in Finder via `open`, `open -R`, `xdg-open`; argument list, never a shell);
  routes `POST /api/ask` (question up to 300 characters, `scope` a folder id or `all` - only a folder id in PR C; 429 while another question runs; returns the demo's
  payload shape plus a history id), `GET /api/source?folder=&file=&location=`, `POST /api/open`, `GET /api/history?folder=&limit=`,
  `DELETE /api/history/{id}`, `DELETE /api/history?folder=`; Ask and History views in the page; copy (do not edit) the demo's answer card, status badge,
  citation list and highlighted source preview from `src/docs_index/demo/static/` into `gui/static/`; the "no API key" state (Ask explains what to add to `.env`,
  also looked up in `<data dir>/.env`), "provider failed" and "Not found" states; history capped at 1,000 per folder.
- **Pieces PR C reuses (do not rebuild):** `answer_question` in `answer.py` (PR D splits it into retrieve and answer-from-hits; PR C may call it as is),
  `DocsService` for search and source text (`service.py`, `resolve_inside`), the LLM chain `llm.build_chain`, `demo/payload.py` for the answer payload shape,
  `WorkspaceManager` (`gui/workspace.py`: `index_path(id)`, `shared_embedder`, `item(id)`), `Registry` (`history` table exists, `folder_id` NULL means "all folders",
  cascade delete), the gatekeeper (every route is behind it; add routes to `gui/app.py`), `tests/gui_support.py` (`running_gui`, `Gui`, fake embedder; add a scripted
  provider from `tests/fake_llm.py`).
- **Security rows PR C must test (tests/test_gui_security.py):** reading files outside a folder (`file=../../.ssh/id_ed25519`, a symlink pointing out;
  `resolve_inside`, only files in that folder's index), opening runs code (only regular, indexed files ending in `.md .txt .pdf .docx .xlsx`; `install.command` and non-indexed
  paths refused; `open` called with an argument list), script injected through document text (a document or answer containing `<script>` shows as text; the page already
  bans `innerHTML`), prompt injection (the existing 16 injection tests pass against the new route), keys never returned or logged. Re-index in progress: answers for that folder are unavailable
  (`rebuilding` is in the folder item).
- **Rules for M11 (owner):** do not change `src/docs_index/demo/` or the Lambda build; the retrieval eval must stay identical (full comparison shown in PR D);
  no test calls a real LLM or touches folders outside temporary directories (use `running_gui`; macOS temp folders need its `system_exempt` hook); `make check` exit 0 before each push,
  never merge on red; update PROGRESS.md as you go; stop before tagging v1.1.0 and show the owner the README section and the screenshot.
- **Owner decisions so far:** blocklist keeps `~/Library` blocked but allows iCloud Drive and `~/Library/CloudStorage`; the app embeds 8 passages at a time (`GUI_BATCH_SIZE`, kept);
  one embedding cache per folder; re-index is a rebuild; the CLI's 1.64 GB peak is a documented follow-up ([limitations.md](docs/limitations.md) item 24).
- **v1.1.0 release notes:** draft in [docs/release-notes-v1.1.0.md](docs/release-notes-v1.1.0.md); the "Bug fixes" section already holds the missing-folder fix; add features and the README section in PR E.
- **Numbers (PR B, [docs/measurements-m11.md](docs/measurements-m11.md)):** 1,000 files index in 96 s; memory 328 MB (1 folder), 338 MB (3 folders), peak 588 MB on a content-heavy folder.
  Retrieval eval byte-identical to v1.0.0 (hit@5 0.939, location 0.879, MRR 0.847, multi-doc 0.812). Tests: 669 passed, 96.7% coverage; `make sync-loop` (also runs the GUI folder tests) 20 of 20.
- **How to run and look at it:** `uv run docs-index ui` (port 8790, opens the browser with a single-use link; restart it if the session is lost). A headless-browser smoke test used in PR B lives outside the repo
  (`uv run --no-project --with playwright python <script>`; Playwright's page CSP forbids `eval`, so poll from Python instead of `wait_for_function`).
- **Owner actions pending:** the 60 to 90 s video (`docs/media/video-storyboard.md`) and the LinkedIn post; deactivate the access keys of IAM user `project-admin`; review the Pillow audit ignore by **2027-01-31**
  ([issue #20](https://github.com/syedanish591/docs-index/issues/20)); watch the email alerts.
- **Blockers:** none.

## Milestones

| # | Milestone | Status | PR | Date |
|---|---|---|---|---|
| 0 | Setup + CI | done | [#1](https://github.com/syedanish591/docs-index/pull/1) | 2026-12-13 |
| 1 | Demo corpus + evaluation set | done | [#2](https://github.com/syedanish591/docs-index/pull/2) | 2026-12-13 |
| 2 | Parsing + storage | done | [#4](https://github.com/syedanish591/docs-index/pull/4), follow-up in M2 session log | 2026-12-13 |
| 3 | Search | done | [#6](https://github.com/syedanish591/docs-index/pull/6) | 2026-12-13 |
| 4 | Answers (LLM providers) | done | [#7](https://github.com/syedanish591/docs-index/pull/7) | 2026-12-13 |
| 5 | MCP server | done | [#8](https://github.com/syedanish591/docs-index/pull/8) | 2026-12-13 |
| 6 | Folder sync | done | [#10](https://github.com/syedanish591/docs-index/pull/10) | 2026-12-13 |
| 7 | Hybrid search + rerank | done | [#11](https://github.com/syedanish591/docs-index/pull/11) | 2026-12-14 |
| 8 | Security + logging | done | [#13](https://github.com/syedanish591/docs-index/pull/13) | 2026-12-14 |
| 9 | Public demo on AWS Lambda (UI = FastAPI chat page) | done, deployed | [#15](https://github.com/syedanish591/docs-index/pull/15), [#19](https://github.com/syedanish591/docs-index/pull/19), [#21](https://github.com/syedanish591/docs-index/pull/21) | 2026-12-22 |
| 10 | Polish (v1.0.0) | done, except the owner's QuickTime video | [#23](https://github.com/syedanish591/docs-index/pull/23) | 2026-12-23 |
| 11 | Local GUI (v1.1.0), PRs A to E | A merged, B in review | [#24](https://github.com/syedanish591/docs-index/pull/24) (A) | 2026-12-23 |

## Latest evaluation

Date 2026-12-14, branch `m7-hybrid`. bge-small-en-v1.5, 300-token chunks, dev questions only (41: 33
answerable, 8 unanswerable, 16 multi-document; the dev set changed on 2026-12-14, see the eval
changelog, so older numbers are not comparable). Full ablation: `eval/results.md`.

| Search (dev) | Hit @5 | Location hit @5 | MRR @10 | Multi-doc files | q52 rank | p50 / p95 |
|---|---|---|---|---|---|---|
| M3 vector only | 0.909 | 0.697 | 0.849 | 0.625 | 32 | 17 / 19 ms |
| hybrid RRF + cap 3 (M7 first pass) | 0.939 | 0.879 | 0.847 | 0.562 | 5 | 20 / 30 ms |
| hybrid + cross-encoder top 30 (off) | 0.879 | 0.758 | 0.820 | 0.625 | 2 | 1511 / 1622 ms |
| **+ decomposition, changelog stream, whole question first (chosen)** | 0.939 | 0.879 | 0.847 | 0.812 | 5 | 30 / 58 ms |

Answers, mean of 3 fresh runs, same questions (ADR 0010):

| | M7 answer flow | Evidence-first (now) |
|---|---|---|
| False refusal | 0.202 (5 to 9 of 33) | 0.061 (2 of 33, every run) |
| Correct refusal | 0.875 (7/8) | 0.875 (7/8) |
| Key-fact coverage | 0.677 | 0.722 |
| Invalid citations / unverified quotes in final answers | 0 / n.a. | 0 / 0 |
| LLM calls per question | 1.00 | 1.02 (escalation never fired) |

Held-out, re-run once on 2026-12-14 with the second-pass pipeline (`eval/results-heldout.md`, comparison on top): hit @5 8/8 and location 6/8 unchanged, multi-document files 1/2 to 2/2, correct refusal 2/2. Answers were not comparable: Gemini hit quota, Groq answered 9 of 10; false refusal 2/8 to 3/8. No sign of overfitting in retrieval.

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
- Sync: one `index_folder(only=...)` for full and incremental scans; size+mtime before SHA-256 (trusted only with a matching scan signature and a 2 s racy window); renames keep chunks and vectors; watchdog events only queue paths, one worker thread is the single writer; full scan every 10 min, `--poll` for network folders: [ADR 0008](docs/adr/0008-folder-sync.md)
- Hybrid retrieval: FTS5 `porter unicode61` over heading path + text (migration 5, same transaction), RRF k=60 over 50+50 candidates, cap 3 per file; refusal stays on best vector cosine (threshold 0.66 re-checked); cross-encoder implemented but off by default (1.7 s for no gain): [ADR 0009](docs/adr/0009-hybrid-retrieval.md)
- Multi-part questions: rule-based split, changelog-only stream for "which version" parts, round-robin merge behind the whole question's best 4; weighted RRF is a setting, off: addendum to [ADR 0009](docs/adr/0009-hybrid-retrieval.md)
- Answers: one call, evidence quotes first, `status` full/partial/none, quotes verified verbatim in code, escalation to stronger models on a confident none (never fired on dev): [ADR 0010](docs/adr/0010-evidence-first-answering.md)
- Security and logging: structure over detection for prompt injection, limits in the parsers, rate limit before token check, name-based log redaction, SHA-pinned actions, gitleaks + pip-audit: [ADR 0011](docs/adr/0011-security-and-observability.md), [docs/security.md](docs/security.md)
- Public demo: AWS Lambda arm64 zip (not Cloud Run), numpy vector snapshot because Lambda's SQLite cannot load extensions, DynamoDB provisioned 5/5 for limits and cache, SSM keys, OIDC deploy role for main only with a permissions boundary, traffic alarm plus breaker: [ADR 0012](docs/adr/0012-aws-lambda-demo.md)
- OIDC deploy trust uses GitHub's immutable subject (owner and repo ids, `repo:owner@id/name@id:ref:refs/heads/main`): [PR #19](https://github.com/syedanish591/docs-index/pull/19); `pip-audit` ignores Pillow CVE-2026-137940 (ImageMath, unreachable) until 2027-01-31: docs/security.md, [issue #20](https://github.com/syedanish591/docs-index/issues/20)
- Location formats: heading path (Markdown), `page N` (PDF), heading path + `¶N` (DOCX): [ADR 0002](docs/adr/0002-demo-corpus-and-evaluation.md)

## Open issues and known limitations

- The quota-exhausted path (long Retry-After) is unit-tested only.
- Chunk-size ablation done in M3 (ADR 0005); differences between chunk settings are at most one
  question. Embedding the heading path with the text was not ablated.
- vec0 dimension is fixed at 384 in migration 3; another model size needs a migration.
- The retrieval score alone cannot refuse FastAPI-adjacent questions (0.72-0.78 vs answerable 0.68-0.89); the model's found=false does it. Hybrid search fixed the release-notes false refusals but total false refusals stayed at 5/33 (ADR 0009). Multi-document recall was fixed with decomposition and a changelog stream (ADR 0009 addendum); the 4 whole-question lead hits and the changelog word list are fitted to this corpus but are now settings (`WHOLE_QUESTION_LEAD`, `CHANGELOG_PATH_PATTERNS`). q45 stays unanswerable: the model asserts a negative from outside knowledge (eval regression list).
- Groq free tier is limited by tokens per minute (8,000): about 3 prompts a minute; it is a fallback, not a workhorse. phi3:mini aborts on 3 dev questions (token repeat) and is over 10x slower.
- Key-fact matcher is lenient on plurals (ADR 0006). Model names change often (gemini-2.5-flash is already gone for new users).
- Comparison index times were measured on a busy laptop and are rough.
- Included code samples repeat near-identical variants on some pages (ADR 0003).
- A same-size edit that also preserves the mtime of a file older than 2 s is not noticed by the stat check (ADR 0008). Events are best effort; the periodic scan is the safety net. Queue length in `index_status` is known only to the process that owns the watcher.
- Chunk size is estimated as 4 characters per token (ADR 0004); revisit with real embeddings.
- Failed files are retried on every scan; XLSX cached formula values are empty if never computed.
- Word overlap is a rough guide to question independence, checked only against the quoted text.
- Held-out: only the M3 summary survives (seeded in results-heldout.md from PROGRESS.md); the DOCX location metric compares heading path only.
- `eval/`, `scripts/` and `tests/` are not in the coverage gate (it covers `src/` only).
- Corpus: 22 `reference/` pages are mkdocstrings stubs; pages that include `docs_src/` code show the
  directive, not the code; PDF page breaks come from the fixture generator.
- `reportlab` and `python-docx` pull in compiled Pillow and lxml (dev only, about 13 MB).
- Security limits and the live injection results are in docs/security.md (14 known limitations): model compliance is not guaranteed, rate limit is per process, parsers run in-process.

## Session log (newest first)

### 2026-12-23: milestone 11, PR B folders and indexing (m11-b-folders)
- Hooks in existing code, all optional and off by default: `index_folder(progress, cancel)`, `Syncer(work_lock, on_event)` plus a root check before every scan (an unplugged drive used to empty the index, CLI `watch` too), `SharedEmbedder`, `FastEmbedder(batch_size)`. Same files indexed with and without the hooks give identical chunks and vectors (test).
- `gui/`: `paths.py` (blocklist, browse, bounded preview), `registry.py` folder operations, `events.py` (SSE bus), `workspace.py` (workspace per folder, shared model, status, remove/reindex/pause), nine routes, the dashboard page, `scripts/measure_gui.py`, ADR 0013 addendum, security.md rows.
- Owner's changes: iCloud Drive and `~/Library/CloudStorage` allowed (rest of `~/Library` blocked); a test-only `UiConfig.system_exempt` for macOS `/private` temp folders, unreachable from CLI, env or settings (tests prove it); a per-folder embedding cache `indexes/<id>.cache.db` (editing one paragraph of a 40-section file re-embeds only that chunk); re-index is a rebuild and the dialog says answers are unavailable; a warning when a folder grows past 20,000 files; "Downloading model" as a status.
- Found by measuring and testing: memory peaks at 1.4 to 1.6 GB on long passages with batch 32 (the CLI at v1.0.0 too), fixed for the app with batch 8; a restart right after Ctrl+C failed with "Address already in use" (TIME_WAIT; now `SO_REUSEADDR`, still refuses a live listener); an open event stream kept Ctrl+C waiting (graceful-shutdown timeout, shutdown now 0.4 s); system-folder rule must come before the data-folder rule so `/var` says "system folder".
- CI found two things the Mac run did not: Linux reuses a deleted file's inode at once (the re-index test now checks a marker row instead), and folders connected in the same second came back in random order (`ORDER BY rowid`, so insertion order; the order is shown in the sidebar).
- Real browser run (headless Chromium, real model, outside the repo): connect, index, failed list, pause and resume, rename with HTML in the name, re-index, remove; no console errors, hostile file name inert, files intact.
- `make check` exit 0; `make sync-loop` 20 of 20 (now also runs the GUI folder tests).


### 2026-12-23: milestone 11, PR A foundation (m11-gui)
- Plan moved to `docs/plans/m11-local-gui.md`. Built `gui/` (paths, registry, security, app, launch, static shell), `docs-index ui` (`--port` 8790, `--no-browser`, `--data-dir`), ADR 0013, a GUI section in docs/security.md, CLAUDE.md note, FastAPI into the main dependencies (`uv.lock` +2 lines; Lambda group untouched).
- Owner's additions: token single-use (restart hint in the terminal and on the 401 page), cookie name `docs_index_<port>`, localhost redirects to 127.0.0.1, `/health` passes the Host check and says only `ok`, "local program running as me" out of scope in the threat model.
- Found while testing: the registry connection is closed from the server's thread (needs `check_same_thread=False`); `mkdir(exist_ok)` on a file raises `FileExistsError` (now a `DataDirError`); the test client's own log line held the token (the assertion looks at `docs_index` loggers only). Real run checked with curl: foreign Origin 403, wrong Host 403, no cookie 401, form post 415, token replay 401, listener on 127.0.0.1 only.
- `make check` exit 0: 609 passed, 97.0% coverage. Eval not run: no change to parsing, chunking, embedding, ranking or prompts.

### 2026-12-22: milestone 10, portfolio polish (m10-polish)
- Replaced `gitleaks-action` with the pinned gitleaks 8.30.1 binary (sha256-checked, `.github/actions/install-gitleaks`), scanning each push's or PR's commit range; weekly full-history job kept. Dependabot #14 is superseded.
- Wrote README, architecture, limitations, write-up, LinkedIn text, video storyboard; GIF via headless Chromium (Playwright, installed outside the repo) against the live demo using only prepared examples (no LLM quota).
- Live injection test with Gemini alone: 0 of 7 followed (docs/security.md). `make check` exit 0 (565 passed, 96.9%). Eval not re-run: no change to parsing, chunking, embedding, ranking or prompts.
- Review round 1 (owner): GIF re-recorded (cropped to the answer, CORS answer then source preview, background-tasks answer, Not found; 214 KB); README eval counts and Claude Desktop instructions fixed; citation figure unified on 0 of 48 in answers (205/205 is the search figure, explained in README); LinkedIn line added.
- Owner approved; merged #23, closed Dependabot #14 (superseded), tagged v1.0.0. Left: the owner's video.

### 2026-12-22: milestone 9 closed (m9-oidc-subject, audit-ignore-pillow-imagemath, m9-closeout)
- Read the Pillow advisory (ImageMath `INT32_MIN / -1` crash), searched our dependencies for any use (none), added the documented ignore (#21) and issue #20. Merged #19 and #21; main green; the deploy after #19 passed. Drift detection on both stacks: IN_SYNC.
- Set GitHub variables and secret from the stack outputs, merged #15. First deploy failed: GitHub issues immutable OIDC subjects for this repo, so the trust condition never matched; fixed in bootstrap.yaml and the stack, reran: deploy (UPDATE_COMPLETE) and smoke test passed from `main`. No IAM policy gaps found.

### 2026-12-16: milestone 9, public demo on AWS Lambda (m9-lambda)
- Measured first: Lambda's Python has no `enable_load_extension`, so vec0 is out; package is 244 MiB of 250 (onnxruntime 54, model 63, numpy 44). Added `snapshot.py` (exact numpy search, tested equal to vec0), `Store.open_snapshot`, `demo/` (FastAPI app, quota, runtime, handler, static page), `scripts/build_demo_assets.py`, `build_lambda.sh`, `smoke_test.py`, `template.yaml`, `infra/bootstrap.yaml`, deploy and smoke workflows, ADR 0012, security section, `docs/deploy-aws.md`.
- Found by tests: a slots dataclass default read as a descriptor (`Limits.visitor_answers`); fixed. Prepared examples (6) were generated with the real LLM chain; CI rebuilds the index and gets the same fingerprint.
- Package cut to 211 MiB (Pillow stub etc.), Streamlit removed (`make app` = chat page). Deployed 2026-12-15 20:19 UTC; smoke test passes; live 429 after 6 new answers confirmed. Measured 405 MB memory, cold 3.8 s billed, warm 3 ms. Kept 1536 MB.
- Left: nothing; see 2026-12-22.

### 2026-12-14: milestone 8, security and observability (m8-security)
- Added `parsers/limits.py` (PDF pages, zip bombs, spreadsheet rows), query limit in `search.retrieve`, `observability.py` (JSON logs, request ids, name-based redaction, secret scrubbing), `http_layer.py` (request id + access log, `/health`, body limit, per-client token bucket in front of the bearer check), digest-based token comparison, provider token counts, `strip_unsupported_links` (images always, URLs only if a verified quote has them), `tests/fixtures/injection/` and 90 new tests (521 total, 97% coverage).
- CI: `security.yml` (gitleaks over each push's or PR's commits, pip-audit over uv.lock, weekly), all Actions pinned to SHAs with `persist-credentials: false`, Dependabot (uv, github-actions), `make audit`. pip-audit locally: no known vulnerabilities (runtime and dev). gitleaks: not run locally (see Current status).
- Live injection test (`RUN_LIVE_LLM_TESTS=1`): 0 attacks followed in 10 cases (phi3:mini 7/7, Groq 3/3 completed); Groq failed JSON validation on 4 of 7 poisoned questions vs 0 of 8 clean ones (limitation 14); Gemini quota exhausted.
- Left: CI result on the PR, then owner merge.

Older entries (milestones 0 to 7) are in [docs/progress-archive.md](docs/progress-archive.md).
