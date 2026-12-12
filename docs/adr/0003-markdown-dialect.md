# ADR 0003: How the Markdown parser treats MkDocs / FastAPI syntax

Status: accepted

## Context

The demo corpus is the FastAPI documentation, written for MkDocs Material with extensions. Indexing
the raw text would put markup noise into chunks and embeddings, and a naive parser would treat code
comments such as `# not a heading` as headings. Before writing the parser the corpus was searched
for each construct (counts are for the 150 `.md` pages under `corpus/fastapi/`):

| Construct | Occurrences | Decision |
|---|---|---|
| YAML front matter (`---` block) | 4 files | Dropped. It is page configuration (`hide: navigation`), not content. |
| Heading anchors `# Title { #title }` | every heading | Anchor removed. The heading path matches the evaluation set's location format, which has no anchors. |
| Admonitions `/// tip \| Title` ... `///` (818 marker lines) | 96 files | Marker lines removed, text kept. A title becomes a lead-in paragraph (`Tip: Title`); an untitled admonition prefixes its first paragraph (`Note: ...`). The type carries meaning ("warning") that a reader and a search would want. |
| Tabs `//// tab \| Python 3.10+` ... `////` | 18 | Marker lines removed and the tab title dropped; the body is kept. The titles are Python version labels and add only noise. |
| Code includes `{* ../../docs_src/x.py hl[2] ln[1:9,29] *}` | 92 files, 451 directives | **Inlined** as a fenced code block (language from the extension). `ln[...]` selects 1-based inclusive line ranges, joined by a `...` line; `hl[...]` only highlights and is ignored. The files come from `<folder>/includes/` (see below). If the file is missing, empty, too large (1 MB) or not UTF-8, the directive is dropped. |
| Legacy includes `{!> file !}`, `{!file!}` | 3 files | Same treatment, whole file. |
| mkdocstrings `::: fastapi.HTTPException` + indented options | 22 stub pages | The dotted name is kept as a paragraph (it is the only content of those pages and the likeliest lookup term); the indented option lines are dropped. |
| Layout HTML (`<div>`, `<img>`, `<a>`, `<details>`, `<summary>`) | about 300 lines | Tags from a fixed allow-list are stripped and the text between them kept (`<summary>` text survives). Tags are only stripped outside fenced code, and only the listed layout tags, so inline `<name>` placeholders in prose are untouched. |
| Fenced code (` ``` `, `~~~`, longer fences) | everywhere | One `code` block each. Fence length is tracked so a four-backtick fence can contain three-backtick lines. An unterminated fence runs to the end of the file. |
| Tables | some pages | One `table` block each, kept whole when they fit. |

Setext headings (`Title` over `====`) are not recognised: the corpus has none, and they are rare in
MkDocs projects. Markdown is not rendered; inline syntax (links, emphasis) stays as written because
it is readable and costs little.

## Consequences

- Chunk text for these pages is plain and readable, and no chunk contains `///`, `{*` directives or
  layout tags (checked on the indexed corpus: the only `{*` matches are inside real code).
- Included code is now searchable and citable under the page's heading path.

## Where include files live (revision, milestone 2 follow-up)

The first version of this ADR dropped includes because the files were not in the corpus. They are
now: `corpus/includes/` holds the 305 referenced files, fetched at the pinned commit by
`scripts/fetch_includes.py` and listed in `corpus/SOURCES.md`. The directive path is normalised by
removing leading `../` and `./` (so `../../docs_src/a.py` becomes `docs_src/a.py`) and resolved
under `<indexed folder>/includes/`. A path with any remaining `..`, an absolute path, or a symlink
that resolves outside that folder is refused. The `includes/` folder is on the default ignore
list, so its files are never indexed as documents.

Change detection: a page's stored `inputs_sha256` is a hash of the chunking settings plus the
text of every include it names. Editing or deleting an include re-indexes exactly the pages that
use it; changing the chunk settings re-indexes everything.

Costs: the upstream docs repeat near-identical samples (for example per Python version), and the
inlined code raises the chunk count from 2146 to 2187 (628 chunks contain a fenced block). The chunker keeps a fenced block whole up to 800 estimated tokens and splits larger
ones at line ends.
- If the corpus changes to another dialect, this is the file to revisit (`parsers/markdown.py`);
  the tests in `tests/test_parsers.py` pin each decision above.
