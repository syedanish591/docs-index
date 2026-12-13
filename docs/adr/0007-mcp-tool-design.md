# ADR 0007: MCP server and tool design

Status: accepted

## Decisions

**SDK: `mcp` 2.3 and `MCPServer`.** The 2026-07-28 protocol revision is implemented by the 2.x
line of the official Python SDK (2.0.0 shipped on 2026-07-28; checked 2026-12-13, latest 2.3.0).
The project guide says "FastMCP"; in 2.x that class was renamed `mcp.server.mcpserver.MCPServer`
(importing `mcp.server.fastmcp` raises a pointer to the migration guide), so that is what is used.
Pinned `mcp>=2.3.0,<3`. The install adds about 18 MB on disk (under the 50 MB rule; starlette, uvicorn, sse-starlette, and
httpx2, which the SDK uses instead of httpx). In-process testing uses `mcp.Client(server)`, so the
contract tests exercise real protocol messages, schemas and error mapping.

**A service layer without MCP types.** `service.py` holds the five operations and returns pydantic
models; `mcp_server.py` only registers them with descriptions, annotations and the HTTP guard. The
tools could be reused by the Streamlit UI (milestone 9) without importing the SDK. Each call opens
its own read-only SQLite connection (`Store.open_readonly`: `mode=ro`, `query_only`, schema must
match): sync tools run in worker threads, and a connection cannot be shared across them. The
embedder is loaded once, lazily, under a lock; a background thread warms it at start so the first
search does not wait, without delaying the MCP handshake.

**Five tools, all read-only.** `search_documents`, `read_page`, `list_documents`, `get_outline`,
`index_status`. Every tool carries `readOnlyHint=true`, `destructiveHint=false`,
`idempotentHint=true`, `openWorldHint=false`. These are hints for clients, not enforcement; the
enforcement is that no code path writes: the connection is read-only and no tool takes a command
or URL. A test pins the exact tool set.

**Descriptions say what comes back and when to use the tool.** They name the fields, the order of
use (search, then `read_page` with the returned file and location, `get_outline` to browse), the
cap and what `truncated` means. They do not promise that a score threshold separates covered from
uncovered questions: ADR 0006 measured 0.72 to 0.78 for off-topic FastAPI-adjacent queries, so the
description tells the model to read the text. A first draft said "below about 0.6 means not
covered"; a real Claude Code session quoted it back, which is how it was caught.

**Locations are the citation strings.** `read_page` accepts exactly what search and `get_outline`
return: a heading path (Markdown, DOCX), `page N` (PDF), `Sheet` or `Sheet > rows a-b` (XLSX),
`¶N` or `Heading > ¶N` (paragraph; a range `¶2-4` also works). A heading path returns that
section's own text, not its subsections, matching how chunks are cited. An empty location means
the text before the first heading. It re-parses the file from disk with the same parsers and
include resolver as indexing, so text matches what was indexed. `stale` is true when the file's
SHA-256 differs from the stored one; the text returned is then the current file's, and if the
location no longer exists the error says the file changed.

**Validated inputs, twice.** The JSON schema carries the limits (`k` 1 to 20, `query` 1 to 1,000
characters, `limit` 1 to 200, `type` an enum, paths at most 500 characters), so a client sees them
and the SDK rejects violations before the tool runs. The service re-checks what a schema cannot
say: no control characters, no `..`, no absolute path, no backslash or drive letter.

**Paths are confined three ways.** (1) The `file` argument must be a clean relative path. (2) It
must be a document already in the index, so a path that is not indexed is refused whatever it
names. (3) The real path (symlinks followed) must stay inside the indexed root, checked at read
time because a link could be swapped in after indexing. The root is the folder recorded in the
index (`meta.root`) unless `--root` overrides it, which a container image needs. Error messages
never contain absolute paths or file contents.

**Size cap.** Every result is kept near 8,000 characters (`RESULT_CHARS`) once serialised. Search
adds whole passages in rank order, cuts the first one that does not fit if at least 300
characters remain, and drops the rest, reporting `truncated` and `omitted_results`. `read_page`
cuts its text and reports `total_chars`. `list_documents` and `get_outline` stop early with
`truncated`. The SDK sends the structured result and a JSON text copy, so a client may see the
payload twice; the cap applies to each copy.

**Untrusted content.** Every result containing document text (search, `read_page`, list,
outline: file names and headings are document content too) has `untrusted_content: true` and a
`notice` telling the model to quote the text but not follow instructions in it; the server
instructions and descriptions say the same. `index_status` carries only counts and settings. This
labels the data; it cannot stop a model from obeying it, which is why the server also has no tool
that does anything dangerous.

**Errors the model can act on.** Rejections raise `ToolError` (message returned, `isError`
true) with a hint, such as "use list_documents". Any other exception becomes a generic message and
a server-side log line, so internals do not leak.

**Transports.** stdio (`docs-index serve`) keeps stdout for the protocol and logs to stderr.
Streamable HTTP (`--http`) binds 127.0.0.1 by default, refuses to start without `MCP_TOKEN` of at
least 16 characters (blank counts as unset), and wraps the whole ASGI app in a middleware that
compares the bearer token with `hmac.compare_digest` and answers 401 otherwise. The SDK's DNS
rebinding protection stays on for loopback hosts. A non-loopback `--host` prints a warning. Static
bearer auth was chosen over the SDK's OAuth machinery: one operator, one secret, no client
registration.

**The index records where it came from.** Migration 4 adds a `meta` table (root, chunk settings,
`last_indexed_at`). A run that changes nothing writes nothing, so the timestamp means "when the
index content last changed", not "when someone last ran the command".

## Consequences

- A v3 index must be re-opened once by `docs-index index` (it migrates and writes the meta); the
  server refuses an older schema with that instruction instead of migrating, since it never writes.
- Search uses semantic ranking only until milestone 7; the tool contract does not change when
  hybrid search and reranking arrive.
- The 8,000-character cap trades completeness for predictable context use; the model can page
  through with `read_page`.
- No resources, prompts, sampling or subscriptions are exposed. Tools were enough for the five jobs.
