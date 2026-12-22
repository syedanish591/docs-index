"""``app.db``: the folders you connected, your chat history and the app's settings.

PR A creates the schema only; later steps add the operations. ``user_version`` carries the schema
version, so a later migration is one more entry in ``MIGRATIONS``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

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


class Registry:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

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
        self._db.close()
