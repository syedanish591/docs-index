# Architecture

One SQLite file, one embedding model in the process, one answer pipeline, two front doors (MCP
and the web demo). Reasons for each choice are in the ADRs linked below; this page is the map.

```mermaid
flowchart TB
    subgraph SRC["Documents (untrusted)"]
        F["Folder: .md .txt .pdf .docx .xlsx"]
    end

    subgraph IDX["Indexing: docs-index index / watch"]
        direction TB
        W["Watcher + periodic scan<br/>size+mtime, then SHA-256 (ADR 0008)"]
        P["Parsers with limits<br/>pypdf, python-docx, openpyxl, Markdown (ADR 0003)"]
        C["Chunker: about 300 tokens<br/>file + page / heading path + paragraph (ADR 0004)"]
        E["fastembed, bge-small-en-v1.5<br/>ONNX, CPU, in process (ADR 0005)"]
        W --> P --> C --> E
    end

    subgraph DB["SQLite file, one transaction per document"]
        T["documents, chunks, meta"]
        K["FTS5 keyword index<br/>Porter, BM25"]
        V["vectors (sqlite-vec vec0)<br/>numpy copy on Lambda (ADR 0012)"]
    end

    F --> W
    C --> T
    C --> K
    E --> V

    subgraph SEARCH["Hybrid search (ADR 0009)"]
        direction TB
        Q["Question -> plan<br/>split multi-part, changelog stream"]
        R["Keyword top 50 + vector top 50<br/>reciprocal rank fusion, at most 3 per file"]
        Q --> R
    end

    T --- R
    K --- R
    V --- R

    subgraph ANS["Evidence-first answers (ADR 0006, 0010)"]
        direction TB
        TH{"best similarity<br/>below 0.66?"}
        L["LLM chain: Gemini, Groq, Ollama<br/>chunks framed as quoted untrusted data"]
        VER["Code checks every quote verbatim<br/>and every cited chunk was shown;<br/>strips images and unquoted URLs"]
        OUT["status full / partial / none<br/>citations with verified quotes"]
        TH -- no --> L --> VER --> OUT
        TH -- yes --> NF["Not found in the documents."]
    end

    R --> TH

    subgraph FRONT["Front doors"]
        MCP["MCP server, read-only (ADR 0007)<br/>search_documents, read_page,<br/>list_documents, get_outline, index_status<br/>stdio or HTTP + bearer token"]
        WEB["Web demo on AWS Lambda (ADR 0012)<br/>chat page, quotas, answer cache"]
    end

    R --> MCP
    OUT --> WEB
    OUT --> CLI["CLI: docs-index ask"]
    MCP --> CD["Claude Desktop / Claude Code"]
    WEB --> BR["Browser"]
```

## Trust boundaries

| Input | Treated as | Where it is contained |
|---|---|---|
| File contents | untrusted data, never instructions | parser limits (size, pages, zip ratio); framed as quoted material in the prompt; the model has no tools; results returned over MCP carry `untrusted_content: true` ([ADR 0011](adr/0011-security-and-observability.md)) |
| File paths | untrusted | resolved and checked to stay inside the indexed root, every entry point |
| Visitor questions (demo) | untrusted | length and character checks, per-visitor and global daily limits, answers verified like any other ([security.md](security.md#public-demo-aws-lambda-milestone-9)) |
| Requests to the local GUI | untrusted until they pass the gatekeeper | Host, Origin, token to cookie, JSON content type ([security.md](security.md#local-gui-milestone-11)) |
| LLM output | untrusted | JSON schema, quotes verified verbatim, citation ids restricted to chunks shown |

## Where the code is

| Stage | Module |
|---|---|
| Parse and chunk | `parsers/`, `chunker.py` |
| Index and sync | `indexer.py`, `sync.py`, `store.py` |
| Embeddings | `embeddings.py`, `snapshot.py` (numpy vectors for Lambda) |
| Search | `search.py`, `keyword.py`, `decompose.py`, `rerank.py` (off by default) |
| Answers | `answer.py`, `llm.py` |
| MCP | `mcp_server.py`, `service.py`, `http_layer.py` |
| Demo | `demo/` (app, quota, runtime, handler, static page) |
| Local GUI | `gui/` (gatekeeper `security.py`, routes `app.py`, folder rules `paths.py`, `registry.py`, workspaces and status `workspace.py`, live updates `events.py`, `launch.py`, static page; [ADR 0013](adr/0013-local-gui.md)) |
| Logging | `observability.py` |

## Deployment

Local: `docs-index index`, then `serve` (MCP) or `make app` (demo page); `docs-index ui` is the local app for your own folders (milestone 11). Demo: CI builds the index
from `corpus/`, bakes it and the model into a 211 MiB arm64 zip, and deploys it with SAM through
a GitHub OIDC role; keys live in SSM Parameter Store, limits and the answer cache in DynamoDB, and a
traffic alarm can stop the function ([deploy-aws.md](deploy-aws.md)).
