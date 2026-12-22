"""One workspace per connected folder, and the manager that owns them (ADR 0013).

A workspace is a ``Syncer`` (watch, scan, index) writing one SQLite index at
``indexes/<id>.db``, with its own embedding cache at ``indexes/<id>.cache.db`` that only that
folder's worker thread opens. Every folder shares one embedding model (``SharedEmbedder``) and one
work lock, so only one folder indexes at a time while the others show "waiting"; searching is never
blocked by it. The manager turns what the syncers report into the status the page shows and into
events for ``/api/events``.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from docs_index.chunker import DEFAULT_CONFIG
from docs_index.embeddings import (
    DEFAULT_MODEL,
    CachedEmbedder,
    Embedder,
    FastEmbedder,
    SharedEmbedder,
)
from docs_index.gui.events import EventBus
from docs_index.gui.paths import (
    MAX_FILES,
    MAX_FOLDERS,
    MAX_NAME_CHARS,
    ConnectedFolder,
    PathPolicy,
    create_private_file,
    preview,
)
from docs_index.gui.registry import FolderLimitError, FolderRecord, Registry
from docs_index.indexer import IndexReport
from docs_index.models import SUFFIXES, Status
from docs_index.store import Store
from docs_index.sync import Syncer, SyncOptions

log = logging.getLogger(__name__)

INDEX_SUFFIXES = ("", "-wal", "-shm", "-journal")
# Passages embedded at once by the app. The CLI uses 32; with long passages that makes the model's
# working memory reach 1.6 GB (measured), so the app embeds 8 at a time (docs/measurements-m11.md).
GUI_BATCH_SIZE = 8
PROGRESS_INTERVAL = 0.2  # seconds between progress events for one folder
LABELS = {
    "paused": "Paused",
    "unavailable": "Unavailable",
    "downloading_model": "Downloading model",
    "starting": "Starting",
    "waiting": "Waiting",
    "ready": "Ready",
    "watching": "Watching",
    "error": "Error",
}


class FolderError(Exception):
    """A request refused for a reason the person can act on; the message is shown as it is."""


class FolderNotFound(Exception):
    pass


class FolderBusy(Exception):
    """The folder's worker is still finishing a file; try again in a moment."""


@dataclass(frozen=True)
class Limits:
    max_folders: int = MAX_FOLDERS
    max_files: int = MAX_FILES


@dataclass
class _Runtime:
    record: FolderRecord
    syncer: Syncer | None = None
    token: object | None = None  # identifies the current syncer; events from older ones are ignored
    phase: str = "idle"  # idle, waiting or working
    progress: tuple[int, int] | None = None
    unavailable: bool = False
    rebuilding: bool = False
    scanned: bool = False  # a full scan finished since this syncer started
    error: str | None = None
    warning: str | None = None
    documents: int = 0
    chunks: int = 0
    failed: int = 0
    last_sync: str | None = None
    last_progress_event: float = 0.0
    control: threading.Lock = field(default_factory=threading.Lock)  # start, stop, remove
    state: threading.Lock = field(default_factory=threading.Lock)  # the fields above


def clean_name(raw: str, fallback: str) -> str:
    name = "".join(ch for ch in raw if ch.isprintable()).strip()[:MAX_NAME_CHARS]
    return name or fallback


