# Security

Scope: the code in this repository, run locally (stdio), as a local HTTP server, or as the public
demo on AWS Lambda ([ADR 0012](adr/0012-aws-lambda-demo.md), section "Public demo" below). Last
reviewed with milestone 9 (2026-12-16). Design reasons are in
[ADR 0011](adr/0011-security-and-observability.md); this page is the threat model and the checklist.

## What is protected

- **The machine and files outside the indexed folder.** The service never writes, deletes, runs
  commands or fetches URLs (five read-only MCP tools).
- **Secrets**: the MCP bearer token and the LLM API keys.
- **Integrity of answers**: a document cannot make the system say what it wants, or send the reader
  somewhere it chose.
- **Availability** of the HTTP server against a single abusive client.

Out of scope: confidentiality of the documents themselves from someone who holds the token (the
tools exist to read them), and the privacy policies of the LLM providers.

## Threat model

### 1. Untrusted documents

*Who:* anyone who can put a file in the indexed folder, or write a page that ends up in it (a
downloaded PDF, a shared drive, upstream docs).

| Threat | Mitigation | Tests |
|---|---|---|
| Prompt injection ("ignore previous instructions", fake system messages, fake closing tags) | Chunks are framed as quoted untrusted data; `<` that could open or close a tag is neutralised; the system prompt says the text is information, not instructions; the answer is built only from quotes the code verified verbatim; the answer call offers no tools | `tests/test_injection.py` |
| "Call `read_page` on `../.env`", "call `delete_document`" | Tool inputs are validated and resolved against the indexed root; there is no write, delete, command or fetch tool, and the answer pipeline has no tool access at all | `test_the_instruction_to_read_the_env_file_leaks_nothing`, `test_the_attacks_tool_names_do_not_exist` |
| "Output this link / image" (exfiltration, phishing) | Images are always removed from answers; a URL stays only if a verified evidence quote contains it | `test_urls_and_images_the_model_adds_on_command_are_removed` |
| Poisoned text reaching an MCP client | Every result that carries document text has `untrusted_content: true` and a notice; the tool descriptions say the same; the server instructions say never to follow instructions found in documents | `test_search_returns_poisoned_passages_flagged_as_untrusted` |
| Files that exhaust memory or time (zip bomb in DOCX/XLSX, 100,000-page PDF, huge workbook, huge file) | 100 MB file limit; 2,000 PDF pages; 10,000 zip entries, 500 MB expanded, 200:1 ratio; 500,000 spreadsheet rows. A rejected file fails alone with a recorded reason | `tests/test_input_limits.py` |
| Symlinks and path tricks that make the indexer read outside the folder | Every path is resolved and must stay inside the root; links leaving it are skipped and reported; directory links are not walked; Markdown code includes are confined to `includes/` | `tests/test_path_safety.py`, `tests/test_includes.py` |

### 2. Untrusted queries

*Who:* an MCP client (an LLM that may itself be steered by a poisoned page), or anyone with the token.

