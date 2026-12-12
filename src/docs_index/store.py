"""SQLite storage: documents and chunks, versioned migrations, one transaction per document.

The schema version lives in ``PRAGMA user_version``. Each entry of ``MIGRATIONS`` upgrades the
database by one version and runs inside a transaction together with the version bump. The FTS5
keyword index and the vectors arrive in later milestones as further migrations.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

from docs_index.models import Chunk, Document, DocumentType, Location, Status

MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE documents (
        id        INTEGER PRIMARY KEY,
        path      TEXT NOT NULL UNIQUE,
        sha256    TEXT NOT NULL,
        type      TEXT NOT NULL,
        size      INTEGER NOT NULL,
        mtime_ns  INTEGER NOT NULL,
        status    TEXT NOT NULL CHECK (status IN ('pending', 'ready', 'failed')),
        error     TEXT
    );
    CREATE TABLE chunks (
        id              TEXT PRIMARY KEY,
        document_id     INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        ordinal         INTEGER NOT NULL,
        text            TEXT NOT NULL,
        citation        TEXT NOT NULL,
        heading_path    TEXT NOT NULL,
        page            INTEGER,
        paragraph_start INTEGER,
        paragraph_end   INTEGER,
        sheet           TEXT,
        row_start       INTEGER,
        row_end         INTEGER,
        char_start      INTEGER NOT NULL,
        char_end        INTEGER NOT NULL,
        text_sha256     TEXT NOT NULL,
        UNIQUE (document_id, ordinal)
    );
    CREATE INDEX chunks_document ON chunks(document_id);
    """,
    "ALTER TABLE documents ADD COLUMN inputs_sha256 TEXT NOT NULL DEFAULT '';",
)

HEADING_JOIN = "\x1f"  # unit separator: cannot appear in a heading


class SchemaTooNew(Exception):
    """The database was written by a newer version of docs-index."""


class Store:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    @classmethod
    def open(cls, path: Path | str) -> Store:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(path), isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 5000")
        store = cls(connection)
        store.migrate()
        return store

    def close(self) -> None:
        self._db.close()

    @property
    def version(self) -> int:
        return int(self._db.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        current = self.version
        if current > len(MIGRATIONS):
            raise SchemaTooNew(f"database schema v{current} is newer than this program supports")
        for number in range(current, len(MIGRATIONS)):
            with self._transaction():
                for statement in MIGRATIONS[number].split(";"):
                    if statement.strip():
                        self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {number + 1}")

    @contextmanager
    def _transaction(self) -> Generator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    # -- writes: each is one transaction ---------------------------------------------------

    def save_document(self, document: Document, chunks: Sequence[Chunk]) -> None:
        """Replace a document and all its chunks atomically. Marks it ``ready``."""
        with self._transaction():
            document_id = self._upsert(document, Status.PENDING, None)
            self._db.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))
            self._db.executemany(
                "INSERT INTO chunks (id, document_id, ordinal, text, citation, heading_path, page,"
                " paragraph_start, paragraph_end, sheet, row_start, row_end, char_start, char_end,"
                " text_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [_chunk_row(document_id, document.type, chunk) for chunk in chunks],
            )
            self._db.execute(
                "UPDATE documents SET status = ?, error = NULL WHERE id = ?",
                (Status.READY.value, document_id),
            )

    def save_failure(self, document: Document, error: str) -> None:
        """Record a failed document and drop its chunks, so stale text is never served."""
        with self._transaction():
            document_id = self._upsert(document, Status.FAILED, error)
            self._db.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))

    def delete_document(self, path: str) -> None:
        with self._transaction():
            self._db.execute("DELETE FROM documents WHERE path = ?", (path,))

    def _upsert(self, document: Document, status: Status, error: str | None) -> int:
        self._db.execute(
            "INSERT INTO documents"
            " (path, sha256, type, size, mtime_ns, status, error, inputs_sha256)"
            " VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256, type=excluded.type,"
            " size=excluded.size, mtime_ns=excluded.mtime_ns, status=excluded.status,"
            " error=excluded.error,"
            " inputs_sha256=excluded.inputs_sha256",
            (
                document.path,
                document.sha256,
                document.type.value,
                document.size,
                document.mtime_ns,
                status.value,
                error,
                document.inputs_sha256,
            ),
        )
        row = self._db.execute("SELECT id FROM documents WHERE path = ?", (document.path,))
        return int(row.fetchone()[0])

    # -- reads -----------------------------------------------------------------------------

    def documents(self) -> dict[str, Document]:
        rows = self._db.execute("SELECT * FROM documents ORDER BY path").fetchall()
        return {row["path"]: _document(row) for row in rows}

    def chunks(self, path: str | None = None) -> list[Chunk]:
        query = (
            "SELECT c.*, d.path AS document_path FROM chunks c JOIN documents d"
            " ON d.id = c.document_id"
        )
        params: tuple[str, ...] = ()
        if path is not None:
            query += " WHERE d.path = ?"
            params = (path,)
        rows = self._db.execute(query + " ORDER BY d.path, c.ordinal", params).fetchall()
        return [_chunk(row) for row in rows]

    def chunk_sizes(self) -> list[int]:
        rows = self._db.execute("SELECT length(text) FROM chunks ORDER BY id").fetchall()
        return [int(row[0]) for row in rows]


def _chunk_row(document_id: int, kind: DocumentType, chunk: Chunk) -> tuple[object, ...]:
    loc = chunk.location
    return (
        chunk.id,
        document_id,
        chunk.ordinal,
        chunk.text,
        loc.citation(kind),
        HEADING_JOIN.join(loc.heading_path),
        loc.page,
        loc.paragraph_start,
        loc.paragraph_end,
        loc.sheet,
        loc.row_start,
        loc.row_end,
        chunk.char_start,
        chunk.char_end,
        chunk.text_sha256,
    )


def _document(row: sqlite3.Row) -> Document:
    return Document(
        path=row["path"],
        sha256=row["sha256"],
        type=DocumentType(row["type"]),
        size=row["size"],
        mtime_ns=row["mtime_ns"],
        status=Status(row["status"]),
        error=row["error"],
        inputs_sha256=row["inputs_sha256"],
    )


def _chunk(row: sqlite3.Row) -> Chunk:
    heading = row["heading_path"]
    return Chunk(
        id=row["id"],
        document=row["document_path"],
        ordinal=row["ordinal"],
        text=row["text"],
        location=Location(
            heading_path=tuple(heading.split(HEADING_JOIN)) if heading else (),
            page=row["page"],
            paragraph_start=row["paragraph_start"],
            paragraph_end=row["paragraph_end"],
            sheet=row["sheet"],
            row_start=row["row_start"],
            row_end=row["row_end"],
        ),
        char_start=row["char_start"],
        char_end=row["char_end"],
        text_sha256=row["text_sha256"],
    )
