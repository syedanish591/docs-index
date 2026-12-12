"""Data model: documents and chunks.

Locations follow the citation formats the evaluation set uses (see ADR 0002):
Markdown cites the heading path, PDF cites ``page N``, DOCX cites heading path + ``¶N``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum

HEADING_SEPARATOR = " > "


class DocumentType(StrEnum):
    PDF = "pdf"
    DOCX = "docx"
    XLSX = "xlsx"
    MARKDOWN = "markdown"
    TEXT = "text"


class Status(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


SUFFIXES: dict[str, DocumentType] = {
    ".pdf": DocumentType.PDF,
    ".docx": DocumentType.DOCX,
    ".xlsx": DocumentType.XLSX,
    ".md": DocumentType.MARKDOWN,
    ".markdown": DocumentType.MARKDOWN,
    ".txt": DocumentType.TEXT,
}


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class Document:
    """A file in the indexed folder. ``path`` is relative to the folder, with ``/`` separators."""

    path: str
    sha256: str
    type: DocumentType
    size: int
    mtime_ns: int
    status: Status = Status.PENDING
    error: str | None = None
    inputs_sha256: str = ""  # hash of the non-file inputs: chunking settings and included code


@dataclass(frozen=True, slots=True)
class Location:
    """Where a chunk sits inside its document. Unused fields stay ``None`` or empty."""

    heading_path: tuple[str, ...] = ()
    page: int | None = None  # PDF, 1-based
    paragraph_start: int | None = None  # DOCX, Markdown, text; 1-based
    paragraph_end: int | None = None
    sheet: str | None = None  # XLSX
    row_start: int | None = None  # XLSX, 1-based sheet row numbers
    row_end: int | None = None

    def citation(self, kind: DocumentType) -> str:
        """The human-readable location string used in citations."""
        heading = HEADING_SEPARATOR.join(self.heading_path)
        match kind:
            case DocumentType.PDF:
                return f"page {self.page}" if self.page is not None else ""
            case DocumentType.DOCX:
                paragraph = f"¶{self.paragraph_start}" if self.paragraph_start is not None else ""
                return HEADING_SEPARATOR.join(part for part in (heading, paragraph) if part)
            case DocumentType.XLSX:
                rows = ""
                if self.row_start is not None:
                    rows = f"rows {self.row_start}-{self.row_end}"
                return HEADING_SEPARATOR.join(part for part in (self.sheet or "", rows) if part)
            case DocumentType.MARKDOWN:
                return heading
            case DocumentType.TEXT:
                return f"¶{self.paragraph_start}" if self.paragraph_start is not None else ""


@dataclass(frozen=True, slots=True)
class Chunk:
    """A searchable piece of one document.

    ``char_start``/``char_end`` are offsets into the document's extracted text (the parsed blocks
    joined as described in ``chunker``), not into the raw file. For XLSX the offsets cover the data
    rows only; the repeated header row is not part of the slice.
    """

    id: str
    document: str  # relative path of the owning document
    ordinal: int
    text: str
    location: Location
    char_start: int
    char_end: int
    text_sha256: str


def make_chunk_id(document_path: str, text_sha256: str, repeat: int) -> str:
    """Deterministic id from path, chunk text and how often that text already occurred.

    It does not depend on the ordinal, so editing one section leaves the ids of all unchanged
    chunks in the same document intact.
    """
    return sha256_hex(f"{document_path}\0{text_sha256}\0{repeat}")[:20]
