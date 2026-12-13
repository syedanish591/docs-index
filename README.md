# docs-index

A local-first RAG system: it indexes a folder of documents, keeps the index in sync as files
change, and serves hybrid search with page-level citations over MCP.

Status: milestone 4 (answers with citations). See `docs/adr/` for the design decisions and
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
