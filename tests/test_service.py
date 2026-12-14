"""Service-level units: location parsing, path checks, read-only store, index facts, serve CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from docs_index.cli import main
from docs_index.indexer import index_folder
from docs_index.models import DocumentType
from docs_index.parsers.base import Block, BlockKind
from docs_index.service import (
    ToolInputError,
    clean_relative_path,
    resolve_inside,
    select_blocks,
)
from docs_index.store import MIGRATIONS, SchemaMismatch, Store
from tests.fake_embedder import FakeEmbedder


def test_clean_relative_path_normalises_and_rejects() -> None:
    assert clean_relative_path("./a/b.md") == "a/b.md"
    assert clean_relative_path("a//b.md") == "a/b.md"
    for bad in ["", "/abs.md", "../a", "a/../../b", "a\\b", "c:/x", "a\nb", "q" * 501]:
        with pytest.raises(ToolInputError):
            clean_relative_path(bad)


def test_resolve_inside_follows_symlinks_before_checking(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("s", encoding="utf-8")
    (root / "ok.txt").write_text("ok", encoding="utf-8")
    (root / "link.txt").symlink_to(tmp_path / "secret.txt")
    assert resolve_inside(root, "ok.txt") == (root / "ok.txt").resolve()
    with pytest.raises(ToolInputError, match="outside"):
        resolve_inside(root, "link.txt")


def block(kind: BlockKind, text: str, **fields: object) -> Block:
    return Block(kind, text, **fields)  # type: ignore[arg-type]


def test_select_blocks_per_document_type() -> None:
    pdf = [block(BlockKind.PARAGRAPH, "a", page=1), block(BlockKind.PARAGRAPH, "b", page=2)]
    assert [b.text for b in select_blocks(DocumentType.PDF, pdf, "Page 2")] == ["b"]
    assert select_blocks(DocumentType.PDF, pdf, "nope") == []
    text = [block(BlockKind.PARAGRAPH, str(n), paragraph=n) for n in (1, 2, 3)]
    assert [b.text for b in select_blocks(DocumentType.TEXT, text, "¶2-3")] == ["2", "3"]
    assert select_blocks(DocumentType.TEXT, text, "Heading > ¶2") == []
    sheet = [
        block(BlockKind.HEADER, "h", sheet="S", row=1),
        block(BlockKind.ROW, "r2", sheet="S", row=2),
        block(BlockKind.ROW, "r3", sheet="S", row=3),
    ]
    assert [b.text for b in select_blocks(DocumentType.XLSX, sheet, "S > rows 3-3")] == ["h", "r3"]
    assert len(select_blocks(DocumentType.XLSX, sheet, "S")) == 3
    md = [
        block(BlockKind.PARAGRAPH, "intro"),
        block(BlockKind.PARAGRAPH, "x", heading_path=("A", "B"), paragraph=4),
        block(BlockKind.PARAGRAPH, "y", heading_path=("A", "B"), paragraph=5),
    ]
    assert [b.text for b in select_blocks(DocumentType.MARKDOWN, md, "")] == ["intro"]
    assert [b.text for b in select_blocks(DocumentType.MARKDOWN, md, "A > B > ¶5")] == ["y"]
    assert [b.text for b in select_blocks(DocumentType.MARKDOWN, md, "¶4")] == []  # no heading


def test_indexing_records_where_and_how(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text("# A\n\ntext\n", encoding="utf-8")
    store = Store.open(":memory:")
    index_folder(folder, store, embedder=FakeEmbedder())
    meta = store.meta()
    assert meta["root"] == str(folder.resolve())
    assert meta["chunk_target_tokens"] == "300"
    assert meta["last_indexed_at"].endswith("+00:00")
    assert store.status_counts() == {"pending": 0, "ready": 1, "failed": 0}
    assert store.chunk_counts() == {"a.md": 1}
    writes = store._db.total_changes  # pyright: ignore[reportPrivateUsage]
    index_folder(folder, store, embedder=FakeEmbedder())  # nothing changed: nothing is written
    assert store._db.total_changes == writes  # pyright: ignore[reportPrivateUsage]
    (folder / "b.md").write_text("# B\n\nmore\n", encoding="utf-8")
    store._db.execute("UPDATE meta SET value = 'old' WHERE key = 'last_indexed_at'")  # pyright: ignore[reportPrivateUsage]
    index_folder(folder, store, embedder=FakeEmbedder())  # a change refreshes the timestamp
    assert store.meta()["last_indexed_at"].endswith("+00:00")
    assert len(store.meta()) == len(meta)


def test_open_readonly_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        Store.open_readonly(tmp_path / "none.db")
    old = Store.open(tmp_path / "old.db")
    old._db.execute(f"PRAGMA user_version = {len(MIGRATIONS) - 1}")  # pyright: ignore[reportPrivateUsage]
    old.close()
    with pytest.raises(SchemaMismatch, match="docs-index index"):
        Store.open_readonly(tmp_path / "old.db")


def test_serve_cli_refuses_bad_setups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("MCP_TOKEN", raising=False)
    db = tmp_path / "i.db"
    Store.open(db).close()
    assert main(["serve", "--db", str(db), "--http"]) == 2
    assert "MCP_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("MCP_TOKEN", "   ")
    assert main(["serve", "--db", str(db), "--http"]) == 2
    assert main(["serve", "--db", str(tmp_path / "missing.db")]) == 2
    assert "no index" in capsys.readouterr().err
    assert main(["serve", "--db", str(db), "--root", str(tmp_path / "nope")]) == 2
    assert "not a folder" in capsys.readouterr().err


def test_serve_cli_starts_the_right_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import docs_index.mcp_server as mcp_server

    calls: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp_server, "serve_stdio", lambda server: calls.append(("stdio", ())))
    monkeypatch.setattr(
        mcp_server,
        "serve_http",
        lambda server, token, host, port, limits, health: calls.append(
            ("http", (token, host, port))
        ),
    )
    db = tmp_path / "i.db"
    Store.open(db).close()
    monkeypatch.setenv("MCP_TOKEN", "k" * 20)
    assert main(["serve", "--db", str(db)]) == 0
    assert main(["serve", "--db", str(db), "--http", "--port", "9001"]) == 0
    assert main(["serve", "--db", str(db), "--http", "--host", "localhost"]) == 0
    assert calls == [
        ("stdio", ()),
        ("http", ("k" * 20, "127.0.0.1", 9001)),
        ("http", ("k" * 20, "localhost", 8765)),
    ]


def test_warm_up_swallows_model_errors() -> None:
    from docs_index.service import DocsService

    def broken() -> FakeEmbedder:
        raise RuntimeError("no network")

    DocsService(Path("x.db"), broken).warm_up()  # must not raise
