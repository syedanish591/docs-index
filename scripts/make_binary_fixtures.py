"""Convert a few corpus pages to PDF and DOCX so the demo corpus has binary documents.

Dev-only tool (reportlab + python-docx). Output is committed; run it again only if the source
pages or this converter change:

    uv run python scripts/make_binary_fixtures.py

The conversion is deliberately simple (headings, paragraphs, bullets, code blocks, admonitions)
and deterministic, so re-running it produces byte-identical files.
"""

from __future__ import annotations

import html
import re
import textwrap
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Pt
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Flowable, Paragraph, Preformatted, SimpleDocTemplate, Spacer

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "scripts" / "fixture_sources"
OUT_DIR = ROOT / "corpus" / "binary"

# (source page in scripts/fixture_sources, output file name). The sources are verbatim copies of
# upstream pages, kept outside corpus/ so the same text is not indexed twice.
PDF_PAGES: list[tuple[str, str]] = [
    ("server-workers.md", "server-workers.pdf"),
    ("manually.md", "run-a-server-manually.pdf"),
    ("fastapi-cli.md", "fastapi-cli.pdf"),
]
DOCX_PAGES: list[tuple[str, str]] = [
    ("security-index.md", "security-concepts.docx"),
    ("features.md", "features.docx"),
]

FIXED_DATE = datetime(2026, 1, 1)  # fixed on purpose, for reproducible output
_TAGS = re.compile(r"</?(?:font|span|u|b|div|abbr|dfn|strong|em|br)\b[^>]*>")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_ANCHOR = re.compile(r"\s*\{ #[^}]*\}\s*$")
_BULLET = re.compile(r"^(\s*)[*-]\s+(.*)$")
_FENCE = re.compile(r"^\s*```")
_ADMONITION = re.compile(r"^///\s*(\w+)")
_BOX_CHARS = {
    0x251C: "+",  # box drawings: tree branch
    0x2514: "+",
    0x2502: "|",
    0x2500: "-",
    0x2019: "'",  # typographic quotes
    0x201C: '"',
    0x201D: '"',
}


@dataclass(frozen=True)
class Block:
    kind: str  # h1 h2 h3 p bullet code label
    text: str
    level: int = 0  # bullet nesting level


def clean_inline(text: str) -> str:
    """Strip Markdown/HTML decoration from a line of prose."""
    text = _IMAGE.sub("", text)
    text = _LINK.sub(r"\1", text)
    text = _TAGS.sub("", text)
    text = html.unescape(text)
    return text.replace("**", "").replace("`", "").strip()


def clean_code(line: str) -> str:
    return html.unescape(_TAGS.sub("", line)).rstrip()


def parse_markdown(source: str) -> list[Block]:
    """Turn a docs page into a flat list of blocks."""
    blocks: list[Block] = []
    paragraph: list[str] = []
    code: list[str] = []
    in_code = False

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append(Block("p", " ".join(paragraph)))
            paragraph.clear()

    for raw in source.splitlines():
        if _FENCE.match(raw):
            if in_code:
                blocks.append(Block("code", "\n".join(code)))
                code.clear()
            else:
                flush_paragraph()
            in_code = not in_code
            continue
        if in_code:
            code.append(clean_code(raw))
            continue

        stripped = raw.strip()
        if not stripped or stripped.startswith(("////", "<div")) or stripped == "</div>":
            flush_paragraph()
            continue
        if (admonition := _ADMONITION.match(stripped)) is not None:
            flush_paragraph()
            blocks.append(Block("label", admonition.group(1).capitalize()))
            continue
        if stripped == "///":
            flush_paragraph()
            continue
        if stripped.startswith("#"):
            flush_paragraph()
            hashes = len(stripped) - len(stripped.lstrip("#"))
            title = clean_inline(_ANCHOR.sub("", stripped.lstrip("#").strip()))
            blocks.append(Block(f"h{min(hashes, 3)}", title))
            continue
        if (bullet := _BULLET.match(raw)) is not None:
            flush_paragraph()
            level = len(bullet.group(1)) // 4
            blocks.append(Block("bullet", clean_inline(bullet.group(2)), level))
            continue
        if cleaned := clean_inline(stripped):
            paragraph.append(cleaned)
    flush_paragraph()
    return [b for b in blocks if b.text or b.kind == "code"]


