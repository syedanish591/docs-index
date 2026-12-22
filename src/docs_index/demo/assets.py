"""Turn a normal index into the read-only files the Lambda package carries.

``build_assets`` copies the index without its ``vec0`` table (which needs an SQLite extension that
Lambda lacks), writes the vectors as a numpy snapshot, and records a fingerprint of the content so
the answers prepared at build time can be checked against the index they were made from.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from docs_index.snapshot import VectorSnapshot
from docs_index.store import Store

DB_NAME = "index.db"
VECTORS_NAME = "vectors.npz"
META_NAME = "meta.json"
MODEL_DIR_NAME = "model"


@dataclass(frozen=True, slots=True)
class AssetInfo:
    fingerprint: str  # of the chunk ids (which hash path and text) and the embedding model
    model: str
    documents: int
    chunks: int


def fingerprint(model: str, chunk_ids: list[str]) -> str:
    digest = hashlib.sha256(model.encode())
    for chunk_id in sorted(chunk_ids):
        digest.update(b"\0" + chunk_id.encode())
    return digest.hexdigest()[:16]


def build_assets(index_db: Path, out_dir: Path) -> AssetInfo:
    """Write ``index.db``, ``vectors.npz`` and ``meta.json`` into ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    full = Store.open(index_db)  # needs sqlite-vec: reads the vec0 table and copies the index
    try:
        models = full.vector_models()
        if len(models) != 1:
            raise ValueError(f"expected vectors from exactly one model, found {sorted(models)}")
        (model,) = models
        snapshot = VectorSnapshot.build(model, full.vector_rows(model))
        target = out_dir / DB_NAME
        target.unlink(missing_ok=True)
        full.copy_without_vectors(target)
    finally:
        full.close()
    copy = Store.open_snapshot(target, snapshot)
    try:
        documents, chunks = len(copy.documents()), len(copy.chunk_sizes())
    finally:
        copy.close()
    snapshot.save(out_dir / VECTORS_NAME)
    info = AssetInfo(fingerprint(model, list(snapshot.ids)), model, documents, chunks)
    (out_dir / META_NAME).write_text(json.dumps(asdict(info), indent=2) + "\n", encoding="utf-8")
    return info


def read_info(assets_dir: Path) -> AssetInfo:
    data = json.loads((assets_dir / META_NAME).read_text(encoding="utf-8"))
    return AssetInfo(**data)
