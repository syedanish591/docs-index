"""DOCX via python-docx.

Word has no stable page numbers, so the citation is the heading path plus the paragraph number.
Paragraphs are numbered 1-based over the body's top-level paragraphs, empty ones included, which
is the numbering Word users and python-docx both see. Tables take the number of the paragraph
before them and are rendered as text rows.
"""

from __future__ import annotations

from io import BytesIO

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

from docs_index.parsers import limits
from docs_index.parsers.base import Block, BlockKind, ParseError


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style.name if paragraph.style is not None else None
    if style and style.startswith("Heading "):
        suffix = style.split(" ", 1)[1]
        if suffix.isdigit():
            return int(suffix)
    return None


def _table_text(table: Table) -> str:
    lines: list[str] = []
    for row in table.rows:
        cells: list[str] = []
        for cell in row.cells:
            text = " ".join(cell.text.split())
            if not cells or cells[-1] != text or not text:
                cells.append(text)  # merged cells repeat; keep the first copy
        line = " | ".join(cells).strip(" |")
        if line:
            lines.append(line)
    return "\n".join(lines)


def parse_docx(data: bytes) -> list[Block]:
    limits.check_zip_container(data, "DOCX")
    try:
        document = Document(BytesIO(data))
        blocks: list[Block] = []
        stack: list[tuple[int, str]] = []
        number = 0
        for item in document.iter_inner_content():
            if isinstance(item, Table):
                text = _table_text(item)
                if text:
                    path = tuple(title for _, title in stack)
                    blocks.append(Block(BlockKind.TABLE, text, path, paragraph=number or None))
                continue
            number += 1
            text = item.text.strip()
            level = _heading_level(item)
            if level is not None:
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, text))
            if not text:
                continue
            path = tuple(title for _, title in stack)
            kind = BlockKind.HEADING if level is not None else BlockKind.PARAGRAPH
            blocks.append(Block(kind, text, path, paragraph=number))
    except Exception as error:  # zip, XML and python-docx errors all mean "unreadable file"
        raise ParseError(f"cannot read DOCX: {type(error).__name__}: {error}") from error
    return blocks
