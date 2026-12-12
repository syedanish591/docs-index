"""Read corpus files (Markdown, PDF, DOCX) and resolve locations inside them.

A location is a string that points inside one document:

* Markdown: the heading path, e.g. ``Release Notes > 0.168.0 (2026-12-11) > Features``
* PDF: ``page N`` (1-based)
* DOCX: the heading path plus the paragraph number, e.g. ``Security > OpenAPI > ¶36``

This module is used by the question verifier and the metrics runner. It is independent of the
indexing code under ``src/`` on purpose: the evaluation must not trust the system it measures.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from docx import Document
from pypdf import PdfReader

SEPARATOR = " > "
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_ANCHOR = re.compile(r"\s*\{ #[^}]*\}\s*$")
_FENCE = re.compile(r"^\s*```")
_PAGE = re.compile(r"^page (\d+)$")
_PARAGRAPH = re.compile(r"^(?:(.*) > )?¶(\d+)$")


def normalise(text: str) -> str:
    """Collapse whitespace so line wrapping does not matter when comparing text."""
    return " ".join(text.split())


@dataclass(frozen=True)
class Unit:
    """One citable piece of a document: a Markdown line, a PDF page or a DOCX paragraph."""

    text: str
    location: str


@cache
def load_units(path: Path) -> tuple[Unit, ...]:
    suffix = path.suffix.lower()
    if suffix == ".md":
        return _markdown_units(path.read_text(encoding="utf-8"))
    if suffix == ".pdf":
        pages = PdfReader(path).pages
        return tuple(
            Unit(page.extract_text() or "", f"page {number}")
            for number, page in enumerate(pages, start=1)
        )
    if suffix == ".docx":
        return _docx_units(path)
    raise ValueError(f"unsupported file type: {path}")


def _markdown_units(source: str) -> tuple[Unit, ...]:
    units: list[Unit] = []
    stack: list[tuple[int, str]] = []
    in_code = False
    for line in source.splitlines():
        if _FENCE.match(line):
            in_code = not in_code
            continue
        heading = None if in_code else _HEADING.match(line)
        if heading is not None:
            level = len(heading.group(1))
            title = _ANCHOR.sub("", heading.group(2)).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            continue
        if line.strip():
            units.append(Unit(line, SEPARATOR.join(title for _, title in stack)))
    return tuple(units)


def _docx_units(path: Path) -> tuple[Unit, ...]:
    units: list[Unit] = []
    stack: list[tuple[int, str]] = []
    for number, paragraph in enumerate(Document(str(path)).paragraphs, start=1):
        style = (paragraph.style.name if paragraph.style is not None else None) or ""
        if style.startswith("Heading "):
            level = int(style.split()[1])
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, paragraph.text))
        prefix = SEPARATOR.join(title for _, title in stack)
        units.append(Unit(paragraph.text, f"{prefix}{SEPARATOR if prefix else ''}¶{number}"))
    return tuple(units)


def full_text(path: Path) -> str:
    """All text of a document, whitespace-normalised, for substring checks (headings included)."""
    if path.suffix.lower() == ".md":
        return normalise(path.read_text(encoding="utf-8"))
    return normalise(" ".join(unit.text for unit in load_units(path)))


def locate(path: Path, quote: str) -> str | None:
    """Location of the first unit containing ``quote`` (whitespace-insensitive), else None."""
    wanted = normalise(quote)
    for unit in load_units(path):
        if wanted in normalise(unit.text):
            return unit.location
    return None


def location_exists(path: Path, location: str) -> bool:
    """True if ``location`` points at something that exists in the document."""
    suffix = path.suffix.lower()
    if not path.is_file() or suffix not in {".md", ".pdf", ".docx"}:
        return False
    units = load_units(path)
    if suffix == ".pdf":
        match = _PAGE.match(location)
        return match is not None and 1 <= int(match.group(1)) <= len(units)
    if suffix == ".docx":
        match = _PARAGRAPH.match(location)
        return match is not None and any(unit.location == location for unit in units)
    paths = {unit.location for unit in units}
    return any(
        p == location
        or p.startswith(f"{location}{SEPARATOR}")
        or p.endswith(f"{SEPARATOR}{location}")
        for p in paths
    )
