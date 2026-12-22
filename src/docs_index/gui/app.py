"""The GUI's HTTP app: a static page and a few JSON endpoints, behind the gatekeeper.

Layers, outermost first: request context (id, access line without the query string, so the launch
token never reaches a log) -> gatekeeper -> body size limit (64 KiB) -> FastAPI.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Response
from pydantic import SecretStr
from starlette.types import ASGIApp

from docs_index import __version__
from docs_index.gui.paths import tighten
from docs_index.gui.registry import Registry
from docs_index.gui.security import Gatekeeper, new_token
from docs_index.http_layer import BodySizeLimitMiddleware, RequestContextMiddleware
from docs_index.observability import register_secret
from docs_index.settings import Settings

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
MAX_BODY_BYTES = 64 * 1024
REGISTRY_FILE = "app.db"


@dataclass(frozen=True)
class UiConfig:
    data_dir: Path
    port: int
    token: str = field(default_factory=new_token, repr=False)
    settings: Settings | None = None  # tests pass one; otherwise the environment and .env files


def _settings(config: UiConfig) -> Settings:
    if config.settings is not None:
        return config.settings
    # The repo's .env when run from the repo, and the one in the data folder otherwise.
    return Settings(_env_file=(".env", str(config.data_dir / ".env")))  # pyright: ignore[reportCallIssue]


def _configured(secret: SecretStr | None) -> bool:
    return secret is not None and bool(secret.get_secret_value().strip())


def create_app(config: UiConfig) -> ASGIApp:
    settings = _settings(config)
    for key in (settings.gemini_api_key, settings.groq_api_key):
        if key is not None:
            register_secret(key.get_secret_value())
    registry = Registry.open(config.data_dir / REGISTRY_FILE)
    tighten(config.data_dir)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            registry.close()

    api = FastAPI(
        title="docs-index ui",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    def static(name: str, media_type: str) -> Response:
        return Response((STATIC / name).read_bytes(), media_type=media_type)

    @api.get("/", include_in_schema=False)
    def page() -> Response:  # pyright: ignore[reportUnusedFunction]
        return static("index.html", "text/html; charset=utf-8")

    @api.get("/app.js", include_in_schema=False)
    def script() -> Response:  # pyright: ignore[reportUnusedFunction]
        return static("app.js", "text/javascript; charset=utf-8")

    @api.get("/styles.css", include_in_schema=False)
    def styles() -> Response:  # pyright: ignore[reportUnusedFunction]
        return static("styles.css", "text/css; charset=utf-8")

    @api.get("/api/settings")
    def show_settings() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        """Which keys exist (never their values), the models, the data folder and the version."""
        return {
            "version": __version__,
            "data_dir": str(config.data_dir),
            "keys": {
                "gemini": _configured(settings.gemini_api_key),
                "groq": _configured(settings.groq_api_key),
            },
            "models": {
                "gemini": settings.gemini_model,
                "groq": settings.groq_model,
                "ollama": settings.ollama_model,
            },
        }

    guarded = Gatekeeper(
        BodySizeLimitMiddleware(api, MAX_BODY_BYTES), port=config.port, token=config.token
    )
    return RequestContextMiddleware(guarded)
