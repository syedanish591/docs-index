# ADR 0013: Local GUI (`docs-index ui`)

Status: accepted (2026-12-23). Adds a second UI beside the Lambda demo (ADR 0012); it changes
neither it nor the CLI and MCP behaviour. The owner approved the plan in
[docs/plans/m11-local-gui.md](../plans/m11-local-gui.md); this ADR records the decisions in it that
a reviewer might question, and the ones made while building the first step.

## Context

Until v1.0.0 a person could use docs-index only through the CLI, Claude Desktop (MCP) or the
single-corpus demo. Milestone 11 lets one person connect their own folders on their Mac, watch them
index and ask questions with verified citations, with no packaging step.

## Decisions

**A local web page, not a desktop app.** One Python process serves a plain HTML/CSS/JS page on
`127.0.0.1` and opens the default browser. A packaged `.app` would need signing and notarising, and
a framework would bring a build step and an npm supply chain. The demo's page rules carry over: all
server text is set with `textContent`, no inline script, a strict CSP.

**Cloud LLMs for every folder, with a confirm per folder.** Gemini then Groq give the best answers
on an 8 GB machine. Because private text then leaves the Mac (the question and the few chosen
passages, never whole files), connecting a folder requires an explicit acknowledgement that is
stored with its date. Ollama stays the last fallback through `.env`; there is no per-folder
local-only mode in this milestone.

**One index file per folder, one shared embedder, one indexing job at a time.** Keeps work and
personal documents apart and removal exact (delete one file). The embedding model is loaded once.
Details and measurements arrive with the workspaces in PR B.

**The gatekeeper is the first thing built and wraps the whole app.** It is ASGI middleware in
front of FastAPI, so a route added later cannot forget it. Order of refusals: Host, Origin and
Sec-Fetch-Site (403); `/health`; `localhost` redirected to `127.0.0.1`; token exchange; session
cookie (401); JSON content type for anything that changes state (415). Every response carries the
security headers; there are no CORS headers at all.

**Token to cookie, once.** Each launch makes a 32-byte token, printed and opened as
`/?token=...`. It is compared in constant time and works once, being swapped for a session id
(a different random value) in an `HttpOnly`, `SameSite=Strict` cookie that ends with the browser.
When the session is lost the user restarts `docs-index ui`: there is no "log in again" path, so
there is nothing to guess or brute-force. The terminal and the 401 page both say so. A browser that
already holds a valid session and reopens the used link is sent to `/` without a new cookie.

**The cookie name includes the port** (`docs_index_8790`). Browsers do not isolate cookies by port
on `127.0.0.1`, so two instances, or another local app, could otherwise overwrite one another's
cookie. Because the cookie is also sent to *every* port of `127.0.0.1`, another local web server
you browse to would receive it; see the threat model in [docs/security.md](../security.md).

**`localhost:<port>` redirects to `127.0.0.1:<port>`** (307, GET and HEAD only; other methods are
refused). The cookie belongs to one host name, and the Origin check accepts only
`http://127.0.0.1:<port>`. `/health` is answered on either host without a redirect, passes the Host
check like everything else, and returns only `ok`.

**App data outside the repo.** `~/Library/Application Support/docs-index` on macOS,
`~/.local/share/docs-index` on Linux, `--data-dir` to override. Folders are 0700 and files 0600
(including SQLite's `-wal` and `-shm`, which inherit the main file's mode). An existing folder with
looser modes is tightened; one owned by another user is refused.

**`app.db` holds folders, history and settings, created now.** History rows have a nullable
`folder_id` (NULL means "asked of all folders") with `ON DELETE CASCADE`, so removing a folder
removes its history in the same statement. `cloud_ack_at` is `NOT NULL`. The schema version is
`PRAGMA user_version`; a database written by a newer version is refused.

**FastAPI moves into the main dependencies.** It is already locked and tested for the demo
(`uv.lock` changes by two lines); uvicorn already comes with the MCP SDK. The `lambda` group and
the Lambda build are untouched.

## Consequences

- `gui/launch.py` (not in the plan's file list) holds the start-up: it binds the socket itself on
  `127.0.0.1`, so the listener cannot be on another interface whatever uvicorn's defaults are, and
  access logging is off so a URL with a token can never reach a log.
- Every state-changing request, including `DELETE` without a body, must send
  `Content-Type: application/json`. The page's fetch helper sets it.
- A program running as the same user can read the token from the process list or the files
  directly; that is out of scope (docs/security.md).
- Tests for Security-table rows whose route does not exist yet land with that route: file reads
  and Open (PR B and C), the cloud confirm and folder limits (PR B), prompt injection (PR C).
