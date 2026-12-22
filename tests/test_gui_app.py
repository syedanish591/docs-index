"""The GUI's page, settings, data folder, registry, launcher and the ``ui`` command."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from docs_index import __version__, cli
from docs_index.gui import launch as launch_module
from docs_index.gui.paths import DataDirError, default_data_dir, ensure_data_dir
from docs_index.gui.registry import SCHEMA_VERSION, Registry, RegistryError
from tests.gui_support import make_client, sign_in


@pytest.fixture(autouse=True)
def keep_root_logging_as_it_was() -> Iterator[None]:
    """``launch.run`` configures process-wide logging; do not leave that for other tests."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def test_page_and_assets_are_served_to_a_signed_in_browser(tmp_path: Path) -> None:
    client = make_client(tmp_path / "d")
    sign_in(client)
    page = client.get("/")
    assert page.status_code == 200 and "Connect a folder" in page.text
    assert client.get("/app.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/styles.css").headers["content-type"].startswith("text/css")
    assert client.get("/api/settings").json()["version"] == __version__
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_lifespan_closes_the_registry(tmp_path: Path) -> None:
    client = make_client(tmp_path / "d")
    with client:
        sign_in(client)
        assert client.get("/api/settings").status_code == 200
    assert (tmp_path / "d" / "app.db").is_file()


def test_default_data_dir_per_platform(tmp_path: Path) -> None:
    mac = default_data_dir(tmp_path, "darwin")
    assert mac == tmp_path / "Library" / "Application Support" / "docs-index"
    assert default_data_dir(tmp_path, "linux") == tmp_path / ".local" / "share" / "docs-index"


def test_ensure_data_dir_tightens_an_existing_folder(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir(mode=0o755)
    ensure_data_dir(root)
    assert root.stat().st_mode & 0o777 == 0o700
    assert (root / "indexes").is_dir() and (root / "models").is_dir()


def test_ensure_data_dir_refuses_a_file_and_someone_elses_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "file").write_text("x")
    with pytest.raises(DataDirError):
        ensure_data_dir(tmp_path / "file")
    monkeypatch.setattr("docs_index.gui.paths.os.getuid", lambda: 4242)
    with pytest.raises(DataDirError, match="another user"):
        ensure_data_dir(tmp_path / "mine")


def test_registry_schema_and_reopen(tmp_path: Path) -> None:
    path = tmp_path / "app.db"
    registry = Registry.open(path)
    assert registry.schema_version == SCHEMA_VERSION
    registry.close()
    Registry.open(path).close()  # idempotent
    names = {
        row[0]
        for row in sqlite3.connect(path).execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert {"folders", "history", "settings"} <= names


def test_registry_cascades_history_and_requires_a_cloud_acknowledgement(tmp_path: Path) -> None:
    registry = Registry.open(tmp_path / "app.db")
    db = registry._db  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO folders (id, name, path, created_at) VALUES ('a', 'A', '/a', 'now')"
        )
    db.execute("INSERT INTO folders VALUES ('a', 'A', '/a', 0, '2026-12-23', '2026-12-23')")
    db.execute(
        "INSERT INTO history (folder_id, question, answer_json, created_at) "
        "VALUES ('a', 'q', '{}', 'n')"
    )
    db.execute(
        "INSERT INTO history (folder_id, question, answer_json, created_at) "
        "VALUES (NULL, 'q', '{}', 'n')"
    )
    db.execute("DELETE FROM folders WHERE id = 'a'")
    assert db.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 1  # all-folders entry stays
    registry.close()


def test_registry_refuses_a_newer_schema(tmp_path: Path) -> None:
    path = tmp_path / "app.db"
    Registry.open(path).close()
    connection = sqlite3.connect(path)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    connection.commit()
    connection.close()
    with pytest.raises(RegistryError, match="newer"):
        Registry.open(path)


def test_launch_serves_a_real_session_on_loopback(tmp_path: Path) -> None:
    launch = launch_module.prepare(0, tmp_path / "data")
    thread = threading.Thread(
        target=launch.server.run, kwargs={"sockets": [launch.sock]}, daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not launch.server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert launch.server.started
        base = f"http://127.0.0.1:{launch.port}"
        with httpx.Client(follow_redirects=False) as browser:
            assert browser.get(f"{base}/").status_code == 401
            entered = browser.get(launch.launch_url)
            assert entered.status_code == 303
            assert browser.get(f"{base}/api/settings").status_code == 200
            assert browser.get(f"{base}/health").text == "ok"
        with httpx.Client(follow_redirects=False) as stranger:
            assert stranger.get(launch.launch_url).status_code == 401  # used
    finally:
        launch.server.should_exit = True
        thread.join(10)
        launch.sock.close()


def test_run_reports_a_busy_port_and_a_bad_data_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    taken = launch_module.bind_loopback(0)
    taken.listen()
    try:
        port = taken.getsockname()[1]
        assert launch_module.run(port, tmp_path / "d", open_browser=False) == 2
        assert "cannot listen" in capsys.readouterr().out
    finally:
        taken.close()
    (tmp_path / "file").write_text("x")
    assert launch_module.run(0, tmp_path / "file", open_browser=False) == 2
    assert "not a folder" in capsys.readouterr().out


def test_run_prints_the_link_and_the_restart_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(launch_module.webbrowser, "open", lambda url: opened.append(url) or True)
    monkeypatch.setattr(
        launch_module.uvicorn.Server,
        "run",
        lambda self, sockets: setattr(self, "started", True) or time.sleep(0.3),
    )
    assert launch_module.run(0, tmp_path / "d", open_browser=True) == 0
    out = capsys.readouterr().out
    assert "/?token=" in out and "run docs-index ui again" in out and "Ctrl+C" in out
    assert opened and opened[0].startswith("http://127.0.0.1:") and "?token=" in opened[0]
    assert launch_module.run(0, tmp_path / "d2", open_browser=False) == 0
    assert len(opened) == 1


def test_ui_command_arguments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int, Path | None, bool]] = []
    monkeypatch.setattr(
        launch_module,
        "run",
        lambda port, data_dir, open_browser: calls.append((port, data_dir, open_browser)) or 0,
    )
    assert cli.main(["ui"]) == 0
    assert cli.main(["ui", "--port", "9000", "--no-browser", "--data-dir", str(tmp_path)]) == 0
    assert calls == [(8790, None, True), (9000, tmp_path, False)]
    for bad in ("0", "65536", "abc", "-1"):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(["ui", "--port", bad])
