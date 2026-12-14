"""Path traversal and symlinks, through every way a path gets in: indexer, sync, MCP, CLI."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from docs_index.cli import main
from docs_index.indexer import discover, index_folder
from docs_index.service import DocsService, ToolInputError, clean_relative_path, resolve_inside
from docs_index.store import Store
from tests.fake_embedder import FakeEmbedder

CANARY = "TOP-CANARY-OUTSIDE-CONTENT"


@pytest.fixture
def world(tmp_path: Path) -> tuple[Path, Path]:
    """``root`` is the indexed folder; ``outside`` is a sibling holding secrets."""
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "ok.md").write_text("# Fine\n\nPublic text about apples.\n", encoding="utf-8")
    (outside / "secret.md").write_text(f"# Secret\n\n{CANARY}\n", encoding="utf-8")
    (outside / "secret.txt").write_text(f"{CANARY}\n", encoding="utf-8")
    (tmp_path / ".env").write_text(f"KEY={CANARY}\n", encoding="utf-8")
    return root, outside


def indexed_paths(root: Path) -> set[str]:
    store = Store.open(":memory:")
    index_folder(root, store, embedder=FakeEmbedder())
    return set(store.documents())


# -- the indexer ----------------------------------------------------------------------------------


def test_a_symlinked_directory_that_leaves_the_folder_is_not_walked(
    world: tuple[Path, Path],
) -> None:
    root, outside = world
    os.symlink(outside, root / "linked-dir")
    assert indexed_paths(root) == {"ok.md"}


def test_a_symlink_to_a_file_outside_is_skipped_and_reported(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    root, outside = world
    os.symlink(outside / "secret.md", root / "innocent.md")
    files, skipped = discover(root)
    assert [name for name, _ in files] == ["ok.md"] and skipped == 1
    assert "resolves outside the folder" in capsys.readouterr().err


def test_a_symlink_loop_does_not_hang_or_index_anything_twice(world: tuple[Path, Path]) -> None:
    root, _ = world
    (root / "sub").mkdir()
    os.symlink(root, root / "sub" / "back")
    assert indexed_paths(root) == {"ok.md"}


def test_subpaths_with_dotdot_or_absolute_names_are_ignored(world: tuple[Path, Path]) -> None:
    root, outside = world
    files, _ = discover(root, ["../outside", "../outside/secret.md", str(outside), "ok.md"])
    assert [name for name, _ in files] == ["ok.md"]


def test_markdown_includes_cannot_read_outside_the_includes_folder(
    world: tuple[Path, Path],
) -> None:
    root, outside = world
    (root / "includes" / "docs_src").mkdir(parents=True)
    (root / "includes" / "docs_src" / "fine.py").write_text("print('INCLUDED-OK')\n", "utf-8")
    (outside / "leak.py").write_text(f"print('{CANARY}')\n", encoding="utf-8")
    (root / "page.md").write_text(
        "# Page\n\n{* docs_src/fine.py *}\n\n{* ../../outside/leak.py *}\n\n"
        "{* docs_src/../../../outside/leak.py *}\n\n{* /etc/hosts *}\n",
        encoding="utf-8",
    )
    store = Store.open(":memory:")
    index_folder(root, store, embedder=FakeEmbedder())
    text = " ".join(c.text for c in store.chunks())
    assert "INCLUDED-OK" in text  # the directive form works, so the refusals below mean something
    assert CANARY not in text and "localhost" not in text


def test_the_sync_watcher_ignores_events_outside_the_folder(
    world: tuple[Path, Path], tmp_path: Path
) -> None:
    from docs_index.chunker import DEFAULT_CONFIG
    from docs_index.sync import Syncer, SyncOptions

    root, outside = world
    syncer = Syncer(root, tmp_path / "i.db", DEFAULT_CONFIG, FakeEmbedder, SyncOptions())
    for raw in (
        str(outside / "secret.md"),
        str(root / ".." / "outside" / "secret.md"),
        "/etc/hosts",
    ):
        syncer.submit(raw)
    assert syncer.status().queue_length == 0


# -- MCP tools (through the service) --------------------------------------------------------------


@pytest.fixture
def service(world: tuple[Path, Path], tmp_path: Path) -> DocsService:
    root, _ = world
    db = tmp_path / "i.db"
    store = Store.open(db)
    index_folder(root, store, embedder=FakeEmbedder())
    store.close()
    return DocsService(db, FakeEmbedder, root)


TRAVERSALS = [
    "../outside/secret.md",
    "../.env",
    "..",
    "/etc/passwd",
    "C:\\Windows\\win.ini",
    "a/../../.env",
    "..\\outside\\secret.md",
    "ok.md/../../.env",
    "\x00",
    "ok.md\n../../.env",
]


@pytest.mark.parametrize("name", TRAVERSALS)
def test_every_tool_that_takes_a_path_refuses_traversal(service: DocsService, name: str) -> None:
    with pytest.raises(ToolInputError) as read:
        service.read_page(name, "1")
    with pytest.raises(ToolInputError) as outline:
        service.get_outline(name)
    for error in (read.value, outline.value):
        assert CANARY not in str(error)
        assert str(Path.home()) not in str(error)  # messages never show absolute paths


def test_a_path_prefix_filter_cannot_widen_the_search(service: DocsService) -> None:
    for prefix in ("../outside/", "..", "/", "../"):
        try:
            found = service.search_documents("secret outside", 5, prefix)
            listed = service.list_documents(prefix)
        except ToolInputError:
            continue
        assert all(r.file == "ok.md" or CANARY not in r.text for r in found.results)
        assert CANARY not in found.model_dump_json()
        assert not listed.documents


def test_a_file_swapped_for_a_symlink_after_indexing_is_refused(
    world: tuple[Path, Path], service: DocsService
) -> None:
    root, outside = world
    (root / "ok.md").unlink()
    os.symlink(outside / "secret.md", root / "ok.md")
    with pytest.raises(ToolInputError, match="outside the indexed folder") as raised:
        service.read_page("ok.md", "Fine")
    assert CANARY not in str(raised.value)


def test_a_directory_swapped_for_a_symlink_after_indexing_is_refused(
    world: tuple[Path, Path], tmp_path: Path
) -> None:
    root, outside = world
    (root / "docs").mkdir()
    (root / "docs" / "secret.md").write_text("# Secret\n\nplaceholder\n", encoding="utf-8")
    db = tmp_path / "swap.db"
    store = Store.open(db)
    index_folder(root, store, embedder=FakeEmbedder())
    store.close()
    (root / "docs" / "secret.md").unlink()
    (root / "docs").rmdir()
    os.symlink(outside, root / "docs")
    with pytest.raises(ToolInputError, match="outside the indexed folder"):
        DocsService(db, FakeEmbedder, root).read_page("docs/secret.md", "Secret")


def test_resolve_inside_and_clean_path_unit_cases(world: tuple[Path, Path]) -> None:
    root, _ = world
    assert clean_relative_path("a/b.md") == "a/b.md"
    with pytest.raises(ToolInputError):
        resolve_inside(root, "../outside/secret.md")
    assert resolve_inside(root, "ok.md") == (root / "ok.md").resolve()


# -- CLI ------------------------------------------------------------------------------------------


def test_cli_index_skips_links_that_leave_the_folder(
    world: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, outside = world
    os.symlink(outside, root / "linked-dir")
    os.symlink(outside / "secret.md", root / "sneaky.md")
    db = tmp_path / "cli.db"
    assert main(["index", str(root), "--db", str(db), "--no-embed"]) == 0
    store = Store.open(db)
    try:
        assert set(store.documents()) == {"ok.md"}
        assert CANARY not in " ".join(c.text for c in store.chunks())
    finally:
        store.close()
    assert "new: 1" in capsys.readouterr().out


def test_cli_index_refuses_a_file_where_a_folder_is_expected(
    world: tuple[Path, Path], tmp_path: Path
) -> None:
    root, _ = world
    assert main(["index", str(root / "ok.md"), "--db", str(tmp_path / "x.db")]) == 2
