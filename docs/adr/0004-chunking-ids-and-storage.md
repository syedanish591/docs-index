# ADR 0004: Chunking, chunk ids and the stored schema

Status: accepted

## Decisions

**Chunking.** Parsers emit ordered blocks (heading, paragraph, code, table, spreadsheet row). The
chunker packs blocks greedily to about 300 tokens (500 until milestone 3, see ADR 0005) with about 50 tokens of overlap, where a token is
estimated as 4 characters (no tokenizer dependency; the estimate is off for code and non-English
text, which is acceptable at this resolution). A chunk never crosses a heading-path, PDF-page or
sheet boundary, so each chunk has exactly one citation. Code blocks and tables that fit under 800
tokens are never split and never start an overlap; larger ones are cut at line ends and are not
re-fenced. A chunk shorter than `min_chars` (default 200) is merged into the previous, else the next, chunk of the same section when the result stays under the maximum; sections never merge across headings, pages or sheets. Target, maximum, overlap and minimum are a `ChunkConfig` (CLI: `--chunk-tokens`, `--min-chunk-chars`); defaults are unchanged apart from the new minimum. Chunks holding only headings are dropped (the heading survives in the path). XLSX header
rows are repeated at the top of each chunk of that sheet.

**Locations.** PDF `page N`; DOCX and Markdown heading path plus paragraph index (DOCX counts all
body paragraphs, empty ones included; Markdown counts non-heading blocks); XLSX sheet plus row
range; plain text paragraph index. The citation string is stored beside the structured columns so
other tools do not re-implement the formatting.

**Offsets.** `char_start`/`char_end` index the document's extracted text (blocks joined by a blank
line), not the raw file, because the parsers drop markup. For XLSX they cover the data rows only.

**Chunk ids.** `sha256(path, chunk text hash, repeat count)[:20]`. The ordinal is deliberately not
an input: editing one section changes only that section's ids, which matters when embeddings are
keyed by chunk id. Identical text in one document gets distinct ids through the repeat count.

**Storage.** One SQLite file, WAL, foreign keys on, schema version in `PRAGMA user_version` with
each migration applied in its own transaction. A document and its chunks are replaced in a single
`BEGIN IMMEDIATE` transaction. `pending` exists in the model for the sync work in milestone 6 but a
single-transaction write goes straight to `ready`, so a crash can never leave a half-written
document. A failed file keeps its row (`failed` plus the error) and loses its old chunks, so stale
text is never served for a file that no longer parses.

**Change detection.** The SHA-256 of the file bytes decides, together with `inputs_sha256` (schema migration 2): a hash of the chunking settings and, for Markdown, the text of every include file the page names. Size and mtime are stored but not
trusted: an unchanged document costs one read and zero database writes. Failed files are retried on
every run. Files that disappear are removed (reported as `removed`).

**Input safety.** Files are read once into memory and parsed from those bytes, so the hash always
describes what was parsed. Each path is resolved and must stay inside the indexed folder (symlinks
that leave it are skipped); hidden files and folders are skipped, as are `SOURCES.md` and `LICENSE*` (corpus metadata); a `.docsindexignore` in the folder adds gitignore-style patterns and can re-include with `!`; files over 100 MB fail without
being read.

## Consequences

PDF text from pypdf has no paragraph structure, so PDF chunks split by blank lines, then sentence
ends. Scanned PDFs fail with an explicit message instead of indexing as empty. The 4-characters-per-token
estimate is a single constant to change if an embedding model's real tokenizer shows it is off.
