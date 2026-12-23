"""Keep an index in step with its folder while the program runs.

``Syncer`` owns one background thread and, in native mode, a watchdog observer. File events are
only *noted* (a path and a due time); the worker thread does everything else, so a burst of events
costs nothing and the observer thread never touches SQLite. The worker:

* waits ``debounce`` seconds after the last event *anywhere* (the burst is quiet), so the two halves
  of a rename, or all the files of a moved folder, land in one batch; then waits until the files'
  size and mtime stop changing (a copy or download in progress), then indexes the batch with
  ``index_folder(only=...)``, which detects renames and re-embeds only changed chunks;
* retries a batch that raised (a locked database, a vanished file) with exponential backoff, and
  retries a file that failed to parse a few times, in case it was caught half-written;
* runs a full reconciliation scan at start and then every ``scan_interval`` seconds, which finds
  anything an event missed; ``poll`` mode has no observer and relies on short-interval scans, for
  network and cloud-synced folders where events do not arrive.

Nothing the worker does can stop it: every failure is logged and recorded in ``status()``.
Design reasons: ADR 0008.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from docs_index.chunker import DEFAULT_CONFIG, ChunkConfig
from docs_index.embeddings import Embedder
from docs_index.indexer import IGNORE_FILE, INCLUDES_DIR, IndexReport, index_folder
from docs_index.models import SUFFIXES
from docs_index.store import Store

log = logging.getLogger(__name__)

TEMP_SUFFIXES = (".swp", ".swx", ".tmp", ".temp", ".part", ".partial", ".crdownload", ".download")
TEMP_NAMES = frozenset({".ds_store", "4913", "thumbs.db", "desktop.ini"})


def is_temp_name(name: str) -> bool:
    """Editor, OS and download scratch files that must never be indexed or even looked at."""
    lower = name.lower()
    return (
        lower.startswith(("~$", ".#", ".~lock"))
        or lower.endswith(("~", *TEMP_SUFFIXES))
        or lower in TEMP_NAMES
    )


@dataclass(frozen=True, slots=True)
class SyncOptions:
    debounce: float = 1.0  # quiet time after the last event for a path
    stable_interval: float = 0.5  # how long size and mtime must stay put
    stable_timeout: float = 60.0  # stop waiting for a file that never settles
    scan_interval: float = 600.0  # full reconciliation scan
    poll: bool = False  # no watchdog: rely on scans every ``scan_interval``
    max_attempts: int = 5  # for a batch that raised
    max_batch_wait: float = 10.0  # a never-ending burst is cut after this long
    parse_retries: int = 3  # for a file that failed to parse (maybe half-written)
    backoff: float = 1.0  # first retry delay; doubles each time, capped at 60 s


@dataclass(frozen=True, slots=True)
class SyncSnapshot:
    watching: bool
    mode: str  # "native", "poll" or "off"
    queue_length: int
    initial_scan_done: bool
    last_scan_at: str | None
    scan_interval_seconds: float
    last_error: str | None


@dataclass(slots=True)
class _Item:
    due: float
    first_seen: float
    signature: tuple[int, int] | None = None
    attempts: int = 0
    fresh: bool = True  # False for a scheduled retry, whose due time is its own backoff


@dataclass
class _Counters:
    scans: int = 0
    batches: int = 0
    last_scan_at: str | None = None
    last_error: str | None = None
    initial_scan_done: bool = False
    reports: list[IndexReport] = field(default_factory=lambda: [])


class Syncer:
    def __init__(
        self,
        root: Path,
        db_path: Path,
        config: ChunkConfig = DEFAULT_CONFIG,
        embedder_factory: Callable[[], Embedder] | None = None,
        options: SyncOptions = SyncOptions(),
        clock: Callable[[], float] = time.monotonic,
        work_lock: threading.Lock | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        """``work_lock``: held while indexing, so several syncers (one per folder) take turns.
        ``on_event(kind, data)``: "waiting", "working", "progress", "report", "unavailable" and
        "error"; called from the worker thread, must be quick and must not raise."""
        self._work_lock = work_lock
        self._on_event = on_event
        self._root = root.resolve()
        self._db_path = db_path
        self._config = config
        self._embedder_factory = embedder_factory
        self._options = options
        self._clock = clock
        self._cond = threading.Condition()
        self._pending: dict[str, _Item] = {}
        self._failed_parse: dict[str, int] = {}
        self._inflight = 0
        self._full_requested = False
        self._next_scan = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._observer: Any = None
        self._counters = _Counters()

    # -- lifecycle -------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("already started")
        self._thread = threading.Thread(target=self._run, name="docs-index-sync", daemon=True)
        self._thread.start()
        if not self._options.poll:
            self._observer = Observer()
            self._observer.schedule(_Handler(self), str(self._root), recursive=True)
            self._observer.start()

    def stop(self, timeout: float = 15.0) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout)
        if self._thread is not None:
            self._thread.join(timeout)

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """True once the first scan is done and nothing is queued or running."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.idle():
                return True
            time.sleep(0.01)
        return False

    def idle(self) -> bool:
        with self._cond:
            return self._counters.initial_scan_done and not self._pending and self._inflight == 0

    def status(self) -> SyncSnapshot:
        with self._cond:
            alive = self._thread is not None and self._thread.is_alive()
            mode = ("poll" if self._options.poll else "native") if alive else "off"
            return SyncSnapshot(
                watching=alive,
                mode=mode,
                queue_length=len(self._pending) + self._inflight,
                initial_scan_done=self._counters.initial_scan_done,
                last_scan_at=self._counters.last_scan_at,
                scan_interval_seconds=self._options.scan_interval,
                last_error=self._counters.last_error,
            )

    @property
    def reports(self) -> list[IndexReport]:
        """Every report so far, oldest first (kept for tests and diagnostics)."""
        with self._cond:
            return list(self._counters.reports)

    # -- events ----------------------------------------------------------------------------

    def request_scan(self) -> None:
        with self._cond:
            self._full_requested = True
            self._cond.notify_all()

    def submit(self, raw_path: str) -> None:
        """Note that something happened at ``raw_path``; cheap, safe from any thread."""
        try:
            relative = Path(raw_path).resolve().relative_to(self._root).as_posix()
        except (ValueError, OSError):
            return  # outside the folder
        if relative == ".":
            return
        parts = PurePosixPath(relative).parts
        if parts == (IGNORE_FILE,) or parts[0] == INCLUDES_DIR:
            self.request_scan()  # these change how *other* files are indexed
            return
        if any(is_temp_name(part) for part in parts):
            return
        suffix = PurePosixPath(relative).suffix.lower()
        if suffix and suffix not in SUFFIXES and not Path(self._root, relative).is_dir():
            return
        now = self._clock()
        with self._cond:
            earlier = self._pending.get(relative)
            self._pending[relative] = _Item(
                now + self._options.debounce, earlier.first_seen if earlier else now
            )
            # The debounce is a quiet period for the whole burst, not per path: events that belong
            # together (a rename's two paths, a moved folder) must be indexed in one batch.
            for item in self._pending.values():
                if item.fresh and now - item.first_seen < self._options.max_batch_wait:
                    item.due = max(item.due, now + self._options.debounce)
            self._cond.notify_all()

    # -- the worker ------------------------------------------------------------------------

    def _run(self) -> None:
        store: Store | None = None
        embedder: Embedder | None = None
        try:
            store = Store.open(self._db_path)
            embedder = self._embedder_factory() if self._embedder_factory else None
            self._scan(store, embedder)
            while not self._stop.is_set():
                try:
                    self._tick(store, embedder)
                except Exception as error:  # nothing may stop the watcher
                    self._record_error(f"{type(error).__name__}: {error}")
                    log.exception("sync step failed")
                    self._stop.wait(1.0)
        except Exception as error:
            self._record_error(f"sync could not start: {type(error).__name__}: {error}")
            log.exception("sync stopped")
        finally:
            if store is not None:
                store.close()
            close = getattr(embedder, "close", None)
            if callable(close):
                close()

    def _tick(self, store: Store, embedder: Embedder | None) -> None:
        with self._cond:
            now = self._clock()
            due = [path for path, item in self._pending.items() if item.due <= now]
            scan_due = self._full_requested or now >= self._next_scan
            if not due and not scan_due:
                soonest = min([self._next_scan, *(i.due for i in self._pending.values())])
                self._cond.wait(max(0.005, min(soonest - now, 1.0)))
                return
        if scan_due:
            self._scan(store, embedder)
        if due:
            self._process(store, embedder, due)

    def _scan(self, store: Store, embedder: Embedder | None) -> None:
        with self._cond:
            self._full_requested = False
            self._inflight += 1
        try:
            if not self._root.is_dir():
                # An unplugged drive or a renamed folder looks empty: indexing it would delete
                # every document. Keep the index and look again soon.
                self._unavailable()
                return
            with self._working() as acquired:
                if not acquired:
                    return
                report = index_folder(
                    self._root, store, self._config, embedder,
                    progress=self._progress, cancel=self._stop.is_set,
                )  # fmt: skip
            if report.cancelled:
                return
            stamp = datetime.now(UTC).isoformat(timespec="seconds")
            store.set_meta({"last_scan_at": stamp})
            with self._cond:
                self._counters.scans += 1
                self._counters.last_scan_at = stamp
                self._counters.initial_scan_done = True
                self._counters.reports.append(report)
                self._next_scan = self._clock() + self._options.scan_interval
            self._after(report, set())
            self._emit("report", report=report, full=True)
        except Exception as error:
            self._record_error(f"scan failed: {type(error).__name__}: {error}")
            log.exception("full scan failed")
            with self._cond:
                self._next_scan = self._clock() + min(self._options.scan_interval, 5.0)
                self._counters.initial_scan_done = True
        finally:
            with self._cond:
                self._inflight -= 1

    def _process(self, store: Store, embedder: Embedder | None, due: list[str]) -> None:
        """Index the due paths together, once none of them is still being written."""
        now = self._clock()
        settled: list[str] = []
        waiting = False
        with self._cond:
            for path in due:
                item = self._pending.get(path)
                if item is None:
                    continue
                if self._is_settled(path, item, now):
                    settled.append(path)
                else:
                    waiting = True
            if waiting:
                # Hold the whole batch: a rename shows up as one path vanishing and another
                # appearing, and they must be indexed in the same run to be seen as a rename.
                for path in settled:
                    self._pending[path].due = now + self._options.stable_interval
                return
            batch = {path: self._pending.pop(path) for path in settled}
            self._inflight += 1
        try:
            if not self._root.is_dir():
                self._unavailable()
                return
            with self._working() as acquired:
                if not acquired:
                    return
                report = index_folder(
                    self._root, store, self._config, embedder, only=list(batch),
                    progress=self._progress, cancel=self._stop.is_set,
                )  # fmt: skip
            with self._cond:
                self._counters.batches += 1
                self._counters.reports.append(report)
            self._after(report, set(batch))
            self._emit("report", report=report, full=False)
        except (OSError, sqlite3.Error, RuntimeError) as error:
            self._retry(batch, error)
        finally:
            with self._cond:
                self._inflight -= 1

    def _is_settled(self, path: str, item: _Item, now: float) -> bool:
        target = self._root / path
        try:
            stat = target.stat()
        except OSError:
            return True  # gone: nothing to wait for
        if not target.is_file():
            return True
        signature = (stat.st_size, stat.st_mtime_ns)
        if item.signature == signature or now - item.first_seen > self._options.stable_timeout:
            return True
        item.signature = signature
        item.due = now + self._options.stable_interval
        return False

    def _retry(self, batch: dict[str, _Item], error: Exception) -> None:
        now = self._clock()
        self._record_error(f"{type(error).__name__}: {error}")
        log.warning("sync batch failed, will retry: %s", error)
        with self._cond:
            for path, item in batch.items():
                item.attempts += 1
                if item.attempts >= self._options.max_attempts:
                    log.error("giving up on %s until the next full scan", path)
                    continue
                delay = min(self._options.backoff * 2 ** (item.attempts - 1), 60.0)
                item.due, item.signature, item.fresh = now + delay, None, False
                self._pending.setdefault(path, item)
            self._cond.notify_all()

    def _after(self, report: IndexReport, batch: set[str]) -> None:
        """Queue another look at files that failed to parse, in case they were half-written."""
        now = self._clock()
        failed = {path for path, _ in report.failures}
        with self._cond:
            for path in list(self._failed_parse):
                if path not in failed and (path in batch or not batch):
                    del self._failed_parse[path]
            for path in failed:
                tries = self._failed_parse.get(path, 0)
                if tries >= self._options.parse_retries:
                    continue
                self._failed_parse[path] = tries + 1
                delay = min(self._options.backoff * 2**tries, 60.0)
                self._pending.setdefault(path, _Item(now + delay, now, fresh=False))
            self._cond.notify_all()

    def _record_error(self, message: str) -> None:
        with self._cond:
            self._counters.last_error = message
        self._emit("error", message=message)

    def _emit(self, kind: str, **data: Any) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(kind, data)
        except Exception:  # a listener must never stop the worker
            log.exception("sync listener failed")

    def _progress(self, done: int, total: int) -> None:
        self._emit("progress", done=done, total=total)

    def _unavailable(self) -> None:
        with self._cond:
            self._next_scan = self._clock() + min(self._options.scan_interval, 5.0)
        self._emit("unavailable")

    @contextmanager
    def _working(self) -> Generator[bool]:
        """Hold the shared work lock (if any); False when stopped while waiting for it."""
        lock = self._work_lock
        if lock is None:
            self._emit("working")
            yield True
            return
        if not lock.acquire(blocking=False):
            self._emit("waiting")
            while not lock.acquire(timeout=0.2):
                if self._stop.is_set():
                    yield False
                    return
        try:
            self._emit("working")
            yield True
        finally:
            lock.release()


class _Handler(FileSystemEventHandler):
    def __init__(self, syncer: Syncer) -> None:
        self._syncer = syncer

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type in ("opened", "closed_no_write"):
            return
        if event.is_directory and event.event_type == "modified":
            return
        for raw in (event.src_path, getattr(event, "dest_path", "")):
            if raw:
                self._syncer.submit(os.fsdecode(raw))
