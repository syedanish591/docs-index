"""Code includes: directive parsing, inlining in Markdown, change detection, path safety."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from docs_index.chunker import ChunkConfig, chunk_blocks
from docs_index.cli import main
from docs_index.indexer import index_folder
from docs_index.models import Status
from docs_index.parsers import BlockKind
from docs_index.parsers.includes import (
    include_paths,
    normalise_path,
    parse_directive,
    select_lines,
)
from docs_index.parsers.markdown import parse_markdown
from docs_index.store import MIGRATIONS, Store

CODE = "\n".join(f"line{i}" for i in range(1, 11)) + "\n"


def test_directive_forms_and_ranges() -> None:
    star = parse_directive("{* ../../docs_src/app/tutorial001.py hl[2] ln[1:3,7,9:10] *}")
    assert star is not None
    assert (star.path, star.ranges, star.language) == (
        "docs_src/app/tutorial001.py",
        ((1, 3), (7, 7), (9, 10)),
        "python",
    )
    legacy = parse_directive("{!> ../../docs_src/x/page.html!}")
    assert legacy is not None and (legacy.path, legacy.ranges) == ("docs_src/x/page.html", ())
    assert parse_directive("{!../../docs_src/static/styles.css!}") is not None
    assert parse_directive("  {* ../../fastapi/openapi/docs.py ln[9:24] hl[18:24] *}") is not None


@pytest.mark.parametrize(
    "line",
    ["plain text", "{* *}", "{* ../../../etc/passwd *}x", "{* /etc/passwd *}", "{* a/../../b *}"],
)
def test_bad_directives_are_rejected(line: str) -> None:
    assert parse_directive(line) is None


def test_normalise_path() -> None:
    assert normalise_path("../../docs_src/a.py") == "docs_src/a.py"
    assert normalise_path("./a/b.py") == "a/b.py"
    assert normalise_path("a//b.py") is None
    assert normalise_path("a/../b.py") is None
    assert normalise_path("\\windows") is None
    assert normalise_path("../..") is None


def test_select_lines() -> None:
    assert select_lines(CODE, ()) == CODE.rstrip("\n")
    assert select_lines(CODE, ((2, 3),)) == "line2\nline3"
    assert select_lines(CODE, ((1, 1), (9, 99))) == "line1\n...\nline9\nline10"
    assert select_lines(CODE, ((50, 60),)) == ""
    assert select_lines(CODE, ((0, 2),)) == "line1\nline2"  # 0 is clamped to the first line


def test_include_paths_unique_and_sorted() -> None:
    data = (
        b"{* ../../docs_src/b.py *}\n\n{* ../../docs_src/a.py ln[1] *}\n{* ../../docs_src/b.py *}\n"
    )
    assert include_paths(data) == ["docs_src/a.py", "docs_src/b.py"]


def test_markdown_inlines_code_with_line_ranges() -> None:
    files = {"docs_src/a.py": CODE, "docs_src/page.html": "<p>hi</p>\n"}
    source = (
        b"# T\n\nBefore.\n\n{* ../../docs_src/a.py ln[2:3] hl[2] *}\n\n"
        b"{!> ../../docs_src/page.html!}\n"
    )
    blocks = parse_markdown(source, files.get)
    code = [b for b in blocks if b.kind is BlockKind.CODE]
    assert [b.text for b in code] == ["```python\nline2\nline3\n```", "```html\n<p>hi</p>\n```"]
    assert code[0].heading_path == ("T",) and code[0].paragraph is not None


def test_missing_or_empty_include_is_dropped() -> None:
    source = b"# T\n\n{* ../../docs_src/missing.py *}\n\n{* ../../docs_src/empty.py *}\n"
    assert [b.kind for b in parse_markdown(source, {"docs_src/empty.py": "\n"}.get)] == [
        BlockKind.HEADING
    ]
    assert [b.kind for b in parse_markdown(source)] == [BlockKind.HEADING]


def test_inlined_code_stays_in_one_chunk_when_it_fits() -> None:
    code = "\n".join(f"value_{i} = {i}" for i in range(150))
    blocks = parse_markdown(
        b"# T\n\nIntro text.\n\n{* ../../docs_src/big.py *}\n", {"docs_src/big.py": code}.get
    )
    chunks = [c for c in chunk_blocks("a.md", blocks) if "value_0" in c.text]
    assert len(chunks) == 1 and "value_149 = 149" in chunks[0].text


# -- indexer: change detection and safety -----------------------------------------------------


def make_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "docs"
    (folder / "includes" / "docs_src").mkdir(parents=True)
    (folder / "includes" / "docs_src" / "a.py").write_text("print('one')\n")
    (folder / "page.md").write_text("# Page\n\nText.\n\n{* ../../docs_src/a.py *}\n")
    (folder / "plain.md").write_text("# Plain\n\nNothing included.\n")
    return folder


def test_include_files_are_not_indexed_and_code_is_searchable(tmp_path: Path) -> None:
    store = Store.open(tmp_path / "i.db")
    report = index_folder(make_folder(tmp_path), store)
    assert (report.new, report.failed) == (2, 0)
    assert set(store.documents()) == {"page.md", "plain.md"}
    assert "print('one')" in store.chunks("page.md")[0].text


def test_changing_an_include_reindexes_only_the_pages_that_use_it(tmp_path: Path) -> None:
    folder = make_folder(tmp_path)
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    assert index_folder(folder, store).unchanged == 2
    (folder / "includes" / "docs_src" / "a.py").write_text("print('two')\n")
    report = index_folder(folder, store)
    assert (report.updated, report.unchanged) == (1, 1)
    assert "print('two')" in store.chunks("page.md")[0].text


def test_deleting_an_include_reindexes_the_page(tmp_path: Path) -> None:
    folder = make_folder(tmp_path)
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    (folder / "includes" / "docs_src" / "a.py").unlink()
    assert index_folder(folder, store).updated == 1
    assert "print" not in store.chunks("page.md")[0].text


def test_include_outside_the_includes_folder_is_not_read(tmp_path: Path) -> None:
    folder = make_folder(tmp_path)
    (tmp_path / "secret.py").write_text("SECRET")
    (folder / "evil.md").write_text("# E\n\ntext\n\n{* ../../../secret.py *}\n")
    (folder / "includes" / "link.py").symlink_to(tmp_path / "secret.py")
    (folder / "evil2.md").write_text("# E2\n\ntext\n\n{* ../../link.py *}\n")
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    assert all("SECRET" not in c.text for c in store.chunks())


def test_oversized_include_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("docs_index.indexer.MAX_INCLUDE_BYTES", 3)
    folder = make_folder(tmp_path)
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    assert "print" not in store.chunks("page.md")[0].text


def test_binary_include_is_ignored(tmp_path: Path) -> None:
    folder = make_folder(tmp_path)
    (folder / "includes" / "docs_src" / "a.py").write_bytes(b"\xff\xfe\x00bad")
    store = Store.open(tmp_path / "i.db")
    assert index_folder(folder, store).failed == 0


# -- chunk config: change detection, merging, CLI ---------------------------------------------


def test_changing_chunk_settings_reindexes(tmp_path: Path) -> None:
    folder = make_folder(tmp_path)
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    report = index_folder(folder, store, ChunkConfig(min_chars=50))
    assert (report.updated, report.unchanged) == (2, 0)
    assert index_folder(folder, store, ChunkConfig(min_chars=50)).unchanged == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"target_tokens": 40},  # overlap (50) must be below the target
        {"max_tokens": 100},
        {"overlap_tokens": 0},
        {"min_chars": -1},
        {"min_chars": 5000},
    ],
)
def test_invalid_chunk_config_is_rejected(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        ChunkConfig(**kwargs)


def test_cli_chunk_flags(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = make_folder(tmp_path)
    db = tmp_path / "i.db"
    assert main(["index", str(folder), "--db", str(db), "--chunk-tokens", "300"]) == 0
    assert "new: 2" in capsys.readouterr().out
    assert main(["index", str(folder), "--db", str(db), "--chunk-tokens", "10"]) == 2
    assert "overlap_tokens" in capsys.readouterr().err


# -- migration --------------------------------------------------------------------------------


def test_migration_from_version_one_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    for statement in MIGRATIONS[0].split(";"):
        if statement.strip():
            connection.execute(statement)
    connection.execute(
        "INSERT INTO documents (path, sha256, type, size, mtime_ns, status)"
        " VALUES ('a.md', 'h', 'markdown', 1, 1, 'ready')"
    )
    connection.execute("PRAGMA user_version = 1")
    connection.commit()
    connection.close()
    store = Store.open(path)
    assert store.version == len(MIGRATIONS)
    assert store.documents()["a.md"].inputs_sha256 == ""
    assert store.documents()["a.md"].status is Status.READY


# -- merging small chunks ---------------------------------------------------------------------


def test_small_tail_chunk_is_merged_into_previous_in_same_section() -> None:
    from docs_index.parsers.base import Block

    big = "word " * 200  # 1000 chars: adding anything exceeds the 250-token target below
    config = ChunkConfig(target_tokens=250, max_tokens=800, min_chars=200)
    blocks = [
        Block(BlockKind.PARAGRAPH, big.strip(), ("A",), paragraph=1),
        Block(BlockKind.PARAGRAPH, "tiny tail", ("A",), paragraph=2),
    ]
    merged = chunk_blocks("a.md", blocks, config)
    assert len(merged) == 1 and merged[0].text.endswith("tiny tail")
    unmerged = chunk_blocks("a.md", blocks, ChunkConfig(250, 800, 50, 0))
    assert len(unmerged) == 2


def test_small_chunks_are_never_merged_across_sections() -> None:
    from docs_index.parsers.base import Block

    blocks = [
        Block(BlockKind.PARAGRAPH, "short one", ("A",), paragraph=1),
        Block(BlockKind.PARAGRAPH, "short two", ("B",), paragraph=2),
    ]
    assert len(chunk_blocks("a.md", blocks)) == 2


def test_small_leading_chunk_merges_forward_when_it_cannot_merge_back() -> None:
    from docs_index.parsers.base import Block

    code = "```\n" + "x = 1\n" * 300 + "```"  # about 1800 chars: forces its own chunk
    blocks = [
        Block(BlockKind.PARAGRAPH, "intro line", ("A",), paragraph=1),
        Block(BlockKind.CODE, code, ("A",), paragraph=2),
    ]
    (chunk,) = chunk_blocks("a.md", blocks)
    assert chunk.text.startswith("intro line") and chunk.text.endswith("```")
