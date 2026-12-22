"""SQLite storage: documents and chunks, versioned migrations, one transaction per document.

The schema version lives in ``PRAGMA user_version``. Each entry of ``MIGRATIONS`` upgrades the
database by one version and runs inside a transaction together with the version bump. Vectors live
in a sqlite-vec ``vec0`` table keyed by chunk id (migration 3) and the FTS5 keyword index
(migration 5) holds each chunk's heading path and text under the chunk's rowid; both are written
and deleted together with the chunks they belong to, in the same transaction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import sqlite_vec  # pyright: ignore[reportMissingTypeStubs]

from docs_index.models import (
    Chunk,
    Document,
    DocumentType,
    Location,
    Status,
    make_chunk_id,
)

if TYPE_CHECKING:
    from docs_index.snapshot import VectorSnapshot

VECTOR_DIM = 384
# Keyword index tokenizer: Porter stemming over unicode61 (chosen by eval, ADR 0009).
FTS_TOKENIZER = "porter unicode61"
# BM25 column weights: a match in the heading path counts this many times a match in the text.
# 1.0 and 2.0 scored identically on the dev set, so the simpler value stays (ADR 0009).
HEADING_WEIGHT = 1.0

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
    # The dimension is fixed by the schema; a model with another size needs a new migration.
    f"""
    CREATE VIRTUAL TABLE chunk_vectors USING vec0(
        chunk_id  TEXT PRIMARY KEY,
        model     TEXT,
        embedding FLOAT[{VECTOR_DIM}] distance_metric=cosine
    );
    """,
    # Facts about the index as a whole: root folder, last run time, chunk settings.
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);",
    # Keyword index over heading path and text, keyed by the chunk's rowid, backfilled from the
    # chunks already stored. Kept in step by save_document and _delete_chunks.
    f"""
    CREATE VIRTUAL TABLE chunk_fts USING fts5(heading, body, tokenize = '{FTS_TOKENIZER}');
    INSERT INTO chunk_fts (rowid, heading, body)
        SELECT rowid, replace(heading_path, char(31), ' > '), text FROM chunks;
    """,  # noqa: S608 (only constants and "?" marks are interpolated)
)

HEADING_JOIN = "\x1f"  # unit separator: cannot appear in a heading


class SchemaTooNew(Exception):
    """The database was written by a newer version of docs-index."""


class SchemaMismatch(Exception):
    """A read-only open found a schema that is not the one this program expects."""


@dataclass(frozen=True, slots=True)
class VectorRecord:
    """One stored vector: which chunk it belongs to, which model made it, and the values."""

    chunk_id: str
    model: str
    vector: Sequence[float]


@dataclass(frozen=True, slots=True)
class Filters:
    """Restrict a search. ``path_prefix`` matches the start of the document path;
    ``path_contains`` keeps documents whose lower-cased path contains any of the words."""

    path_prefix: str | None = None
    document_types: frozenset[DocumentType] | None = None
    path_contains: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class KeywordMatch:
    chunk: Chunk
    citation: str
    score: float  # BM25 relevance, higher is better


@dataclass(frozen=True, slots=True)
class Neighbour:
    chunk: Chunk
    citation: str  # as stored: heading path, page N, or heading path + paragraph
    distance: float  # cosine distance: 0 is identical, 2 is opposite


class Store:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection
        self._vectors: VectorSnapshot | None = None  # set by open_snapshot

    @classmethod
    def open(cls, path: Path | str) -> Store:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(path), isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.enable_load_extension(False)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 5000")
        store = cls(connection)
        store.migrate()
        return store

    @classmethod
    def open_readonly(cls, path: Path | str) -> Store:
        """Open an existing, up-to-date index without any way to write to it (for the server)."""
        file = Path(path)
        if not file.is_file():
            raise FileNotFoundError(f"no index at {file}")
        connection = sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            connection.enable_load_extension(True)
            sqlite_vec.load(connection)
            connection.enable_load_extension(False)
            connection.execute("PRAGMA query_only = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            store = cls(connection)
            if store.version != len(MIGRATIONS):
                raise SchemaMismatch(
                    f"the index has schema v{store.version}, this program needs "
                    f"v{len(MIGRATIONS)}; run `docs-index index` to upgrade it"
                )
        except BaseException:
            connection.close()
            raise
        return store

    @classmethod
    def open_snapshot(cls, path: Path | str, vectors: VectorSnapshot) -> Store:
        """Open a demo index that cannot be written or extended, with vectors held in memory.

        For hosts whose SQLite cannot load extensions (AWS Lambda). The file must be a copy made
        by ``scripts/build_demo_assets.py``: no ``vec0`` table, rollback journal, never modified.
        ``immutable=1`` lets SQLite skip locking, so the file can sit on a read-only file system.
        """
        file = Path(path)
        if not file.is_file():
            raise FileNotFoundError(f"no index at {file}")
        connection = sqlite3.connect(
            f"{file.resolve().as_uri()}?mode=ro&immutable=1", uri=True, check_same_thread=False
        )  # read-only and never changing, so threads may share it (SQLite is built serialized)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only = ON")
            store = cls(connection)
            store._vectors = vectors
            if store.version != len(MIGRATIONS):
                raise SchemaMismatch(
                    f"the index has schema v{store.version}, this program needs v{len(MIGRATIONS)}"
                )
        except BaseException:
            connection.close()
            raise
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

    def save_document(
        self,
        document: Document,
        chunks: Sequence[Chunk],
        vectors: Sequence[VectorRecord] = (),
    ) -> None:
        """Replace a document, its chunks and their vectors atomically. Marks it ``ready``."""
        with self._transaction():
            document_id = self._upsert(document, Status.PENDING, None)
            self._delete_chunks(document_id)
            self._db.executemany(
                "INSERT INTO chunks (id, document_id, ordinal, text, citation, heading_path, page,"
                " paragraph_start, paragraph_end, sheet, row_start, row_end, char_start, char_end,"
                " text_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [_chunk_row(document_id, document.type, chunk) for chunk in chunks],
            )
            self._db.execute(
                "INSERT INTO chunk_fts (rowid, heading, body)"
                " SELECT rowid, replace(heading_path, char(31), ' > '), text FROM chunks"
                " WHERE document_id = ?",
                (document_id,),
            )
            self._db.executemany(
                "INSERT INTO chunk_vectors (chunk_id, model, embedding) VALUES (?,?,?)",
                [
                    (v.chunk_id, v.model, sqlite_vec.serialize_float32(list(v.vector)))
                    for v in vectors
                ],
            )
            self._db.execute(
                "UPDATE documents SET status = ?, error = NULL WHERE id = ?",
                (Status.READY.value, document_id),
            )

    def save_failure(self, document: Document, error: str) -> None:
        """Record a failed document and drop its chunks, so stale text is never served."""
        with self._transaction():
            document_id = self._upsert(document, Status.FAILED, error)
            self._delete_chunks(document_id)

    def delete_document(self, path: str) -> None:
        with self._transaction():
            row = self._db.execute("SELECT id FROM documents WHERE path = ?", (path,)).fetchone()
            if row is not None:
                self._delete_chunks(int(row[0]))
            self._db.execute("DELETE FROM documents WHERE path = ?", (path,))

    def touch_document(self, path: str, mtime_ns: int, size: int) -> None:
        """Record a new mtime and size for a document whose bytes did not change."""
        with self._transaction():
            self._db.execute(
                "UPDATE documents SET mtime_ns = ?, size = ? WHERE path = ?", (mtime_ns, size, path)
            )

    def rename_document(self, old: str, new: str, mtime_ns: int) -> None:
        """Move a document to a new path, keeping its chunks and vectors (one transaction).

        Chunk ids contain the path, so they are re-derived for the new one; otherwise a new file
        later created at the old path with the same text would collide with them. vec0 will not
        update a primary key, so each vector is copied under its new id.
        """
        with self._transaction():
            row = self._db.execute("SELECT id FROM documents WHERE path = ?", (old,)).fetchone()
            if row is None:
                raise KeyError(old)
            document_id = int(row[0])
            self._db.execute(
                "UPDATE documents SET path = ?, mtime_ns = ? WHERE id = ?",
                (new, mtime_ns, document_id),
            )
            seen: dict[str, int] = {}
            chunks = self._db.execute(
                "SELECT id, text_sha256 FROM chunks WHERE document_id = ? ORDER BY ordinal",
                (document_id,),
            ).fetchall()
            for chunk_id, digest in chunks:
                repeat = seen.get(digest, 0)
                seen[digest] = repeat + 1
                fresh = make_chunk_id(new, digest, repeat)
                if fresh == chunk_id:
                    continue
                vector = self._db.execute(
                    "SELECT model, embedding FROM chunk_vectors WHERE chunk_id = ?", (chunk_id,)
                ).fetchone()
                if vector is not None:
                    self._db.execute("DELETE FROM chunk_vectors WHERE chunk_id = ?", (chunk_id,))
                    self._db.execute(
                        "INSERT INTO chunk_vectors (chunk_id, model, embedding) VALUES (?,?,?)",
                        (fresh, vector[0], vector[1]),
                    )
                self._db.execute("UPDATE chunks SET id = ? WHERE id = ?", (fresh, chunk_id))

    def set_meta(self, values: dict[str, str]) -> None:
        with self._transaction():
            self._db.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                sorted(values.items()),
            )

    def _delete_chunks(self, document_id: int) -> None:
        """Remove a document's keyword entries and vectors, then its chunks.

        vec0 and FTS5 tables have no foreign keys, so they are cleared by hand first.
        """
        self._db.execute(
            "DELETE FROM chunk_fts WHERE rowid IN (SELECT rowid FROM chunks WHERE document_id = ?)",
            (document_id,),
        )
        self._db.execute(
            "DELETE FROM chunk_vectors WHERE chunk_id IN"
            " (SELECT id FROM chunks WHERE document_id = ?)",
            (document_id,),
        )
        self._db.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))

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

    def chunk(self, chunk_id: str) -> Chunk | None:
        """One chunk by id, or None."""
        row = self._db.execute(
            "SELECT c.*, d.path AS document_path FROM chunks c"
            " JOIN documents d ON d.id = c.document_id WHERE c.id = ?",
            (chunk_id,),
        ).fetchone()
        return _chunk(row) if row is not None else None

    def vector_rows(self, model: str) -> list[tuple[str, bytes]]:
        """Raw ``(chunk id, float32 bytes)`` of every vector of ``model``, to export a snapshot."""
        rows = self._db.execute(
            "SELECT chunk_id, embedding FROM chunk_vectors WHERE model = ?", (model,)
        ).fetchall()
        return [(str(r[0]), bytes(r[1])) for r in rows]

    def copy_without_vectors(self, target: Path) -> None:
        """Write a self-contained copy of this index to ``target`` with no ``vec0`` table.

        Needs the sqlite-vec extension (this connection has it). The copy uses a rollback
        journal and can be opened by ``open_snapshot``.
        """
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self._db.execute("VACUUM INTO ?", (str(target),))
        copy = sqlite3.connect(target)
        try:
            copy.enable_load_extension(True)
            sqlite_vec.load(copy)
            copy.enable_load_extension(False)
            copy.execute("DROP TABLE chunk_vectors")
            copy.commit()
            copy.execute("VACUUM")
            copy.execute("PRAGMA journal_mode = DELETE")
        finally:
            copy.close()

    def citation_of(self, chunk_id: str) -> str | None:
        """The location string stored for a chunk (heading path, page N, ...)."""
        row = self._db.execute("SELECT citation FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
        return str(row[0]) if row is not None else None

    def meta(self) -> dict[str, str]:
        return {str(k): str(v) for k, v in self._db.execute("SELECT key, value FROM meta")}

    def status_counts(self) -> dict[str, int]:
        """Documents per status; every status is present, with 0 when none."""
        counts = {status.value: 0 for status in Status}
        for status, count in self._db.execute("SELECT status, count(*) FROM documents GROUP BY 1"):
            counts[str(status)] = int(count)
        return counts

    def chunk_counts(self) -> dict[str, int]:
        """Document path -> number of chunks (documents without chunks are absent)."""
        rows = self._db.execute(
            "SELECT d.path, count(*) FROM chunks c JOIN documents d ON d.id = c.document_id"
            " GROUP BY d.path"
        )
        return {str(path): int(count) for path, count in rows}

    def vector_models(self) -> dict[str, int]:
        """Model name -> number of stored vectors."""
        if self._vectors is not None:
            return {self._vectors.model: len(self._vectors)}
        rows = self._db.execute("SELECT model, count(*) FROM chunk_vectors GROUP BY model")
        return {str(model): int(count) for model, count in rows.fetchall()}

    def nearest(
        self, query: Sequence[float], model: str, k: int, filters: Filters | None = None
    ) -> list[Neighbour]:
        """The ``k`` chunks closest to ``query`` among vectors made by ``model``, best first.

        Filters are applied before ranking, so a filtered search still returns up to ``k`` hits.
        """
        if self._vectors is not None:
            return self._nearest_in_memory(self._vectors, query, model, k, filters)
        sql = (
            "SELECT c.*, d.path AS document_path, v.distance FROM chunk_vectors v"
            " JOIN chunks c ON c.id = v.chunk_id JOIN documents d ON d.id = c.document_id"
            " WHERE v.embedding MATCH ? AND v.k = ? AND v.model = ?"
        )
        params: list[object] = [sqlite_vec.serialize_float32(list(query)), k, model]
        condition = _filter_condition(filters)
        if condition is not None:
            sql += (
                " AND v.chunk_id IN (SELECT c2.id FROM chunks c2"  # noqa: S608 (only constants and "?" marks are interpolated)
                f" JOIN documents d2 ON d2.id = c2.document_id WHERE {condition[0]})"
            )
            params += condition[1]
        rows = self._db.execute(sql + " ORDER BY v.distance", params).fetchall()
        return [
            Neighbour(_chunk(row), str(row["citation"]), float(row["distance"])) for row in rows
        ]

    def _nearest_in_memory(
        self,
        vectors: VectorSnapshot,
        query: Sequence[float],
        model: str,
        k: int,
        filters: Filters | None,
    ) -> list[Neighbour]:
        if model != vectors.model:
            return []
        allowed: set[str] | None = None
        condition = _filter_condition(filters)
        if condition is not None:
            allowed_sql = (
                "SELECT c2.id FROM chunks c2"  # noqa: S608 (only constants and "?" marks are interpolated)
                f" JOIN documents d2 ON d2.id = c2.document_id WHERE {condition[0]}"
            )
            allowed = {str(r[0]) for r in self._db.execute(allowed_sql, condition[1])}
        best = vectors.nearest(query, k, allowed)
        if not best:
            return []
        marks = ",".join("?" * len(best))
        rows = self._db.execute(
            "SELECT c.*, d.path AS document_path FROM chunks c"  # noqa: S608 (only constants and "?" marks are interpolated)
            f" JOIN documents d ON d.id = c.document_id WHERE c.id IN ({marks})",
            [chunk_id for chunk_id, _ in best],
        ).fetchall()
        by_id = {str(row["id"]): row for row in rows}
        return [
            Neighbour(_chunk(by_id[i]), str(by_id[i]["citation"]), distance)
            for i, distance in best
            if i in by_id
        ]

    def keyword(self, match: str, limit: int, filters: Filters | None = None) -> list[KeywordMatch]:
        """The ``limit`` chunks best matching an FTS5 ``match`` expression, best first (BM25).

        Build ``match`` with ``keyword.match_expression``. Filters apply before ranking.
        """
        sql = (
            "SELECT c.*, d.path AS document_path,"  # noqa: S608 (only constants and "?" marks are interpolated)
            f" -bm25(chunk_fts, {HEADING_WEIGHT}, 1.0) AS relevance FROM chunk_fts"
            " JOIN chunks c ON c.rowid = chunk_fts.rowid JOIN documents d ON d.id = c.document_id"
            " WHERE chunk_fts MATCH ?"
        )
        params: list[object] = [match]
        condition = _filter_condition(filters, "d")
        if condition is not None:
            sql += f" AND {condition[0]}"
            params += condition[1]
        rows = self._db.execute(
            sql + " ORDER BY relevance DESC, c.id LIMIT ?", [*params, limit]
        ).fetchall()
        return [
            KeywordMatch(_chunk(row), str(row["citation"]), float(row["relevance"])) for row in rows
        ]

    def similarities(
        self, query: Sequence[float], model: str, chunk_ids: Sequence[str]
    ) -> dict[str, float]:
        """Cosine similarity between ``query`` and the stored vectors of the given chunks."""
        if not chunk_ids:
            return {}
        if self._vectors is not None:
            return (
                self._vectors.similarities(query, chunk_ids) if model == self._vectors.model else {}
            )
        marks = ",".join("?" * len(chunk_ids))
        rows = self._db.execute(
            "SELECT chunk_id, 1.0 - vec_distance_cosine(embedding, ?) FROM chunk_vectors"  # noqa: S608 (only constants and "?" marks are interpolated)
            f" WHERE model = ? AND chunk_id IN ({marks})",
            [sqlite_vec.serialize_float32(list(query)), model, *chunk_ids],
        ).fetchall()
        return {str(chunk_id): float(similarity) for chunk_id, similarity in rows}

    def database_bytes(self) -> int:
        """Size of the main database file once the write-ahead log has been merged into it."""
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        page_count = int(self._db.execute("PRAGMA page_count").fetchone()[0])
        return page_count * int(self._db.execute("PRAGMA page_size").fetchone()[0])

    def chunk_sizes(self) -> list[int]:
        rows = self._db.execute("SELECT length(text) FROM chunks ORDER BY id").fetchall()
        return [int(row[0]) for row in rows]


def _filter_condition(
    filters: Filters | None, alias: str = "d2"
) -> tuple[str, list[object]] | None:
    """SQL and parameters restricting documents to ``filters``; None when nothing restricts."""
    if filters is None:
        return None
    conditions: list[str] = []
    params: list[object] = []
    if filters.path_prefix:
        conditions.append(f"substr({alias}.path, 1, ?) = ?")
        params += [len(filters.path_prefix), filters.path_prefix]
    if filters.document_types is not None:
        marks = ",".join("?" * len(filters.document_types))
        conditions.append(f"{alias}.type IN ({marks})")
        params += sorted(t.value for t in filters.document_types)
    if filters.path_contains:
        anywhere = " OR ".join(f"instr(lower({alias}.path), ?) > 0" for _ in filters.path_contains)
        conditions.append(f"({anywhere})")
        params += [word.lower() for word in filters.path_contains]
    return (" AND ".join(conditions), params) if conditions else None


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
