"""Parsers: one function per file type, all with the ``Parser`` signature."""

from __future__ import annotations

from docs_index.models import DocumentType
from docs_index.parsers.base import Block, BlockKind, ParseError, Parser
from docs_index.parsers.docx import parse_docx
from docs_index.parsers.includes import IncludeResolver
from docs_index.parsers.markdown import parse_markdown
from docs_index.parsers.pdf import parse_pdf
from docs_index.parsers.text import parse_text
from docs_index.parsers.xlsx import parse_xlsx

PARSERS: dict[DocumentType, Parser] = {
    DocumentType.PDF: parse_pdf,
    DocumentType.DOCX: parse_docx,
    DocumentType.XLSX: parse_xlsx,
    DocumentType.MARKDOWN: parse_markdown,
    DocumentType.TEXT: parse_text,
}


def parse(kind: DocumentType, data: bytes, includes: IncludeResolver | None = None) -> list[Block]:
    """Parse one file. ``includes`` only matters for Markdown (code-include directives)."""
    if kind is DocumentType.MARKDOWN:
        return parse_markdown(data, includes)
    return PARSERS[kind](data)


__all__ = ["PARSERS", "Block", "BlockKind", "ParseError", "Parser", "parse"]
