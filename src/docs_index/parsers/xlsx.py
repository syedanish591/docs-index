"""XLSX via openpyxl (read-only, ``data_only=True``).

``data_only`` returns the value Excel last cached for a formula cell. A workbook written by a
library that never computed its formulas has no cached values; those cells read as empty.
The first non-empty row of each sheet is the header and is repeated in every chunk of that sheet.
"""

from __future__ import annotations

from io import BytesIO

from openpyxl import load_workbook

from docs_index.parsers import limits
from docs_index.parsers.base import Block, BlockKind, ParseError


def _cell(value: object) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def parse_xlsx(data: bytes) -> list[Block]:
    limits.check_zip_container(data, "XLSX")
    try:
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
        blocks: list[Block] = []
        try:
            for sheet in workbook.worksheets:
                header_seen = False
                for number, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                    cells = [_cell(value) for value in row]
                    if not any(cells):
                        continue
                    line = " | ".join(cells).rstrip(" |")
                    kind = BlockKind.ROW if header_seen else BlockKind.HEADER
                    header_seen = True
                    blocks.append(Block(kind, line, sheet=sheet.title, row=number))
                    if len(blocks) > limits.MAX_XLSX_ROWS:
                        raise ParseError(f"XLSX has more than {limits.MAX_XLSX_ROWS} rows")
        finally:
            workbook.close()
    except ParseError:
        raise
    except Exception as error:  # zip, XML and openpyxl errors all mean "unreadable file"
        raise ParseError(f"cannot read XLSX: {type(error).__name__}: {error}") from error
    return blocks
