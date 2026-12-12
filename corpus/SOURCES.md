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
- The code samples that many pages pull in with `{* ../../docs_src/... *}` directives live in
  `docs_src/`, which is not copied. Those pages therefore contain the directive instead of the
  code. Evaluation questions do not depend on those samples.
- The `reference/` pages are thin stubs whose content is generated from docstrings by mkdocstrings
  (`::: fastapi.FastAPI`). They are kept because they are real source pages, but no evaluation
  question relies on them.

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
