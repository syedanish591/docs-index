"""Walk a folder and keep the index in step with it.

Change detection is cheap first: a file whose size and mtime equal what the index stored (and
whose settings, included code and clock are trustworthy, see ``scan_signature``) is not even read.
Otherwise its bytes are hashed; the same hash means nothing changed but the mtime. A new file whose
hash matches a document that disappeared in the same run is a rename: the document moves and keeps
its chunks and vectors. Anything else is parsed, chunked, embedded and saved in one transaction,
and a file that fails is recorded as ``failed`` with the reason while the run carries on. The same
function serves a full scan and a scan limited to some paths (what the watcher sends).
"""

from __future__ import annotations

import contextlib
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from pathspec import GitIgnoreSpec

from docs_index.chunker import DEFAULT_CONFIG, ChunkConfig, chunk_blocks
from docs_index.embeddings import Embedder, embedding_text
from docs_index.models import SUFFIXES, Chunk, Document, DocumentType, Status, sha256_hex
from docs_index.parsers import ParseError, parse
from docs_index.parsers.includes import include_paths
from docs_index.store import Store, VectorRecord

MAX_FILE_BYTES = 100 * 1024 * 1024


@dataclass
class IndexReport:
    new: int = 0
    unchanged: int = 0
    updated: int = 0
    failed: int = 0
    removed: int = 0
    renamed: int = 0
    skipped: int = 0  # unsupported type, ignored, or outside the folder
    failures: list[tuple[str, str]] = field(default_factory=lambda: [])
    changed: bool = False  # the searchable content of the index is different after this run
    hashed: int = 0  # files whose bytes were read; 0 on a quiet re-scan of an old folder
    total: int = 0  # supported files this run looked at (the whole folder for a full scan)
    cancelled: bool = False  # stopped early at the caller's request; the index is consistent


# A file modified less than this long before a scan is hashed even when size and mtime match what
# the index stored: a coarse filesystem clock could hide an edit made in the same tick (git's
# "racily clean" rule).
RACY_NS = 2_000_000_000

IGNORE_FILE = ".docsindexignore"
INCLUDES_DIR = "includes"  # code files that Markdown pages pull in; see ADR 0003
MAX_INCLUDE_BYTES = 1024 * 1024
DEFAULT_IGNORE = ("SOURCES.md", "LICENSE*", ".*", f"/{INCLUDES_DIR}/")  # metadata, hidden, code


def load_ignore(root: Path) -> GitIgnoreSpec:
    """Default patterns plus the folder's ``.docsindexignore`` (gitignore syntax, if present)."""
    patterns = list(DEFAULT_IGNORE)
    with contextlib.suppress(OSError, UnicodeDecodeError):
        patterns += (root / IGNORE_FILE).read_text(encoding="utf-8").splitlines()
    return GitIgnoreSpec.from_lines(patterns)


def discover(
    root: Path, subpaths: Collection[str] | None = None
) -> tuple[list[tuple[str, Path]], int]:
    """Supported files under ``root`` as (relative posix path, real path), sorted; plus skips.

    Every path is resolved and must stay inside ``root``: symlinks that leave it are skipped.
    ``subpaths`` limits the walk to those files or folders (relative to ``root``).
    """
    base = root.resolve()
    found: list[tuple[str, Path]] = []
    skipped = 0
    ignore = load_ignore(base)
    for path in _walk(base, subpaths):
        relative = path.relative_to(base)
        if ignore.match_file(relative.as_posix() + ("/" if path.is_dir() else "")):
            skipped += path.is_file()
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() not in SUFFIXES:
            skipped += 1
            continue
        real = path.resolve()
        if not real.is_relative_to(base):
            print(f"skipping {relative.as_posix()}: resolves outside the folder", file=sys.stderr)
            skipped += 1
            continue
        found.append((relative.as_posix(), real))
    return found, skipped


def _walk(base: Path, subpaths: Collection[str] | None) -> list[Path]:
    if subpaths is None:
        return sorted(base.rglob("*"))
    paths: set[Path] = set()
    for sub in subpaths:
        clean = PurePosixPath(sub)
        if not sub or clean.is_absolute() or ".." in clean.parts:
            continue  # only paths inside the folder are ever looked at
        target = base / clean
        if target.is_dir():
            paths.add(target)
            paths.update(target.rglob("*"))
        elif target.exists() or target.is_symlink():
            paths.add(target)
    return sorted(p for p in paths if p != base)


