"""Parser tests: every file type, including empty, no-text, protected and malformed inputs."""

from __future__ import annotations

import pytest

from docs_index.models import DocumentType
from docs_index.parsers import BlockKind, ParseError, parse
from docs_index.parsers.markdown import parse_markdown
from docs_index.parsers.text import parse_text
from tests import builders

# -- plain text -------------------------------------------------------------------------------


def test_text_paragraphs_and_crlf() -> None:
    blocks = parse_text(b"first line\r\nsecond\r\n\r\n\r\nthird")
    assert [b.text for b in blocks] == ["first line\nsecond", "third"]
    assert [b.paragraph for b in blocks] == [1, 2]


def test_text_empty_and_whitespace_only() -> None:
    assert parse_text(b"") == []
    assert parse_text(b"  \n\n \t\n") == []


def test_text_bom_and_bad_bytes_do_not_fail() -> None:
    blocks = parse_text(b"\xef\xbb\xbfcaf\xc3\xa9 \xff ok")
    assert blocks[0].text == "café � ok"


# -- markdown ---------------------------------------------------------------------------------

MARKDOWN = """---
hide:
  - navigation
---

# Title { #title }

Intro paragraph
continues here.

## Section { #section }

/// tip | Handy trick

Body of the tip.

///

/// note

Untitled note body.

///

//// tab | Python 3.10+

{* ../../docs_src/app/tutorial001.py hl[2] *}

////

{!> ../../docs_src/app/tutorial002.py!}

::: fastapi.HTTPException
    options:
      members: false

<div class="x">
<img src="/a.png">
</div>

<details markdown="1">
<summary>Click me</summary>

Hidden text.

</details>

```python
# not a heading
x = 1

y = 2
```

| a | b |
| - | - |
| 1 | 2 |
"""


def test_markdown_front_matter_and_heading_anchors() -> None:
    blocks = parse_markdown(MARKDOWN.encode())
    assert "hide" not in " ".join(b.text for b in blocks)
    headings = [(b.text, b.heading_path) for b in blocks if b.kind is BlockKind.HEADING]
    assert headings == [("Title", ("Title",)), ("Section", ("Title", "Section"))]


def test_markdown_admonitions_keep_text_and_drop_markers() -> None:
    texts = [b.text for b in parse_markdown(MARKDOWN.encode())]
    assert "Tip: Handy trick" in texts
    assert "Body of the tip." in texts
    assert "Note: Untitled note body." in texts
    assert not any("///" in t for t in texts)


def test_markdown_code_includes_and_tabs_are_dropped() -> None:
    joined = "\n".join(b.text for b in parse_markdown(MARKDOWN.encode()))
    assert "docs_src" not in joined
    assert "Python 3.10+" not in joined


def test_markdown_mkdocstrings_keeps_name_only() -> None:
    texts = [b.text for b in parse_markdown(MARKDOWN.encode())]
    assert "fastapi.HTTPException" in texts
    assert not any("options" in t or "members" in t for t in texts)


def test_markdown_html_layout_tags_stripped_text_kept() -> None:
    texts = [b.text for b in parse_markdown(MARKDOWN.encode())]
    assert "Click me" in texts
    assert "Hidden text." in texts
    assert not any("<" in t for t in texts if not t.startswith(("x =", "# not")))


def test_markdown_code_block_is_one_block_and_hash_is_not_a_heading() -> None:
    code = [b for b in parse_markdown(MARKDOWN.encode()) if b.kind is BlockKind.CODE]
    assert len(code) == 1
    assert "# not a heading" in code[0].text
    assert "y = 2" in code[0].text


def test_markdown_table_is_one_block() -> None:
    tables = [b for b in parse_markdown(MARKDOWN.encode()) if b.kind is BlockKind.TABLE]
    assert len(tables) == 1
    assert "| 1 | 2 |" in tables[0].text


def test_markdown_paragraph_numbers_skip_headings() -> None:
    blocks = parse_markdown(b"# A\n\none\n\n## B\n\ntwo\n")
    assert [(b.text, b.paragraph) for b in blocks if b.kind is BlockKind.PARAGRAPH] == [
        ("one", 1),
        ("two", 2),
    ]


def test_markdown_empty_and_unterminated_fence() -> None:
    assert parse_markdown(b"") == []
    blocks = parse_markdown(b"# T\n\n```py\nprint(1)\n")
    assert blocks[-1].kind is BlockKind.CODE and "print(1)" in blocks[-1].text


def test_markdown_longer_fence_is_not_closed_by_shorter_one() -> None:
    blocks = parse_markdown(b"````md\n```\ninner\n```\n````\n\nafter\n")
    assert [b.kind for b in blocks] == [BlockKind.CODE, BlockKind.PARAGRAPH]


