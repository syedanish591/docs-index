"""Folder sync: add, edit, rename and delete through the real file watcher.

Every wait is on observable state (what the index holds, what search finds) with a deadline, never
a fixed sleep. ``scripts/flaky_check.sh`` runs this file 20 times in a row.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from docs_index import sync as sync_module
from docs_index.chunker import DEFAULT_CONFIG
from docs_index.embeddings import CachedEmbedder
from docs_index.indexer import discover, index_folder
from docs_index.models import Status
from docs_index.search import ModelMismatchError, search
from docs_index.store import Store
from docs_index.sync import Syncer, SyncOptions, is_temp_name
from tests import builders
from tests.fake_embedder import FakeEmbedder

ROOT = Path(__file__).resolve().parent.parent
FAST = SyncOptions(debounce=0.05, stable_interval=0.05, scan_interval=3600, backoff=0.05)


def wait_for[T](what: str, probe: Callable[[], T | None], timeout: float = 20.0) -> T:
    """Poll ``probe`` until it returns something truthy; fail with ``what`` after ``timeout``."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            value = probe()
        except (sqlite3.Error, OSError, ModelMismatchError):
            value = None  # the writer may hold the file for a moment
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for: {what}")
        time.sleep(0.01)


class Harness:
    def __init__(self, folder: Path, db: Path, embedder: FakeEmbedder) -> None:
        self.folder, self.db, self.embedder = folder, db, embedder

    def docs(self) -> dict[str, Status]:
        store = Store.open_readonly(self.db)
        try:
            return {path: doc.status for path, doc in store.documents().items()}
        finally:
            store.close()

    def find(self, query: str, k: int = 3) -> list[tuple[str, str]]:
        store = Store.open_readonly(self.db)
        try:
            return [(h.file, h.text) for h in search(store, self.embedder, query, k)]
        finally:
            store.close()

    def top_file(self, query: str) -> str | None:
        hits = self.find(query, 1)
        return hits[0][0] if hits else None

    def chunks(self, path: str) -> list[str]:
        store = Store.open_readonly(self.db)
        try:
            return [c.text for c in store.chunks(path)]
        finally:
            store.close()

    def write(self, name: str, text: str) -> Path:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    folder = tmp_path / "docs"
    folder.mkdir()
    return Harness(folder, tmp_path / "index.db", FakeEmbedder())


@pytest.fixture
def running(harness: Harness) -> Iterator[Syncer]:
    harness.write("base.md", "# Base\n\nThe base page talks about gardening tools.\n")
    syncer = Syncer(harness.folder, harness.db, DEFAULT_CONFIG, lambda: harness.embedder, FAST)
    syncer.start()
    assert syncer.wait_idle(30)
    yield syncer
    syncer.stop()


# -- the four basic changes ------------------------------------------------------------------


def test_startup_scan_indexes_what_is_already_there(harness: Harness, running: Syncer) -> None:
    assert harness.docs() == {"base.md": Status.READY}
    assert running.status().initial_scan_done
    assert running.status().last_scan_at is not None
    assert harness.top_file("gardening tools") == "base.md"


def test_adding_a_file_makes_it_searchable(harness: Harness, running: Syncer) -> None:
    harness.write("guides/zebra.md", "# Zebra\n\nStripes protect the zebra from flies.\n")
    wait_for(
        "new file searchable", lambda: harness.top_file("zebra stripes flies") == "guides/zebra.md"
    )
    assert harness.docs()["guides/zebra.md"] is Status.READY


def test_editing_a_file_replaces_its_text_and_reembeds_only_what_changed(
    harness: Harness, tmp_path: Path
) -> None:
    sections = {n: f"## Part {n}\n\n" + f"alpha{n} " * 120 for n in range(1, 5)}
    body = "# Long\n\n" + "\n\n".join(sections.values()) + "\n"
    harness.write("long.md", body)
    cached = lambda: CachedEmbedder(harness.embedder, ":memory:")  # noqa: E731
    syncer = Syncer(harness.folder, harness.db, DEFAULT_CONFIG, cached, FAST)
    syncer.start()
    try:
        assert syncer.wait_idle(30)
        embedded = len(harness.embedder.document_texts)
        assert embedded >= 4
        harness.write("long.md", body.replace("alpha3 " * 120, "omega3 " * 120))
        wait_for("edit applied", lambda: any("omega3" in t for t in harness.chunks("long.md")))
        assert not any("alpha3" in t for t in harness.chunks("long.md"))
        assert len(harness.embedder.document_texts) - embedded == 1  # one changed section
    finally:
        syncer.stop()


