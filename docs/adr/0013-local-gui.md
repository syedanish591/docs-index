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

## Addendum: PR B, folders and indexing (2026-12-23)

**One workspace per folder, one manager.** A workspace is a `Syncer` writing `indexes/<id>.db`
(mode 0600, created before SQLite touches it). `WorkspaceManager` starts every unpaused folder at
launch, turns what the syncers report into a status and into events, and owns the shared parts.
The page is told through `GET /api/events` (server-sent events): `folder.status` (the whole
status item), `folder.progress` (at most five a second per folder), `folder.error`, `sync.change`,
`folders.changed` (reload the list) and `resync` (the page fell behind; reload). A tab that cannot
keep up loses its oldest events and gets `resync`; publishing never waits for a page. A closed tab
is noticed within a second. Ctrl+C does not wait for an open page (`timeout_graceful_shutdown=2`).

**One embedding model and one work lock.** `SharedEmbedder` loads the model once and serialises
`embed` calls; each folder's worker wraps it in its own `CachedEmbedder`. `Syncer` takes an
optional `work_lock` held around every `index_folder` call, so folders index one at a time and the
others show "waiting"; a worker waiting for the lock still stops promptly. `index_folder` takes
optional `progress(done, total)` and `cancel()` arguments (checked between files; a document is one
transaction, so a cancel leaves a consistent index and skips the deletions and scan signature,
which the next run does). All of these default to off: indexing the same files with and without
them gives byte-identical chunks and vectors (tested), so the CLI, MCP and eval are unchanged.

**One embedding cache per folder, opened only by that folder's worker thread**
(`indexes/<id>.cache.db`). The existing `CachedEmbedder` holds a SQLite connection tied to one
thread, so a single shared cache would not be safe, and a per-folder file means removing a folder
removes everything derived from its text. Editing one paragraph of a 40-section file re-embeds
exactly the chunks whose text changed (tested). Re-index keeps the cache, so it is fast.

**Status.** One word per state, shown beside the coloured dot: `downloading_model` (first run, no
model files in `<data>/models`), `starting` (model loading from disk, or worker not yet scanning),
`waiting` (another folder holds the work lock), `indexing` (with a percentage), `watching`
(initial scan done, native file events) or `ready` (polling mode), `paused`, `unavailable`, `error`
(with the reason). A model that cannot be downloaded shows `error` with the message, and the next
scan retries.

**A folder that disappears keeps its index.** `Syncer` now checks that its root is a folder before
every scan. Previously an unplugged drive or a renamed folder looked empty and the scan deleted
every document (this also affected `docs-index watch`; tested). The manager notices a missing folder
within 30 seconds (`unavailable`, index kept) and restarts the worker, with a new file watcher,
when it returns.

**Re-index rebuilds.** It stops the worker, deletes that folder's index files and starts again; the
folder's embedding cache is kept. Until the first documents are back, searches on it find nothing,
and the confirm dialog says answers for the folder are unavailable until it finishes.

**Remove** stops the worker (waiting up to 30 s; a `409` if it is still finishing a file), deletes
the `.db`, `-wal`, `-shm` and cache files and the registry row, whose history rows go with it.
History of questions asked of all folders (`folder_id` NULL) stays. The folder itself is never
written to; a test compares every file before and after.

**Which folders can be connected.** Refused, each with its reason: the disk root, the home folder
itself, hidden folders (the name or any parent below home), the app's own data folder or a folder
containing it, system folders (`/System`, `/Library`, `/Applications`, `/usr`, `/bin`, `/sbin`,
`/etc`, `/var`, `/private`, `/dev`, `/cores`, `/opt`, and `/proc`, `/sys`, `/boot`, `/run`, `/lib`
on Linux), and everything in `~/Library` **except** `~/Library/Mobile Documents/com~apple~CloudDocs`
(iCloud Drive) and `~/Library/CloudStorage` (Dropbox, Google Drive, OneDrive), which are the
cloud-synced folders the app supports. Symlinks are resolved before any check. A folder equal to,
inside or containing a connected folder is refused. `~` in a pasted path means the app's idea of the
home folder.

