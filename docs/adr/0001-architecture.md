# ADR 0001: Architecture

Status: accepted

## Context

docs-index is a local-first RAG system. It indexes a folder of documents, keeps the index in sync
as files change, and serves hybrid (keyword + vector) search with page-level citations over MCP.
It is a portfolio project that must be measured, tested, reproducible and safe by default, and it
must run on a laptop and in a single container on Google Cloud Run at no or near-zero cost.

## Decision

- **Language and tooling:** Python 3.12 managed with `uv`; ruff, pyright and pytest in CI.
- **Storage:** one SQLite file holding metadata, an FTS5 keyword index and sqlite-vec vectors,
  with one transaction per document. No vector database or database server.
- **Embeddings:** `fastembed` (ONNX, CPU) in-process, same model locally and in the container.
  The model name is stored with every vector; changing it requires a full re-index.
- **Parsing:** `pypdf` for PDF (keeps the repo MIT-compatible), python-docx, openpyxl, plain
  text/Markdown. DOCX has no page numbers, so citations use heading path + paragraph number.
- **Answer LLM:** Gemini free tier, Groq free tier on rate-limit errors, Ollama (3-4B) offline,
  all behind one `LLMProvider` interface with timeouts, retries and fallback.
- **MCP:** official Python SDK (FastMCP). Tools: `search_documents`, `read_page`,
  `list_documents`, `get_outline`, `index_status`. stdio for Claude Desktop; Streamable HTTP with
  a bearer token in the container. Strictly read-only: no tool writes, deletes, runs commands or
  fetches URLs.
- **UI:** Streamlit chat page with clickable citations and an index-status panel.
- **No LangChain or LlamaIndex:** the core stays small and readable.
- **Deployment:** one Docker image on Cloud Run. CI builds the index and bakes it into the image,
  opened read-only. Live folder sync is demonstrated locally and on video, off in the hosted demo.

## Alternatives considered

- Dedicated vector database (Qdrant, Chroma, pgvector): extra process and operations cost for a
  corpus that fits comfortably in SQLite.
- PyMuPDF for PDF: better extraction but AGPL, which conflicts with an MIT repo.
- LangChain / LlamaIndex: faster to start, but heavy, fast-moving abstractions that hide the
  retrieval logic this project is meant to demonstrate.
- Hosted embedding APIs: add cost, latency and a network dependency, and break offline use.

## Consequences

- Deployment and backup are a single file; the hosted image is immutable and reproducible.
- Brute-force or sqlite-vec search limits scale to roughly a single user's document set.
- Changing the embedding model forces a full re-index.
- PDF extraction quality is bounded by pypdf; scanned PDFs (no OCR) are out of scope.
- Free-tier LLMs can rate-limit, so the provider fallback chain is required, not optional.
- Retrieved text is untrusted: it is quoted in prompts and can never trigger tool calls.
