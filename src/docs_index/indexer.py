"""Walk a folder and keep the index in step with it.

For each supported file: hash its bytes; if the stored hash matches and the document is ready,
nothing else happens (no parsing, no writes). Otherwise parse, chunk and save in one transaction.
A file that fails is recorded as ``failed`` with the reason and the run carries on.
"""

from __future__ import annotations

import contextlib
import sys
from dataclasses import dataclass, field
from pathlib import Path

from pathspec import GitIgnoreSpec

from docs_index.chunker import chunk_blocks
from docs_index.models import SUFFIXES, Document, Status, sha256_hex
from docs_index.parsers import ParseError, parse
from docs_index.store import Store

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
DEFAULT_IGNORE = ("SOURCES.md", "LICENSE*", ".*")  # corpus metadata and hidden files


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


def index_folder(root: Path, store: Store) -> IndexReport:
    report = IndexReport()
    files, report.skipped = discover(root)
    known = store.documents()
    for relative, path in files:
        _index_file(relative, path, known.get(relative), store, report)
    for gone in sorted(set(known) - {relative for relative, _ in files}):
        store.delete_document(gone)
        report.removed += 1
    return report


def _index_file(
    relative: str, path: Path, existing: Document | None, store: Store, report: IndexReport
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
    document = Document(relative, digest, kind, len(data), stat.st_mtime_ns)
    if existing and existing.sha256 == digest and existing.status is Status.READY:
        report.unchanged += 1
        return
    try:
        chunks = chunk_blocks(relative, parse(kind, data))
        store.save_document(document, chunks)
    except ParseError as error:
        _fail(store, report, document, str(error))
    except Exception as error:  # a bug in one file's parse must not stop the whole run
        _fail(store, report, document, f"{type(error).__name__}: {error}")
    else:
        if existing and existing.status is Status.READY:
            report.updated += 1
        else:
            report.new += 1


def _fail(store: Store, report: IndexReport, document: Document, message: str) -> None:
    store.save_failure(document, message)
    report.failed += 1
    report.failures.append((document.path, message))
