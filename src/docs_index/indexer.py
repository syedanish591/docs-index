"""Walk a folder and keep the index in step with it.

For each supported file: hash its bytes; if the stored hash matches and the document is ready,
nothing else happens (no parsing, no writes). Otherwise parse, chunk and save in one transaction.
A file that fails is recorded as ``failed`` with the reason and the run carries on.
"""

from __future__ import annotations

import contextlib
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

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
    skipped: int = 0  # unsupported type, ignored, or outside the folder
    failures: list[tuple[str, str]] = field(default_factory=lambda: [])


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


def discover(root: Path) -> tuple[list[tuple[str, Path]], int]:
    """Supported files under ``root`` as (relative posix path, real path), sorted; plus skips.

    Every path is resolved and must stay inside ``root``: symlinks that leave it are skipped.
    """
    base = root.resolve()
    found: list[tuple[str, Path]] = []
    skipped = 0
    ignore = load_ignore(base)
    for path in sorted(base.rglob("*")):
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


def index_folder(
    root: Path,
    store: Store,
    config: ChunkConfig = DEFAULT_CONFIG,
    embedder: Embedder | None = None,
) -> IndexReport:
    """Bring the index in step with ``root``. With an ``embedder``, chunks also get vectors;
    changing the model changes every document's inputs hash, so it triggers a full re-index."""
    report = IndexReport()
    root = root.resolve()
    files, report.skipped = discover(root)
    known = store.documents()
    includes = Includes(root)
    for relative, path in files:
        _index_file(relative, path, known.get(relative), store, report, config, includes, embedder)
    for gone in sorted(set(known) - {relative for relative, _ in files}):
        store.delete_document(gone)
        report.removed += 1
    # A run that finds nothing to do writes nothing (tests check this), so the timestamp means
    # "when the index content last changed". Facts are also written when the folder moved.
    facts = index_facts(root, config)
    changed = report.new or report.updated or report.removed or report.failed
    if changed or store.meta().get("root") != facts["root"]:
        store.set_meta(facts)
    return report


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


def _index_file(
    relative: str,
    path: Path,
    existing: Document | None,
    store: Store,
    report: IndexReport,
    config: ChunkConfig,
    includes: Includes,
    embedder: Embedder | None,
) -> None:
    kind = SUFFIXES[path.suffix.lower()]
    stat = path.stat()
    document = Document(relative, "", kind, stat.st_size, stat.st_mtime_ns)
    try:
        if stat.st_size > MAX_FILE_BYTES:
            raise ParseError(f"file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
        data = path.read_bytes()
    except (OSError, ParseError) as error:
        _fail(store, report, document, str(error) or type(error).__name__)
        return
    digest = sha256_hex(data)
    inputs = includes.digest(config, data, kind, embedder.name if embedder else None)
    document = Document(relative, digest, kind, len(data), stat.st_mtime_ns, inputs_sha256=inputs)
    if (
        existing
        and existing.sha256 == digest
        and existing.inputs_sha256 == inputs
        and existing.status is Status.READY
    ):
        report.unchanged += 1
        return
    try:
        chunks = chunk_blocks(relative, parse(kind, data, includes), config)
        vectors = _embed(chunks, embedder)
        store.save_document(document, chunks, vectors)
    except ParseError as error:
        _fail(store, report, document, str(error))
    except Exception as error:  # a bug in one file's parse must not stop the whole run
        _fail(store, report, document, f"{type(error).__name__}: {error}")
    else:
        if existing and existing.status is Status.READY:
            report.updated += 1
        else:
            report.new += 1


def _embed(chunks: list[Chunk], embedder: Embedder | None) -> list[VectorRecord]:
    """Embed before the transaction opens: the model is slow and must not hold the write lock."""
    if embedder is None or not chunks:
        return []
    vectors = embedder.embed_documents([embedding_text(chunk) for chunk in chunks])
    return [
        VectorRecord(chunk.id, embedder.name, vector)
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]


def _fail(store: Store, report: IndexReport, document: Document, message: str) -> None:
    store.save_failure(document, message)
    report.failed += 1
    report.failures.append((document.path, message))
