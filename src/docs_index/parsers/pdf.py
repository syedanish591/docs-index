"""PDF via pypdf. One page is one citation unit; pages without extractable text are skipped."""

from __future__ import annotations

import re
from io import BytesIO

from pypdf import PdfReader

from docs_index.parsers import limits
from docs_index.parsers.base import Block, BlockKind, ParseError

_BLANK_LINES = re.compile(r"\n[ \t]*\n")


def parse_pdf(data: bytes) -> list[Block]:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ParseError("password-protected PDF (a password is required to read it)")
        if len(reader.pages) > limits.MAX_PDF_PAGES:
            raise ParseError(f"PDF has {len(reader.pages)} pages (limit {limits.MAX_PDF_PAGES})")
        blocks: list[Block] = []
        for number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").replace("\r\n", "\n").replace("\r", "\n")
            for part in _BLANK_LINES.split(text):
                cleaned = "\n".join(line.rstrip() for line in part.strip().split("\n"))
                if cleaned.strip():
                    blocks.append(Block(BlockKind.PARAGRAPH, cleaned, page=number))
    except ParseError:
        raise
    except Exception as error:  # pypdf raises many types on corrupt input
        raise ParseError(f"cannot read PDF: {type(error).__name__}: {error}") from error
    if not blocks:
        raise ParseError("PDF has no extractable text (scanned images? OCR is not supported)")
    return blocks
