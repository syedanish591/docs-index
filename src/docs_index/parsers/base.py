"""The parser interface and the block type every parser produces."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class ParseError(Exception):
    """A file that cannot be turned into text. The message is shown to the user and stored."""


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    CODE = "code"  # fenced code: kept whole when it fits
    TABLE = "table"  # Markdown or DOCX table: kept whole when it fits
    HEADER = "header"  # XLSX header row, repeated at the top of every chunk of the sheet
    ROW = "row"  # XLSX data row


@dataclass(frozen=True, slots=True)
class Block:
    """One structural unit of a document, with the location fields that apply to it."""

    kind: BlockKind
    text: str
    heading_path: tuple[str, ...] = ()
    page: int | None = None
    paragraph: int | None = None
    sheet: str | None = None
    row: int | None = None


class Parser(Protocol):
    """Turn the bytes of one file into ordered blocks. Raise ``ParseError`` on bad input."""

    def __call__(self, data: bytes) -> list[Block]: ...
