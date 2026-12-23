"""The optional hooks the GUI relies on: progress, cancel, the shared work lock, events.

Every default stays what it was: the same files indexed with and without the hooks give the same
index, so the CLI, the MCP server and the evaluation are unaffected.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from docs_index.chunker import DEFAULT_CONFIG
from docs_index.embeddings import CachedEmbedder, SharedEmbedder
from docs_index.indexer import index_folder
from docs_index.store import Store
from docs_index.sync import Syncer, SyncOptions
from tests import builders
from tests.fake_embedder import FakeEmbedder
from tests.test_sync import FAST, wait_for


def write_pages(folder: Path, count: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for n in range(count):
        (folder / f"page{n}.md").write_text(f"# Page {n}\n\nText about subject{n} " * 5, "utf-8")


def snapshot(
    store: Store, model: str
) -> tuple[list[tuple[str, str, str]], list[tuple[str, bytes]]]:
    chunks = sorted((c.id, c.document, c.text) for c in store.chunks())
    return chunks, sorted(store.vector_rows(model))


# -- index_folder: progress and cancel ---------------------------------------------------------


def test_progress_counts_every_file_and_ends_at_the_total(tmp_path: Path) -> None:
    write_pages(tmp_path / "f", 5)
    seen: list[tuple[int, int]] = []
    store = Store.open(tmp_path / "i.db")
    report = index_folder(
        tmp_path / "f", store, embedder=FakeEmbedder(), progress=lambda d, t: seen.append((d, t))
    )
    assert report.total == 5 and seen[0] == (0, 5) and seen[-1] == (5, 5)
    assert [d for d, _ in seen] == sorted(d for d, _ in seen)
    again: list[tuple[int, int]] = []
    index_folder(
        tmp_path / "f", store, embedder=FakeEmbedder(), progress=lambda d, t: again.append((d, t))
    )
    assert again[-1] == (5, 5)  # files this young are re-read (racy window), but still counted
    store.close()


def test_cancel_stops_between_files_and_leaves_a_consistent_index(tmp_path: Path) -> None:
    write_pages(tmp_path / "f", 6)
    store = Store.open(tmp_path / "i.db")
    calls = 0

    def cancel() -> bool:
        nonlocal calls
        calls += 1
        return calls > 2

    report = index_folder(tmp_path / "f", store, embedder=FakeEmbedder(), cancel=cancel)
    assert report.cancelled and report.new == 2 and len(store.documents()) == 2
    finished = index_folder(tmp_path / "f", store, embedder=FakeEmbedder())
    assert not finished.cancelled and len(store.documents()) == 6 and finished.new == 4
    store.close()


def test_a_cancelled_run_does_not_delete_what_it_did_not_get_to(tmp_path: Path) -> None:
    write_pages(tmp_path / "f", 3)
    store = Store.open(tmp_path / "i.db")
    index_folder(tmp_path / "f", store, embedder=FakeEmbedder())
    (tmp_path / "f" / "page0.md").unlink()
    (tmp_path / "f" / "page1.md").write_text("# Changed\n\nnew words here", "utf-8")
    report = index_folder(tmp_path / "f", store, embedder=FakeEmbedder(), cancel=lambda: True)
    assert report.cancelled and "page0.md" in store.documents()  # the removal waits for a full run
    index_folder(tmp_path / "f", store, embedder=FakeEmbedder())
    assert "page0.md" not in store.documents()
    store.close()


def test_hooks_do_not_change_what_gets_indexed(tmp_path: Path) -> None:
    folder = tmp_path / "f"
    write_pages(folder, 4)
    (folder / "report.pdf").write_bytes(builders.pdf(["alpha beta", "gamma delta"]))
    (folder / "memo.docx").write_bytes(builders.docx([("Heading 1", "Intro"), ("Normal", "words")]))
    plain, hooked = Store.open(tmp_path / "a.db"), Store.open(tmp_path / "b.db")
    index_folder(folder, plain, DEFAULT_CONFIG, FakeEmbedder())
    index_folder(
        folder,
        hooked,
        DEFAULT_CONFIG,
        FakeEmbedder(),
        progress=lambda d, t: None,
        cancel=lambda: False,
    )
    assert snapshot(plain, "fake-model") == snapshot(hooked, "fake-model")
    assert plain.chunks() and plain.vector_rows("fake-model")
    plain.close()
    hooked.close()


# -- Syncer: the shared work lock, events, a vanished folder --------------------------------------


class SlowEmbedder(FakeEmbedder):
    """Records how many embed calls overlap."""

    def __init__(self) -> None:
        super().__init__()
        self.active = 0
        self.peak = 0
        self._mutex = threading.Lock()

    def embed_documents(self, texts):  # type: ignore[no-untyped-def]
        with self._mutex:
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(0.15)
        try:
            return super().embed_documents(texts)
        finally:
            with self._mutex:
                self.active -= 1


def test_two_folders_take_turns_on_the_work_lock(tmp_path: Path) -> None:
    write_pages(tmp_path / "a", 3)
    write_pages(tmp_path / "b", 3)
    embedder = SlowEmbedder()
    lock = threading.Lock()
    events: dict[str, list[str]] = {"a": [], "b": []}
    syncers = [
        Syncer(
            tmp_path / name, tmp_path / f"{name}.db", DEFAULT_CONFIG, lambda: embedder, FAST,
            work_lock=lock, on_event=lambda kind, data, name=name: events[name].append(kind),
        )
        for name in ("a", "b")
    ]  # fmt: skip
    for syncer in syncers:
        syncer.start()
    try:
        assert all(s.wait_idle(60) for s in syncers)
    finally:
        for syncer in syncers:
            syncer.stop()
    assert embedder.peak == 1  # never two embedding jobs at once
    assert any("waiting" in kinds for kinds in events.values())  # one of them had to queue
    for kinds in events.values():
        assert "working" in kinds and "progress" in kinds and kinds.count("report") >= 1
    for name in ("a", "b"):
        store = Store.open_readonly(tmp_path / f"{name}.db")
        assert len(store.documents()) == 3
        store.close()


def test_a_syncer_waiting_for_the_lock_can_still_be_stopped(tmp_path: Path) -> None:
    write_pages(tmp_path / "a", 1)
    lock = threading.Lock()
    lock.acquire()  # another folder is "indexing" for as long as this test likes
    syncer = Syncer(
        tmp_path / "a",
        tmp_path / "a.db",
        DEFAULT_CONFIG,
        lambda: FakeEmbedder(),
        FAST,
        work_lock=lock,
    )
    syncer.start()
    time.sleep(0.3)
    started = time.monotonic()
    syncer.stop(timeout=5)
    assert not syncer.alive() and time.monotonic() - started < 3
    lock.release()


def test_stopping_cancels_the_running_index_between_files(tmp_path: Path) -> None:
    write_pages(tmp_path / "a", 40)
    embedder = SlowEmbedder()
    syncer = Syncer(tmp_path / "a", tmp_path / "a.db", DEFAULT_CONFIG, lambda: embedder, FAST)
    syncer.start()
    wait_for("indexing started", lambda: embedder.document_texts)
    syncer.stop(timeout=10)
    assert not syncer.alive()
    store = Store.open_readonly(tmp_path / "a.db")
    assert 0 < len(store.documents()) < 40
    store.close()


def test_a_folder_that_vanishes_keeps_its_index(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    write_pages(folder, 3)
    events: list[str] = []
    syncer = Syncer(
        folder, tmp_path / "i.db", DEFAULT_CONFIG, lambda: FakeEmbedder(),
        SyncOptions(debounce=0.05, stable_interval=0.05, scan_interval=3600, poll=True),
        on_event=lambda kind, data: events.append(kind),
    )  # fmt: skip
    syncer.start()
    try:
        assert syncer.wait_idle(30)
        folder.rename(tmp_path / "moved")  # an unplugged drive looks like this
        syncer.request_scan()
        wait_for("unavailable reported", lambda: "unavailable" in events)
        store = Store.open_readonly(tmp_path / "i.db")
        assert len(store.documents()) == 3  # nothing was deleted
        store.close()
        (tmp_path / "moved").rename(folder)
        (folder / "late.md").write_text("# Late\n\nback again", "utf-8")
        syncer.request_scan()
        wait_for("recovered", lambda: len(Store.open_readonly(tmp_path / "i.db").documents()) == 4)
    finally:
        syncer.stop()


def test_a_listener_that_raises_does_not_stop_the_worker(tmp_path: Path) -> None:
    write_pages(tmp_path / "a", 2)

    def boom(kind: str, data: dict[str, Any]) -> None:
        raise RuntimeError("listener bug")

    syncer = Syncer(
        tmp_path / "a",
        tmp_path / "a.db",
        DEFAULT_CONFIG,
        lambda: FakeEmbedder(),
        FAST,
        on_event=boom,
    )
    syncer.start()
    try:
        assert syncer.wait_idle(30)
    finally:
        syncer.stop()
    store = Store.open_readonly(tmp_path / "a.db")
    assert len(store.documents()) == 2
    store.close()


# -- SharedEmbedder --------------------------------------------------------------------------------


def test_shared_embedder_loads_once_and_serialises_calls() -> None:
    loads: list[int] = []
    inner = SlowEmbedder()

    def factory() -> SlowEmbedder:
        loads.append(1)
        time.sleep(0.05)
        return inner

    shared = SharedEmbedder("fake-model", factory)
    assert shared.name == "fake-model" and not shared.loaded
    threads = [
        threading.Thread(target=shared.embed_documents, args=(["alpha beta"],)) for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert loads == [1] and shared.loaded and inner.peak == 1
    assert shared.dim == inner.dim and shared.embed_query("alpha") == inner.embed_query("alpha")
    shared.close()
    assert shared.embed_documents(["still works"])  # close() must not unload the model


# -- the per-folder embedding cache ---------------------------------------------------------------


def test_editing_one_paragraph_of_a_large_file_reembeds_only_that_chunk(tmp_path: Path) -> None:
    folder = tmp_path / "docs"
    folder.mkdir()
    sections = [
        f"## Section {n}\n\n" + " ".join(f"word{n}x{i}" for i in range(150)) for n in range(40)
    ]
    page = folder / "big.md"
    page.write_text("# Big\n\n" + "\n\n".join(sections) + "\n", "utf-8")
    model = FakeEmbedder()
    shared = SharedEmbedder(model.name, lambda: model)
    cache = tmp_path / "abc123.cache.db"
    syncer = Syncer(
        folder, tmp_path / "abc123.db", DEFAULT_CONFIG, lambda: CachedEmbedder(shared, cache), FAST
    )
    syncer.start()
    try:
        assert syncer.wait_idle(60)
        store = Store.open_readonly(tmp_path / "abc123.db")
        before = {c.text for c in store.chunks("big.md")}
        store.close()
        assert len(before) >= 40
        embedded_first = len(model.document_texts)
        assert embedded_first == len(before)

        edited = sections[:]
        edited[17] = edited[17].replace("word17x75", "REPLACEDWORD")
        page.write_text("# Big\n\n" + "\n\n".join(edited) + "\n", "utf-8")
        wait_for(
            "edit indexed", lambda: any("REPLACEDWORD" in c for c in _texts(tmp_path / "abc123.db"))
        )
        after = set(_texts(tmp_path / "abc123.db"))
        changed = after - before
        assert 1 <= len(changed) <= 2
        assert len(model.document_texts) - embedded_first == len(
            changed
        )  # nothing else re-embedded
    finally:
        syncer.stop()
    assert cache.is_file()


def _texts(db: Path) -> list[str]:
    store = Store.open_readonly(db)
    try:
        return [c.text for c in store.chunks("big.md")]
    finally:
        store.close()


# -- the embedder's batch size ---------------------------------------------------------------------


class _RecordingModel:
    embedding_size = 384

    def __init__(self, **_: object) -> None:
        self.batches: list[int] = []

    def embed(self, texts: list[str], batch_size: int) -> list[list[float]]:
        self.batches.append(batch_size)
        return [[0.0] * 384 for _ in texts]


def test_fast_embedder_batch_size_defaults_to_the_cli_value_and_can_be_lowered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fastembed

    from docs_index.embeddings import BATCH_SIZE, FastEmbedder

    created: list[_RecordingModel] = []

    def make(**kwargs: object) -> _RecordingModel:
        created.append(_RecordingModel(**kwargs))
        return created[-1]

    monkeypatch.setattr(fastembed, "TextEmbedding", make)
    FastEmbedder().embed_documents(["a"])
    FastEmbedder(batch_size=8).embed_documents(["a"])
    assert [m.batches for m in created] == [[BATCH_SIZE], [8]] and BATCH_SIZE == 32


def test_the_app_embeds_in_small_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from docs_index.gui import workspace
    from docs_index.gui.events import EventBus
    from docs_index.gui.paths import PathPolicy
    from docs_index.gui.registry import Registry

    seen: dict[str, object] = {}

    def fake(model: str, cache: Path, batch_size: int) -> FakeEmbedder:
        seen.update(model=model, cache=cache, batch_size=batch_size)
        return FakeEmbedder(model)

    monkeypatch.setattr(workspace, "FastEmbedder", fake)
    registry = Registry.open(tmp_path / "app.db")
    manager = workspace.WorkspaceManager(
        tmp_path, registry, EventBus(), PathPolicy(tmp_path), needs_download=lambda: False
    )
    manager.shared_embedder.load()
    registry.close()
    assert seen["batch_size"] == workspace.GUI_BATCH_SIZE == 8
    assert seen["cache"] == tmp_path / "models"
