"""Tests for scripts/make_binary_fixtures.py and the committed binary fixtures."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from docx import Document
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent


def _load_script() -> ModuleType:
    path = ROOT / "scripts" / "make_binary_fixtures.py"
    spec = importlib.util.spec_from_file_location("make_binary_fixtures", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


script = _load_script()


def test_parse_markdown_blocks() -> None:
    source = (
        "# Title { #title }\n\n"
        "Some **bold** text with a [link](x.md).\n"
        "Second line.\n\n"
        "* item one\n"
        "    * nested\n\n"
        "/// tip\n\nBe careful.\n\n///\n\n"
        '```console\n$ <font color="#fff">run</font> &apos;x&apos;\n```\n'
    )
    blocks = script.parse_markdown(source)
    assert [(b.kind, b.text) for b in blocks] == [
        ("h1", "Title"),
        ("p", "Some bold text with a link. Second line."),
        ("bullet", "item one"),
        ("bullet", "nested"),
        ("label", "Tip"),
        ("p", "Be careful."),
        ("code", "$ run 'x'"),
    ]
    assert blocks[3].level == 1


def test_latin1_safe_drops_emoji_and_maps_box_chars() -> None:
    assert script._latin1_safe("├── a 🚀") == "+-- a"


@pytest.mark.parametrize(
    ("name", "needle", "page"),
    [
        ("server-workers.pdf", "start 4 worker processes", 2),
        ("run-a-server-manually.pdf", "shouldn't use it in production", 2),
        ("fastapi-cli.pdf", "sets the FASTAPI_ENV environment variable", 2),
    ],
)
def test_pdf_fixture_text_and_page(name: str, needle: str, page: int) -> None:
    pages = PdfReader(ROOT / "corpus" / "binary" / name).pages
    text = " ".join(pages[page - 1].extract_text().split())
    assert needle in text


@pytest.mark.parametrize(
    ("name", "needle"),
    [
        ("security-concepts.docx", "OpenAPI defines the following security schemes:"),
        ("features.docx", "100% test coverage."),
    ],
)
def test_docx_fixture_text(name: str, needle: str) -> None:
    document = Document(str(ROOT / "corpus" / "binary" / name))
    assert needle in [p.text for p in document.paragraphs]


def test_generation_is_reproducible(tmp_path: Path) -> None:
    blocks = script.parse_markdown((script.SRC_DIR / "fastapi-cli.md").read_text("utf-8"))
    first, second = tmp_path / "a.pdf", tmp_path / "b.pdf"
    script.build_pdf(blocks, first)
    script.build_pdf(blocks, second)
    assert first.read_bytes() == second.read_bytes()
    docx_a, docx_b = tmp_path / "a.docx", tmp_path / "b.docx"
    script.build_docx(blocks, docx_a)
    script.build_docx(blocks, docx_b)
    assert docx_a.read_bytes() == docx_b.read_bytes()
