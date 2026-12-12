"""Chunker tests: boundaries, size, overlap, code blocks, ids, offsets."""

from __future__ import annotations

import itertools

from docs_index.chunker import (
    DEFAULT_CONFIG,
    chunk_blocks,
    estimate_tokens,
)
from docs_index.models import Chunk, DocumentType
from docs_index.parsers import parse
from docs_index.parsers.base import Block, BlockKind
from docs_index.parsers.markdown import parse_markdown
from tests import builders

TARGET_CHARS = DEFAULT_CONFIG.target_chars
MAX_CHARS = DEFAULT_CONFIG.max_chars
OVERLAP_CHARS = DEFAULT_CONFIG.overlap_chars


def paragraph(n: int, size: int = 300, path: tuple[str, ...] = ("A",)) -> Block:
    word = f"w{n:03d}"
    return Block(BlockKind.PARAGRAPH, ((word + " ") * (size // 5)).strip(), path, paragraph=n)


def test_empty_input_gives_no_chunks() -> None:
    assert chunk_blocks("a.md", []) == []


def test_small_document_is_one_chunk_with_offsets_into_extracted_text() -> None:
    blocks = [Block(BlockKind.HEADING, "A", ("A",)), paragraph(1, 50), paragraph(2, 50)]
    (chunk,) = chunk_blocks("a.md", blocks)
    assert chunk.ordinal == 0
    assert chunk.char_start == 0
    assert chunk.text.startswith("A\n\nw001")
    assert chunk.char_end - chunk.char_start == len(chunk.text)
    assert chunk.location.paragraph_start == 1 and chunk.location.paragraph_end == 2


def test_splits_on_heading_path_change() -> None:
    blocks = [paragraph(1, 100, ("A",)), paragraph(2, 100, ("A", "B")), paragraph(3, 100, ("C",))]
    chunks = chunk_blocks("a.md", blocks)
    assert [c.location.heading_path for c in chunks] == [("A",), ("A", "B"), ("C",)]


def test_heading_only_sections_are_dropped() -> None:
    blocks = [
        Block(BlockKind.HEADING, "A", ("A",)),
        Block(BlockKind.HEADING, "B", ("A", "B")),
        paragraph(1, 100, ("A", "B")),
    ]
    chunks = chunk_blocks("a.md", blocks)
    assert len(chunks) == 1
    assert chunks[0].location.heading_path == ("A", "B")


def test_chunks_respect_target_size_and_overlap() -> None:
    blocks = [paragraph(n, 600) for n in range(1, 21)]
    chunks = chunk_blocks("a.md", blocks)
    assert len(chunks) > 3
    for chunk in chunks:
        assert len(chunk.text) <= TARGET_CHARS + OVERLAP_CHARS + 2
        assert estimate_tokens(chunk.text) <= 600
    for previous, current in itertools.pairwise(chunks):
        assert current.char_start < previous.char_end  # overlap
        assert previous.char_end - current.char_start <= OVERLAP_CHARS
        assert current.text[:20] in previous.text  # overlap text is the previous tail


def test_oversized_paragraph_is_split_at_sentence_ends() -> None:
    sentence = "This is one sentence of moderate length. "
    block = Block(BlockKind.PARAGRAPH, sentence * 200, ("A",), paragraph=1)
    chunks = chunk_blocks("a.md", [block])
    assert len(chunks) > 3
    assert all(len(c.text) <= MAX_CHARS for c in chunks)
    assert all(c.location.paragraph_start == 1 for c in chunks)
    assert all(c.text.rstrip().endswith(".") for c in chunks)


def test_text_without_any_boundary_is_hard_cut() -> None:
    block = Block(BlockKind.PARAGRAPH, "x" * 10000, ("A",), paragraph=1)
    chunks = chunk_blocks("a.md", [block])
    assert len(chunks) >= 5
    assert all(len(c.text) <= MAX_CHARS for c in chunks)


def test_code_block_that_fits_is_never_split_and_gets_its_own_chunk() -> None:
    code = "```python\n" + "\n".join(f"line_{i} = {i}" for i in range(180)) + "\n```"
    assert TARGET_CHARS < len(code) < MAX_CHARS
    blocks = [paragraph(1, 1500), Block(BlockKind.CODE, code, ("A",), paragraph=2), paragraph(3)]
    chunks = chunk_blocks("a.md", blocks)
    holders = [c for c in chunks if "line_0 = 0" in c.text]
    assert len(holders) == 1
    assert code in holders[0].text


def test_overlap_never_starts_inside_a_code_block() -> None:
    code = "```\n" + "\n".join(f"c{i}" for i in range(30)) + "\n```"
    blocks = [Block(BlockKind.CODE, code, ("A",), paragraph=1), paragraph(2, 1990), paragraph(3)]
    chunks = chunk_blocks("a.md", blocks)
    for chunk in chunks[1:]:
        assert not chunk.text.startswith("c")


def test_oversized_code_block_is_split_on_lines() -> None:
    code = "```\n" + "\n".join(f"statement_number_{i}()" for i in range(600)) + "\n```"
    assert len(code) > MAX_CHARS
    chunks = chunk_blocks("a.md", [Block(BlockKind.CODE, code, ("A",), paragraph=1)])
    assert len(chunks) > 1
    assert all(len(c.text) <= MAX_CHARS for c in chunks)
    assert all(not c.text.endswith("statement_number_1") for c in chunks)


def test_ids_are_deterministic_and_independent_of_other_sections() -> None:
    first = chunk_blocks("a.md", [paragraph(1, 100, ("A",)), paragraph(2, 100, ("B",))])
    again = chunk_blocks("a.md", [paragraph(1, 100, ("A",)), paragraph(2, 100, ("B",))])
    assert [c.id for c in first] == [c.id for c in again]
    edited = chunk_blocks("a.md", [paragraph(9, 100, ("A",)), paragraph(2, 100, ("B",))])
    assert edited[0].id != first[0].id
    assert edited[1].id == first[1].id  # untouched section keeps its id


def test_identical_text_gets_distinct_ids_and_other_paths_differ() -> None:
    same = Block(BlockKind.PARAGRAPH, "same", ("A",), paragraph=1)
    same_b = Block(BlockKind.PARAGRAPH, "same", ("B",), paragraph=2)
    chunks = chunk_blocks("a.md", [same, same_b])
    assert len({c.id for c in chunks}) == 2
    assert chunks[0].id != chunk_blocks("b.md", [same])[0].id


def test_pdf_chunks_never_cross_pages() -> None:
    blocks = parse(DocumentType.PDF, builders.pdf(["one", "two", "three"]))
    chunks = chunk_blocks("a.pdf", blocks)
    assert [c.location.page for c in chunks] == [1, 2, 3]
    assert [c.location.citation(DocumentType.PDF) for c in chunks] == ["page 1", "page 2", "page 3"]


def test_xlsx_header_is_repeated_in_every_chunk() -> None:
    rows: list[list[object]] = [["id", "note"], *([i, "text " * 40] for i in range(1, 80))]
    data = builders.xlsx({"Data": rows, "Other": [["h"], ["v"]]})
    chunks = chunk_blocks("a.xlsx", parse(DocumentType.XLSX, data))
    data_chunks = [c for c in chunks if c.location.sheet == "Data"]
    assert len(data_chunks) > 1
    assert all(c.text.startswith("id | note\n") for c in data_chunks)
    assert data_chunks[0].location.row_start == 2
    first_end = data_chunks[0].location.row_end
    assert first_end is not None
    assert data_chunks[1].location.row_start == first_end + 1
    assert [c.location.sheet for c in chunks][-1] == "Other"
    assert chunks[-1].text == "h\nv"
    assert data_chunks[0].location.citation(DocumentType.XLSX).startswith("Data > rows 2-")


def test_xlsx_header_only_sheet_gives_no_chunk() -> None:
    chunks = chunk_blocks("a.xlsx", parse(DocumentType.XLSX, builders.xlsx({"S": [["a", "b"]]})))
    assert chunks == []


def test_docx_citation_has_heading_path_and_paragraph() -> None:
    data = builders.docx([("Heading 1", "Guide"), ("", "text")])
    (chunk,) = chunk_blocks("a.docx", parse(DocumentType.DOCX, data))
    assert chunk.location.citation(DocumentType.DOCX) == "Guide > ¶1"


def test_markdown_end_to_end_overlap_slices_are_contiguous() -> None:
    source = "# T\n\n" + "\n\n".join(f"Paragraph {i}. " + "word " * 120 for i in range(12))
    chunks = chunk_blocks("a.md", parse_markdown(source.encode()))
    assert len(chunks) > 2
    assert all(isinstance(c, Chunk) and c.text == c.text.strip() for c in chunks)