def _latin1_safe(text: str) -> str:
    """The built-in PDF fonts only cover Latin-1; drop emoji and map box-drawing characters."""
    text = text.translate(_BOX_CHARS)
    return text.encode("cp1252", errors="ignore").decode("cp1252").rstrip()


def build_pdf(blocks: list[Block], target: Path) -> None:
    styles = getSampleStyleSheet()
    code_style = ParagraphStyle("Code", parent=styles["Code"], fontSize=8, leading=10)
    story: list[Flowable] = []
    for block in blocks:
        text = _latin1_safe(block.text) if block.kind != "code" else block.text
        if block.kind in {"h1", "h2", "h3"}:
            story.append(Paragraph(escape(text), styles[f"Heading{block.kind[1]}"]))
        elif block.kind == "bullet":
            indent = 0.6 * cm * (block.level + 1)
            style = ParagraphStyle(
                f"Bullet{block.level}", parent=styles["BodyText"], leftIndent=indent + 0.4 * cm
            )
            story.append(Paragraph(escape(text), style, bulletText="•"))
        elif block.kind == "label":
            story.append(Paragraph(f"<b>{escape(text)}</b>", styles["BodyText"]))
        elif block.kind == "code":
            lines = [
                wrapped
                for line in block.text.splitlines()
                for wrapped in textwrap.wrap(
                    _latin1_safe(line), 95, replace_whitespace=False, drop_whitespace=False
                )
                or [""]
            ]
            story.append(Preformatted("\n".join(lines), code_style))
            story.append(Spacer(1, 6))
        else:
            story.append(Paragraph(escape(text), styles["BodyText"]))
    document = SimpleDocTemplate(
        str(target),
        pagesize=A4,
        title=_title(blocks),
        author="docs-index fixture generator",
        invariant=1,
    )
    document.build(story)


def build_docx(blocks: list[Block], target: Path) -> None:
    document = Document()
    properties = document.core_properties
    properties.title = _title(blocks)
    properties.author = "docs-index fixture generator"
    properties.created = properties.modified = FIXED_DATE
    properties.last_modified_by = ""
    for block in blocks:
        if block.kind in {"h1", "h2", "h3"}:
            document.add_heading(block.text, level=int(block.kind[1]))
        elif block.kind == "bullet":
            suffix = "" if block.level == 0 else f" {min(block.level + 1, 3)}"
            document.add_paragraph(block.text, style=f"List Bullet{suffix}")
        elif block.kind == "label":
            document.add_paragraph().add_run(block.text).bold = True
        elif block.kind == "code":
            run = document.add_paragraph().add_run(block.text)
            run.font.name = "Courier New"
            run.font.size = Pt(9)
        else:
            document.add_paragraph(block.text)
    document.save(str(target))
    _normalise_zip(target)


def _normalise_zip(path: Path) -> None:
    """Rewrite the archive with fixed timestamps so the bytes do not change between runs."""
    with zipfile.ZipFile(path) as archive:
        members = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members:
            entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)


def _title(blocks: list[Block]) -> str:
    return next((b.text for b in blocks if b.kind == "h1"), "Untitled")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for page, name in PDF_PAGES:
        blocks = parse_markdown((SRC_DIR / page).read_text(encoding="utf-8"))
        build_pdf(blocks, OUT_DIR / name)
        print(f"{page} -> corpus/binary/{name}")
    for page, name in DOCX_PAGES:
        blocks = parse_markdown((SRC_DIR / page).read_text(encoding="utf-8"))
        build_docx(blocks, OUT_DIR / name)
        print(f"{page} -> corpus/binary/{name}")


if __name__ == "__main__":
    main()