class Includes:
    """Reads include files from ``<folder>/includes/`` and remembers their hashes."""

    def __init__(self, root: Path) -> None:
        self._base = (root / INCLUDES_DIR).resolve()
        self._cache: dict[str, str | None] = {}

    def __call__(self, path: str) -> str | None:
        if path not in self._cache:
            self._cache[path] = self._read(path)
        return self._cache[path]

    def _read(self, path: str) -> str | None:
        target = (self._base / path).resolve()
        try:
            if not target.is_relative_to(self._base) or target.stat().st_size > MAX_INCLUDE_BYTES:
                return None
            return target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def digest(
        self, config: ChunkConfig, data: bytes, kind: DocumentType, model: str | None = None
    ) -> str:
        """Hash of everything besides the file bytes that shapes its chunks and vectors."""
        parts = [config.fingerprint]
        if model is not None:
            parts.append(f"model:{model}")
        if kind is DocumentType.MARKDOWN:
            for path in include_paths(data):
                text = self(path)
                parts.append(f"{path}\0{sha256_hex(text) if text is not None else 'missing'}")
        return sha256_hex("\n".join(parts))


def scan_signature(root: Path, config: ChunkConfig, model: str | None) -> str:
    """Hash of everything outside a file's own stat that decides whether the stat can be trusted.

    Chunk settings and the embedding model change every document's chunks; the stat of each file
    under ``includes/`` stands in for the code a Markdown page pulls in. When it differs from the
    value saved by the last full scan, every file is hashed again instead of skipped on its stat.
    """
    parts = [config.fingerprint, f"model:{model}"]
    folder = root / INCLUDES_DIR
    if folder.is_dir():
        for path in sorted(folder.rglob("*")):
            with contextlib.suppress(OSError):
                if path.is_file():
                    stat = path.stat()
                    name = path.relative_to(folder).as_posix()
                    parts.append(f"{name}\0{stat.st_size}\0{stat.st_mtime_ns}")
    return sha256_hex("\n".join(parts))


def index_folder(
    root: Path,
    store: Store,
    config: ChunkConfig = DEFAULT_CONFIG,
    embedder: Embedder | None = None,
    only: Collection[str] | None = None,
    progress: Callable[[int, int], None] | None = None,
    cancel: Callable[[], bool] | None = None,
) -> IndexReport:
    """Bring the index in step with ``root``, or with just the paths in ``only``.

    ``progress(done, total)`` is called after each file; ``cancel()`` is asked between files and a
    True stops the run early (each document is its own transaction, so nothing is half-written,
    and deletions and the scan signature are left for the next run). Both are optional.

    With an ``embedder``, chunks also get vectors; changing the model changes every document's
    inputs hash, so it triggers a full re-index. ``only`` holds files or folders relative to
    ``root``: those are rescanned (and what the index holds under them but the disk does not is
    removed); everything else is left alone.
    """
    report = IndexReport()
    root = root.resolve()
    known = store.documents()
    signature = scan_signature(root, config, embedder.name if embedder else None)
    meta = store.meta()
    trusted = meta.get("scan_signature") == signature
    if only is None:
        files, report.skipped = discover(root)
        candidates = dict(files)
        gone = set(known) - set(candidates)
    else:
        found, report.skipped = discover(root, only)
        candidates = dict(found)
        prefixes = [p.strip("/") for p in only]
        gone = {
            path
            for path in known
            if any(path == p or path.startswith(p + "/") for p in prefixes if p)
        } - set(candidates)
    includes = Includes(root)
    now = time.time_ns()
    report.total = len(candidates)
    todo: list[tuple[str, Path, Document | None]] = []
    for relative, path in candidates.items():
        existing = known.get(relative)
        if trusted and existing is not None and _stat_matches(path, existing, now):
            report.unchanged += 1
        else:
            todo.append((relative, path, existing))
    done = report.unchanged
    if progress is not None:
        progress(done, report.total)
    preloaded: dict[str, tuple[bytes, str]] = {}
    renames = _find_renames(todo, gone, known, preloaded, config, includes, embedder, report)
    for new_path, old_path in renames.items():
        mtime = candidates[new_path].stat().st_mtime_ns
        store.rename_document(old_path, new_path, mtime)
        gone.discard(old_path)
        report.renamed += 1
        report.changed = True
        done += 1
    for relative, path, existing in todo:
        if relative in renames:
            continue
        if cancel is not None and cancel():
            report.cancelled = True
            return report
        _index_file(
            relative, path, existing, store, report, config, includes, embedder,
            preloaded.pop(relative, None),
        )  # fmt: skip
        done += 1
        if progress is not None:
            progress(done, report.total)
    for old in sorted(gone):
        store.delete_document(old)
        report.removed += 1
        report.changed = True
    facts = index_facts(root, config)
    update: dict[str, str] = {}
    if report.changed or meta.get("root") != facts["root"]:
        update = facts
    if only is None and meta.get("scan_signature") != signature:
        update = {**update, "scan_signature": signature}
    if update:
        store.set_meta(update)
    return report


