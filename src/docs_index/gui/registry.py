"""``app.db``: the folders you connected, your chat history and the app's settings.

Folder operations (PR B) and chat history operations (PR C) live here. ``user_version`` carries
the schema version, so a later migration is one more entry in ``MIGRATIONS``.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from docs_index.gui.paths import create_private_file

MIGRATIONS = (
    """
    CREATE TABLE folders (
        id           TEXT PRIMARY KEY,
        name         TEXT NOT NULL,
        path         TEXT NOT NULL UNIQUE,
        paused       INTEGER NOT NULL DEFAULT 0,
        cloud_ack_at TEXT NOT NULL,       -- when you confirmed the cloud notice for this folder
        created_at   TEXT NOT NULL
    );
    CREATE TABLE history (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        folder_id   TEXT REFERENCES folders(id) ON DELETE CASCADE,  -- NULL: asked of all folders
        question    TEXT NOT NULL,
        answer_json TEXT NOT NULL,
        created_at  TEXT NOT NULL
    );
    CREATE INDEX history_by_folder ON history(folder_id, id);
    CREATE TABLE settings (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
)
SCHEMA_VERSION = len(MIGRATIONS)


class RegistryError(RuntimeError):
    """The registry file cannot be used."""


class FolderLimitError(RegistryError):
    """Too many folders are connected."""


HISTORY_CAP = 1_000  # entries kept per folder; the oldest go first


@dataclass(frozen=True)
class FolderRecord:
    id: str
    name: str
    path: Path
    paused: bool
    cloud_ack_at: str
    created_at: str


def _record(row: sqlite3.Row | tuple[object, ...]) -> FolderRecord:
    return FolderRecord(
        str(row[0]), str(row[1]), Path(str(row[2])), bool(row[3]), str(row[4]), str(row[5])
    )


_SELECT = "SELECT id, name, path, paused, cloud_ack_at, created_at FROM folders"


@dataclass(frozen=True)
class HistoryRecord:
    id: int
    folder_id: str | None
    question: str
    answer: dict[str, Any]
    created_at: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "folder": self.folder_id,
            "question": self.question,
            "answer": self.answer,
            "created_at": self.created_at,
        }


class Registry:
    """Thread-safe: request threads and sync threads share one connection behind a lock."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection
        self._lock = threading.RLock()

    @classmethod
    def open(cls, path: Path) -> Registry:
        create_private_file(path)  # 0600 before SQLite writes anything; -wal and -shm inherit it
        connection = sqlite3.connect(
            path, check_same_thread=False
        )  # closed from the server's thread
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        registry = cls(connection)
        registry._migrate()
        return registry

    @property
    def schema_version(self) -> int:
        return int(self._db.execute("PRAGMA user_version").fetchone()[0])

    def _migrate(self) -> None:
        version = self.schema_version
        if version > SCHEMA_VERSION:
            raise RegistryError(
                f"app.db has schema {version}, newer than this docs-index ({SCHEMA_VERSION}); "
                "update docs-index"
            )
        for number in range(version, SCHEMA_VERSION):
            with self._db:
                self._db.executescript("BEGIN;" + MIGRATIONS[number])
                self._db.execute(f"PRAGMA user_version = {number + 1}")
                # executescript issued BEGIN; the context manager commits it

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- folders ---------------------------------------------------------------------------

    def folders(self) -> list[FolderRecord]:
        """In the order they were connected (insertion order: timestamps tie within a second)."""
        with self._lock:
            rows = self._db.execute(_SELECT + " ORDER BY rowid")
            return [_record(row) for row in rows.fetchall()]

    def folder(self, folder_id: str) -> FolderRecord | None:
        with self._lock:
            row = self._db.execute(_SELECT + " WHERE id = ?", (folder_id,)).fetchone()
            return _record(row) if row is not None else None

    def add_folder(self, path: Path, name: str, max_folders: int) -> FolderRecord:
        """Record a folder the user confirmed the cloud notice for (stamped now)."""
        now = datetime.now(UTC).isoformat(timespec="seconds")
        record = FolderRecord(secrets.token_hex(6), name, path, False, now, now)
        with self._lock, self._db:
            if self._db.execute("SELECT COUNT(*) FROM folders").fetchone()[0] >= max_folders:
                raise FolderLimitError(f"at most {max_folders} folders can be connected")
            self._db.execute(
                "INSERT INTO folders (id, name, path, paused, cloud_ack_at, created_at) "
                "VALUES (?, ?, ?, 0, ?, ?)",
                (record.id, name, str(path), now, now),
            )
        return record

    def rename_folder(self, folder_id: str, name: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE folders SET name = ? WHERE id = ?", (name, folder_id))

    def set_paused(self, folder_id: str, paused: bool) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE folders SET paused = ? WHERE id = ?", (int(paused), folder_id))

    def remove_folder(self, folder_id: str) -> None:
        """Delete the row; its history goes with it (ON DELETE CASCADE)."""
        with self._lock, self._db:
            self._db.execute("DELETE FROM folders WHERE id = ?", (folder_id,))

    # -- history ---------------------------------------------------------------------------

    def add_history(
        self, folder_id: str, question: str, answer: dict[str, Any], cap: int = HISTORY_CAP
    ) -> int:
        """Save one answered question; keeps only the newest ``cap`` entries of this folder."""
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with self._lock, self._db:
            cursor = self._db.execute(
                "INSERT INTO history (folder_id, question, answer_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                (folder_id, question, json.dumps(answer, ensure_ascii=False), now),
            )
            entry = int(cursor.lastrowid or 0)
            self._db.execute(
                "DELETE FROM history WHERE folder_id = ? AND id NOT IN "
                "(SELECT id FROM history WHERE folder_id = ? ORDER BY id DESC LIMIT ?)",
                (folder_id, folder_id, cap),
            )
        return entry

    def history(self, folder_id: str, limit: int = 50) -> list[HistoryRecord]:
        """Newest first. An entry whose saved answer cannot be read is skipped, not fatal."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, folder_id, question, answer_json, created_at FROM history "
                "WHERE folder_id = ? ORDER BY id DESC LIMIT ?",
                (folder_id, limit),
            ).fetchall()
        records: list[HistoryRecord] = []
        for row in rows:
            try:
                answer: object = json.loads(row[3])
            except ValueError:
                continue
            if isinstance(answer, dict):
                saved = cast("dict[str, Any]", answer)
                records.append(HistoryRecord(int(row[0]), row[1], str(row[2]), saved, str(row[4])))
        return records

    def delete_history(self, entry_id: int) -> bool:
        with self._lock, self._db:
            return self._db.execute("DELETE FROM history WHERE id = ?", (entry_id,)).rowcount > 0

    def clear_history(self, folder_id: str) -> int:
        with self._lock, self._db:
            return self._db.execute(
                "DELETE FROM history WHERE folder_id = ?", (folder_id,)
            ).rowcount
