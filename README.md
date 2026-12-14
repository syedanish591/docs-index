# docs-index

A local-first RAG system: it indexes a folder of documents, keeps the index in sync as files
change, and serves hybrid search with page-level citations over MCP.

Status: milestone 7 (hybrid search). See `docs/adr/` for the design decisions and
`PROGRESS.md` for where the project stands.

## Development

```
make install   # uv sync
make test      # pytest with coverage gate
make check     # ruff, pyright, pytest
make eval      # verify questions, score retrieval and answers, write eval/results.md
```

Requires [uv](https://docs.astral.sh/uv/). Python 3.12 is installed automatically.

## Ask a question

```
cp .env.example .env              # add a free Gemini and/or Groq key; Ollama needs none
make index                        # index corpus/ into .docs-index/index.db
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

**Claude Desktop.** Run `make index` once, then open Settings > Developer > Edit Config (the file
is `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS) and add:

```json
{
  "mcpServers": {
    "docs-index": {
      "command": "/opt/homebrew/bin/uv",
      "args": [
        "run", "--quiet",
        "--directory", "/Users/syeddanish/Projects/docs-index",
        "docs-index", "serve", "--db", ".docs-index/index.db"
      ]
    }
  }
}
```

Quit and reopen Claude Desktop; the tools appear under the connectors menu. The full path to `uv`
(`which uv`) is needed because the app does not use your shell's `PATH`; `--directory` makes the
relative index and model paths resolve against this repository. The first search loads the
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

`eval/questions.jsonl` has 51 questions (10 unanswerable, 10 needing two documents, 10 held out
for a final check). `eval/verify_questions.py` checks every quoted answer against the corpus, and
`eval/run.py` scores any `(query, k) -> SearchResult` function. Current numbers, including a
keyword baseline, answer quality and refusal, are in `eval/results.md`; held-out scores are
appended to `eval/results-heldout.md` and never overwritten. `eval/answers.py` calls real LLMs
(cached by prompt, throttled for free tiers), so CI runs it only in the nightly/manual
`Answer evaluation` workflow, not on pull requests.

## Licence

MIT
