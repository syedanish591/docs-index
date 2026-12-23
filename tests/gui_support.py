"""Shared set-up for the GUI tests: an app on a temporary data folder, and a signed-in client."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr

from docs_index.gui.app import UiConfig, create_app
from docs_index.gui.asking import Chains
from docs_index.gui.paths import ensure_data_dir
from docs_index.gui.security import cookie_name
from docs_index.llm import LLMProvider
from docs_index.settings import Settings
from docs_index.sync import SyncOptions
from tests.fake_embedder import FakeEmbedder

PORT = 8790
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "t" * 43
GEMINI_KEY = "AIzaSyABCDEFGH-gemini-sentinel-0123456789"
GROQ_KEY = "gsk_abcdefghijk-groq-sentinel-0123456789"


def make_settings() -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,  # pyright: ignore[reportCallIssue]
        gemini_api_key=SecretStr(GEMINI_KEY),
        groq_api_key=SecretStr(GROQ_KEY),
    )


def make_client(
    data_dir: Path,
    port: int = PORT,
    token: str = TOKEN,
    settings: Settings | None = None,
    **config: Any,
) -> TestClient:
    root = ensure_data_dir(data_dir)
    app = create_app(UiConfig(root, port, token, settings or make_settings(), **config))
    return TestClient(app, base_url=f"http://127.0.0.1:{port}", follow_redirects=False)


def sign_in(client: TestClient, port: int = PORT, token: str = TOKEN) -> str:
    """Do the one token exchange; returns the session cookie value (the client keeps it too)."""
    response = client.get(f"/?token={token}")
    assert response.status_code == 303
    value = client.cookies.get(cookie_name(port))
    assert value
    return value


JSON = {"content-type": "application/json"}  # DELETE has no body but still must say so
FAST = SyncOptions(debounce=0.05, stable_interval=0.05, scan_interval=3600, backoff=0.05)


def wait_until[T](what: str, probe: Callable[[], T | None], timeout: float = 30.0) -> T:
    deadline = time.monotonic() + timeout
    while True:
        value = probe()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for: {what}")
        time.sleep(0.02)


@dataclass
class Gui:
    """A running app on temporary folders: a fake home, a fake embedding model, fast syncing."""

    client: TestClient
    tmp: Path
    home: Path
    data: Path
    embedder: FakeEmbedder

    def folder(self, name: str, files: int | dict[str, str] = 3) -> Path:
        path = self.home / "Documents" / name
        path.mkdir(parents=True, exist_ok=True)
        pages = (
            files
            if isinstance(files, dict)
            else {f"page{n}.md": f"# Page {n}\n\nText {n} " * 5 for n in range(files)}
        )
        for relative, text in pages.items():
            (path / relative).parent.mkdir(parents=True, exist_ok=True)
            (path / relative).write_text(text, "utf-8")
        return path

    def connect(self, path: Path | str, name: str = "", ack: bool = True) -> Any:
        return self.client.post(
            "/api/folders", json={"path": str(path), "name": name, "cloud_ack": ack}
        )

    def items(self) -> list[dict[str, Any]]:
        return self.client.get("/api/folders").json()["folders"]

    def item(self, folder_id: str) -> dict[str, Any]:
        return next(i for i in self.items() if i["id"] == folder_id)

    def wait_status(self, folder_id: str, *wanted: str, timeout: float = 30.0) -> dict[str, Any]:
        def probe() -> dict[str, Any] | None:
            item = self.item(folder_id)
            return item if item["status"] in wanted else None

        return wait_until(f"{folder_id} to be {wanted}", probe, timeout)

    def connect_ready(self, path: Path, name: str = "") -> dict[str, Any]:
        response = self.connect(path, name)
        assert response.status_code == 202, response.text
        return self.wait_status(response.json()["id"], "watching", "ready")

    def index_files(self) -> list[Path]:
        return sorted((self.data / "indexes").iterdir())


@contextmanager
def running_gui(tmp: Path, embedder: FakeEmbedder | None = None, **config: Any) -> Iterator[Gui]:
    embedder = embedder or FakeEmbedder()
    home = tmp / "home"
    home.mkdir(exist_ok=True)
    options: dict[str, Any] = {
        "home": home,
        "system_exempt": (tmp,),
        "sync_options": FAST,
        "embedder_factory": lambda: embedder,
        "needs_download": lambda: False,
        "retry_seconds": 0.1,
    }
    options.update(config)
    client = make_client(tmp / "data", **options)
    with client:
        sign_in(client)
        yield Gui(client, tmp, home, tmp / "data", embedder)


def chains_of(llm: LLMProvider | None, strong: LLMProvider | None = None) -> Callable[..., Chains]:
    """A ``chains_factory`` that hands out a scripted provider (no network, no keys)."""
    return lambda _settings: Chains(llm, strong)
