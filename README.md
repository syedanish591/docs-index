# docs-index

A local-first RAG system: it indexes a folder of documents, keeps the index in sync as files
change, and serves hybrid search with page-level citations over MCP.

Status: milestone 0 (project setup). See `docs/adr/0001-architecture.md` for the design.

## Development

```
make install   # uv sync
make test      # pytest with coverage gate
make check     # ruff, pyright, pytest
```

Requires [uv](https://docs.astral.sh/uv/). Python 3.12 is installed automatically.

## Licence

MIT
