"""Units under the GUI: preview limits, the registry's folder operations, the event bus."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import httpx
import pytest

from docs_index.gui import launch as launch_module
from docs_index.gui.events import QUEUE_SIZE, EventBus, stream
from docs_index.gui.paths import PathPolicy, preview
from docs_index.gui.registry import FolderLimitError, Registry
from docs_index.gui.workspace import clean_name
from docs_index.models import SUFFIXES

# -- preview -----------------------------------------------------------------------------


def make_tree(root: Path) -> None:
    (root / "sub" / "deep").mkdir(parents=True)
    (root / ".hidden").mkdir()
    (root / "skipme").mkdir()
    for name, size in {
        "a.md": 10, "b.txt": 20, "sub/c.pdf": 30, "sub/deep/d.docx": 40, "e.xlsx": 50,
        "notes.png": 99, "SOURCES.md": 5, ".hidden/x.md": 5, "skipme/y.md": 5, "LICENSE": 5,
    }.items():  # fmt: skip
        (root / name).write_bytes(b"x" * size)
    (root / ".docsindexignore").write_text("skipme/\n", "utf-8")


def test_preview_counts_what_the_index_will_hold(tmp_path: Path) -> None:
    make_tree(tmp_path)
    result = preview(tmp_path, SUFFIXES)
    assert result.supported_files == 5 and result.total_bytes == 150
    assert result.by_type == {".md": 1, ".txt": 1, ".pdf": 1, ".docx": 1, ".xlsx": 1}
    assert not result.too_many and not result.incomplete and result.oversized == []


def test_preview_lists_files_over_the_size_limit(tmp_path: Path) -> None:
    (tmp_path / "small.md").write_bytes(b"x" * 10)
    (tmp_path / "huge.pdf").write_bytes(b"x" * 100)
    result = preview(tmp_path, SUFFIXES, max_bytes=50)
    assert result.oversized == [("huge.pdf", 100)] and result.total_bytes == 10
    assert result.supported_files == 2


def test_preview_stops_at_the_file_limit_and_the_entry_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(8):
        (tmp_path / f"{n}.md").write_text("x", "utf-8")
    assert preview(tmp_path, SUFFIXES, max_files=5).too_many
    assert not preview(tmp_path, SUFFIXES, max_files=8).too_many
    monkeypatch.setattr("docs_index.gui.paths.PREVIEW_ENTRY_CAP", 3)
    assert preview(tmp_path, SUFFIXES).incomplete


def test_preview_does_not_follow_symlinked_folders(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("x", "utf-8")
    inside = tmp_path / "inside"
    inside.mkdir()
    (inside / "link").symlink_to(outside)
    (inside / "own.md").write_text("x", "utf-8")
    assert preview(inside, SUFFIXES).supported_files == 1


# -- the policy's own small pieces -------------------------------------------------------


def test_tilde_means_the_policys_home_not_the_environments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    policy = PathPolicy(tmp_path / "data", home=tmp_path / "home")
    assert policy.expand("~") == (tmp_path / "home").resolve()
    assert policy.expand("~/Documents") == (tmp_path / "home").resolve() / "Documents"
    assert policy.expand("~other/x") == Path("~other/x")  # only the plain ~ is expanded


def test_clean_name() -> None:
    assert clean_name("  My\x00 notes\n", "x") == "My notes"
    assert clean_name("   ", "Fallback") == "Fallback"
    assert len(clean_name("a" * 200, "x")) == 60


# -- registry folders --------------------------------------------------------------------


def test_registry_folder_operations(tmp_path: Path) -> None:
    registry = Registry.open(tmp_path / "app.db")
    first = registry.add_folder(tmp_path / "a", "A", 2)
    second = registry.add_folder(tmp_path / "b", "B", 2)
    assert [f.name for f in registry.folders()] == ["A", "B"] and first.id != second.id
    assert len(first.id) == 12 and first.cloud_ack_at and not first.paused
    with pytest.raises(FolderLimitError):
        registry.add_folder(tmp_path / "c", "C", 2)
    registry.rename_folder(first.id, "Renamed")
    registry.set_paused(first.id, True)
    stored = registry.folder(first.id)
    assert stored is not None and stored.name == "Renamed" and stored.paused
    registry.remove_folder(first.id)
    assert registry.folder(first.id) is None and [f.id for f in registry.folders()] == [second.id]
    registry.close()


def test_registry_keeps_folders_across_restarts(tmp_path: Path) -> None:
    registry = Registry.open(tmp_path / "app.db")
    record = registry.add_folder(tmp_path / "a", "A", 10)
    registry.close()
    again = Registry.open(tmp_path / "app.db")
    assert again.folders() == [record]
    again.close()


# -- event bus and stream ----------------------------------------------------------------


def test_events_reach_a_subscriber_from_another_thread() -> None:
    async def scenario() -> list[bytes]:
        bus = EventBus()
        disconnected = False

        async def gone() -> bool:
            return disconnected

        chunks: list[bytes] = []
        stream_ = stream(bus, gone, heartbeat=0.2, poll=0.05)
        chunks.append(await anext(stream_))  # hello
        assert bus.subscribers == 1
        threading.Thread(
            target=bus.publish, args=("folder.progress",), kwargs={"id": "a", "done": 1}
        ).start()
        chunks.append(await anext(stream_))
        chunks.append(await anext(stream_))  # nothing published: a ping
        disconnected = True
        await stream_.aclose()
        assert bus.subscribers == 0
        return chunks

    hello, progress, ping = asyncio.run(scenario())
    assert hello.startswith(b"event: hello\n")
    assert progress == b'event: folder.progress\ndata: {"id":"a","done":1}\n\n'
    assert ping == b": ping\n\n"


def test_a_page_that_cannot_keep_up_is_told_to_reload_and_never_blocks_publishing() -> None:
    async def scenario() -> list[str]:
        bus = EventBus()
        subscription = bus.subscribe()
        for n in range(QUEUE_SIZE + 20):
            bus.publish("folder.progress", n=n)
        await asyncio.sleep(0.2)  # let the loop deliver them
        kinds = []
        while not subscription.queue.empty():
            kinds.append(subscription.queue.get_nowait().kind)
        return kinds

    kinds = asyncio.run(scenario())
    assert len(kinds) <= QUEUE_SIZE and "resync" in kinds


def test_publishing_with_no_subscribers_or_a_closed_loop_is_harmless() -> None:
    bus = EventBus()
    bus.publish("x")
    loop = asyncio.new_event_loop()
    subscription = []
    loop.run_until_complete(asyncio.sleep(0))

    async def subscribe() -> None:
        subscription.append(bus.subscribe())

    loop.run_until_complete(subscribe())
    loop.close()
    bus.publish("after the page went away")  # must not raise


# -- the live server: the event stream and a clean shutdown ------------------------------


def test_event_stream_over_a_real_connection_and_shutdown_does_not_hang(tmp_path: Path) -> None:
    launch = launch_module.prepare(0, tmp_path / "data")
    thread = threading.Thread(
        target=launch.server.run, kwargs={"sockets": [launch.sock]}, daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 10
    while not launch.server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    base = f"http://127.0.0.1:{launch.port}"
    with httpx.Client(follow_redirects=False, timeout=10) as browser:
        assert browser.get(f"{base}/api/events").status_code == 401  # needs the session too
        assert browser.get(launch.launch_url).status_code == 303
        with browser.stream("GET", f"{base}/api/events") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["cache-control"] == "no-store"
            assert "default-src 'self'" in response.headers["content-security-policy"]
            first = next(response.iter_lines())
            assert first == "event: hello"
            started = time.monotonic()
            launch.server.should_exit = True  # Ctrl+C with the page still open
            thread.join(15)
            assert not thread.is_alive() and time.monotonic() - started < 10
    launch.sock.close()


def test_the_listener_is_not_reachable_on_other_addresses(tmp_path: Path) -> None:
    import socket

    launch = launch_module.prepare(0, tmp_path / "data")
    launch.sock.listen()  # really accepting connections, on 127.0.0.1 only
    try:
        other = {
            str(info[4][0])
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
            if not str(info[4][0]).startswith("127.")
        }
        for address in other:
            probe = socket.socket()
            probe.settimeout(1)
            assert probe.connect_ex((address, launch.port)) != 0, address
            probe.close()
    finally:
        launch.sock.close()


def test_a_restart_right_after_stopping_can_reuse_the_port(tmp_path: Path) -> None:
    """Closing a server with a connection still open leaves the port in TIME_WAIT."""
    import socket

    first = launch_module.bind_loopback(0)
    first.listen()
    port = first.getsockname()[1]
    client = socket.create_connection(("127.0.0.1", port))
    accepted, _ = first.accept()
    accepted.close()  # the server side closes first, so it is the one left in TIME_WAIT
    client.close()
    first.close()
    second = launch_module.bind_loopback(
        port
    )  # would raise "Address already in use" without SO_REUSEADDR
    second.listen()
    with pytest.raises(OSError):
        launch_module.bind_loopback(port)  # but a live listener still blocks it
    second.close()
