# docs-index

[![CI](https://github.com/syedanish591/docs-index/actions/workflows/ci.yml/badge.svg)](https://github.com/syedanish591/docs-index/actions/workflows/ci.yml)
[![Security](https://github.com/syedanish591/docs-index/actions/workflows/security.yml/badge.svg)](https://github.com/syedanish591/docs-index/actions/workflows/security.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Ask questions about a folder of documents and get answers whose every citation shows the exact
quote it rests on, checked against the source, or the plain statement "Not found in the
documents."** A local-first RAG system: it indexes a folder (Markdown, text, PDF, DOCX, XLSX),
keeps the index in sync as files change, and serves hybrid search with page-level citations over
[MCP](https://modelcontextprotocol.io) and as a small web page.

**Live demo: https://l6e5p523ebhqz3imhu7mkbbita0gcuzj.lambda-url.ap-south-1.on.aws/** (the FastAPI
documentation; example questions are free, new questions are limited per visitor).

![The demo answering a question, opening a citation and refusing an off-topic one](docs/media/demo.gif)

## Why it is different

- **Citations you can check.** The model proposes quotes; the code verifies each one verbatim
  against the chunk it names and drops any that is not there. An answer left with no verified quote
  becomes "Not found". The model never decides what a citation points at.
- **Honest about what it measured.** Every claim below comes from `eval/results.md`, a fixed
  question set with machine-verified answers, a held-out set that was not tuned against, and a list
  of what still fails ([docs/limitations.md](docs/limitations.md)).
- **Small and safe by default.** One SQLite file (FTS5 and vectors), one in-process embedding model,
  no LangChain or LlamaIndex, a read-only MCP server, documents treated as untrusted data
  ([threat model](docs/security.md)).
- **Runs for $0.** The public demo fits AWS Lambda's always-free allowances and has limits and a
  circuit breaker so visitors cannot run up a bill ([cost table](#expected-monthly-cost)).

## Results

FastAPI docs 0.168.0 (155 documents indexed, 2,530 chunks), 41 development questions (33 answerable, 8
unanswerable, 16 needing two documents); 10 further questions were held out and scored once per
milestone, not tuned against. Full tables, ablations and the failure list: [eval/results.md](eval/results.md).

| | Result |
|---|---|
| Right file in the top 5 | 94% (31 of 33); held-out 8 of 8 |
| Right section in the top 5 | 88% (29 of 33) |
| Two-document questions, both right sections found | **44% (7 of 16)**: the weak spot |
| Answerable questions wrongly refused | 6% (2 of 33) |
| Out-of-scope questions correctly refused | 88% (7 of 8); the miss is q45, see [limitations](docs/limitations.md) |
| Invalid citations in answers (file or location does not exist) | 0 of 48 |
| Search latency (local, median / p95) | 30 / 58 ms |
| Live answer, demo (median) | 1 to 7 s, almost all of it the LLM provider |

> **Citation figures.** `eval/results.md` has two counts of the same strict test (the cited file
> exists and the cited page or section resolves inside it). **205/205** is for *search*: the top 5
> hits of each of the 41 questions. **48/48** is for *answers*: the citations in the 41 answers the
> model gave. This page, the write-up and the demo's About panel quote the answer figure, 48.

## How it works

```mermaid
flowchart LR
    D[Documents] --> I[Parse, chunk, embed<br/>SQLite: text + FTS5 + vectors]
    I --> S[Hybrid search<br/>keyword + vector, fused]
    S --> A[LLM writes an answer from quoted chunks<br/>code verifies every quote]
    A --> M[MCP server<br/>Claude Desktop / Code]
    A --> W[Web demo<br/>AWS Lambda]
```

The full diagram, trust boundaries and a module map are in [docs/architecture.md](docs/architecture.md);
each design choice has an [ADR](docs/adr/) with the alternatives that lost.

## Quickstart

```
make install   # uv sync (needs uv; Python 3.12 is installed for you)
cp .env.example .env              # add a free Gemini and/or Groq key; Ollama needs none
make index                        # index corpus/ into .docs-index/index.db
make app                          # the chat page on http://localhost:8080
make check                        # ruff, pyright, pytest (coverage gate 85%)
make eval                         # score retrieval and answers, write eval/results.md
```

## Ask a question from the command line

```
uv run docs-index ask "Which hashing algorithm do the docs recommend for storing passwords?"
```

The answer comes with sources (file, page or heading, and a link), or the exact line
`Not found in the documents.` Providers are tried in order Gemini, Groq, then a local Ollama model;
`-v` logs which one answered, and `--cache` keeps replies so repeats are free. Retrieved text is
treated as untrusted quoted material, and a citation the model was not shown is dropped. The
design is in [ADR 0006](docs/adr/0006-answers-providers-and-refusal.md).

## Use it from an MCP client

`docs-index serve` is a read-only [MCP](https://modelcontextprotocol.io) server over the index
(`make index` first). Five tools, none of which can write, delete, run commands or fetch URLs:

| Tool | Use it to |
|---|---|
| `search_documents(query, k<=20, path_prefix?, type?)` | find the best passages (keyword + semantic, fused), with file, location and cosine score |
| `read_page(file, location)` | read a page or section fresh from the file on disk; `stale` says if the file changed since indexing |
| `list_documents(path_prefix?, limit)` | see what is indexed and each file's status |
| `get_outline(file)` | list a document's headings, pages or sheets (locations for `read_page`) |
| `index_status()` | document counts by status, last change, embedding model, chunk settings |

Output is capped at about 8,000 characters (a `truncated` flag says when something was cut), file
paths cannot leave the indexed folder, and everything taken from a document is marked
`untrusted_content`. Design and reasons: [ADR 0007](docs/adr/0007-mcp-tool-design.md).

**Claude Code.** The repository's `.mcp.json` registers the server for this project. Run
`make index`, start `claude` in the repository, approve the `docs-index` server when asked, and
ask about the documents. `claude mcp list` shows its state.

**Claude Desktop.** Run `make index` once, then edit
`~/Library/Application Support/Claude/claude_desktop_config.json` directly (macOS; the app's
settings no longer open it for you). Back the file up first, and use a plain-text editor, because
TextEdit can insert curly quotes that break the JSON. Create the file if it does not exist, or add
the `docs-index` entry to an existing `mcpServers` object:

```json
{
  "mcpServers": {
    "docs-index": {
      "command": "/opt/homebrew/bin/uv",
      "args": [
        "run", "--quiet",
        "--directory", "/absolute/path/to/docs-index",
        "docs-index", "serve", "--db", ".docs-index/index.db"
      ]
    }
  }
}
```

Quit and reopen Claude Desktop; the tools appear under the connectors menu. The full path to `uv`
(`which uv`) is needed because the app does not use your shell's `PATH`; `--directory` (replace the placeholder with the
full path of your clone) makes the relative index and model paths resolve against this repository. The first search loads the
embedding model, which takes a few seconds (and a one-off download if `.docs-index/models` is
empty).

**Streamable HTTP.** `MCP_TOKEN=$(openssl rand -hex 32) uv run docs-index serve --http` listens on
`127.0.0.1:8765/mcp`. It refuses to start without a token of at least 16 characters (set it in
the environment or `.env`) and rejects any request without `Authorization: Bearer <token>`. To
use it from Claude Code: `claude mcp add --transport http docs-index http://127.0.0.1:8765/mcp
--header "Authorization: Bearer <token>"`. `--host` can bind another address; put TLS in front
of it if you do.

The HTTP server also limits request bodies (64 KiB) and requests per client (120 a minute, burst
30; `HTTP_MAX_BODY_BYTES`, `HTTP_REQUESTS_PER_MINUTE`, `HTTP_RATE_BURST`), answers `GET /health`
without a token, and writes one JSON log line per event to stderr with a `request_id` (also sent
back as the `X-Request-ID` header). Logs never contain document text, tokens or keys
(`LOG_FORMAT=text` for a terminal). Threat model and known limitations: [docs/security.md](docs/security.md).

## Keep the index in sync with the folder

```
uv run docs-index watch corpus/                   # index, then follow changes
uv run docs-index serve --watch --root corpus/    # the MCP server, with the watcher beside it
```

Adding, editing, renaming and deleting files shows up in search about 1.5 seconds after the save
(1 second for a delete). A rename keeps the document's chunks and vectors; an edit re-embeds only
the changed chunks; a re-scan of an unchanged folder reads no files and writes nothing. Editor and
download scratch files (`~$*`, `*.swp`, `*.tmp`, `*.part`, `.DS_Store`) are ignored, a file still
being copied is indexed once it stops changing, and `.docsindexignore` is respected. A full scan
runs at start and every 10 minutes (`--scan-interval`) to catch missed events; for network or
cloud-synced folders where file events do not arrive, use `--poll` (rescan every 15 seconds, or
`--poll 5`). `index_status` shows the watcher's state, queue length, last scan and last error.
For Claude Desktop add `"--watch", "--root", "<folder>"` to the server's `args`. Design and
trade-offs: [ADR 0008](docs/adr/0008-folder-sync.md). `make sync-loop` runs the sync tests 20 times
in a row.

## Demo corpus and evaluation

`corpus/` holds the English FastAPI docs (150 Markdown pages, MIT licence) plus five PDF and DOCX
documents generated from other pages. Sources and licences are in `corpus/SOURCES.md`.

`eval/questions.jsonl` has 51 questions: 41 for development (33 answerable, 8 unanswerable, 16 of
them needing two documents) and 10 held out for a final check. `eval/verify_questions.py` checks every quoted answer against the corpus, and
`eval/run.py` scores any `(query, k) -> SearchResult` function. Current numbers, including a
keyword baseline, answer quality and refusal, are in `eval/results.md`; held-out scores are
appended to `eval/results-heldout.md` and never overwritten. `eval/answers.py` calls real LLMs
(cached by prompt, throttled for free tiers), so CI runs it only in the nightly/manual
`Answer evaluation` workflow, not on pull requests.

## Public demo on AWS Lambda

A one-page chat UI (plain HTML, CSS and JavaScript; keyboard and screen-reader friendly; works on a
phone) in front of the same retrieval and answer code. Each answer shows a status badge (full,
partial or not found), the answer, and its citations: file and section, the verified quote, and a
source preview with the quote highlighted. There are example questions and an About panel with the
evaluation numbers. Design and reasons: [ADR 0012](docs/adr/0012-aws-lambda-demo.md); threat model:
[docs/security.md](docs/security.md#public-demo-aws-lambda-milestone-9).

```mermaid
flowchart LR
    V[Visitor's browser] -->|HTTPS| U[Lambda function URL<br/>account limit of 10 concurrent runs]
    U --> F["FastAPI via Mangum<br/>arm64, Python 3.12<br/>index + model baked in, read-only"]
    F -->|"limits, answer cache<br/>(DynamoDB, TTL)"| D[(DynamoDB<br/>5/5 provisioned units)]
    F -->|"keys, read at cold start"| S[SSM Parameter Store<br/>SecureString]
    F -->|"only on a new question<br/>within the limits"| L[Gemini, then Groq]
    A[CloudWatch alarm<br/>3,000 calls / 5 min] --> N[SNS: email] --> B[breaker function<br/>sets concurrency to 0]
    B -.-> U
    G[GitHub Actions<br/>OIDC, main only] -->|sam deploy| U
    G -->|daily smoke test| U
```

How abuse is bounded: example questions are answered at build time and cost nothing; a repeated
question is served from a 14-day cache; a visitor gets 6 new answers a day and everyone together
100, then the page says "demo limit reached" while the examples keep working; at most 10 requests
run at once (the account limit); and a traffic alarm stops the whole function if calls pass 10 a second.

Build and run it locally (Docker is needed for the package, not for `make app`):

```
make app             # the same chat page on http://localhost:8080 (limits in memory, keys from .env)
make demo-package    # build/lambda.zip for arm64, fails if it passes Lambda's 250 MiB limit
make demo-smoke URL=https://<id>.lambda-url.ap-south-1.on.aws
```

Deploying (one-time setup, then every push to `main`) is in
[docs/deploy-aws.md](docs/deploy-aws.md).

### Expected monthly cost

| Item | Free allowance | Expected use | Cost |
|---|---|---|---|
| Lambda requests and compute | 1M requests, 400,000 GB-s, always free | a few thousand requests | $0.00 |
| Function URL | no charge | | $0.00 |
| DynamoDB (5 read + 5 write units, TTL) | 25 + 25 units and 25 GB, always free | tiny items | $0.00 |
| CloudWatch Logs (7-day retention) | 5 GB ingest and storage | a few MB | $0.00 |
| CloudWatch alarm | 10 alarms | 1 | $0.00 |
| SNS email, SSM standard parameters, AWS Budgets (2), AWS-managed KMS key | free | | $0.00 |
| S3 for the package (about 130 MB, expires after 14 days) | 5 GB for 12 months on new accounts | | $0.00 for a year, then about $0.01 |
| GitHub Actions (public repository, arm64 runners) | free | | $0.00 |
| Gemini and Groq | free tiers, capped by the limits above | | $0.00 |
| **Total** | | | **$0.00 (at most about $0.01 after the first year)** |

Measured on the deployed function (ap-south-1, arm64, 1536 MB, 2026-12-16):

| | Result |
|---|---|
| Package | 211 MiB unzipped (limit 250), 112 MiB zipped |
| Memory used | 403 to 407 MB (so 1536 MB is for speed, not need; 1024 MB also works) |
| Cold start | 1.3 s init, then 2.5 s to load the model on the first request: 3.8 s billed, about 5 s seen from a browser |
| Warm, prepared example or cached answer | 3 ms in Lambda, 75 to 105 ms from a browser in India |
| Warm, new question | 1 to 7 s: retrieval 20 to 100 ms, the rest is the LLM provider |
| Cold start at 1024 / 768 MB | 4.9 s / 6.2 s billed (more memory buys CPU for the model load only) |


## Security

Prompt injection is contained by structure (quoted data, verified quotes, no tools, flagged results)
rather than by detection; inputs have limits; secrets stay out of logs; CI scans for secrets with a
checksum-pinned gitleaks and audits dependencies. The live injection test (7 poisoned documents) was
run against three models: 0 attacks followed. Details, the public-URL threat model and the accepted
advisory are in [docs/security.md](docs/security.md).

## Limitations

The list is in [docs/limitations.md](docs/limitations.md). The ones to know first: quote
verification proves a quote exists, not that it supports the claim (q45); two-document questions
find the right sections only 44% of the time; an edit that keeps size and modification time is not
noticed; the escalation retry and the quote check have not yet been seen firing on real data; and
under injection a provider's JSON failures can push traffic to the next provider.

## What I'd do next

1. **Check support, not only presence.** A second pass (an entailment model or a stricter prompt)
   asking whether each quote supports the sentence it is attached to; q45 is the regression test.
2. **Fix section-level recall for multi-document questions** (0.438): retrieve per sub-question and
   rank sections, not chunks, then measure it on a larger set.
3. **A bigger, more varied evaluation:** a second corpus, questions written by someone else, and
   adversarial cases where the quote check and the escalation retry must fire.
4. **Optional paranoid sync mode** that hashes every file on every scan.
5. **Sandbox the parsers** in a subprocess with resource limits.
6. **Demo:** streaming answers, and a container image if the corpus outgrows Lambda's 250 MiB.

## Documentation

| | |
|---|---|
| [docs/architecture.md](docs/architecture.md) | the map: diagram, trust boundaries, modules |
| [docs/adr/](docs/adr/) | 12 decision records |
| [docs/limitations.md](docs/limitations.md) | what is not solved |
| [docs/security.md](docs/security.md) | threat model, checklist, live injection results |
| [docs/deploy-aws.md](docs/deploy-aws.md) | deploying the demo |
| [docs/writeup.md](docs/writeup.md) | the write-up |
| [PROGRESS.md](PROGRESS.md) | status and session log |

## Licence

MIT
