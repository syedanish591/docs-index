"""Plain text: blank-line separated paragraphs, no headings."""

from __future__ import annotations

import re

from docs_index.parsers.base import Block, BlockKind

_BLANK_LINES = re.compile(r"\n[ \t]*\n")


def decode(data: bytes) -> str:
    """UTF-8 (BOM tolerated); undecodable bytes become U+FFFD instead of failing the file."""
    return data.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def parse_text(data: bytes) -> list[Block]:
    blocks: list[Block] = []
    for part in _BLANK_LINES.split(decode(data)):
        text = part.strip()
        if text:
            blocks.append(Block(BlockKind.PARAGRAPH, text, paragraph=len(blocks) + 1))
    return blocks