def test_renaming_a_file_keeps_its_chunks_and_vectors(harness: Harness, running: Syncer) -> None:
    harness.write("old-name.md", "# Moose\n\nThe moose walks through the quiet birch forest.\n")
    wait_for("original indexed", lambda: harness.top_file("moose birch forest") == "old-name.md")
    embedded = len(harness.embedder.document_texts)
    (harness.folder / "old-name.md").rename(harness.folder / "new-name.md")
    wait_for(
        "renamed path searchable", lambda: harness.top_file("moose birch forest") == "new-name.md"
    )
    wait_for("old path gone", lambda: "old-name.md" not in harness.docs())
    assert len(harness.embedder.document_texts) == embedded  # nothing was embedded again
    assert any(r.renamed == 1 for r in running.reports)
    assert harness.find("moose birch forest", 5)[0][0] == "new-name.md"
    assert (
        len([f for f, _ in harness.find("moose birch forest", 10) if f.endswith("-name.md")]) == 1
    )


def test_the_two_halves_of_a_rename_arrive_apart_and_are_still_one_batch(
    harness: Harness,
) -> None:
    """Linux delivers a rename's two paths a hair apart; the quiet period must join them."""
    harness.write("before.md", "# Before\n\nThe manatee drifts in the warm shallows.\n")
    options = SyncOptions(debounce=0.3, stable_interval=0.05, scan_interval=3600, poll=True)
    syncer = Syncer(harness.folder, harness.db, DEFAULT_CONFIG, lambda: harness.embedder, options)
    syncer.start()
    try:
        assert syncer.wait_idle(30)
        embedded = len(harness.embedder.document_texts)
        (harness.folder / "before.md").rename(harness.folder / "after.md")
        syncer.submit(str(harness.folder / "before.md"))
        time.sleep(0.15)  # half the debounce: the second path is not due yet when the first is
        syncer.submit(str(harness.folder / "after.md"))
        wait_for("renamed", lambda: set(harness.docs()) == {"after.md"})
        assert len(harness.embedder.document_texts) == embedded
        assert sum(r.renamed for r in syncer.reports) == 1
    finally:
        syncer.stop()


def test_moving_a_folder_renames_every_file_in_it(harness: Harness, running: Syncer) -> None:
    harness.write("sub/one.md", "# One\n\nFirst page about walruses on the ice.\n")
    harness.write("sub/two.md", "# Two\n\nSecond page about penguins in the wind.\n")
    wait_for("both indexed", lambda: {"sub/one.md", "sub/two.md"} <= set(harness.docs()))
    embedded = len(harness.embedder.document_texts)
    (harness.folder / "sub").rename(harness.folder / "moved")
    wait_for(
        "both under the new folder",
        lambda: set(harness.docs()) == {"base.md", "moved/one.md", "moved/two.md"},
    )
    assert harness.top_file("walruses ice") == "moved/one.md"
    assert len(harness.embedder.document_texts) == embedded


def test_deleting_a_file_removes_it_from_search(harness: Harness, running: Syncer) -> None:
    harness.write("temp-page.md", "# Gone\n\nThe quokka is a small cheerful marsupial.\n")
    wait_for("indexed", lambda: harness.top_file("quokka marsupial") == "temp-page.md")
    (harness.folder / "temp-page.md").unlink()
    wait_for("removed", lambda: "temp-page.md" not in harness.docs())
    assert all(f != "temp-page.md" for f, _ in harness.find("quokka marsupial", 5))
    assert harness.chunks("temp-page.md") == []


