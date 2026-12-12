# Corpus sources

## FastAPI documentation (English)

| Field | Value |
|---|---|
| Source repository | https://github.com/fastapi/fastapi |
| Path in repository | `docs/en/docs/` |
| Release tag | `0.168.0` (published 2026-12-11) |
| Commit | `a11076c7e22a1d756f3641e7e4a8d8b4b886b229` |
| Retrieved | 2026-12-13 |
| Licence | MIT, Copyright (c) 2018 Sebastián Ramírez. Full text in `corpus/LICENSE-fastapi.txt` |

The repository has a single MIT licence at its root and no separate documentation licence, so the
docs are covered by it and may be redistributed with the licence text. The pages are copied
verbatim (no edits) into `corpus/fastapi/`, keeping their directory structure. The release notes
are included as `corpus/fastapi/release-notes.md`.

### What is in the corpus

- 150 Markdown pages in `corpus/fastapi/`.
- 5 binary documents in `corpus/binary/`, generated from 5 other pages (below).

### What was left out

- Translations (only `docs/en` is used), images, CSS and JavaScript.
- Pages that are include-only snippets or generated at build time: `_llm-test.md`,
  `agent-banner.md`, `translation-banner.md`, `fastapi-people.md` (template-generated).
- Everything under `docs_src/` that no page references (see the next section for what is kept).
- The `reference/` pages are thin stubs whose content is generated from docstrings by mkdocstrings
  (`::: fastapi.FastAPI`). They are kept because they are real source pages, but no evaluation
  question relies on them.

### Included code samples (`corpus/includes/`)

Many pages pull in code with `{* ../../docs_src/... *}` (and a few legacy `{!> ... !}`)
directives. The 305 files those directives name, and only those, are copied unmodified from the
same pinned commit (`a11076c7e22a1d756f3641e7e4a8d8b4b886b229`, tag 0.168.0) into
`corpus/includes/`, keeping the path after the leading `../`:

- `corpus/includes/docs_src/<topic>/<name>.py|.js|.html|.css` (304 files, MIT, same licence as above)
- `corpus/includes/fastapi/openapi/docs.py` (1 file, quoted by one page with a line range)

`scripts/fetch_includes.py` regenerates the folder from the directives in `corpus/fastapi/`
(total 1.2 MB). The indexer does not index these files as documents; the Markdown parser inlines
the referenced lines into the page that includes them (ADR 0003).

### Converted pages (binary fixtures)

Five pages were converted by `scripts/make_binary_fixtures.py` (dev dependencies: reportlab,
python-docx). The verbatim Markdown sources are kept in `scripts/fixture_sources/`, outside the
corpus, so the same text is not indexed twice. The generated files are committed.

| Upstream page | Source copy | Output |
|---|---|---|
| `deployment/server-workers.md` | `scripts/fixture_sources/server-workers.md` | `corpus/binary/server-workers.pdf` |
| `deployment/manually.md` | `scripts/fixture_sources/manually.md` | `corpus/binary/run-a-server-manually.pdf` |
| `fastapi-cli.md` | `scripts/fixture_sources/fastapi-cli.md` | `corpus/binary/fastapi-cli.pdf` |
| `tutorial/security/index.md` | `scripts/fixture_sources/security-index.md` | `corpus/binary/security-concepts.docx` |
| `features.md` | `scripts/fixture_sources/features.md` | `corpus/binary/features.docx` |

The conversion keeps headings, paragraphs, bullets, code blocks and admonitions (rendered as a bold
label). It strips links, images, HTML colour markup and emoji, so wording matches the Markdown but
not the layout. PDF page breaks come from the generator, so cite PDF pages from the committed files.
