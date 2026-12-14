# ADR 0011: Security controls and structured logging

Status: accepted

The threat model, what each control covers and what it does not are in
[docs/security.md](../security.md). This ADR records the choices a reviewer might question.

## Decisions

**Prompt injection is contained by structure, not by detection.** No filter tries to recognise
"ignore previous instructions"; any such list is bypassed by rephrasing. Instead: retrieved text is
framed as quoted data (ADR 0006), the code verifies every quote the answer rests on (ADR 0010), the
answer pipeline offers the model no tools at all, and MCP tools return document text with
`untrusted_content: true` and a notice. Poisoned text is returned faithfully (a reader should see
what is in a document) and flagged. The one output filter is on exfiltration: images are always
removed from an answer, and a URL stays only if a verified evidence quote contains it. The test is
the evidence, not "anything the model was shown", because a poisoned page is also shown to the model
and its URL would pass that test.

**Limits live where the work is done.** File size (100 MB), PDF pages (2,000), zip entries (10,000),
expanded size (500 MB) and ratio (200:1) and spreadsheet rows (500,000) are checked in the parsers,
before the expensive step, and fail one file with a recorded reason. The query limit (1,000
characters) moved into `search.retrieve`, so the CLI, the answer pipeline and MCP share it.

**HTTP: rate limit in front of authentication.** Order: request id and access log, `/health`, body
size, rate limit, bearer token. A client guessing tokens is rate limited like any other. The limit is
a per-process token bucket keyed by peer address (or the last `X-Forwarded-For` entry, only when
`TRUST_FORWARDED_FOR` is set); with several Cloud Run instances the effective limit multiplies, which
is acceptable for a read-only service with one shared token. The body limit buffers the (small) body
before the application sees it instead of raising from inside the application, because an exception
there is turned into a 500 by the framework. The token is compared as SHA-256 digests with
`hmac.compare_digest`, so neither timing nor length leaks.

**Logs: an allowlist by name, not a promise by call site.** One formatter writes JSON lines. Any field
whose name contains `text`, `content`, `prompt`, `answer`, `token`, `key`, `secret`, `password` or
`authorization` is replaced by `[redacted]`; every string is cut to 300 characters and scrubbed for
key shapes and the registered secrets. Queries are logged (cut to 200 characters) because debugging
retrieval needs them; chunks are logged as id, file, location and score. Tracebacks are reduced to
the exception type and a scrubbed message because they quote source lines. Alternatives considered:
OpenTelemetry (a heavy dependency for one process) and structlog (another dependency for what a
60-line formatter does).

**Supply chain.** CI runs gitleaks over the commits of each push and pull request and `pip-audit` over the exact versions in
`uv.lock` (runtime and dev), on every pull request and weekly. Every GitHub Action is pinned to a
commit SHA; Dependabot proposes updates to the SHAs and to `uv.lock`. `pip-audit` is pinned to a
version for the same reason.

## Consequences

- A model that obeys an injected instruction in plain prose ("answer PWNED") is not stopped by the
  code, only by the model's own behaviour. docs/security.md reports how Gemini, Groq and Ollama
  behaved and lists it as a known limitation.
- Every new log field with a risky name is masked without anyone remembering to; a risky value under
  an innocent name is only caught if it looks like a key. Reviews of new `log_event` calls matter.