**A test-only hook, unreachable in production.** macOS puts pytest's temporary folders under
`/private/var`, which the system-folder rule refuses. `UiConfig.system_exempt` lists folders that
skip *that one rule* (the home, hidden, Library, data-folder and overlap rules still apply, so they
are tested with a fake home). It is a field of a dataclass that only code can build: there is no
command-line flag, no environment variable and no setting, a test asserts `docs-index ui` accepts
exactly `--port`, `--no-browser` and `--data-dir`, that the GUI modules never read the environment,
and that the app `docs-index ui` builds refuses `/etc`, `/private` and (on macOS) pytest's own
temporary folders.

**Limits.** 10 folders, and 20,000 supported files per folder, checked when connecting by a walk
that gives up early (200,000 entries) and counts only what the indexer would index. A folder that
later grows past the limit keeps working; the dashboard shows a warning after the next full scan.
Files over 100 MB are listed in the preview and are not indexed.

## Addendum: PR C, ask one folder (2026-12-24)

**Ask calls `answer_question` as it is.** One folder, one index, the unchanged pipeline and prompts,
so the retrieval eval is untouched; the retrieve/answer split waits for PR D ("All folders").
`scope` is already in the request (a folder id or `all`); `all` answers 400 until PR D.

**Order of checks in `POST /api/ask`**, each refusing before anything costs money: question
(3 to 300 characters, no control characters) -> folder exists -> **a stored cloud acknowledgement**
(read from the registry on every question, not from memory, so a missing one cannot be bypassed;
`403 cloud_ack_required`) -> not being rebuilt (`409`) -> something indexed (`409`) -> one question
at a time (`429`, so free-tier quotas are not spent in parallel) -> an LLM chain exists
(`503 no_key`, which says what to put in `.env`) -> the answer. A provider failure is `502`, unless
no cloud key is configured at all, which is the same `no_key` state. Questions that fail are not
saved to the history. A folder that is still indexing can be asked: the answer says it was made
from what was indexed so far (`partial_index`).

**The refusal number is shown, not hidden.** Every answer carries `details`: the best vector
similarity, the refusal threshold (0.66, tuned on the FastAPI docs), who answered, model calls and
timings. The page shows them in a collapsed "Details" section, so a wrong "Not found" on personal
notes can be traced to the number that caused it (the plan's Risks section). The same object is
stored in the history entry, and a saved answer is shown again without asking the model.

**History** is the `history` table created in PR A: one row per answered question with the whole
payload as JSON, the newest 1,000 kept per folder, cascade-deleted with the folder. Entries that
no longer parse are skipped, not fatal.

**Open file and Reveal in Finder** (`gui/opener.py`) judge a file by what it *is*, not by what it is
called. The relative name must be in that folder's index; it is then resolved with symlinks
followed, and only the resolved path is checked: inside the folder, a regular file, and an
extension in `.md .txt .pdf .docx .xlsx`. So a `notes.md` that is a link to `install.command`, or to
a file outside the folder, is refused. `open` is run with an argument list (never a shell) and the
absolute resolved path, so a name starting with `-` cannot become an option. Between the check and
`open` a file could still be swapped by a program running as the same user; that program is out of
scope in the threat model (docs/security.md).

**Source preview** reuses `DocsService.read_page` (the MCP tool's code): indexed files only,
`resolve_inside` on the real path, the section's text, and a note when the file changed since it was
indexed. The page highlights the verified quote in it.

**Keys from the data folder's `.env`.** Settings were already read from `.env` in the working
folder; `<data dir>/.env` is now read too, for running outside the repo. Starting the app sets
every file under the data folder to 0600, so a `.env` that others could read is tightened. The
mode is looked at first and a warning is printed (the path only, never the contents).

