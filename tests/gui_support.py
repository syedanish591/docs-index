"""Shared set-up for the GUI tests: an app on a temporary data folder, and a signed-in client."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import SecretStr

from docs_index.gui.app import UiConfig, create_app
from docs_index.gui.paths import ensure_data_dir
from docs_index.gui.security import cookie_name
from docs_index.settings import Settings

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


def make_client(data_dir: Path, port: int = PORT, token: str = TOKEN) -> TestClient:
    root = ensure_data_dir(data_dir)
    app = create_app(UiConfig(root, port, token, make_settings()))
    return TestClient(app, base_url=f"http://127.0.0.1:{port}", follow_redirects=False)


def sign_in(client: TestClient, port: int = PORT, token: str = TOKEN) -> str:
    """Do the one token exchange; returns the session cookie value (the client keeps it too)."""
    response = client.get(f"/?token={token}")
    assert response.status_code == 303
    value = client.cookies.get(cookie_name(port))
    assert value
    return value
