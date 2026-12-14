"""Input limits: file size, pages, zip expansion, rows, query length, k, result size."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

import docs_index.indexer as indexer
from docs_index.cli import main
from docs_index.indexer import index_folder
from docs_index.models import DocumentType, Status
from docs_index.parsers import ParseError, limits, parse
from docs_index.parsers.limits import check_zip_container
from docs_index.search import MAX_QUERY_CHARS, retrieve
from docs_index.service import MAX_K, MAX_LIST_LIMIT, RESULT_CHARS, DocsService, ToolInputError
from docs_index.store import Store
from tests import builders
from tests.fake_embedder import FakeEmbedder

# -- parsers --------------------------------------------------------------------------------------


def test_a_pdf_with_too_many_pages_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "MAX_PDF_PAGES", 2)
    assert parse(DocumentType.PDF, builders.pdf(["one", "two"]))
    with pytest.raises(ParseError, match="3 pages"):
        parse(DocumentType.PDF, builders.pdf(["one", "two", "three"]))


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_a_zip_bomb_inside_an_office_file_is_refused_before_it_is_read() -> None:
    bomb = zip_bytes({"word/document.xml": b"\0" * (30 * 1024 * 1024)})  # ~30 KB on disk
    assert len(bomb) < 100_000
    for kind in (DocumentType.DOCX, DocumentType.XLSX):
        with pytest.raises(ParseError, match="compression ratio"):
            parse(kind, bomb)


def test_zip_entry_count_and_total_size_are_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    many = zip_bytes({f"f{i}.xml": b"x" for i in range(5)})
    monkeypatch.setattr(limits, "MAX_ZIP_ENTRIES", 4)
    with pytest.raises(ParseError, match="5 zip entries"):
        check_zip_container(many, "DOCX")
    monkeypatch.setattr(limits, "MAX_ZIP_ENTRIES", 100)
    monkeypatch.setattr(limits, "MAX_ZIP_UNCOMPRESSED_BYTES", 3)
    with pytest.raises(ParseError, match="expands to"):
        check_zip_container(many, "XLSX")


def test_a_file_that_is_not_a_zip_is_a_parse_error_not_a_crash() -> None:
    for kind in (DocumentType.DOCX, DocumentType.XLSX):
        with pytest.raises(ParseError):
            parse(kind, b"PK but not really")


def test_normal_office_files_are_well_inside_the_limits() -> None:
    assert parse(DocumentType.DOCX, builders.docx([("Heading 1", "Hi"), ("", "Body")]))
    assert parse(DocumentType.XLSX, builders.xlsx({"S": [["a", "b"], [1, 2]]}))


def test_a_workbook_with_too_many_rows_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "MAX_XLSX_ROWS", 3)
    with pytest.raises(ParseError, match="more than 3 rows"):
        parse(DocumentType.XLSX, builders.xlsx({"S": [[i, i] for i in range(1, 8)]}))


# -- the indexer ----------------------------------------------------------------------------------


def test_an_oversized_file_fails_alone_and_the_rest_is_indexed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(indexer, "MAX_FILE_BYTES", 200)
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "small.md").write_text("# Small\n\nFits easily.\n", encoding="utf-8")
    (folder / "big.md").write_text("# Big\n\n" + "word " * 200, encoding="utf-8")
    store = Store.open(":memory:")
    report = index_folder(folder, store, embedder=FakeEmbedder())
    documents = store.documents()
    assert documents["small.md"].status is Status.READY
    assert documents["big.md"].status is Status.FAILED
    assert "larger than" in (documents["big.md"].error or "")
    assert report.failed == 1 and report.new == 1


def test_a_corrupt_pdf_among_good_files_does_not_stop_the_run(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "ok.txt").write_text("fine text here\n", encoding="utf-8")
    (folder / "bad.pdf").write_bytes(b"%PDF-1.4 garbage")
    store = Store.open(":memory:")
    report = index_folder(folder, store, embedder=FakeEmbedder())
    assert report.failed == 1 and report.new == 1


# -- queries, k, results: every entry point -------------------------------------------------------


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Path, Path]:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text("# Alpha\n\nApples are red fruit.\n", encoding="utf-8")
    for n in range(8):
        (folder / f"huge{n}.md").write_text(
            "# Huge\n\n" + "\n\n".join(f"zebra paragraph {i} " + "zebra " * 80 for i in range(12)),
            encoding="utf-8",
        )
    db = tmp_path / "i.db"
    store = Store.open(db)
    index_folder(folder, store, embedder=FakeEmbedder())
    store.close()
    return folder, db


def test_retrieve_refuses_an_overlong_query_and_a_bad_k(indexed: tuple[Path, Path]) -> None:
    store = Store.open(indexed[1])
    try:
        with pytest.raises(ValueError, match="longer than"):
            retrieve(store, FakeEmbedder(), "a" * (MAX_QUERY_CHARS + 1))
        for k in (0, 101):
            with pytest.raises(ValueError, match="k must be"):
                retrieve(store, FakeEmbedder(), "apples", k)
    finally:
        store.close()


def test_the_service_enforces_every_limit(indexed: tuple[Path, Path]) -> None:
    folder, db = indexed
    service = DocsService(db, FakeEmbedder, folder)
    with pytest.raises(ToolInputError, match="query must be"):
        service.search_documents("q" * (MAX_QUERY_CHARS + 1))
    with pytest.raises(ToolInputError, match="query must be"):
        service.search_documents("   ")
    for k in (0, MAX_K + 1):
        with pytest.raises(ToolInputError, match="k must be"):
            service.search_documents("zebra", k)
    with pytest.raises(ToolInputError, match="limit must be"):
        service.list_documents(None, MAX_LIST_LIMIT + 1)
    with pytest.raises(ToolInputError):
        service.list_documents("x" * 501)


def test_results_never_exceed_the_cap_even_for_the_largest_k(indexed: tuple[Path, Path]) -> None:
    folder, db = indexed
    response = DocsService(db, FakeEmbedder, folder).search_documents("zebra", MAX_K)
    assert len(json.dumps(response.model_dump(), ensure_ascii=False)) <= RESULT_CHARS
    assert response.truncated


def test_the_cli_rejects_a_long_query_and_a_bad_k_with_exit_2(
    indexed: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import docs_index.cli as cli

    monkeypatch.setattr(cli, "FastEmbedder", lambda *a, **k: FakeEmbedder("BAAI/bge-small-en-v1.5"))
    _, db = indexed
    assert main(["search", "x" * (MAX_QUERY_CHARS + 1), "--db", str(db)]) == 2
    assert "longer than" in capsys.readouterr().err
    assert main(["search", "apples", "-k", "5000", "--db", str(db)]) == 2
    assert "k must be" in capsys.readouterr().err