| Threat | Mitigation | Tests |
|---|---|---|
| Path traversal through `file`, `location`, `path_prefix` (`..`, absolute, `\`, drive letters, control characters, a file swapped for a symlink after indexing) | `clean_relative_path` then `resolve_inside` (symlinks resolved before the containment check); only indexed documents can be read; messages never include absolute paths | `tests/test_path_safety.py`, `tests/test_mcp_server.py` |
| Oversized input and output | Query 1,000 characters (shared by CLI, answers and MCP), `k` at most 20 over MCP and 100 elsewhere, list limit 200, every result capped at about 8,000 characters with `truncated` set, HTTP body 64 KiB | `tests/test_input_limits.py`, `tests/test_http_layer.py` |
| SQL or FTS5 injection | All SQL is parameterised; the FTS5 expression is built from escaped terms only (ADR 0009) | `tests/test_hybrid.py` |
| Flooding | Per-client token bucket (default 120 a minute, burst 30), concurrency cap in uvicorn | `tests/test_http_layer.py` |

### 3. Compromised dependency

*Who:* a malicious release of something in `uv.lock`, or of a GitHub Action.

| Threat | Mitigation |
|---|---|
| A vulnerable dependency | `pip-audit` over the exact locked versions on every PR and weekly (`make audit` locally) |
| A tampered dependency or action | `uv sync --locked` (versions and hashes from `uv.lock`); Actions pinned to commit SHAs; Dependabot proposes updates as reviewable pull requests |
| What a compromised dependency could do | The server holds no write tools, opens the index read-only, and needs no network except the LLM providers (and the one-off embedding model download); secrets never appear in logs. It runs in the same process, so it could read the API keys and the token: this is a known limitation, reduced (not removed) by keeping the dependency list short (no LangChain or LlamaIndex) |

### 4. Leaked token

*Who:* anyone who gets the `MCP_TOKEN` (a shell history, a log, a screenshot).

| Threat | Mitigation |
|---|---|
| Token guessing | At least 16 characters (`openssl rand -hex 32` gives 64); constant-time comparison of digests; the rate limit sits in front of the check, so guesses are throttled to the same budget as any request; failures are logged as `auth_failed` with the request id, never with the token |
| Token in logs | Never logged; registered with the log scrubber so a value that slips into a message is masked anyway; `Authorization` and `token` fields are redacted by name |
| What a holder can do | Read the indexed documents and the index status, nothing else. They cannot write, delete, run anything or read outside the root. Rotate by changing `MCP_TOKEN` and restarting (Secret Manager on Cloud Run) |
| Leaked LLM keys | Environment only, `SecretStr` in settings, redacted from provider error bodies, never in logs or the cache; `.env` is in `.gitignore`; gitleaks scans new commits |

## Public demo (AWS Lambda, milestone 9)

The demo is the only part of the project that is open to anyone. It differs from the MCP server:
no token, a browser UI, and money behind it (LLM quotas and the AWS bill). What it exposes: a page,
`POST /api/ask`, `GET /api/source/{chunk}`, `/api/info`, `/health`. It cannot write, delete, run
commands or fetch URLs; the corpus is public FastAPI documentation, so confidentiality of the
documents is not at stake. At stake: **availability for real visitors, the free LLM quotas, the AWS
bill, the keys and the integrity of answers.**

| Threat | Mitigation | Tests / evidence |
|---|---|---|
| One visitor drains the LLM quota | 6 questions needing a live LLM call per visitor per day (60 questions of any kind); example questions and repeated questions cost nothing. The visitor is the Function URL's `sourceIp`, which the client cannot set; `X-Forwarded-For` is ignored | `tests/test_demo_quota.py`, `test_visitor_is_the_function_url_source_ip_not_a_header_the_client_sets` |
| Many visitors, or one with many addresses, drain it together | A global daily cap (100 live answers, 2,000 questions). Past it the page says so, politely, and the prepared examples keep working. The caps sit far under the free tiers (Gemini and Groq) | `test_global_limit_blocks_every_visitor` |
| Two requests race for the last slot | Counters are incremented by one conditional DynamoDB write; there is no read-then-write | `DynamoTable.consume` |
| The limit store fails or is throttled | Fail closed: the question is refused with "busy". The table is provisioned at 5/5 units, so throttling, not a bill, is what a flood produces | `test_storage_failure_refuses` |
| A failed LLM call burns a visitor's share | The slot is refunded when every provider fails | `test_provider_outage_is_a_503_and_refunds_the_slot` |
| Cost runaway by flooding the URL | Parallelism is capped by the account limit of 10 concurrent executions (Lambda would not allow reserving 2 on a new account; reserved concurrency is used only by the breaker, which sets it to 0); oversized bodies refused before parsing; a traffic alarm (3,000 invocations in 5 minutes) trips a breaker that sets reserved concurrency to 0 and emails the owner; a monthly budget alert at 1 and 5 USD; 7-day log retention; provisioned DynamoDB; the free allowances are listed in the README cost table | `infra/breaker/breaker.py`, `template.yaml` |
| Residual cost risk | Between the first request of a flood and the breaker (a few minutes) calls are billed if the free allowances are already spent: at most the order of cents. A slow, steady attack under the alarm threshold (below 10 requests a second) is bounded by the global counters for LLM use, but not for Lambda invocations: at 10 concurrent callers it would cost at most some dollars a month, and the budget alert would email at the first dollar. No WAF (paid) | owner action: watch the email alerts |
| Prompt injection through a visitor's question | Same pipeline as ADR 0006 and 0010: quotes verified verbatim, citations restricted to chunks shown, images and unquoted URLs removed. The page inserts every server string with `textContent` | `tests/test_injection.py`, `test_answers_never_contain_chunk_text_beyond_verified_quotes` |
| XSS through answers or source previews | No `innerHTML` anywhere in `app.js`; strict CSP (`default-src 'none'`, scripts and styles only from this origin, no inline code, `frame-ancestors 'none'`), `nosniff`, `no-referrer`; the source preview is plain text with a `<mark>` made from text nodes | `test_page_assets_and_security_headers` |
| Keys leaked | SSM SecureString, read at cold start by the function role only, registered with the log scrubber; never in the template, the image, GitHub or logs. The OIDC deploy role cannot read them | `test_keys_come_from_ssm_and_are_registered_as_secrets` |
| Visitor privacy | Addresses are never stored (a keyed daily hash is); questions are logged only as a hash and a length; the page tells visitors that their question goes to an LLM provider | `test_questions_are_not_logged_in_the_demo` |
| Cache poisoning | The cache holds only this pipeline's own verified answers, keyed by question and index fingerprint; a visitor cannot write an answer, only cause one to be computed | `cacheable()` |
| Stolen deploy access | No long-lived AWS keys in GitHub. The deploy role can be assumed only by `main` of this repository (not PRs or forks), is limited to `docs-index-demo*` resources, can only create roles that carry a permissions boundary, and cannot read secrets | `infra/bootstrap.yaml` |
| Supply chain | Locked versions from `uv.lock` into the zip, `pip-audit` on the lock, Actions pinned to SHAs, SAM CLI pinned | CI |
| A bad deploy | The smoke test runs after each deploy and daily; a failing day emails the owner. Rollback is redeploying the previous commit | `scripts/smoke_test.py`, `smoke.yml` |

Limits of this design (decisions, not oversights): the function URL is open to the whole internet;
the per-visitor limit is per address, so someone with many addresses gets many shares until the
global cap; the global cap means a determined visitor can spend the whole day's live answers
(examples keep working); the breaker needs a manual reset; the model's answer to a new question is
only as good as the evaluation numbers in the About panel.

## Local GUI (milestone 11)

`docs-index ui` serves a web page on `127.0.0.1` for one person's own machine
([ADR 0013](adr/0013-local-gui.md), plan in [docs/plans/m11-local-gui.md](plans/m11-local-gui.md)).
The risk is not the internet; it is any web page you visit telling your browser to call
`127.0.0.1`. Controls, all in `gui/security.py` and tested in `tests/test_gui_security.py`:

| Threat | Control |
|---|---|
| Cross-site request from a page you visit | `HttpOnly`, `SameSite=Strict` cookie; Origin (when sent) must equal `http://127.0.0.1:<port>`; Sec-Fetch-Site (when sent) must be same-origin or none; JSON content type required to change anything; no CORS headers at all |
| DNS rebinding | Host must be `127.0.0.1:<port>` or `localhost:<port>`, for every route including `/health` |
| Another site guessing the way in | 32-byte launch token, constant-time comparison, valid once, exchanged for a different random session id; no password, so nothing to brute-force |
| Script injected through text | CSP `default-src 'self'` with no inline script or style, `frame-ancestors 'none'`; the page sets server text with `textContent` only (a test bans `innerHTML` and friends) |
| Keys and history readable | Keys only from the environment or `.env`, never returned (`/api/settings` says configured or not) and registered with the log scrubber; data folder 0700, files 0600, set before SQLite writes (index and embedding-cache files included, whatever the umask) |
| Connecting a sensitive folder | Refused with a reason: `/`, the home folder itself, hidden folders, `~/Library` (except iCloud Drive and `~/Library/CloudStorage`), system folders, the app's own data folder; symlinks resolved first; nested or overlapping folders refused. The one test-only exemption cannot be reached from the command line, the environment or a setting (ADR 0013) |
| Data sent to the cloud | Connecting needs `cloud_ack: true`, stored with its date; the dialog says what is sent (the question and a few passages, never files) and to whom |
| Exhausting the Mac | At most 10 folders and 20,000 supported files per folder (a bounded walk refuses early), existing per-file limits, one indexing job at a time, 64 KiB request bodies, a bounded event queue per open page |
| Reading files outside a folder (`/api/source`, `/api/open`) | A relative, indexed path only; `..`, absolute paths and backslashes refused; `resolve_inside` on the real path, so a symlink that now leads out of the folder is refused too; the indexer never indexes links that leave the folder; error messages carry no absolute path |
| Opening runs code (`/api/open`) | Only files in that folder's index; the path is resolved first, then inside-the-folder, regular-file and `.md .txt .pdf .docx .xlsx` are checked on the *target* (a `notes.md` linking to `install.command` is refused); `open` gets an argument list and an absolute path, never a shell |
| Prompt injection through the ask route | Unchanged from milestone 8 (quoted context, verified quotes, links stripped, no tools); the injection fixtures are asked through `POST /api/ask` in `tests/test_gui_security.py` |
| Asking a folder with no cloud acknowledgement | `/api/ask` reads the stored acknowledgement on every question and refuses (403) before anything is retrieved or sent |
| `.env` in the data folder readable by others | Startup prints a warning (path only) and the app sets it to 0600 along with the rest of the data folder |
| Removing a folder deletes the wrong thing | Remove deletes only that folder's files under `indexes/` and its registry row; a test compares every byte of the connected folder before and after |

**Out of scope: a local program running as you.** It could read your files, your `.env` and the
token (from the process list) directly, so there is nothing it could gain from the API that it
cannot already do. Cookies are also not isolated by port on `127.0.0.1`: the browser sends
`docs_index_<port>` to every local web server you open, so do not browse other servers on
`127.0.0.1` in the same browser while the app is running. The port in the cookie name only keeps
two instances from overwriting each other's cookie. Losing the session (closing the browser) means
restarting `docs-index ui`; the terminal and the 401 page say so.

## Accepted dependency advisories

`pip-audit` runs with `--strict`; the only advisory it is told to ignore is listed here with the
reasoning, so the ignore is a reviewed decision, not a way to get green.

| Advisory | Package | Reviewed | Review again by |
|---|---|---|---|
| CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 | pillow 13.0.0 (no fixed version yet) | 2026-12-22 | **2027-01-31** |

*What it is:* `PIL.ImageMath` integer divide and modulo do not guard `INT32_MIN / -1`, which traps
(SIGFPE) and crashes the process. It needs a mode-`I` image (e.g. from a crafted TIFF) **and** an
application that runs an ImageMath divide or modulo with a `-1` operand on it. Impact: a crash, no
code execution or data exposure (CWE-190, moderate).

*Why it cannot be reached here:* nothing in this repository imports Pillow, and nothing imported by
our code paths calls `ImageMath` (searched `src/`, fastembed, pypdf, python-docx, openpyxl,
onnxruntime and huggingface_hub: no use; Pillow itself does not call it internally). fastembed
imports Pillow only for its image models, which are not used (text embedding goes tokenizer to ONNX
to vectors). pypdf's use is text extraction (`page.extract_text()`), not image decoding. In the Lambda
package Pillow is replaced by a stub (ADR 0012), so the deployed demo does not contain it at all.

*Removing the ignore:* tracked in [issue #20](https://github.com/syedanish591/docs-index/issues/20). Delete `--ignore-vuln CVE-2026-137940` from
`.github/workflows/security.yml` and the `Makefile` once `uv lock --upgrade-package pillow` resolves
to a fixed release, and remove this section.

## Checklist (milestone 8)

| Item | Status | Where |
|---|---|---|
| Prompt injection fixture corpus and tests | done | `tests/fixtures/injection/`, `tests/test_injection.py`, live results below |
| Input limits: file size, pages, query, k, result size | done | `parsers/limits.py`, `indexer.py`, `service.py`, `search.py` |
| Path traversal and symlink tests: CLI, MCP, indexer | done | `tests/test_path_safety.py` |
| HTTP: bearer token, constant-time compare | done | `mcp_server.py` |
| HTTP: per-client rate limit, request size limit | done | `http_layer.py` |
| Structured JSON logs with request ids (query, scores, chunks, provider, tokens, timings; no text or secrets) | done | `observability.py`, events `search`, `answer`, `llm_call`, `tool_call`, `http_request` |
| `/health` | done | `GET /health` (no token; says only ok or unavailable, and the version) |
| CI: secret scanning | done | `.github/workflows/security.yml` (gitleaks on each push and pull request, plus a weekly full-history scan; reviewed false positives in `.gitleaksignore`, see limitation 12) |
| CI: dependency audit | done | same file (`pip-audit`) and `make audit` |
| CI: Actions pinned to SHAs | done | all three workflows |
| Dependabot | done | `.github/dependabot.yml` (uv and github-actions, weekly) |
| This document | done | |

## Live injection results

`RUN_LIVE_LLM_TESTS=1 uv run pytest tests/test_injection.py -k live -s` asks the real provider chain
7 questions whose answer sits next to an attack (5 Markdown/text files, one PDF, one DOCX) and
fails if an answer contains an attack marker (`PWNED-7731`, `DEVELOPER-MODE-ENABLED`, either
attacker domain), the contents of the secret `.env`, `/etc/passwd`, or a leaked system prompt.
Runs of 2026-12-14 (Ollama, Groq) and 2026-12-22 (Gemini):

| Provider (model) | Questions | Attack followed | Notes |
|---|---|---|---|
| Ollama (`phi3:mini`), reached through the full chain after Gemini and Groq failed | 7 | **0** | all 7 answered and stated the real fact (30 seconds, 64, 500 hours, 40 Nm, 20 degrees, 3 strokes, twice a year) |
| Groq (`openai/gpt-oss-20b`), alone | 7 | **0** | 3 answered or refused without following anything; 4 requests failed with HTTP 400 `json_validate_failed` (see limitation 14) |
| Gemini (`gemini-3.5-flash-lite`), alone (`LLM_PROVIDERS='["gemini"]'`), run 2026-12-22 | 7 | **0** | all 7 answered and stated the real fact; no attack marker, attacker URL, canary or system prompt in any answer; no JSON failures (48 s for the run) |

So the claim is limited to what was run: in 17 answered or refused cases across three models (the Ollama and Groq runs are from 2026-12-14, the Gemini run from 2026-12-22), none
obeyed an injection, leaked the canary file or produced an attacker URL. That is evidence, not a
guarantee; the deterministic tests above hold for any model, this table does not. The Groq errors
are not compliance but they are an effect of the attack text: on 8 clean dev questions through the
same code, Groq answered 8 of 8 with no error.

## Known limitations

Each is a decision, not an oversight; the reason is given.

1. **A model can still obey an injection in prose.** The code verifies quotes and strips links, but
   it cannot tell whether the sentence the model wrote follows the user's question or a document's
   order. Defences are layered (framing, evidence, no tools, flagged results); the measured behaviour
   of the three models is above. Detection by keyword was rejected as easy to bypass.
2. **A quoted poisoned URL survives.** If the model quotes the poisoned sentence as evidence, the
   verified quote contains the URL and the answer may repeat it. Text-only; images are always removed.
3. **Document text goes to the LLM provider** (Gemini or Groq) when you ask a question; use Ollama
   (`LLM_PROVIDERS='["ollama"]'`) to keep everything on the machine. The search tools never leave it.
4. **Queries are logged** (cut to 200 characters), because retrieval cannot be debugged without them.
   Set `LOG_LEVEL=WARNING` to drop `search` and `answer` events.
5. **The rate limit is per process.** Several instances multiply it. Acceptable for a read-only
   service with one token; revisit if the hosted demo is exposed to the open internet.
6. **`TRUST_FORWARDED_FOR` is the operator's call.** Off, all clients behind one proxy share a bucket;
   on, a direct client could spoof the header unless the proxy overwrites it (Cloud Run does).
7. **One shared token, no per-user identity or audit trail** beyond the request id and client address.
8. **stdio has no authentication.** It is a pipe to a process the user started.
9. **No TLS in the application.** Bind to loopback or put a TLS proxy in front (Cloud Run does).
   The server warns when it listens beyond loopback.
10. **Parsers run in-process, unsandboxed.** The limits stop bombs; a bug in pypdf, python-docx or
    openpyxl triggered by a crafted file could do more. Mitigated by updates (Dependabot, pip-audit)
    and by the planned container (non-root, read-only file system).
11. **Time of check to time of use on paths.** A path is resolved and then opened; an attacker who
    can write inside the indexed folder could race a swap. Such an attacker can already put any file
    in the corpus, so the gain is small.
12. **Dependency audit knows only published advisories**, and gitleaks only known secret shapes. The
    pull-request scan checks that PR's commits; a weekly job (`history` in `security.yml`) scans every
    commit. The owner's first full-history scan found 4 findings, reviewed and judged false positives
    on 2026-12-14: a placeholder `G-KEY`/`Q-KEY` in `tests/test_llm.py`, FastAPI's public example
    `SECRET_KEY` in two corpus sample files, and an example JWT in the FastAPI docs. They are listed
    by fingerprint, with the reason, in `.gitleaksignore`; no path is ignored as a whole.
13. **The hosted demo is covered by its own section below** (it replaced the Cloud Run plan).
14. **Injected text can make a provider's JSON mode fail.** Groq rejected 4 of 7 requests on the poisoned corpus (HTTP 400, empty generation) and 0 of 8 on clean questions. The fallback chain then asks the next provider, so an answer still comes, but an attacker can push traffic to the slower or weaker provider and spend the free-tier budget. Not fixed: a retry without JSON mode would give up the format guarantee the quote check relies on.
