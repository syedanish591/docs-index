"""Size limits for untrusted files, checked before the expensive part of parsing.

A hostile file can be small on disk and huge in memory (a zip bomb inside a DOCX or XLSX, a PDF
with a million pages, a workbook with a million rows). Each limit raises ``ParseError``, so the
file is recorded as failed with the reason and the rest of the folder is indexed normally. The
numbers are generous for real documents (the 155-page demo corpus is far below all of them).
"""

from __future__ import annotations

import zipfile
from io import BytesIO

from docs_index.parsers.base import ParseError

MAX_PDF_PAGES = 2_000
MAX_ZIP_ENTRIES = 10_000
MAX_ZIP_UNCOMPRESSED_BYTES = 500 * 1024 * 1024
MAX_ZIP_RATIO = 200  # uncompressed bytes per compressed byte; real Office files stay under ~20
MAX_XLSX_ROWS = 500_000  # rows with content, over all sheets


def check_zip_container(data: bytes, what: str) -> None:
    """Refuse an Office file whose zip structure promises more data than is sane.

    Sizes come from the zip directory, which a liar can falsify, but the readers below stop at
    the declared size, so the declared size is the bound that matters.
    """
    try:
        entries = zipfile.ZipFile(BytesIO(data)).infolist()
    except zipfile.BadZipFile as error:
        raise ParseError(f"cannot read {what}: not a valid zip container") from error
    if len(entries) > MAX_ZIP_ENTRIES:
        raise ParseError(f"{what} has {len(entries)} zip entries (limit {MAX_ZIP_ENTRIES})")
    total = sum(entry.file_size for entry in entries)
    if total > MAX_ZIP_UNCOMPRESSED_BYTES:
        raise ParseError(
            f"{what} expands to {total // (1024 * 1024)} MB (limit "
            f"{MAX_ZIP_UNCOMPRESSED_BYTES // (1024 * 1024)} MB)"
        )
    packed = sum(entry.compress_size for entry in entries)
    if total > 10 * 1024 * 1024 and total > packed * MAX_ZIP_RATIO:
        raise ParseError(f"{what} has a suspicious compression ratio (limit {MAX_ZIP_RATIO}:1)")