# -- pdf --------------------------------------------------------------------------------------


def test_pdf_pages_become_cited_blocks() -> None:
    blocks = parse(DocumentType.PDF, builders.pdf(["alpha text", "", "gamma text"]))
    assert [(b.text, b.page) for b in blocks] == [("alpha text", 1), ("gamma text", 3)]


def test_pdf_page_without_text_is_skipped_but_other_pages_survive() -> None:
    blocks = parse(DocumentType.PDF, builders.pdf(["", "only page with text"]))
    assert [b.page for b in blocks] == [2]


def test_pdf_with_no_text_at_all_fails_with_a_reason() -> None:
    with pytest.raises(ParseError, match="no extractable text"):
        parse(DocumentType.PDF, builders.blank_pdf(2))


def test_pdf_password_protected_fails_with_a_reason() -> None:
    with pytest.raises(ParseError, match="password-protected"):
        parse(DocumentType.PDF, builders.encrypted_pdf())


@pytest.mark.parametrize("data", [b"", b"%PDF-1.4 truncated", b"not a pdf at all"])
def test_pdf_empty_or_garbage_fails(data: bytes) -> None:
    with pytest.raises(ParseError, match="cannot read PDF"):
        parse(DocumentType.PDF, data)


# -- docx -------------------------------------------------------------------------------------


def test_docx_heading_path_and_paragraph_numbers_count_empty_paragraphs() -> None:
    data = builders.docx(
        [
            ("Heading 1", "Guide"),
            ("", "intro"),
            ("", ""),
            ("Heading 2", "Setup"),
            ("", "install it"),
        ]
    )
    blocks = parse(DocumentType.DOCX, data)
    assert [(b.text, b.heading_path, b.paragraph) for b in blocks] == [
        ("Guide", ("Guide",), 1),
        ("intro", ("Guide",), 2),
        ("Setup", ("Guide", "Setup"), 4),
        ("install it", ("Guide", "Setup"), 5),
    ]
    assert blocks[0].kind is BlockKind.HEADING


def test_docx_table_is_text_rows_attached_to_previous_paragraph() -> None:
    data = builders.docx([("Heading 1", "T"), ("", "before")], table=[["k", "v"], ["a", "b"]])
    table = [b for b in parse(DocumentType.DOCX, data) if b.kind is BlockKind.TABLE]
    assert [(b.text, b.paragraph) for b in table] == [("k | v\na | b", 2)]


def test_docx_with_no_paragraphs_is_empty_not_an_error() -> None:
    assert parse(DocumentType.DOCX, builders.docx([("", "")])) == []


@pytest.mark.parametrize(
    "data", [b"", b"PK\x03\x04 broken zip", b"plain text pretending to be docx"]
)
def test_docx_malformed_fails(data: bytes) -> None:
    with pytest.raises(ParseError, match="cannot read DOCX"):
        parse(DocumentType.DOCX, data)


def test_docx_valid_zip_that_is_not_a_document_fails() -> None:
    from io import BytesIO
    from zipfile import ZipFile

    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("hello.txt", "hi")
    with pytest.raises(ParseError, match="cannot read DOCX"):
        parse(DocumentType.DOCX, buffer.getvalue())


# -- xlsx -------------------------------------------------------------------------------------


def test_xlsx_header_then_rows_with_sheet_row_numbers() -> None:
    data = builders.xlsx({"People": [["name", "age"], ["Ann", 31], [None, None], ["Bob", 40]]})
    blocks = parse(DocumentType.XLSX, data)
    assert [(b.kind, b.text, b.sheet, b.row) for b in blocks] == [
        (BlockKind.HEADER, "name | age", "People", 1),
        (BlockKind.ROW, "Ann | 31", "People", 2),
        (BlockKind.ROW, "Bob | 40", "People", 4),
    ]


def test_xlsx_uses_cached_formula_values_not_formulas() -> None:
    data = builders.xlsx({"S": [["a", "b"], [1, "=A2+1"]]})
    blocks = parse(DocumentType.XLSX, data)
    assert "=A2+1" not in " ".join(b.text for b in blocks)


def test_xlsx_empty_workbook_is_empty_not_an_error() -> None:
    assert parse(DocumentType.XLSX, builders.xlsx({"Empty": []})) == []


@pytest.mark.parametrize("data", [b"", b"PK\x03\x04 broken"])
def test_xlsx_malformed_fails(data: bytes) -> None:
    with pytest.raises(ParseError, match="cannot read XLSX"):
        parse(DocumentType.XLSX, data)