def _stat_matches(path: Path, existing: Document, now_ns: int) -> bool:
    """True when the file looks exactly as it did when indexed, without reading it."""
    if existing.status is not Status.READY:
        return False
    try:
        stat = path.stat()
    except OSError:
        return False
    return (
        stat.st_size == existing.size
        and stat.st_mtime_ns == existing.mtime_ns
        and now_ns - stat.st_mtime_ns > RACY_NS
    )


def _find_renames(
    todo: list[tuple[str, Path, Document | None]],
    gone: set[str],
    known: dict[str, Document],
    preloaded: dict[str, tuple[bytes, str]],
    config: ChunkConfig,
    includes: Includes,
    embedder: Embedder | None,
    report: IndexReport,
) -> dict[str, str]:
    """Pair each new file with a vanished document that has the same bytes (and settings)."""
    waiting: dict[str, list[str]] = defaultdict(list)
    for old in sorted(gone):
        if known[old].status is Status.READY:
            waiting[known[old].sha256].append(old)
    renames: dict[str, str] = {}
    if not waiting:
        return renames
    for relative, path, existing in todo:
        if existing is not None:
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue  # the normal path will record the failure
        report.hashed += 1
        digest = sha256_hex(data)
        preloaded[relative] = (data, digest)
        kind = SUFFIXES[path.suffix.lower()]
        inputs = includes.digest(config, data, kind, embedder.name if embedder else None)
        for old in waiting.get(digest, []):
            before = known[old]
            if before.type is kind and before.inputs_sha256 == inputs:
                waiting[digest].remove(old)
                renames[relative] = old
                preloaded.pop(relative)
                break
    return renames


def _index_file(
    relative: str,
    path: Path,
    existing: Document | None,
    store: Store,
    report: IndexReport,
    config: ChunkConfig,
    includes: Includes,
    embedder: Embedder | None,
    preloaded: tuple[bytes, str] | None = None,
) -> None:
    kind = SUFFIXES[path.suffix.lower()]
    try:
        stat = path.stat()
    except OSError as error:
        _fail(store, report, Document(relative, "", kind, 0, 0), str(error), existing)
        return
    document = Document(relative, "", kind, stat.st_size, stat.st_mtime_ns)
    try:
        if preloaded is not None:
            data, digest = preloaded
        else:
            if stat.st_size > MAX_FILE_BYTES:
                raise ParseError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
            data = path.read_bytes()
            digest = sha256_hex(data)
            report.hashed += 1
    except (OSError, ParseError) as error:
        _fail(store, report, document, str(error) or type(error).__name__, existing)
        return
    inputs = includes.digest(config, data, kind, embedder.name if embedder else None)
    document = Document(relative, digest, kind, len(data), stat.st_mtime_ns, inputs_sha256=inputs)
    if (
        existing
        and existing.sha256 == digest
        and existing.inputs_sha256 == inputs
        and existing.status is Status.READY
    ):
        report.unchanged += 1
        if existing.mtime_ns != stat.st_mtime_ns or existing.size != len(data):
            store.touch_document(relative, stat.st_mtime_ns, len(data))  # same bytes, new stamp
        return
    try:
        chunks = chunk_blocks(relative, parse(kind, data, includes), config)
        vectors = _embed(chunks, embedder)
        store.save_document(document, chunks, vectors)
    except ParseError as error:
        _fail(store, report, document, str(error), existing)
    except Exception as error:  # a bug in one file's parse must not stop the whole run
        _fail(store, report, document, f"{type(error).__name__}: {error}", existing)
    else:
        report.changed = True
        if existing and existing.status is Status.READY:
            report.updated += 1
        else:
            report.new += 1


def index_facts(root: Path, config: ChunkConfig) -> dict[str, str]:
    """What the server reports about the index: where it came from and how it was chunked."""
    return {
        "root": str(root),
        "last_indexed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "chunk_target_tokens": str(config.target_tokens),
        "chunk_max_tokens": str(config.max_tokens),
        "chunk_overlap_tokens": str(config.overlap_tokens),
        "chunk_min_chars": str(config.min_chars),
    }


def _embed(chunks: list[Chunk], embedder: Embedder | None) -> list[VectorRecord]:
    """Embed before the transaction opens: the model is slow and must not hold the write lock."""
    if embedder is None or not chunks:
        return []
    vectors = embedder.embed_documents([embedding_text(chunk) for chunk in chunks])
    return [
        VectorRecord(chunk.id, embedder.name, vector)
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]


def _fail(
    store: Store,
    report: IndexReport,
    document: Document,
    message: str,
    existing: Document | None = None,
) -> None:
    store.save_failure(document, message)
    report.failed += 1
    report.failures.append((document.path, message))
    if existing is None or existing.status is Status.READY or existing.error != message:
        report.changed = True  # searchable content was lost, or the reason is news
