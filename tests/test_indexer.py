"""Indexer and CLI tests: idempotence, change detection, failures, path safety."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from docs_index.cli import main
from docs_index.indexer import discover, index_folder
from docs_index.models import DocumentType, Status
from docs_index.parsers import PARSERS
from docs_index.store import Store
from tests import builders

ROOT = Path(__file__).resolve().parent.parent


def make_folder(root: Path) -> Path:
    root.mkdir()
    (root / "guide.md").write_text("# Guide\n\nFirst paragraph.\n\n## Part\n\nSecond.\n")
    (root / "notes.txt").write_text("plain notes\n\nmore notes")
    (root / "empty.md").write_bytes(b"")
    (root / "empty.txt").write_bytes(b"")
    (root / "doc.pdf").write_bytes(builders.pdf(["page one text", "page two text"]))
    (root / "doc.docx").write_bytes(builders.docx([("Heading 1", "T"), ("", "body")]))
    (root / "sheet.xlsx").write_bytes(builders.xlsx({"S": [["a", "b"], [1, 2]]}))
    (root / "empty.xlsx").write_bytes(builders.xlsx({"S": []}))
    (root / "skip.png").write_bytes(b"\x89PNG")
    return root


def test_second_run_is_identical_and_does_no_work(tmp_path: Path) -> None:
    folder = make_folder(tmp_path / "docs")
    store = Store.open(tmp_path / "i.db")
    first = index_folder(folder, store)
    assert (first.new, first.failed, first.skipped) == (8, 0, 1)
    before = store.chunks()
    version = store._db.execute("PRAGMA data_version").fetchone()[0]
    changes = store._db.total_changes

    second = index_folder(folder, store)
    assert (second.new, second.unchanged, second.updated, second.failed) == (0, 8, 0, 0)
    assert store._db.total_changes == changes  # not a single row written
    assert store.chunks() == before
    assert version == store._db.execute("PRAGMA data_version").fetchone()[0]


def test_fresh_database_gives_identical_chunk_ids(tmp_path: Path) -> None:
    folder = make_folder(tmp_path / "docs")
    ids = []
    for name in ("a.db", "b.db"):
        store = Store.open(tmp_path / name)
        index_folder(folder, store)
        ids.append([(c.document, c.ordinal, c.id) for c in store.chunks()])
    assert ids[0] == ids[1] and ids[0]


def test_empty_files_are_ready_with_no_chunks(tmp_path: Path) -> None:
    folder = make_folder(tmp_path / "docs")
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    for name in ("empty.md", "empty.txt", "empty.xlsx"):
        assert store.documents()[name].status is Status.READY
        assert store.chunks(name) == []


def test_editing_a_file_updates_only_that_file(tmp_path: Path) -> None:
    folder = make_folder(tmp_path / "docs")
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    other = [c.id for c in store.chunks("notes.txt")]
    (folder / "guide.md").write_text("# Guide\n\nChanged paragraph.\n")
    report = index_folder(folder, store)
    assert (report.updated, report.unchanged, report.new) == (1, 7, 0)
    assert "Changed" in store.chunks("guide.md")[0].text
    assert [c.id for c in store.chunks("notes.txt")] == other


def test_removed_file_is_removed_from_index(tmp_path: Path) -> None:
    folder = make_folder(tmp_path / "docs")
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    (folder / "notes.txt").unlink()
    report = index_folder(folder, store)
    assert report.removed == 1
    assert "notes.txt" not in store.documents()
    assert store.chunks("notes.txt") == []


def test_bad_files_are_marked_failed_and_the_run_continues(tmp_path: Path) -> None:
    folder = make_folder(tmp_path / "docs")
    (folder / "locked.pdf").write_bytes(builders.encrypted_pdf())
    (folder / "scan.pdf").write_bytes(builders.blank_pdf())
    (folder / "bad.docx").write_bytes(b"PK\x03\x04 nope")
    (folder / "zero.pdf").write_bytes(b"")
    store = Store.open(tmp_path / "i.db")
    report = index_folder(folder, store)
    assert (report.new, report.failed) == (8, 4)
    failures = dict(report.failures)
    assert "password-protected" in failures["locked.pdf"]
    assert "no extractable text" in failures["scan.pdf"]
    assert "cannot read DOCX" in failures["bad.docx"]
    assert "cannot read PDF" in failures["zero.pdf"]
    documents = store.documents()
    assert documents["locked.pdf"].status is Status.FAILED
    assert documents["locked.pdf"].error == failures["locked.pdf"]
    assert store.chunks("locked.pdf") == []
    again = index_folder(folder, store)  # failed files are retried and reported again
    assert (again.failed, again.unchanged) == (4, 8)


def test_file_that_becomes_broken_loses_its_old_chunks(tmp_path: Path) -> None:
    folder = make_folder(tmp_path / "docs")
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    (folder / "doc.docx").write_bytes(b"corrupted")
    report = index_folder(folder, store)
    assert report.failed == 1
    assert store.chunks("doc.docx") == []
    (folder / "doc.docx").write_bytes(builders.docx([("", "repaired")]))
    assert index_folder(folder, store).new == 1  # failed -> ready counts as new work
    assert store.documents()["doc.docx"].status is Status.READY


def test_unexpected_parser_bug_is_contained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = make_folder(tmp_path / "docs")

    def boom(_data: bytes) -> list:  # type: ignore[type-arg]
        raise RuntimeError("kaboom")

    monkeypatch.setitem(PARSERS, DocumentType.TEXT, boom)
    report = index_folder(folder, Store.open(tmp_path / "i.db"))
    assert report.failed == 2
    assert all("RuntimeError: kaboom" in error for _, error in report.failures)


def test_hidden_files_and_folders_are_skipped(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "x.md").write_text("secret")
    (folder / ".hidden.md").write_text("secret")
    (folder / "ok.md").write_text("fine")
    files, skipped = discover(folder)
    assert [name for name, _ in files] == ["ok.md"]
    assert skipped == 2


def test_default_ignore_covers_corpus_metadata(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    (folder / "sub").mkdir(parents=True)
    for name in ("SOURCES.md", "LICENSE-x.txt", "LICENSE", "sub/SOURCES.md", "sub/LICENSE.md"):
        (folder / name).write_text("metadata")
    (folder / "SOURCES-notes.md").write_text("kept: different name")
    (folder / "guide.md").write_text("kept")
    files, skipped = discover(folder)
    assert [name for name, _ in files] == ["SOURCES-notes.md", "guide.md"]
    assert skipped == 5


def test_docsindexignore_adds_patterns_and_can_reinclude(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    (folder / "drafts").mkdir(parents=True)
    (folder / "drafts" / "wip.md").write_text("x")
    (folder / "drafts" / "keep.md").write_text("x")
    (folder / "notes.txt").write_text("x")
    (folder / "SOURCES.md").write_text("x")
    (folder / ".docsindexignore").write_text(
        "# comment\ndrafts/*\n!drafts/keep.md\n*.txt\n!SOURCES.md\n"
    )
    files, _ = discover(folder)
    assert [name for name, _ in files] == ["SOURCES.md", "drafts/keep.md"]


def test_symlink_outside_the_folder_is_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("private")
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "ok.md").write_text("fine")
    os.symlink(outside, folder / "link.md")
    files, skipped = discover(folder)
    assert [name for name, _ in files] == ["ok.md"]
    assert skipped == 1


def test_symlink_inside_the_folder_is_followed(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "real.md").write_text("fine")
    os.symlink(folder / "real.md", folder / "alias.md")
    files, _ = discover(folder)
    assert [name for name, _ in files] == ["alias.md", "real.md"]


def test_oversized_file_fails_without_being_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("docs_index.indexer.MAX_FILE_BYTES", 5)
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "big.md").write_text("more than five bytes")
    report = index_folder(folder, Store.open(tmp_path / "i.db"))
    assert report.failed == 1 and "larger than" in report.failures[0][1]


def test_unreadable_file_fails(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    secret = folder / "locked.md"
    secret.write_text("x")
    secret.chmod(0)
    try:
        report = index_folder(folder, Store.open(tmp_path / "i.db"))
    finally:
        secret.chmod(0o600)
    if os.geteuid() != 0:
        assert report.failed == 1


# -- CLI --------------------------------------------------------------------------------------


def test_cli_index_prints_counts_and_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = make_folder(tmp_path / "docs")
    (folder / "bad.docx").write_bytes(b"nope")
    db = tmp_path / "out" / "i.db"
    assert main(["index", str(folder), "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "new: 8  unchanged: 0  updated: 0  failed: 1  removed: 0" in out
    assert "failed: bad.docx: cannot read DOCX" in out
    assert "chars min/median/p95/max" in out
    assert main(["index", str(folder), "--db", str(db)]) == 0
    assert "new: 0  unchanged: 8  updated: 0  failed: 1" in capsys.readouterr().out


def test_cli_missing_folder_and_no_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["index", str(tmp_path / "nope")]) == 2
    assert "is not a folder" in capsys.readouterr().err
    assert main([]) == 0
    assert "usage" in capsys.readouterr().out.lower()


def test_real_corpus_indexes_twice_with_identical_ids_and_no_new_work(tmp_path: Path) -> None:
    corpus = ROOT / "corpus"
    first_store = Store.open(tmp_path / "a.db")
    first = index_folder(corpus, first_store)
    assert first.failed == 0 and first.new > 150
    snapshot = [(c.document, c.ordinal, c.id) for c in first_store.chunks()]
    changes = first_store._db.total_changes
    second = index_folder(corpus, first_store)
    assert (second.new, second.updated, second.failed) == (0, 0, 0)
    assert second.unchanged == first.new
    assert first_store._db.total_changes == changes
    other = Store.open(tmp_path / "b.db")
    index_folder(corpus, other)
    assert [(c.document, c.ordinal, c.id) for c in other.chunks()] == snapshot
    assert len({c.id for c in other.chunks()}) == len(snapshot)
