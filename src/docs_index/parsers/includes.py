"""MkDocs code-include directives: ``{* path hl[2] ln[1:9,29] *}`` and ``{!> path !}``.

The directive names a file relative to the docs folder, usually ``../../docs_src/...``. The
indexer keeps those files under ``<folder>/includes/`` with the leading ``../`` removed, so the
path stays below that directory (see ADR 0003). ``ln[...]`` selects 1-based inclusive line ranges;
``hl[...]`` only highlights and is ignored.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

IncludeResolver = Callable[[str], str | None]
"""Maps a normalised include path to the file's text, or None when it is not available."""

_DIRECTIVE = re.compile(r"^\s*\{(?:\*|!>?)\s*(?P<body>.*?)\s*(?:\*|!)\}\s*$")
_LINES = re.compile(r"\bln\[([^\]]*)\]")
LANGUAGES = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".html": "html",
    ".css": "css",
    ".json": "json",
    ".toml": "toml",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".sh": "bash",
    ".txt": "text",
}
OMITTED = "..."


@dataclass(frozen=True, slots=True)
class Include:
    path: str  # normalised, relative, no ".." segments
    ranges: tuple[tuple[int, int], ...]  # empty means the whole file

    @property
    def language(self) -> str:
        suffix = "." + self.path.rsplit(".", 1)[-1].lower() if "." in self.path else ""
        return LANGUAGES.get(suffix, "")


def normalise_path(raw: str) -> str | None:
    """Drop leading ``../`` and ``./``; refuse absolute paths and any remaining ``..``."""
    if raw.startswith(("/", "\\")):
        return None
    parts = raw.replace("\\", "/").split("/")
    while parts and parts[0] in {"..", "."}:
        parts.pop(0)
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return None
    return "/".join(parts)


def _ranges(spec: str) -> tuple[tuple[int, int], ...]:
    result: list[tuple[int, int]] = []
    for item in spec.split(","):
        first, _, last = item.strip().partition(":")
        if first.strip().isdigit() and (not last or last.strip().isdigit()):
            start = int(first)
            result.append((start, int(last) if last else start))
    return tuple(result)


def parse_directive(line: str) -> Include | None:
    match = _DIRECTIVE.match(line)
    if match is None:
        return None
    body = match.group("body")
    tokens = body.split()
    if not tokens:
        return None
    path = normalise_path(tokens[0].rstrip("!"))
    if path is None:
        return None
    lines = _LINES.search(body)
    return Include(path, _ranges(lines.group(1)) if lines else ())


def select_lines(text: str, ranges: tuple[tuple[int, int], ...]) -> str:
    """The whole text, or the chosen line ranges joined by an ``...`` line."""
    lines = text.rstrip("\n").split("\n")
    if not ranges:
        return "\n".join(lines)
    segments = [
        "\n".join(lines[max(start, 1) - 1 : end]) for start, end in ranges if start <= len(lines)
    ]
    return f"\n{OMITTED}\n".join(segment for segment in segments if segment)


def include_paths(data: bytes) -> list[str]:
    """Sorted, unique include paths a Markdown file refers to (used for change detection)."""
    found: set[str] = set()
    for line in data.decode("utf-8", errors="replace").split("\n"):
        if "{" in line:
            include = parse_directive(line)
            if include is not None:
                found.add(include.path)
    return sorted(found)