def test_deleting_a_folder_removes_everything_under_it(harness: Harness, running: Syncer) -> None:
    harness.write("tree/a.md", "# A\n\nlemur text\n")
    harness.write("tree/deep/b.md", "# B\n\nokapi text\n")
    wait_for("indexed", lambda: {"tree/a.md", "tree/deep/b.md"} <= set(harness.docs()))
    for path in sorted((harness.folder / "tree").rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    (harness.folder / "tree").rmdir()
    wait_for("tree removed", lambda: set(harness.docs()) == {"base.md"})


# -- files that must be left alone -----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("~$report.docx", True),
        (".report.md.swp", True),
        ("page.md.tmp", True),
        ("movie.part", True),
        ("file.crdownload", True),
        (".DS_Store", True),
        (".#lock.md", True),
        ("backup.md~", True),
        ("4913", True),
        ("Thumbs.db", True),
        ("report.md", False),
        ("notes.txt", False),
        ("Data.XLSX", False),
    ],
)
def test_temp_file_names(name: str, expected: bool) -> None:
    assert is_temp_name(name) is expected


def test_editor_scratch_files_are_never_indexed(harness: Harness, running: Syncer) -> None:
    for name in ("~$draft.docx", ".draft.md.swp", "draft.md.tmp", ".DS_Store", "draft.part"):
        (harness.folder / name).write_bytes(b"scratch scratch scratch")
    harness.write("marker.md", "# Marker\n\nThe marker is written after the scratch files.\n")
    wait_for("marker indexed", lambda: "marker.md" in harness.docs())
    assert running.wait_idle(10)
    assert set(harness.docs()) == {"base.md", "marker.md"}


def test_atomic_save_through_a_temp_name_is_picked_up(harness: Harness, running: Syncer) -> None:
    scratch = harness.write("saving.md.tmp", "# Saved\n\nThe pangolin curls into a ball.\n")
    scratch.rename(harness.folder / "saving.md")
    wait_for("saved file indexed", lambda: harness.top_file("pangolin curls ball") == "saving.md")
    assert set(harness.docs()) == {"base.md", "saving.md"}


def test_a_file_still_being_written_is_indexed_once_when_complete(
    harness: Harness, tmp_path: Path
) -> None:
    options = SyncOptions(debounce=0.05, stable_interval=0.3, scan_interval=3600, backoff=0.05)
    syncer = Syncer(harness.folder, harness.db, DEFAULT_CONFIG, lambda: harness.embedder, options)
    syncer.start()
    try:
        assert syncer.wait_idle(30)
        path = harness.folder / "slow.md"
        with path.open("w", encoding="utf-8") as handle:
            handle.write("# Slow\n\n")
            for number in range(8):
                handle.write(f"Line {number} about the narwhal tusk and arctic water.\n\n")
                handle.flush()
                time.sleep(0.1)  # shorter than stable_interval: the file never looks settled
        wait_for("complete file indexed", lambda: "Line 7" in " ".join(harness.chunks("slow.md")))
        assert syncer.wait_idle(10)
        written = [r for r in syncer.reports if r.new or r.updated]
        assert sum(r.new + r.updated for r in written) == 1  # never a half-written version
    finally:
        syncer.stop()


def test_docsindexignore_is_respected_and_changes_apply(harness: Harness, running: Syncer) -> None:
    harness.write(".docsindexignore", "private/\n")
    harness.write("private/secret.md", "# Secret\n\nThe aardvark digs at night.\n")
    harness.write("public.md", "# Public\n\nThe heron stands in the shallows.\n")
    wait_for("public indexed", lambda: "public.md" in harness.docs())
    assert running.wait_idle(10)
    assert "private/secret.md" not in harness.docs()
    harness.write(".docsindexignore", "public.md\n")  # now hide a file that is already indexed
    wait_for(
        "newly ignored file removed, hidden one added",
        lambda: "public.md" not in harness.docs() and "private/secret.md" in harness.docs(),
    )


# -- failures never stop the watcher ---------------------------------------------------------


