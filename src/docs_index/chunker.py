"""Turn parsed blocks into chunks.

Rules
-----
* A chunk never crosses a heading-path, page or sheet boundary, so every chunk has one citation.
* Blocks are packed greedily up to ``TARGET_TOKENS``. Tokens are estimated as ``characters / 4``;
  there is no tokenizer dependency.
* A code block or table that fits under ``MAX_TOKENS`` is never split. Larger blocks and long
  paragraphs are cut at line or sentence ends (then spaces), and code pieces are not re-fenced.
* When a section needs several chunks, each starts with about ``OVERLAP_TOKENS`` of the end of the
  previous one (never inside a code block or table).
* Chunks that hold only headings (no body text) are dropped; the heading is in the path anyway.
* XLSX: the sheet's header row is repeated at the top of every chunk of that sheet.

The *extracted text* of a document is its blocks joined with a blank line (rows and split pieces
with a single newline). Chunk text is a slice of it; ``char_start`` and ``char_end`` are offsets
into it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from docs_index.models import Chunk, Location, make_chunk_id, sha256_hex
from docs_index.parsers.base import Block, BlockKind

CHARS_PER_TOKEN = 4
TARGET_TOKENS = 500
MAX_TOKENS = 800
OVERLAP_TOKENS = 50
TARGET_CHARS = TARGET_TOKENS * CHARS_PER_TOKEN
MAX_CHARS = MAX_TOKENS * CHARS_PER_TOKEN
OVERLAP_CHARS = OVERLAP_TOKENS * CHARS_PER_TOKEN

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n")
_WHOLE = {BlockKind.CODE, BlockKind.TABLE}


def estimate_tokens(text: str) -> int:
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


@dataclass(frozen=True, slots=True)
class _Placed:
    block: Block
    start: int
    end: int


def _split_long(text: str, limit: int) -> list[str]:
    """Cut ``text`` into pieces of at most ``limit`` characters, at line or sentence ends."""
    pieces: list[str] = []
    current = ""
    for part in _sentences(text):
        if current and len(current) + len(part) > limit:
            pieces.append(current.strip())
            current = ""
        while len(part) > limit:  # no boundary at all: break at a space, else hard cut
            cut = part.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            pieces.append(part[:cut].strip())
            part = part[cut:]
        current += part
    if current.strip():
        pieces.append(current.strip())
    return [piece for piece in pieces if piece]


def _sentences(text: str) -> list[str]:
    parts: list[str] = []
    last = 0
    for match in _SENTENCE_END.finditer(text):
        parts.append(text[last : match.end()])
        last = match.end()
    parts.append(text[last:])
    return [part for part in parts if part]


def _expand(blocks: list[Block]) -> list[tuple[Block, str]]:
    """Split oversize blocks. Returns (block, joiner placed before it)."""
    out: list[tuple[Block, str]] = []
    for block in blocks:
        tight = block.kind in {BlockKind.ROW, BlockKind.HEADER}
        limit = TARGET_CHARS if block.kind not in _WHOLE else MAX_CHARS
        if len(block.text) > (MAX_CHARS if block.kind in _WHOLE else TARGET_CHARS):
            pieces = _split_long(block.text, limit)
            for index, piece in enumerate(pieces):
                out.append((replace(block, text=piece), "\n" if index or tight else "\n\n"))
        else:
            out.append((block, "\n" if tight else "\n\n"))
    return out


def _place(blocks: list[Block]) -> tuple[str, list[_Placed]]:
    parts: list[str] = []
    placed: list[_Placed] = []
    position = 0
    for block, joiner in _expand(blocks):
        if parts:
            parts.append(joiner)
            position += len(joiner)
        parts.append(block.text)
        placed.append(_Placed(block, position, position + len(block.text)))
        position += len(block.text)
    return "".join(parts), placed


def _group_key(block: Block) -> tuple[tuple[str, ...], int | None, str | None]:
    return (block.heading_path, block.page, block.sheet)


def _location(blocks: list[Block]) -> Location:
    first = blocks[0]
    paragraphs = [b.paragraph for b in blocks if b.paragraph is not None]
    rows = [b.row for b in blocks if b.row is not None]
    return Location(
        heading_path=first.heading_path,
        page=first.page,
        paragraph_start=min(paragraphs) if paragraphs else None,
        paragraph_end=max(paragraphs) if paragraphs else None,
        sheet=first.sheet,
        row_start=min(rows) if rows else None,
        row_end=max(rows) if rows else None,
    )


def _overlap_start(text: str, previous: list[_Placed]) -> int | None:
    """Offset where the next chunk starts so that it repeats the tail of ``previous``."""
    previous_end = previous[-1].end
    wanted = max(previous_end - OVERLAP_CHARS, previous[0].start)
    for item in previous:
        if wanted >= item.end:
            continue
        if item.block.kind in _WHOLE or item.block.kind is BlockKind.ROW:
            return None
        if wanted <= item.start:
            return item.start
        space = text.find(" ", wanted, item.end)
        return space + 1 if space != -1 else None
    return None


def chunk_blocks(document_path: str, blocks: list[Block]) -> list[Chunk]:
    """Chunk one document's blocks. Output is deterministic for identical input."""
    text, placed = _place(blocks)
    groups: list[list[_Placed]] = []
    for item in placed:
        if groups and _group_key(groups[-1][0].block) == _group_key(item.block):
            groups[-1].append(item)
        else:
            groups.append([item])

    chunks: list[Chunk] = []
    seen: dict[str, int] = {}
    for group in groups:
        header = group[0] if group[0].block.kind is BlockKind.HEADER else None
        body = group[1:] if header else group
        for own, begin in _pack(text, body):
            if all(_is_heading(i) for i in own):
                continue
            start, end = begin, own[-1].end
            piece = text[start:end].strip()
            if header is not None:
                piece = f"{header.block.text}\n{piece}"
            digest = sha256_hex(piece)
            repeat = seen.get(digest, 0)
            seen[digest] = repeat + 1
            chunks.append(
                Chunk(
                    id=make_chunk_id(document_path, digest, repeat),
                    document=document_path,
                    ordinal=len(chunks),
                    text=piece,
                    location=_location([i.block for i in own]),
                    char_start=start,
                    char_end=end,
                    text_sha256=digest,
                )
            )
    return chunks


def _pack(text: str, group: list[_Placed]) -> list[tuple[list[_Placed], int]]:
    """Greedy packing. Returns (blocks owned by the chunk, start offset including overlap)."""
    packed: list[tuple[list[_Placed], int]] = []
    current: list[_Placed] = []
    for item in group:
        size = (item.end - current[0].start) if current else item.end - item.start
        if current and size > TARGET_CHARS and not all(_is_heading(i) for i in current):
            packed.append((current, current[0].start))
            current = []
        current.append(item)
    if current:
        packed.append((current, current[0].start))
    # add overlap between consecutive chunks of this group
    result: list[tuple[list[_Placed], int]] = []
    for index, (own, start) in enumerate(packed):
        if index:
            previous = packed[index - 1][0]
            found = _overlap_start(text, previous)
            if found is not None and found < start:
                start = found
        result.append((own, start))
    return result


def _is_heading(item: _Placed) -> bool:
    return item.block.kind is BlockKind.HEADING
