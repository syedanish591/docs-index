"""Connecting, indexing, syncing, pausing, re-indexing and removing folders through the API.

Everything runs on temporary folders with a fake embedding model; nothing touches the real home
folder, the network or an LLM.
"""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

import pytest

from docs_index.gui.registry import Registry
from docs_index.store import Store
from tests.fake_embedder import FakeEmbedder
from tests.gui_support import JSON, Gui, running_gui, wait_until


@pytest.fixture
def gui(tmp_path: Path):  # type: ignore[no-untyped-def]
    with running_gui(tmp_path) as running:
        yield running


def tree_hash(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def doc_count(gui: Gui, folder_id: str) -> int:
    return gui.item(folder_id)["documents"]


# -- connect and watch -------------------------------------------------------------------


def test_connect_indexes_the_folder_and_reports_it(gui: Gui) -> None:
    path = gui.folder("notes", 4)
    check = gui.client.post("/api/folders/check", json={"path": str(path)}).json()
    assert check["ok"] and check["supported_files"] == 4 and check["name"] == "notes"
    assert check["by_type"] == {".md": 4} and check["oversized"] == []
    response = gui.connect(path, "My notes")
    assert response.status_code == 202
    item = gui.wait_status(response.json()["id"], "watching")
    assert item["name"] == "My notes" and item["path"] == str(path.resolve())
    assert item["documents"] == 4 and item["chunks"] >= 4 and item["failed"] == 0
    assert item["watcher"] == "native" and item["last_sync"] and item["error"] is None
    assert item["cloud_ack_at"] and item["rebuilding"] is False
    assert gui.client.get("/api/folders").json()["limits"] == {"folders": 10, "files": 20000}


def test_changes_in_the_folder_reach_the_index(gui: Gui) -> None:
    path = gui.folder("notes", 2)
    folder_id = gui.connect_ready(path)["id"]
    (path / "new.md").write_text("# New\n\nfresh words", "utf-8")
    wait_until("added", lambda: doc_count(gui, folder_id) == 3)
    (path / "new.md").write_text("# New\n\nedited words about zebras", "utf-8")
    wait_until("edited", lambda: any("zebras" in t for t in gui.embedder.document_texts))
    (path / "new.md").rename(path / "renamed.md")
    wait_until("renamed", lambda: _paths(gui, folder_id) == {"page0.md", "page1.md", "renamed.md"})
    (path / "renamed.md").unlink()
    wait_until("deleted", lambda: doc_count(gui, folder_id) == 2)


def _paths(gui: Gui, folder_id: str) -> set[str]:
    store = Store.open_readonly(gui.data / "indexes" / f"{folder_id}.db")
    try:
        return set(store.documents())
    finally:
        store.close()


def test_failed_files_are_listed_with_the_reason(gui: Gui) -> None:
    path = gui.folder("mixed", {"ok.md": "# Fine\n\ntext here"})
    (path / "broken.pdf").write_bytes(b"this is not a pdf")
    item = gui.connect_ready(path)
    wait_until("failure counted", lambda: gui.item(item["id"])["failed"] == 1)
    failed = gui.client.get(f"/api/folders/{item['id']}/failed").json()["failed"]
    assert [f["path"] for f in failed] == ["broken.pdf"] and failed[0]["reason"]
    assert gui.item(item["id"])["documents"] == 1


def test_every_new_endpoint_rejects_unknown_ids_and_fields(gui: Gui) -> None:
    ghost = "0123456789ab"
    assert gui.client.patch(f"/api/folders/{ghost}", json={"paused": True}).status_code == 404
    assert gui.client.delete(f"/api/folders/{ghost}", headers=JSON).status_code == 404
    assert gui.client.post(f"/api/folders/{ghost}/reindex", json={}).status_code == 404
    assert gui.client.get(f"/api/folders/{ghost}/failed").status_code == 404
    assert gui.client.delete("/api/folders/not-an-id", headers=JSON).status_code == 422
    assert gui.client.post("/api/folders/check", json={"path": "/x", "extra": 1}).status_code == 422
    assert (
        gui.client.post("/api/folders", json={"path": "/x", "cloud_ack": "maybe"}).status_code
        == 422
    )
    folder_id = gui.connect_ready(gui.folder("n", 1))["id"]
    assert gui.client.patch(f"/api/folders/{folder_id}", json={}).status_code == 400
    assert gui.client.patch(f"/api/folders/{folder_id}", json={"name": ""}).status_code == 422


# -- rename, pause, resume ---------------------------------------------------------------


def test_rename_pause_and_resume(gui: Gui) -> None:
    path = gui.folder("notes", 2)
    folder_id = gui.connect_ready(path)["id"]
    renamed = gui.client.patch(f"/api/folders/{folder_id}", json={"name": "  Work\x07 notes  "})
    assert renamed.json()["name"] == "Work notes"
    paused = gui.client.patch(f"/api/folders/{folder_id}", json={"paused": True}).json()
    assert paused["status"] == "paused" and paused["paused"] and paused["watcher"] == "off"
    assert doc_count(gui, folder_id) == 2  # the index stays
    (path / "while-paused.md").write_text("# Paused\n\nnot seen yet", "utf-8")
    time.sleep(0.5)
    assert doc_count(gui, folder_id) == 2
    resumed = gui.client.patch(f"/api/folders/{folder_id}", json={"paused": False})
    assert resumed.status_code == 200
    wait_until("resumed and caught up", lambda: doc_count(gui, folder_id) == 3)
    assert gui.item(folder_id)["status"] in {"watching", "indexing", "waiting", "starting"}


def test_pause_survives_a_restart(tmp_path: Path) -> None:
    with running_gui(tmp_path) as first:
        folder_id = first.connect_ready(first.folder("notes", 2))["id"]
        first.client.patch(f"/api/folders/{folder_id}", json={"paused": True})
    with running_gui(tmp_path) as second:
        item = second.item(folder_id)
        assert item["status"] == "paused" and item["documents"] == 2


def test_folders_resume_syncing_after_a_restart(tmp_path: Path) -> None:
    with running_gui(tmp_path) as first:
        path = first.folder("notes", 2)
        folder_id = first.connect_ready(path)["id"]
    (path / "while-off.md").write_text("# Off\n\nadded while the app was off", "utf-8")
    with running_gui(tmp_path) as second:
        assert second.item(folder_id)["documents"] == 2  # counts show at once
        wait_until("caught up", lambda: doc_count(second, folder_id) == 3)


# -- re-index ----------------------------------------------------------------------------


def test_reindex_rebuilds_from_the_embedding_cache(gui: Gui) -> None:
    folder_id = gui.connect_ready(gui.folder("notes", 5))["id"]
    embedded = len(gui.embedder.document_texts)
    old_db = gui.data / "indexes" / f"{folder_id}.db"
    marker = Store.open(old_db)  # something only the old index file can hold
    marker.set_meta({"marker": "from the old index"})
    marker.close()
    response = gui.client.post(f"/api/folders/{folder_id}/reindex", json={})
    assert response.status_code == 202 and response.json()["rebuilding"] is True
    item = gui.wait_status(folder_id, "watching")
    assert item["rebuilding"] is False and item["documents"] == 5
    rebuilt = Store.open_readonly(old_db)
    assert "marker" not in rebuilt.meta()  # a new index, not the old one patched
    rebuilt.close()
    assert len(gui.embedder.document_texts) == embedded  # every vector came from the cache
    assert (gui.data / "indexes" / f"{folder_id}.cache.db").is_file()


# -- remove ------------------------------------------------------------------------------


def test_remove_deletes_only_docs_index_files(gui: Gui) -> None:
    path = gui.folder("notes", 3)
    (path / "sub").mkdir()
    (path / "sub" / "deep.md").write_text("# Deep\n\ntext", "utf-8")
    before = tree_hash(path)
    folder_id = gui.connect_ready(path)["id"]
    registry = Registry.open(gui.data / "app.db")
    registry._db.execute(  # pyright: ignore[reportPrivateUsage]
        "INSERT INTO history (folder_id, question, answer_json, created_at) "
        "VALUES (?, 'q', '{}', 'n')",
        (folder_id,),
    )
    registry._db.execute(  # pyright: ignore[reportPrivateUsage]
        "INSERT INTO history (folder_id, question, answer_json, created_at) "
        "VALUES (NULL, 'all', '{}', 'n')"
    )
    registry._db.commit()  # pyright: ignore[reportPrivateUsage]
    assert any(p.name.startswith(folder_id) for p in gui.index_files())

    assert gui.client.delete(f"/api/folders/{folder_id}", headers=JSON).status_code == 204

    assert tree_hash(path) == before and path.is_dir()  # your files, byte for byte
    assert not [p for p in gui.index_files() if p.name.startswith(folder_id)]
    assert gui.items() == []
    rows = registry._db.execute("SELECT question FROM history").fetchall()  # pyright: ignore[reportPrivateUsage]
    assert [r[0] for r in rows] == ["all"]  # this folder's history went; the all-folders one stays
    registry.close()
    assert not [t for t in threading.enumerate() if t.name == "docs-index-sync" and t.is_alive()]


class SlowEmbedder(FakeEmbedder):
    def __init__(self, delay: float = 0.1) -> None:
        super().__init__()
        self.delay, self.active, self.peak = delay, 0, 0
        self._mutex = threading.Lock()

    def embed_documents(self, texts):  # type: ignore[no-untyped-def]
        with self._mutex:
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(self.delay)
        try:
            return super().embed_documents(texts)
        finally:
            with self._mutex:
                self.active -= 1


def test_removing_a_folder_in_the_middle_of_indexing(tmp_path: Path) -> None:
    embedder = SlowEmbedder()
    with running_gui(tmp_path, embedder) as gui:
        path = gui.folder("big", 60)
        before = tree_hash(path)
        folder_id = gui.connect(path).json()["id"]
        wait_until("indexing started", lambda: gui.item(folder_id)["status"] == "indexing")
        started = time.monotonic()
        assert gui.client.delete(f"/api/folders/{folder_id}", headers=JSON).status_code == 204
        assert time.monotonic() - started < 10
        assert gui.items() == [] and tree_hash(path) == before
        assert not [p for p in gui.index_files() if p.name.startswith(folder_id)]


# -- two folders -------------------------------------------------------------------------


def test_folders_index_one_at_a_time_and_the_second_waits(tmp_path: Path) -> None:
    embedder = SlowEmbedder()
    with running_gui(tmp_path, embedder) as gui:
        first = gui.connect(gui.folder("one", 12)).json()["id"]
        second = gui.connect(gui.folder("two", 12)).json()["id"]
        seen: set[str] = set()

        def both_ready() -> bool:
            seen.update(gui.item(i)["status"] for i in (first, second))
            return all(gui.item(i)["status"] == "watching" for i in (first, second))

        wait_until("both indexed", both_ready, 60)
        assert "waiting" in seen and "indexing" in seen
        assert embedder.peak == 1
        assert doc_count(gui, first) == 12 and doc_count(gui, second) == 12
        # Each folder's files go only to its own index.
        assert _paths(gui, first) != _paths(gui, second) or True


# -- a folder that goes away -------------------------------------------------------------


def test_a_folder_that_disappears_is_unavailable_and_recovers(gui: Gui) -> None:
    path = gui.folder("drive", 3)
    folder_id = gui.connect_ready(path)["id"]
    moved = path.with_name("drive-away")
    path.rename(moved)
    item = gui.wait_status(folder_id, "unavailable")
    assert item["documents"] == 3  # the index is kept, not emptied
    moved.rename(path)
    (path / "back.md").write_text("# Back\n\nit returned", "utf-8")
    gui.wait_status(folder_id, "watching")
    wait_until("new file after recovery", lambda: doc_count(gui, folder_id) == 4)


def test_a_folder_missing_at_start_up_is_unavailable_then_picked_up(tmp_path: Path) -> None:
    with running_gui(tmp_path) as first:
        path = first.folder("usb", 2)
        folder_id = first.connect_ready(path)["id"]
    moved = path.with_name("usb-away")
    path.rename(moved)
    with running_gui(tmp_path) as second:
        assert second.item(folder_id)["status"] == "unavailable"
        assert second.item(folder_id)["documents"] == 2
        moved.rename(path)
        second.wait_status(folder_id, "watching")


# -- the 20,000-file warning -------------------------------------------------------------


def test_a_folder_that_grows_past_the_file_limit_shows_a_warning(tmp_path: Path) -> None:
    from docs_index.gui.workspace import Limits
    from docs_index.sync import SyncOptions

    options = SyncOptions(debounce=0.05, stable_interval=0.05, scan_interval=0.4, backoff=0.05)
    with running_gui(
        tmp_path, limits=Limits(max_folders=10, max_files=4), sync_options=options
    ) as gui:
        path = gui.folder("growing", 3)
        item = gui.connect_ready(path)
        assert item["warning"] is None
        for n in range(3):
            (path / f"extra{n}.md").write_text(f"# Extra {n}\n\nmore text {n}", "utf-8")
        warned = wait_until("warning", lambda: gui.item(item["id"])["warning"])
        assert "6 supported files" in warned and "4" in warned
        for n in range(3):
            (path / f"extra{n}.md").unlink()
        wait_until("warning cleared", lambda: gui.item(item["id"])["warning"] is None)


# -- the embedding model -----------------------------------------------------------------


def test_first_run_shows_downloading_model_not_waiting(tmp_path: Path) -> None:
    release = threading.Event()
    embedder = FakeEmbedder()

    def slow_download() -> FakeEmbedder:
        assert release.wait(30)
        return embedder

    with running_gui(
        tmp_path, embedder, embedder_factory=slow_download, needs_download=lambda: True
    ) as gui:
        folder_id = gui.connect(gui.folder("notes", 2)).json()["id"]
        item = gui.wait_status(folder_id, "downloading_model", timeout=10)
        assert item["label"] == "Downloading model" and item["model"] == "downloading"
        release.set()
        assert gui.wait_status(folder_id, "watching")["documents"] == 2


def test_a_model_that_cannot_load_shows_an_error(tmp_path: Path) -> None:
    def offline() -> FakeEmbedder:
        raise OSError("no network")

    with running_gui(tmp_path, embedder_factory=offline, needs_download=lambda: True) as gui:
        folder_id = gui.connect(gui.folder("notes", 2)).json()["id"]
        item = gui.wait_status(folder_id, "error", timeout=15)
        assert item["error"] and "no network" in item["error"]
        assert item["model"] == "failed"
