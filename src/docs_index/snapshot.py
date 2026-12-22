"""Vectors held in memory, for hosts where SQLite cannot load the sqlite-vec extension.

AWS Lambda's Python runtime is built without ``enable_load_extension``, so the ``vec0`` table that
holds the vectors cannot be queried there. The demo build therefore exports the vectors once into
one ``.npz`` file and the app answers nearest-neighbour questions with numpy. ``vec0`` itself does
an exact scan, not an approximate one, so the results are the same; at 2,500 chunks of 384
numbers (3.8 MB) a query is one matrix-vector product (ADR 0012).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

SNAPSHOT_VERSION = 1


@dataclass(frozen=True, slots=True)
class VectorSnapshot:
    """Unit-length vectors of one embedding model, one row per chunk id."""

    model: str
    ids: tuple[str, ...]
    matrix: NDArray[np.float32]  # shape (len(ids), dim), every row has length 1

    def __post_init__(self) -> None:
        if self.matrix.ndim != 2 or self.matrix.shape[0] != len(self.ids):
            raise ValueError("snapshot matrix does not match its ids")

    @classmethod
    def build(cls, model: str, rows: Sequence[tuple[str, bytes]]) -> VectorSnapshot:
        """From ``(chunk id, float32 bytes)`` pairs as sqlite-vec stores them."""
        if not rows:
            raise ValueError("no vectors to snapshot")
        ordered = sorted(rows)
        matrix = np.stack([np.frombuffer(blob, dtype=np.float32) for _, blob in ordered])
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        matrix = (matrix / np.where(norms == 0, 1.0, norms)).astype(np.float32)
        return cls(model, tuple(chunk_id for chunk_id, _ in ordered), matrix)

    def save(self, path: Path) -> None:
        np.savez(
            path,
            version=np.array(SNAPSHOT_VERSION),
            model=np.array(self.model),
            ids=np.array(self.ids),
            matrix=self.matrix,
        )

    @classmethod
    def load(cls, path: Path) -> VectorSnapshot:
        with np.load(path, allow_pickle=False) as data:
            if int(data["version"]) != SNAPSHOT_VERSION:
                raise ValueError(f"{path}: unsupported snapshot version {int(data['version'])}")
            return cls(
                str(data["model"]),
                tuple(str(i) for i in data["ids"]),
                np.asarray(data["matrix"], dtype=np.float32),
            )

    def __len__(self) -> int:
        return len(self.ids)

    def _unit(self, query: Sequence[float]) -> NDArray[np.float32]:
        vector = np.asarray(query, dtype=np.float32)
        if vector.shape != (self.matrix.shape[1],):
            raise ValueError("query vector has the wrong size")
        norm = float(np.linalg.norm(vector))
        return vector / norm if norm else vector

    def nearest(
        self, query: Sequence[float], k: int, allowed: Collection[str] | None = None
    ) -> list[tuple[str, float]]:
        """The ``k`` closest chunk ids with their cosine distance (0 identical, 2 opposite).

        ``allowed`` restricts the candidates before ranking, like the SQL filters do.
        """
        scores: Any = self.matrix @ self._unit(query)
        order: list[int] = np.argsort(-scores, kind="stable").tolist()
        found: list[tuple[str, float]] = []
        for index in order:
            if allowed is not None and self.ids[index] not in allowed:
                continue
            found.append((self.ids[index], 1.0 - float(scores[index])))
            if len(found) == k:
                break
        return found

    def similarities(self, query: Sequence[float], chunk_ids: Sequence[str]) -> dict[str, float]:
        """Cosine similarity to each of ``chunk_ids`` that has a vector."""
        scores: Any = self.matrix @ self._unit(query)
        position = {chunk_id: i for i, chunk_id in enumerate(self.ids)}
        return {c: float(scores[position[c]]) for c in chunk_ids if c in position}
