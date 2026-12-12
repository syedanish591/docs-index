"""Markdown, including the MkDocs Material / FastAPI dialect. Every choice is in ADR 0003.

Short version: front matter is dropped; ``/// type | title`` admonition markers are removed and
the type or title is kept as a lead-in; ``//// tab`` markers are removed; ``{* file *}`` and
``{!> file !}`` code includes are replaced by the referenced code (honouring ``ln[...]``) when an
include resolver supplies it, and dropped otherwise;
``::: dotted.name`` mkdocstrings lines keep the dotted name; layout HTML tags are stripped and
their text kept; fenced code and tables become single blocks.
"""

from __future__ import annotations

import re

from docs_index.parsers.base import Block, BlockKind
from docs_index.parsers.includes import IncludeResolver, parse_directive, select_lines
from docs_index.parsers.text import decode

_FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})")
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ANCHOR = re.compile(r"\s*\{ ?#[^}]*\}\s*$")
_ADMONITION_OPEN = re.compile(r"^\s*/{3,}\s*([A-Za-z][\w-]*)\s*(?:\|\s*(.*?))?\s*$")
_ADMONITION_CLOSE = re.compile(r"^\s*/{3,}\s*$")
_INCLUDE = re.compile(r"^\s*\{[*!]>?.*[*!]\}\s*$")
_MKDOCSTRINGS = re.compile(r"^:::\s*(\S+)\s*$")
_LAYOUT_TAG = re.compile(
    r"</?(?:div|img|details|summary|table|thead|tbody|tr|th|td|a|p|br|span|script|style|iframe"
    r"|figure|figcaption|center)\b[^>]*>",
    re.IGNORECASE,
)
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_LABELS = {"tip": "Tip", "note": "Note", "warning": "Warning", "danger": "Danger", "info": "Info"}


def _strip_front_matter(lines: list[str]) -> list[str]:
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() in {"---", "..."}:
                return lines[index + 1 :]
    return lines


def _clean_heading(raw: str) -> str:
    return " ".join(_ANCHOR.sub("", raw).split())


def parse_markdown(data: bytes, includes: IncludeResolver | None = None) -> list[Block]:
    lines = _strip_front_matter(decode(data).split("\n"))
    blocks: list[Block] = []
    stack: list[tuple[int, str]] = []
    paragraph_lines: list[str] = []
    paragraph_number = 0
    lead_in = ""  # "Note:" label waiting for the next paragraph of an untitled admonition
    fence: str | None = None
    code_lines: list[str] = []
    skip_indented_options = False

    def path() -> tuple[str, ...]:
        return tuple(title for _, title in stack)

    def add(kind: BlockKind, text: str) -> None:
        nonlocal paragraph_number
        paragraph_number += 1
        blocks.append(Block(kind, text, path(), paragraph=paragraph_number))

    def flush_paragraph() -> None:
        nonlocal lead_in
        if not paragraph_lines:
            return
        text = "\n".join(paragraph_lines).strip()
        paragraph_lines.clear()
        if not text:
            return
        is_table = all(_TABLE_ROW.match(line) for line in text.split("\n"))
        if lead_in:
            text, lead_in = (f"{lead_in} {text}" if not is_table else text), ""
        add(BlockKind.TABLE if is_table else BlockKind.PARAGRAPH, text)

    for line in lines:
        if fence is not None:
            code_lines.append(line)
            match = _FENCE.match(line)
            if match and match.group(2)[0] == fence[0] and len(match.group(2)) >= len(fence):
                add(BlockKind.CODE, "\n".join(code_lines).strip("\n"))
                fence, code_lines = None, []
            continue
        opening = _FENCE.match(line)
        if opening:
            flush_paragraph()
            fence = opening.group(2)
            code_lines = [line]
            continue
        if skip_indented_options and line.startswith((" ", "\t")):
            continue
        skip_indented_options = False
        if not line.strip():
            flush_paragraph()
            continue
        if _ADMONITION_CLOSE.match(line):
            flush_paragraph()
            lead_in = ""
            continue
        admonition = _ADMONITION_OPEN.match(line)
        if admonition:
            flush_paragraph()
            kind, title = admonition.group(1).lower(), (admonition.group(2) or "").strip()
            label = _LABELS.get(kind, "")
            if kind == "tab":
                lead_in = ""
            elif title:
                lead_in = ""
                add(BlockKind.PARAGRAPH, f"{label}: {title}" if label else title)
            else:
                lead_in = f"{label}:" if label else ""
            continue
        if _INCLUDE.match(line):
            flush_paragraph()
            include = parse_directive(line)
            source = includes(include.path) if include and includes else None
            if include and source and source.strip():
                code = select_lines(source, include.ranges)
                add(BlockKind.CODE, f"```{include.language}\n{code}\n```")
            continue
        directive = _MKDOCSTRINGS.match(line)
        if directive:
            flush_paragraph()
            add(BlockKind.PARAGRAPH, directive.group(1))
            skip_indented_options = True
            continue
        heading = _HEADING.match(line)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            title = _clean_heading(heading.group(2))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            blocks.append(Block(BlockKind.HEADING, title, path()))
            continue
        if _LAYOUT_TAG.search(line):
            line = _LAYOUT_TAG.sub("", line)
            if not line.strip():
                flush_paragraph()
                continue
        paragraph_lines.append(line.rstrip())
    flush_paragraph()
    if fence is not None and code_lines:  # unterminated fence: keep what we have
        add(BlockKind.CODE, "\n".join(code_lines).strip("\n"))
    return blocks
