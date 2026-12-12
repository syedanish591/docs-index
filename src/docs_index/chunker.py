"""Turn parsed blocks into chunks.

Rules
-----
* A chunk never crosses a heading-path, page or sheet boundary, so every chunk has one citation.
* Blocks are packed greedily up to ``target_tokens``. Tokens are estimated as ``characters / 4``;
  there is no tokenizer dependency.
* A code block or table that fits under ``max_tokens`` is never split. Larger blocks and long
  paragraphs are cut at line or sentence ends (then spaces), and code pieces are not re-fenced.
* When a section needs several chunks, each starts with about ``overlap_tokens`` of the end of the
  previous one (never inside a code block or table).
* A chunk shorter than ``min_chars`` is merged into a neighbour of the same section (never across
  a heading, page or sheet boundary) when the result stays under ``max_tokens``.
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


@dataclass(frozen=True, slots=True)
class ChunkConfig:
    """Chunk sizing. Tokens are estimated as ``characters / 4``.

    ``target_tokens``  pack blocks up to about this size.
    ``max_tokens``     a code block or table up to this size stays whole; merges stay under it.
    ``overlap_tokens`` repeat this much of the previous chunk when a section needs several.
    ``min_chars``      a chunk shorter than this is merged into a neighbour of the same section.
    """

    target_tokens: int = 300
    max_tokens: int = 800
    overlap_tokens: int = 50
    min_chars: int = 200

    def __post_init__(self) -> None:
        if not 0 < self.overlap_tokens < self.target_tokens <= self.max_tokens:
            raise ValueError("need 0 < overlap_tokens < target_tokens <= max_tokens")
        if self.min_chars < 0 or self.min_chars > self.target_tokens * CHARS_PER_TOKEN:
            raise ValueError("min_chars must be between 0 and the target size in characters")

    @property
    def target_chars(self) -> int:
        return self.target_tokens * CHARS_PER_TOKEN

    @property
    def max_chars(self) -> int:
        return self.max_tokens * CHARS_PER_TOKEN

    @property
    def overlap_chars(self) -> int:
        return self.overlap_tokens * CHARS_PER_TOKEN

    @property
    def fingerprint(self) -> str:
        """Changes whenever the settings (or the algorithm, via the version) change."""
        return (
            f"chunker-v2:{self.target_tokens}:{self.max_tokens}:{self.overlap_tokens}:"
            f"{self.min_chars}"
        )


DEFAULT_CONFIG = ChunkConfig()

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


def _expand(blocks: list[Block], config: ChunkConfig) -> list[tuple[Block, str]]:
    """Split oversize blocks. Returns (block, joiner placed before it)."""
    out: list[tuple[Block, str]] = []
    for block in blocks:
        tight = block.kind in {BlockKind.ROW, BlockKind.HEADER}
        limit = config.max_chars if block.kind in _WHOLE else config.target_chars
        if len(block.text) > limit:
            pieces = _split_long(block.text, limit)
            for index, piece in enumerate(pieces):
                out.append((replace(block, text=piece), "\n" if index or tight else "\n\n"))
        else:
            out.append((block, "\n" if tight else "\n\n"))
    return out


def _place(blocks: list[Block], config: ChunkConfig) -> tuple[str, list[_Placed]]:
    parts: list[str] = []
    placed: list[_Placed] = []
    position = 0
    for block, joiner in _expand(blocks, config):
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


def _overlap_start(text: str, previous: list[_Placed], config: ChunkConfig) -> int | None:
    """Offset where the next chunk starts so that it repeats the tail of ``previous``."""
    previous_end = previous[-1].end
    wanted = max(previous_end - config.overlap_chars, previous[0].start)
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


def chunk_blocks(
    document_path: str, blocks: list[Block], config: ChunkConfig = DEFAULT_CONFIG
) -> list[Chunk]:
    """Chunk one document's blocks. Output is deterministic for identical input."""
    text, placed = _place(blocks, config)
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
        for own, begin in _pack(text, body, config):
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


def _span(items: list[_Placed]) -> int:
    return items[-1].end - items[0].start


def _merge_small(packed: list[list[_Placed]], config: ChunkConfig) -> list[list[_Placed]]:
    """Fold chunks shorter than ``min_chars`` into the previous (else next) chunk of the section."""
    index = 0
    while index < len(packed) and len(packed) > 1:
        if _span(packed[index]) >= config.min_chars:
            index += 1
        elif index > 0 and _span(packed[index - 1] + packed[index]) <= config.max_chars:
            packed[index - 1] = packed[index - 1] + packed.pop(index)
        elif (
            index + 1 < len(packed) and _span(packed[index] + packed[index + 1]) <= config.max_chars
        ):
            packed[index] = packed[index] + packed.pop(index + 1)
        else:
            index += 1
    return packed


def _pack(text: str, group: list[_Placed], config: ChunkConfig) -> list[tuple[list[_Placed], int]]:
    """Greedy packing. Returns (blocks owned by the chunk, start offset including overlap)."""
    packed: list[list[_Placed]] = []
    current: list[_Placed] = []
    for item in group:
        size = _span([*current, item])
        if current and size > config.target_chars and not all(_is_heading(i) for i in current):
            packed.append(current)
            current = []
        current.append(item)
    if current:
        packed.append(current)
    packed = _merge_small(packed, config)
    result: list[tuple[list[_Placed], int]] = []
    for index, own in enumerate(packed):
        start = own[0].start
        if index:
            found = _overlap_start(text, packed[index - 1], config)
            if found is not None and found < start:
                start = found
        result.append((own, start))
    return result


def _is_heading(item: _Placed) -> bool:
    return item.block.kind is BlockKind.HEADING
