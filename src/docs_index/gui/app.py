"""The GUI's HTTP app: a static page and a few JSON endpoints, behind the gatekeeper.

Layers, outermost first: request context (id, access line without the query string, so the launch
token never reaches a log) -> gatekeeper -> body size limit (64 KiB) -> FastAPI.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.types import ASGIApp

from docs_index import __version__
from docs_index.demo.payload import MAX_QUESTION_CHARS
from docs_index.embeddings import Embedder
from docs_index.gui.asking import AskError, AskService, Chains, build_chains
from docs_index.gui.events import EventBus, stream
from docs_index.gui.opener import Opener, OpenRefused
from docs_index.gui.paths import PathPolicy, browse, tighten
from docs_index.gui.registry import HISTORY_CAP, Registry
from docs_index.gui.security import Gatekeeper, new_token
from docs_index.gui.workspace import (
    FolderBusy,
    FolderError,
    FolderNotFound,
    Limits,
    WorkspaceManager,
)
from docs_index.http_layer import BodySizeLimitMiddleware, RequestContextMiddleware
from docs_index.observability import register_secret
from docs_index.service import (
    MAX_LOCATION_CHARS,
    MAX_PATH_CHARS,
    DocsService,
    ToolInputError,
    clean_relative_path,
)
from docs_index.settings import Settings
from docs_index.store import Store
from docs_index.sync import SyncOptions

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
    # Everything below is for tests. None of it is reachable from the command line, the
    # environment or a setting; `docs-index ui` builds a UiConfig with these left at their defaults.
    home: Path | None = None
    system_exempt: tuple[Path, ...] = ()  # folders skipping the "system folder" rule (macOS tmp)
    limits: Limits | None = None
    sync_options: SyncOptions | None = None
    embedder_factory: Callable[[], Embedder] | None = None
    needs_download: Callable[[], bool] | None = None
    retry_seconds: float = 30.0
    chains_factory: Callable[[Settings], Chains] | None = None  # the LLM chain: tests script it
    opener: Opener | None = None  # tests record the command instead of running ``open``


class PathBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: Annotated[str, Field(max_length=4096)]


class ConnectBody(PathBody):
    name: Annotated[str, Field(max_length=200)] = ""
    cloud_ack: bool = False


class ChangeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    paused: bool | None = None


ID_PATTERN = r"^[0-9a-f]{12}$"
FolderId = Annotated[str, PathParam(pattern=ID_PATTERN)]
FolderQuery = Annotated[str, Query(pattern=ID_PATTERN)]


class AskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, Field(max_length=MAX_QUESTION_CHARS * 2)]
    scope: Annotated[str, Field(pattern=r"^(all|[0-9a-f]{12})$")]


class OpenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    folder: Annotated[str, Field(pattern=ID_PATTERN)]
    file: Annotated[str, Field(min_length=1, max_length=MAX_PATH_CHARS)]
    reveal: bool = False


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
    bus = EventBus()
    policy = PathPolicy(config.data_dir, config.home, config.system_exempt)
    manager = WorkspaceManager(
        config.data_dir,
        registry,
        bus,
        policy,
        embedder_factory=config.embedder_factory,
        needs_download=config.needs_download,
        limits=config.limits,
        sync_options=config.sync_options,
        retry_seconds=config.retry_seconds,
    )

    asker = AskService(registry, manager, settings, config.chains_factory or build_chains)
    opener = config.opener or Opener()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        manager.start()
        try:
            yield
        finally:
            manager.stop()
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

    @api.exception_handler(FolderError)
    def refused(_: Request, error: FolderError) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return JSONResponse({"error": "refused", "message": str(error)}, status_code=400)

    @api.exception_handler(FolderNotFound)
    def missing(_: Request, __: FolderNotFound) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return JSONResponse({"error": "not_found", "message": "No such folder."}, status_code=404)

    @api.exception_handler(FolderBusy)
    def busy(_: Request, error: FolderBusy) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return JSONResponse({"error": "busy", "message": str(error)}, status_code=409)

    @api.exception_handler(AskError)
    def not_asked(_: Request, error: AskError) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        return JSONResponse(
            {"error": error.code, "message": error.message}, status_code=error.status
        )

    @api.get("/api/folders")
    def list_folders() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        limits = config.limits or Limits()
        return {
            "folders": manager.items(),
            "limits": {"folders": limits.max_folders, "files": limits.max_files},
        }

    @api.get("/api/browse")
    def browse_folders(path: Annotated[str, Field(max_length=4096)] = "") -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        try:
            return JSONResponse(browse(policy, path or None, manager.connected()))
        except ValueError as error:
            return JSONResponse({"error": "refused", "message": str(error)}, status_code=400)

    @api.post("/api/folders/check")
    def check_folder(body: PathBody) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return manager.check(body.path)

    @api.post("/api/folders", status_code=202)
    def connect_folder(body: ConnectBody) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return manager.add(body.path, body.name, body.cloud_ack)

    @api.patch("/api/folders/{folder_id}")
    def change_folder(folder_id: FolderId, body: ChangeBody) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        manager.item(folder_id)  # 404 before anything changes
        if body.name is None and body.paused is None:
            raise FolderError("Nothing to change: send a name or paused.")
        result = manager.item(folder_id)
        if body.name is not None:
            result = manager.rename(folder_id, body.name)
        if body.paused is True:
            result = manager.pause(folder_id)
        elif body.paused is False:
            result = manager.resume(folder_id)
        return result

    @api.delete("/api/folders/{folder_id}", status_code=204)
    def remove_folder(folder_id: FolderId) -> Response:  # pyright: ignore[reportUnusedFunction]
        manager.remove(folder_id)
        return Response(status_code=204)

    @api.post("/api/folders/{folder_id}/reindex", status_code=202)
    def reindex_folder(folder_id: FolderId) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return manager.reindex(folder_id)

    @api.get("/api/folders/{folder_id}/failed")
    def failed_files(folder_id: FolderId) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return {"failed": manager.failed(folder_id)}

    @api.post("/api/ask")
    def ask(body: AskBody) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        if body.scope == "all":
            raise AskError(400, "scope", "Asking all folders at once is not available yet.")
        return JSONResponse(asker.ask(body.scope, body.question))

    def folder_root(folder_id: str) -> Path:
        record = registry.folder(folder_id)
        if record is None:
            raise FolderNotFound(folder_id)
        return record.path

    @api.get("/api/source")
    def source(  # pyright: ignore[reportUnusedFunction]
        folder: FolderQuery,
        file: Annotated[str, Query(min_length=1, max_length=MAX_PATH_CHARS)],
        location: Annotated[str, Query(max_length=MAX_LOCATION_CHARS)],
    ) -> JSONResponse:
        """The cited page or section, for the highlighted preview. Indexed files only."""
        service = DocsService(
            manager.index_path(folder),
            lambda: manager.shared_embedder,
            root=folder_root(folder),
        )
        try:
            page = service.read_page(file, location)
        except ToolInputError as error:
            return JSONResponse({"error": "refused", "message": str(error)}, status_code=400)
        return JSONResponse(
            {
                "file": page.file,
                "location": page.location,
                "text": page.text,
                "stale": page.stale,
                "truncated": page.truncated,
            }
        )

    @api.post("/api/open")
    def open_file(body: OpenBody) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        root = folder_root(body.folder)
        try:
            name = clean_relative_path(body.file)
            store = Store.open_readonly(manager.index_path(body.folder))
        except (ToolInputError, FileNotFoundError):
            return JSONResponse(
                {"error": "refused", "message": "That file is not in this folder's index."},
                status_code=400,
            )
        try:
            indexed = name in store.documents()
        finally:
            store.close()
        if not indexed:
            return JSONResponse(
                {"error": "refused", "message": "That file is not in this folder's index."},
                status_code=400,
            )
        try:
            opener.open(root, name, body.reveal)
        except OpenRefused as error:
            return JSONResponse({"error": "refused", "message": str(error)}, status_code=400)
        return JSONResponse({"ok": True})

    @api.get("/api/history")
    def history(  # pyright: ignore[reportUnusedFunction]
        folder: FolderQuery, limit: Annotated[int, Query(ge=1, le=HISTORY_CAP)] = 50
    ) -> dict[str, object]:
        folder_root(folder)
        return {"entries": [e.as_dict() for e in registry.history(folder, limit)]}

    @api.delete("/api/history/{entry_id}", status_code=204)
    def delete_history_entry(entry_id: Annotated[int, PathParam(ge=1)]) -> Response:  # pyright: ignore[reportUnusedFunction]
        if not registry.delete_history(entry_id):
            raise FolderNotFound(str(entry_id))
        return Response(status_code=204)

    @api.delete("/api/history", status_code=204)
    def clear_history(folder: FolderQuery) -> Response:  # pyright: ignore[reportUnusedFunction]
        folder_root(folder)
        registry.clear_history(folder)
        return Response(status_code=204)

    @api.get("/api/events")
    async def events(request: Request) -> StreamingResponse:  # pyright: ignore[reportUnusedFunction]
        return StreamingResponse(
            stream(bus, request.is_disconnected),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no"},
        )

    guarded = Gatekeeper(
        BodySizeLimitMiddleware(api, MAX_BODY_BYTES), port=config.port, token=config.token
    )
    return RequestContextMiddleware(guarded)