def test_a_broken_file_is_marked_failed_and_the_watcher_carries_on(
    harness: Harness, running: Syncer
) -> None:
    (harness.folder / "broken.pdf").write_bytes(b"this is not a pdf")
    wait_for("failure recorded", lambda: harness.docs().get("broken.pdf") is Status.FAILED)
    harness.write("after.md", "# After\n\nThe ibex climbs the steep cliff.\n")
    wait_for("later file still indexed", lambda: harness.top_file("ibex steep cliff") == "after.md")
    (harness.folder / "broken.pdf").write_bytes(builders.pdf(["Repaired page about the tapir"]))
    wait_for("repaired file ready", lambda: harness.docs().get("broken.pdf") is Status.READY)
    assert harness.top_file("tapir") == "broken.pdf"


def test_a_batch_that_raises_is_retried_with_backoff(
    harness: Harness, running: Syncer, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = sync_module.index_folder
    calls = {"raised": 0}

    def flaky(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        if kwargs.get("only") is not None and calls["raised"] < 2:
            calls["raised"] += 1
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sync_module, "index_folder", flaky)
    harness.write("retry.md", "# Retry\n\nThe lynx waits in the snow.\n")
    wait_for(
        "indexed after two failures", lambda: harness.top_file("lynx waits snow") == "retry.md"
    )
    assert calls["raised"] == 2
    assert running.status().last_error is not None
    assert "locked" in running.status().last_error  # type: ignore[operator]


def test_giving_up_on_a_batch_leaves_it_to_the_next_full_scan(
    harness: Harness, running: Syncer, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = sync_module.index_folder

    def broken(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        if kwargs.get("only") is not None:
            raise OSError("disk unplugged")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sync_module, "index_folder", broken)
    harness.write("late.md", "# Late\n\nThe gecko clings to the glass.\n")
    wait_for("error recorded", lambda: running.status().last_error is not None)
    wait_for("batch dropped", lambda: running.idle() or None, timeout=30)
    assert "late.md" not in harness.docs()
    running.request_scan()  # the reconciliation scan is the safety net
    wait_for("scan found it", lambda: harness.top_file("gecko clings glass") == "late.md")


# -- scans catch what events miss ------------------------------------------------------------


def test_poll_mode_finds_changes_without_any_events(harness: Harness) -> None:
    harness.write("one.md", "# One\n\nThe heron fishes at dawn.\n")
    options = SyncOptions(scan_interval=0.2, poll=True)
    syncer = Syncer(harness.folder, harness.db, DEFAULT_CONFIG, lambda: harness.embedder, options)
    syncer.start()
    try:
        assert syncer.wait_idle(30)
        assert syncer.status().mode == "poll"
        harness.write("two.md", "# Two\n\nThe ocelot hunts after dusk.\n")
        wait_for("added by polling", lambda: harness.top_file("ocelot hunts dusk") == "two.md")
        (harness.folder / "one.md").unlink()
        wait_for("removed by polling", lambda: "one.md" not in harness.docs())
    finally:
        syncer.stop()


def test_timed_scan_catches_events_that_never_arrived(harness: Harness) -> None:
    options = SyncOptions(debounce=0.05, scan_interval=0.3, stable_interval=0.05)
    syncer = Syncer(harness.folder, harness.db, DEFAULT_CONFIG, lambda: harness.embedder, options)
    syncer.start()
    try:
        assert syncer.wait_idle(30)
        assert syncer._observer is not None  # pyright: ignore[reportPrivateUsage]
        syncer._observer.stop()  # pyright: ignore[reportPrivateUsage]  # events are lost
        harness.write("missed.md", "# Missed\n\nThe capybara rests by the river.\n")
        wait_for(
            "found by the timed scan", lambda: harness.top_file("capybara river") == "missed.md"
        )
    finally:
        syncer.stop()


def test_a_restart_catches_up_on_changes_made_while_it_was_off(harness: Harness) -> None:
    harness.write("keep.md", "# Keep\n\nThe wombat digs burrows.\n")
    harness.write("drop.md", "# Drop\n\nThe dugong grazes on seagrass.\n")
    first = Syncer(harness.folder, harness.db, DEFAULT_CONFIG, lambda: harness.embedder, FAST)
    first.start()
    assert first.wait_idle(30)
    first.stop()
    (harness.folder / "drop.md").unlink()
    harness.write("added.md", "# Added\n\nThe tarsier has enormous eyes.\n")
    second = Syncer(harness.folder, harness.db, DEFAULT_CONFIG, lambda: harness.embedder, FAST)
    second.start()
    try:
        assert second.wait_idle(30)
        assert set(harness.docs()) == {"keep.md", "added.md"}
    finally:
        second.stop()


# -- events outside the folder and bookkeeping ----------------------------------------------


def test_events_outside_the_folder_or_for_unsupported_files_are_ignored(
    harness: Harness, running: Syncer, tmp_path: Path
) -> None:
    running.submit(str(tmp_path / "elsewhere.md"))
    running.submit(str(harness.folder / "picture.png"))
    running.submit(str(harness.folder))
    assert running.status().queue_length == 0


def test_status_reports_queue_scans_and_errors(harness: Harness, running: Syncer) -> None:
    status = running.status()
    assert (status.watching, status.mode, status.queue_length) == (True, "native", 0)
    assert status.scan_interval_seconds == 3600
    assert status.last_error is None
    running.stop()
    assert running.status().watching is False
    assert running.status().mode == "off"


def test_a_second_start_is_refused(running: Syncer) -> None:
    with pytest.raises(RuntimeError, match="already started"):
        running.start()


# -- change detection without the watcher ----------------------------------------------------


def make_old(folder: Path, age_seconds: int = 3600) -> None:
    """Back-date every file so none counts as 'racily clean'."""
    past = time.time() - age_seconds
    for _, path in discover(folder)[0]:
        os.utime(path, (past, past))


def test_an_unchanged_rescan_reads_nothing_and_writes_nothing(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    for n in range(5):
        (folder / f"p{n}.md").write_text(f"# P{n}\n\nParagraph number {n}.\n", encoding="utf-8")
    make_old(folder)
    store = Store.open(tmp_path / "i.db")
    embedder = FakeEmbedder()
    first = index_folder(folder, store, embedder=embedder)
    assert first.new == 5
    second = index_folder(folder, store, embedder=embedder)  # saves the scan signature
    writes, embedded = store._db.total_changes, len(embedder.document_texts)  # pyright: ignore[reportPrivateUsage]
    third = index_folder(folder, store, embedder=embedder)
    assert (third.unchanged, third.hashed, third.new, third.updated) == (5, 0, 0, 0)
    assert store._db.total_changes == writes  # pyright: ignore[reportPrivateUsage]
    assert len(embedder.document_texts) == embedded
    assert second.hashed <= 5


def test_a_changed_mtime_with_the_same_bytes_only_updates_the_stamp(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    page = folder / "a.md"
    page.write_text("# A\n\ntext\n", encoding="utf-8")
    make_old(folder)
    store = Store.open(tmp_path / "i.db")
    embedder = FakeEmbedder()
    index_folder(folder, store, embedder=embedder)
    before = store.chunks("a.md")
    os.utime(page, (time.time() - 100, time.time() - 100))
    report = index_folder(folder, store, embedder=embedder)
    assert (report.hashed, report.updated, report.new, report.unchanged) == (1, 0, 0, 1)
    assert store.chunks("a.md") == before
    assert store.documents()["a.md"].mtime_ns == page.stat().st_mtime_ns


def test_a_racily_recent_edit_of_the_same_size_is_still_noticed(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    page = folder / "a.md"
    page.write_text("# A\n\naaaa\n", encoding="utf-8")
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store, embedder=FakeEmbedder())
    stamp = page.stat()
    page.write_text("# A\n\nbbbb\n", encoding="utf-8")  # same size
    os.utime(page, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))  # and the same mtime
    report = index_folder(folder, store, embedder=FakeEmbedder())
    assert report.updated == 1
    assert "bbbb" in store.chunks("a.md")[0].text


def test_changed_settings_distrust_the_stat_and_reindex(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text("# A\n\ntext\n", encoding="utf-8")
    make_old(folder)
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store, embedder=FakeEmbedder("model-one"))
    again = index_folder(folder, store, embedder=FakeEmbedder("model-two"))
    assert again.updated == 1  # a new embedding model re-embeds even though the file is untouched


def test_changed_include_files_reindex_the_pages_that_use_them(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    (folder / "includes" / "docs_src").mkdir(parents=True)
    (folder / "includes" / "docs_src" / "code.py").write_text("print('one')\n", encoding="utf-8")
    (folder / "page.md").write_text("# P\n\n{* ../../docs_src/code.py *}\n", encoding="utf-8")
    make_old(folder)
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store, embedder=FakeEmbedder())
    before = " ".join(c.text for c in store.chunks("page.md"))
    (folder / "includes" / "docs_src" / "code.py").write_text(
        "print('two two')\n", encoding="utf-8"
    )
    report = index_folder(folder, store, embedder=FakeEmbedder())
    assert report.updated == 1
    assert " ".join(c.text for c in store.chunks("page.md")) != before


def test_rename_needs_the_same_bytes_and_type(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text("# A\n\nsame words\n", encoding="utf-8")
    (folder / "b.txt").write_text("other words\n", encoding="utf-8")
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store, embedder=FakeEmbedder())
    (folder / "a.md").rename(folder / "c.md")  # same bytes: a rename
    (folder / "b.txt").unlink()
    (folder / "d.txt").write_text("other words changed\n", encoding="utf-8")  # different: new
    report = index_folder(folder, store, embedder=FakeEmbedder())
    assert (report.renamed, report.new, report.removed) == (1, 1, 1)
    assert set(store.documents()) == {"c.md", "d.txt"}


def test_a_renamed_documents_chunk_ids_follow_the_new_path(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.md").write_text("# A\n\nsame words\n", encoding="utf-8")
    store = Store.open(tmp_path / "i.db")
    embedder = FakeEmbedder()
    index_folder(folder, store, embedder=embedder)
    (folder / "a.md").rename(folder / "b.md")
    index_folder(folder, store, embedder=embedder)
    # a new file at the old path with identical text must not collide with the moved chunks
    (folder / "a.md").write_text("# A\n\nsame words\n", encoding="utf-8")
    report = index_folder(folder, store, embedder=embedder)
    assert report.new == 1 and report.failed == 0
    ids = [c.id for c in store.chunks()]
    assert len(ids) == len(set(ids)) == 2
    assert store.vector_models() == {"fake-model": 2}
    expected = {c.id for c in store.chunks("b.md")}
    assert {
        n.chunk.id for n in store.nearest(embedder.embed_query("same words"), "fake-model", 5)
    } == set(ids)
    assert expected <= set(ids)


def test_rename_of_two_identical_files_pairs_them_one_to_one(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    for name in ("a.md", "b.md"):
        (folder / name).write_text("# Same\n\nidentical bytes\n", encoding="utf-8")
    store = Store.open(tmp_path / "i.db")
    embedder = FakeEmbedder()
    index_folder(folder, store, embedder=embedder)
    embedded = len(embedder.document_texts)
    (folder / "a.md").rename(folder / "x.md")
    (folder / "b.md").rename(folder / "y.md")
    report = index_folder(folder, store, embedder=embedder)
    assert report.renamed == 2 and report.new == 0 and report.removed == 0
    assert set(store.documents()) == {"x.md", "y.md"}
    assert len(embedder.document_texts) == embedded


def test_only_limits_the_scan_to_the_given_paths(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.md").write_text("# A\n\none\n", encoding="utf-8")
    (folder / "sub" / "b.md").write_text("# B\n\ntwo\n", encoding="utf-8")
    store = Store.open(tmp_path / "i.db")
    index_folder(folder, store)
    (folder / "a.md").write_text("# A\n\nchanged\n", encoding="utf-8")
    (folder / "sub" / "b.md").write_text("# B\n\nalso changed\n", encoding="utf-8")
    report = index_folder(folder, store, only=["sub"])
    assert (report.updated, report.hashed) == (1, 1)
    assert "one" in store.chunks("a.md")[0].text  # untouched until it is asked about
    for hostile in ("../elsewhere", "/etc", "", "sub/../a.md"):
        assert index_folder(folder, store, only=[hostile]).updated == 0


# -- crash safety ----------------------------------------------------------------------------

CRASH_SCRIPT = textwrap.dedent(
    """
    import os, sys
    from pathlib import Path
    import docs_index.store as store_module
    from docs_index.indexer import index_folder
    from docs_index.store import Store
    from tests.fake_embedder import FakeEmbedder

    folder, db = Path(sys.argv[1]), Path(sys.argv[2])
    real, seen = store_module.sqlite_vec.serialize_float32, {"n": 0}

    def die_midway(vector):
        seen["n"] += 1
        if seen["n"] == 2:  # the chunk rows and the first vector are already in the transaction
            os._exit(9)
        return real(vector)

    store_module.sqlite_vec.serialize_float32 = die_midway
    index_folder(folder, Store.open(db), embedder=FakeEmbedder())
    """
)


def run_crashing_indexer(folder: Path, db: Path) -> int:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", CRASH_SCRIPT, str(folder), str(db)],
        cwd=ROOT, env=env, capture_output=True, timeout=120, check=False,
    )  # fmt: skip
    return done.returncode


def long_page(word: str) -> str:
    return "# Long\n\n" + "\n\n".join(f"## Part {n}\n\n" + f"{word}{n} " * 150 for n in range(6))


def test_killing_the_indexer_mid_document_leaves_no_partial_chunks(tmp_path: Path) -> None:
    folder, db = tmp_path / "docs", tmp_path / "i.db"
    folder.mkdir()
    (folder / "long.md").write_text(long_page("first"), encoding="utf-8")
    assert run_crashing_indexer(folder, db) == 9  # the process died inside the transaction

    store = Store.open(db)
    assert store.documents() == {}  # the half-written document is not there at all
    assert store.chunks() == [] and store.vector_models() == {}
    report = index_folder(folder, store, embedder=FakeEmbedder())  # the restart
    assert report.new == 1
    chunks = store.chunks("long.md")
    assert len(chunks) >= 6
    assert store.vector_models() == {"fake-model": len(chunks)}
    assert store.documents()["long.md"].status is Status.READY


def test_killing_the_indexer_while_updating_keeps_the_old_version_whole(tmp_path: Path) -> None:
    folder, db = tmp_path / "docs", tmp_path / "i.db"
    folder.mkdir()
    page = folder / "long.md"
    page.write_text(long_page("first"), encoding="utf-8")
    store = Store.open(db)
    index_folder(folder, store, embedder=FakeEmbedder())
    old_chunks = store.chunks("long.md")
    old_digest = store.documents()["long.md"].sha256
    store.close()

    page.write_text(long_page("second"), encoding="utf-8")
    assert run_crashing_indexer(folder, db) == 9

    store = Store.open(db)
    assert store.chunks("long.md") == old_chunks  # still the complete old version
    assert store.documents()["long.md"].sha256 == old_digest
    assert store.vector_models() == {"fake-model": len(old_chunks)}
    report = index_folder(folder, store, embedder=FakeEmbedder())
    assert report.updated == 1
    texts = " ".join(c.text for c in store.chunks("long.md"))
    assert "second1" in texts and "first1" not in texts
    assert store.vector_models() == {"fake-model": len(store.chunks("long.md"))}


# -- the command line and the MCP server ----------------------------------------------------


def test_watch_command_indexes_then_stops_on_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import docs_index.cli as cli

    folder, db = tmp_path / "docs", tmp_path / "i.db"
    folder.mkdir()
    (folder / "a.md").write_text("# A\n\nhello watcher\n", encoding="utf-8")

    def interrupt_once_indexed() -> None:
        wait_for("indexed", lambda: "a.md" in Harness(folder, db, FakeEmbedder()).docs())
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_block_until_interrupted", interrupt_once_indexed)
    assert (
        cli.main(["watch", str(folder), "--db", str(db), "--no-embed", "--debounce", "0.05"]) == 0
    )
    assert "watching" in capsys.readouterr().err
    assert cli.main(["watch", str(tmp_path / "missing"), "--db", str(db)]) == 2


def test_sync_options_from_the_command_line() -> None:
    import docs_index.cli as cli

    parser = cli.build_parser()
    polled = cli.sync_options(parser.parse_args(["watch", "x", "--poll"]))
    assert (polled.poll, polled.scan_interval) == (True, 15.0)
    assert cli.sync_options(parser.parse_args(["watch", "x", "--poll", "3"])).scan_interval == 3
    native = cli.sync_options(parser.parse_args(["serve", "--watch", "--scan-interval", "99"]))
    assert (native.poll, native.scan_interval) == (False, 99.0)


def test_serve_watch_keeps_the_index_current_while_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import docs_index.cli as cli
    import docs_index.mcp_server as mcp_server

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "FastEmbedder", lambda name, _dir: FakeEmbedder(name))
    folder, db = tmp_path / "docs", tmp_path / "i.db"
    folder.mkdir()
    (folder / "a.md").write_text("# A\n\nThe heron fishes at dawn.\n", encoding="utf-8")
    started: list[Syncer] = []
    real_start = Syncer.start

    def remember(self: Syncer) -> None:
        started.append(self)
        real_start(self)

    monkeypatch.setattr(Syncer, "start", remember)
    seen: dict[str, object] = {}

    def serve(server: object) -> None:  # stands in for the stdio loop
        syncer = started[0]
        assert syncer.wait_idle(30)
        (folder / "b.md").write_text("# B\n\nThe ocelot hunts after dusk.\n", encoding="utf-8")
        reader = Harness(folder, db, FakeEmbedder("BAAI/bge-small-en-v1.5"))
        seen["found"] = wait_for("served index updated", lambda: "b.md" in reader.docs())
        seen["server"] = server

    monkeypatch.setattr(mcp_server, "serve_stdio", serve)
    args = ["serve", "--db", str(db), "--root", str(folder), "--watch", "--debounce", "0.05"]
    assert cli.main(args) == 0
    assert seen["found"] and seen["server"] is not None
    assert not started[0].status().watching  # stopped when the server returned
    assert cli.main(["serve", "--db", str(tmp_path / "none.db"), "--watch"]) == 2


@pytest.mark.anyio
async def test_mcp_search_and_status_see_a_file_added_while_serving(
    harness: Harness, running: Syncer
) -> None:
    from mcp import Client

    from docs_index.mcp_server import build_server
    from docs_index.service import DocsService

    service = DocsService(
        harness.db, lambda: harness.embedder, harness.folder, live_status=running.status
    )
    async with Client(build_server(service)) as client:
        before = (await client.call_tool("index_status", {})).structured_content
        assert before is not None
        assert before["sync"]["watching"] is True and before["sync"]["mode"] == "native"
        assert before["sync"]["initial_scan_done"] is True
        assert before["sync"]["last_scan_at"].endswith("+00:00")
        harness.write("live.md", "# Live\n\nThe kestrel hovers above the open field.\n")
        found = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not found:
            hits = await client.call_tool(
                "search_documents", {"query": "kestrel hovers field", "k": 1}
            )
            assert hits.structured_content is not None
            found = next(
                (r for r in hits.structured_content["results"] if r["file"] == "live.md"), None
            )
            if not found:
                time.sleep(0.02)
        assert found, "the new file never became searchable through the MCP server"
        page = await client.call_tool("read_page", {"file": "live.md", "location": "Live"})
        assert page.structured_content is not None and "kestrel" in page.structured_content["text"]
        listing = (await client.call_tool("list_documents", {})).structured_content
        assert listing is not None and "live.md" in {d["file"] for d in listing["documents"]}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
