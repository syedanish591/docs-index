# docs-index

A local-first RAG system: it indexes a folder of documents, keeps the index in sync as files
change, and serves hybrid search with page-level citations over MCP.

Status: milestone 1 (demo corpus and evaluation set). See `docs/adr/` for the design decisions.

## Development

```
make install   # uv sync
make test      # pytest with coverage gate
make check     # ruff, pyright, pytest
make eval      # verify the question set, score a search, write eval/results.md
```

Requires [uv](https://docs.astral.sh/uv/). Python 3.12 is installed automatically.

## Demo corpus and evaluation

`corpus/` holds the English FastAPI docs (150 Markdown pages, MIT licence) plus five PDF and DOCX
documents generated from other pages. Sources and licences are in `corpus/SOURCES.md`.

`eval/questions.jsonl` has 50 questions (10 unanswerable, 10 needing two documents, 10 held out
for a final check). `eval/verify_questions.py` checks every quoted answer against the corpus, and
`eval/run.py` scores any `(query, k) -> SearchResult` function. Current numbers, including a
keyword baseline, are in `eval/results.md`.

## Licence

MIT