class WorkspaceManager:
    def __init__(
        self,
        data_dir: Path,
        registry: Registry,
        bus: EventBus,
        policy: PathPolicy,
        *,
        embedder_factory: Callable[[], Embedder] | None = None,
        needs_download: Callable[[], bool] | None = None,
        model_name: str = DEFAULT_MODEL,
        limits: Limits | None = None,
        sync_options: SyncOptions | None = None,
        retry_seconds: float = 30.0,
        stop_timeout: float = 30.0,
    ) -> None:
        self._data_dir = data_dir
        self._registry = registry
        self._bus = bus
        self._policy = policy
        self._limits = limits or Limits()
        self._options = sync_options or SyncOptions()
        self._retry = retry_seconds
        self._stop_timeout = stop_timeout
        self._model_dir = data_dir / "models"
        self._make_embedder = embedder_factory or (
            lambda: FastEmbedder(model_name, self._model_dir, batch_size=GUI_BATCH_SIZE)
        )
        self._needs_download = needs_download or self._no_model_files
        self._shared = SharedEmbedder(model_name, self._load_model)
        self._work_lock = threading.Lock()
        self._lock = threading.RLock()
        self._runtimes: dict[str, _Runtime] = {}
        self._model_state = "idle"  # idle, downloading, loading, ready or failed
        self._model_error: str | None = None
        self._model_thread: threading.Thread | None = None
        self._halt = threading.Event()
        self._watcher: threading.Thread | None = None

    # -- lifecycle -------------------------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            for record in self._registry.folders():
                runtime = _Runtime(record)
                self._runtimes[record.id] = runtime
                self._refresh_counts(runtime)
        for runtime in self._all():
            if not runtime.record.paused:
                self._start_syncer(runtime)
        self._watcher = threading.Thread(
            target=self._watch_roots, name="docs-index-roots", daemon=True
        )
        self._watcher.start()

    def stop(self) -> None:
        self._halt.set()
        for runtime in self._all():
            with runtime.control:
                self._silence_and_stop(runtime, raise_if_busy=False)
        if self._watcher is not None:
            self._watcher.join(5)

    @property
    def shared_embedder(self) -> SharedEmbedder:
        return self._shared

    # -- what the page shows ---------------------------------------------------------------

    def items(self) -> list[dict[str, object]]:
        return [self._item(runtime) for runtime in self._all()]

    def item(self, folder_id: str) -> dict[str, object]:
        return self._item(self._get(folder_id))

    def connected(self) -> list[ConnectedFolder]:
        return [ConnectedFolder(r.record.id, r.record.name, r.record.path) for r in self._all()]

    def failed(self, folder_id: str) -> list[dict[str, str]]:
        runtime = self._get(folder_id)
        try:
            store = Store.open_readonly(self.index_path(runtime.record.id))
        except (FileNotFoundError, Exception):  # no index yet (or still being created)
            return []
        try:
            return [
                {"path": path, "reason": document.error or "could not be read"}
                for path, document in sorted(store.documents().items())
                if document.status is Status.FAILED
            ]
        finally:
            store.close()

    def check(self, raw: str) -> dict[str, object]:
        """What connecting ``raw`` would do, without changing anything."""
        verdict = self._policy.check(raw, self.connected())
        if not verdict.ok:
            return {"ok": False, "reason": verdict.reason, "path": str(verdict.path)}
        found = preview(verdict.path, SUFFIXES, self._limits.max_files)
        reason = None
        if found.too_many:
            reason = (
                f"this folder has more than {self._limits.max_files:,} supported files; "
                "pick a smaller folder"
            )
        elif found.incomplete:
            reason = "this folder has too many files to scan; pick a smaller folder"
        elif len(self._all()) >= self._limits.max_folders:
            reason = f"at most {self._limits.max_folders} folders can be connected"
        return {
            "ok": reason is None,
            "reason": reason,
            "path": str(verdict.path),
            "name": clean_name(verdict.path.name, "Folder"),
            "supported_files": found.supported_files,
            "total_bytes": found.total_bytes,
            "by_type": found.by_type,
            "oversized": [{"path": p, "bytes": size} for p, size in found.oversized],
        }

    # -- changes ---------------------------------------------------------------------------

    def add(self, raw_path: str, name: str, cloud_ack: bool) -> dict[str, object]:
        if not cloud_ack:
            raise FolderError("Confirm the cloud notice to connect this folder.")
        with self._lock:  # one add at a time, so the overlap and count checks cannot race
            result = self.check(raw_path)
            if not result["ok"]:
                raise FolderError(str(result["reason"]))
            path = Path(str(result["path"]))
            try:
                record = self._registry.add_folder(
                    path, clean_name(name, str(result["name"])), self._limits.max_folders
                )
            except FolderLimitError as error:
                raise FolderError(str(error)) from None
            runtime = _Runtime(record)
            self._runtimes[record.id] = runtime
        self._start_syncer(runtime)
        self._bus.publish("folders.changed")
        return self._item(runtime)

    def rename(self, folder_id: str, name: str) -> dict[str, object]:
        runtime = self._get(folder_id)
        clean = clean_name(name, runtime.record.name)
        self._registry.rename_folder(folder_id, clean)
        with runtime.state:
            runtime.record = dataclasses.replace(runtime.record, name=clean)
        self._bus.publish("folders.changed")
        return self._item(runtime)

    def pause(self, folder_id: str) -> dict[str, object]:
        runtime = self._get(folder_id)
        with runtime.control:
            self._registry.set_paused(folder_id, True)
            with runtime.state:
                runtime.record = dataclasses.replace(runtime.record, paused=True)
            self._silence_and_stop(runtime)
            with runtime.state:
                runtime.phase, runtime.progress = "idle", None
        self._publish_status(runtime)
        return self._item(runtime)

    def resume(self, folder_id: str) -> dict[str, object]:
        runtime = self._get(folder_id)
        with runtime.control:
            self._registry.set_paused(folder_id, False)
            with runtime.state:
                runtime.record = dataclasses.replace(runtime.record, paused=False)
        self._start_syncer(runtime)
        return self._item(runtime)

    def reindex(self, folder_id: str) -> dict[str, object]:
        """Delete this folder's index and build it again (its embedding cache is kept)."""
        runtime = self._get(folder_id)
        with runtime.control:
            self._silence_and_stop(runtime)
            self._delete_index(runtime.record.id)
            with runtime.state:
                runtime.documents = runtime.chunks = runtime.failed = 0
                runtime.rebuilding, runtime.error = True, None
        if not runtime.record.paused:
            self._start_syncer(runtime)
        self._publish_status(runtime)
        return self._item(runtime)

    def remove(self, folder_id: str) -> None:
        """Stop the worker, delete the index, cache and history. Your files stay."""
        runtime = self._get(folder_id)
        with runtime.control:
            self._silence_and_stop(runtime)
            self._delete_index(folder_id)
            self._delete_files(self._cache_path(folder_id))
            self._registry.remove_folder(folder_id)
            with self._lock:
                self._runtimes.pop(folder_id, None)
        self._bus.publish("folders.changed")

    # -- paths -----------------------------------------------------------------------------

    def index_path(self, folder_id: str) -> Path:
        return self._data_dir / "indexes" / f"{folder_id}.db"

    def _cache_path(self, folder_id: str) -> Path:
        return self._data_dir / "indexes" / f"{folder_id}.cache.db"

    @staticmethod
    def _delete_files(path: Path) -> None:
        for suffix in INDEX_SUFFIXES:
            Path(f"{path}{suffix}").unlink(missing_ok=True)

    def _delete_index(self, folder_id: str) -> None:
        self._delete_files(self.index_path(folder_id))

    # -- workers ---------------------------------------------------------------------------

    def _all(self) -> list[_Runtime]:
        with self._lock:
            return list(self._runtimes.values())

    def _get(self, folder_id: str) -> _Runtime:
        with self._lock:
            runtime = self._runtimes.get(folder_id)
        if runtime is None:
            raise FolderNotFound(folder_id)
        return runtime

    def _start_syncer(self, runtime: _Runtime) -> None:
        with runtime.control:
            if runtime.syncer is not None and runtime.syncer.alive():
                return
            record = runtime.record
            if not record.path.is_dir():
                with runtime.state:
                    runtime.unavailable = True
                self._publish_status(runtime)
                return
            db, cache = self.index_path(record.id), self._cache_path(record.id)
            create_private_file(db)
            create_private_file(cache)
            token = object()
            syncer = Syncer(
                record.path, db, DEFAULT_CONFIG,
                lambda: CachedEmbedder(self._shared, cache),
                self._options,
                work_lock=self._work_lock,
                on_event=lambda kind, data: self._on_event(runtime, token, kind, data),
            )  # fmt: skip
            with runtime.state:
                runtime.token, runtime.syncer = token, syncer
                runtime.unavailable, runtime.scanned = False, False
                runtime.phase, runtime.progress, runtime.error = "idle", None, None
            try:
                syncer.start()
            except Exception as error:  # e.g. the file watcher could not be set up
                log.exception("could not start syncing %s", record.id)
                with runtime.state:
                    runtime.syncer, runtime.token = None, None
                    runtime.error = f"could not start watching this folder: {error}"
            self._ensure_model()
        self._publish_status(runtime)

    def _silence_and_stop(self, runtime: _Runtime, raise_if_busy: bool = True) -> None:
        """Ignore the worker's events, stop it and wait for it. Caller holds ``runtime.control``."""
        with runtime.state:
            syncer, runtime.token = runtime.syncer, None
        if syncer is None:
            return
        syncer.stop(timeout=self._stop_timeout)
        if syncer.alive():
            if raise_if_busy:
                raise FolderBusy("The folder is finishing a file. Try again in a moment.")
            return
        with runtime.state:
            runtime.syncer = None

    def _watch_roots(self) -> None:
        """Notice a folder that disappears or comes back (an unplugged drive, a renamed folder)."""
        while not self._halt.wait(self._retry):
            for runtime in self._all():
                try:
                    self._check_root(runtime)
                except Exception:
                    log.exception("checking %s failed", runtime.record.id)

    def _check_root(self, runtime: _Runtime) -> None:
        if runtime.record.paused or self._halt.is_set():
            return
        present = runtime.record.path.is_dir()
        if not present and not runtime.unavailable:
            with runtime.state:
                runtime.unavailable = True
            self._publish_status(runtime)
        elif present and runtime.unavailable:
            with runtime.control:  # a new worker re-creates the file watcher on the new folder
                self._silence_and_stop(runtime, raise_if_busy=False)
            self._start_syncer(runtime)

    # -- the embedding model ---------------------------------------------------------------

    def _no_model_files(self) -> bool:
        return not any(self._model_dir.rglob("*.onnx"))

    def _load_model(self) -> Embedder:
        self._set_model("downloading" if self._needs_download() else "loading")
        try:
            model = self._make_embedder()
        except Exception as error:
            self._set_model("failed", f"{type(error).__name__}: {error}")
            raise
        self._set_model("ready")
        return model

    def _set_model(self, state: str, error: str | None = None) -> None:
        self._model_state, self._model_error = state, error
        for runtime in self._all():
            self._publish_status(runtime)

    def _ensure_model(self) -> None:
        """Start loading the model in the background, so its status shows before the first file."""
        with self._lock:
            if self._shared.loaded or (self._model_thread and self._model_thread.is_alive()):
                return

            def load() -> None:
                try:
                    self._shared.load()
                except Exception:
                    log.exception("the embedding model could not be loaded")

            self._model_thread = threading.Thread(target=load, name="docs-index-model", daemon=True)
            self._model_thread.start()

    # -- events from the workers -----------------------------------------------------------

    def _on_event(self, runtime: _Runtime, token: object, kind: str, data: dict[str, Any]) -> None:
        with runtime.state:
            if runtime.token is not token:
                return
            publish_progress = False
            match kind:
                case "waiting":
                    runtime.phase = "waiting"
                case "working":
                    runtime.phase = "working"
                case "progress":
                    runtime.phase, runtime.progress = "working", (data["done"], data["total"])
                    now = time.monotonic()
                    if now - runtime.last_progress_event >= PROGRESS_INTERVAL or (
                        data["done"] >= data["total"]
                    ):
                        runtime.last_progress_event = now
                        publish_progress = True
                case "unavailable":
                    runtime.phase, runtime.progress, runtime.unavailable = "idle", None, True
                case "error":
                    runtime.error = str(data["message"])
                case "report":
                    self._on_report(runtime, data["report"], bool(data["full"]))
                case _:
                    pass
        if kind == "progress":
            if publish_progress:
                done, total = data["done"], data["total"]
                self._bus.publish(
                    "folder.progress", id=runtime.record.id, done=done, total=total,
                    percent=_percent(done, total),
                )  # fmt: skip
            return
        if kind == "error":
            self._bus.publish("folder.error", id=runtime.record.id, message=str(data["message"]))
        if kind == "report" and data["report"].changed:
            self._bus.publish("sync.change", id=runtime.record.id)
        self._publish_status(runtime)

    def _on_report(self, runtime: _Runtime, report: IndexReport, full: bool) -> None:
        """Called with ``runtime.state`` held."""
        runtime.phase, runtime.progress, runtime.unavailable = "idle", None, False
        if report.cancelled:
            return
        runtime.error = None
        runtime.rebuilding = False
        if full:
            runtime.scanned = True
            runtime.last_sync = datetime.now(UTC).isoformat(timespec="seconds")
            runtime.warning = (
                f"This folder now has {report.total:,} supported files, over the "
                f"{self._limits.max_files:,} limit for new folders. It still works, but indexing "
                "and memory use grow with it; consider connecting smaller folders."
                if report.total > self._limits.max_files
                else None
            )
        self._refresh_counts(runtime)

    def _refresh_counts(self, runtime: _Runtime) -> None:
        try:
            store = Store.open_readonly(self.index_path(runtime.record.id))
        except Exception:  # not created yet, or being rebuilt
            return
        try:
            counts = store.status_counts()
            runtime.documents = counts[Status.READY.value]
            runtime.failed = counts[Status.FAILED.value]
            runtime.chunks = sum(store.chunk_counts().values())
        finally:
            store.close()

    # -- status ----------------------------------------------------------------------------

    def _status(self, runtime: _Runtime) -> tuple[str, str]:
        """(machine status, label shown next to the dot)."""
        syncer = runtime.syncer
        scanned = runtime.scanned or (runtime.documents > 0 and runtime.phase == "idle")
        if runtime.record.paused:
            return "paused", LABELS["paused"]
        if runtime.unavailable:
            return "unavailable", LABELS["unavailable"]
        if runtime.error and (syncer is None or not syncer.alive()):
            return "error", LABELS["error"]
        if self._model_state == "failed" and not scanned:
            return "error", LABELS["error"]
        if self._model_state == "downloading":
            return "downloading_model", LABELS["downloading_model"]
        if self._model_state == "loading" and not scanned:
            return "starting", LABELS["starting"]
        if runtime.phase == "waiting":
            return "waiting", LABELS["waiting"]
        if runtime.phase == "working":
            if runtime.progress is None:
                return "indexing", "Indexing"
            return "indexing", f"Indexing {_percent(*runtime.progress)}%"
        if runtime.error:
            return "error", LABELS["error"]
        if syncer is None or not runtime.scanned:
            return "starting", LABELS["starting"]
        mode = syncer.status().mode
        return ("watching", LABELS["watching"]) if mode == "native" else ("ready", LABELS["ready"])

    def _item(self, runtime: _Runtime) -> dict[str, object]:
        with runtime.state:
            status, label = self._status(runtime)
            syncer = runtime.syncer
            snapshot = syncer.status() if syncer is not None else None
            record = runtime.record
            error = runtime.error
            if self._model_state == "failed" and status == "error" and error is None:
                error = f"The embedding model could not be loaded: {self._model_error}"
            progress = None
            if runtime.progress is not None:
                done, total = runtime.progress
                progress = {"done": done, "total": total, "percent": _percent(done, total)}
            return {
                "id": record.id,
                "name": record.name,
                "path": str(record.path),
                "paused": record.paused,
                "status": status,
                "label": label,
                "progress": progress,
                "documents": runtime.documents,
                "chunks": runtime.chunks,
                "failed": runtime.failed,
                "queue_length": snapshot.queue_length if snapshot else 0,
                "watcher": snapshot.mode if snapshot else "off",
                "last_sync": runtime.last_sync,
                "error": error,
                "warning": runtime.warning,
                "rebuilding": runtime.rebuilding,
                "model": self._model_state,
                "cloud_ack_at": record.cloud_ack_at,
                "created_at": record.created_at,
            }

    def _publish_status(self, runtime: _Runtime) -> None:
        self._bus.publish("folder.status", **self._item(runtime))


def _percent(done: int, total: int) -> int:
    return min(100, int(done * 100 / total)) if total else 0
