"""Embedders: turn text into vectors.

``Embedder`` is the interface the rest of the code uses. ``FastEmbedder`` runs an ONNX model on the
CPU in-process. ``CachedEmbedder`` wraps any embedder with a small SQLite cache keyed by the hash of
the embedded text plus the model name, so re-indexing and comparing chunk settings never embed the
same text twice.
"""

from __future__ import annotations

import sqlite3
import struct
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from docs_index.models import Chunk, sha256_hex

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_MODEL_DIR = Path(".docs-index/models")
DEFAULT_CACHE = Path(".docs-index/embedding-cache.db")
BATCH_SIZE = 32

# Retrieval models that were trained with an instruction in front of the *query* (not the passages).
_RETRIEVAL = "Represent this sentence for searching relevant passages: "
QUERY_PREFIXES: dict[str, str] = {
    "BAAI/bge-small-en-v1.5": _RETRIEVAL,
    "BAAI/bge-small-en": _RETRIEVAL,
    "snowflake/snowflake-arctic-embed-xs": _RETRIEVAL,
    "snowflake/snowflake-arctic-embed-s": _RETRIEVAL,
}

Vector = list[float]


class Embedder(Protocol):
    """Anything that can embed passages and queries into vectors of one fixed size."""

    @property
    def name(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]: ...

    def embed_query(self, text: str) -> Vector: ...


def embedding_text(chunk: Chunk) -> str:
    """What gets embedded for a chunk: its heading path (if any) above its text."""
    heading = " > ".join(chunk.location.heading_path)
    return f"{heading}\n{chunk.text}" if heading else chunk.text


class FastEmbedder:
    """fastembed (ONNX, CPU). The model is downloaded on first use into ``cache_dir``."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        cache_dir: Path = DEFAULT_MODEL_DIR,
        model_path: Path | None = None,
        batch_size: int = BATCH_SIZE,
    ) -> None:
        """``model_path``: a folder that already holds the model's files (the Lambda package);
        nothing is downloaded and nothing is written next to them. ``batch_size``: passages
        embedded at once; the model's working memory grows with it (and with passage length)."""
        from fastembed import TextEmbedding

        self._name = model
        self._model: Any = (
            TextEmbedding(model_name=model, specific_model_path=str(model_path))
            if model_path is not None
            else TextEmbedding(model_name=model, cache_dir=str(cache_dir))
        )
        self._dim = int(self._model.embedding_size)
        self._batch_size = batch_size
        self._prefix = QUERY_PREFIXES.get(model, "")

    @property
    def name(self) -> str:
        return self._name

    @property
    def dim(self) -> int:
        return self._dim

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        if not texts:
            return []
        return [_floats(v) for v in self._model.embed(list(texts), batch_size=self._batch_size)]

    def embed_query(self, text: str) -> Vector:
        return _floats(next(iter(self._model.embed([self._prefix + text]))))


class LazyEmbedder:
    """Loads the real embedder on first use and shares it between threads.

    The MCP server (searching) and the watcher (indexing) both need the model; this keeps one copy
    in memory and lets the server answer its handshake before the model has loaded.
    """

    def __init__(self, name: str, factory: Callable[[], Embedder]) -> None:
        self._name = name
        self._factory = factory
        self._inner: Embedder | None = None
        self._lock = threading.Lock()

    def _load(self) -> Embedder:
        with self._lock:
            if self._inner is None:
                self._inner = self._factory()
            return self._inner

    @property
    def name(self) -> str:
        return self._name

    @property
    def dim(self) -> int:
        return self._load().dim

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        return self._load().embed_documents(texts)

    def embed_query(self, text: str) -> Vector:
        return self._load().embed_query(text)


class SharedEmbedder:
    """One model for every folder: loaded on first use (or by ``load``), embed calls take turns.

    Each folder's worker thread gets its own ``CachedEmbedder`` around this, so the model sits in
    memory once. ``close`` does nothing: whoever wraps this one must not unload it for the others.
    """

    def __init__(self, name: str, factory: Callable[[], Embedder]) -> None:
        self._name = name
        self._factory = factory
        self._inner: Embedder | None = None
        self._load_lock = threading.Lock()
        self._use_lock = threading.Lock()

    def load(self) -> Embedder:
        with self._load_lock:
            if self._inner is None:
                self._inner = self._factory()
            return self._inner

    @property
    def loaded(self) -> bool:
        return self._inner is not None

    @property
    def name(self) -> str:
        return self._name

    @property
    def dim(self) -> int:
        return self.load().dim

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        inner = self.load()
        with self._use_lock:
            return inner.embed_documents(texts)

    def embed_query(self, text: str) -> Vector:
        inner = self.load()
        with self._use_lock:
            return inner.embed_query(text)

    def close(self) -> None:
        """Deliberately empty: the model outlives any one folder."""


def _floats(vector: Any) -> Vector:
    return [float(x) for x in vector]


class CachedEmbedder:
    """Wraps an embedder with a persistent cache of passage vectors (queries are not cached)."""

    def __init__(self, inner: Embedder, cache_path: Path | str = DEFAULT_CACHE) -> None:
        if str(cache_path) != ":memory:":
            Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
        self._inner = inner
        self._db = sqlite3.connect(str(cache_path))
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS embedding_cache ("
            " model TEXT NOT NULL, text_sha256 TEXT NOT NULL, vector BLOB NOT NULL,"
            " PRIMARY KEY (model, text_sha256))"
        )
        self.hits = 0
        self.misses = 0

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def dim(self) -> int:
        return self._inner.dim

    def embed_query(self, text: str) -> Vector:
        return self._inner.embed_query(text)

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        keys = [sha256_hex(text) for text in texts]
        found: dict[str, Vector] = {}
        for key in set(keys):
            row = self._db.execute(
                "SELECT vector FROM embedding_cache WHERE model = ? AND text_sha256 = ?",
                (self.name, key),
            ).fetchone()
            if row is not None and len(row[0]) == 4 * self.dim:
                found[key] = list(struct.unpack(f"{self.dim}f", row[0]))
        missing = {key: text for key, text in zip(keys, texts, strict=True) if key not in found}
        self.hits += len(keys) - len(missing)
        self.misses += len(missing)
        if missing:
            vectors = self._inner.embed_documents(list(missing.values()))
            with self._db:
                for key, vector in zip(missing, vectors, strict=True):
                    found[key] = vector
                    self._db.execute(
                        "INSERT OR REPLACE INTO embedding_cache VALUES (?,?,?)",
                        (self.name, key, struct.pack(f"{len(vector)}f", *vector)),
                    )
        return [found[key] for key in keys]

    def close(self) -> None:
        self._db.close()
