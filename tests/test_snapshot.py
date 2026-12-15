"""The in-memory vector backend must rank exactly like the sqlite-vec table it replaces."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from docs_index.demo.assets import build_assets, read_info
from docs_index.search import Filters, retrieve
from docs_index.snapshot import VectorSnapshot
from docs_index.store import Store
from tests.demo_support import make_index
from tests.fake_embedder import FakeEmbedder


def snapshot_store(tmp_path: Path) -> tuple[Store, Store]:
    source = tmp_path / "source.db"
    make_index(source)
    build_assets(source, tmp_path / "assets")
    full = Store.open(source)
    light = Store.open_snapshot(
        tmp_path / "assets" / "index.db", VectorSnapshot.load(tmp_path / "assets" / "vectors.npz")
    )
    return full, light


def test_nearest_matches_vec0(tmp_path: Path) -> None:
    full, light = snapshot_store(tmp_path)
    query = FakeEmbedder("fake-model").embed_query("react app calling my API from another domain")
    expected = full.nearest(query, "fake-model", 2)
    got = light.nearest(query, "fake-model", 2)
    assert [n.chunk.id for n in got] == [n.chunk.id for n in expected]
    assert [round(n.distance, 5) for n in got] == [round(n.distance, 5) for n in expected]
    assert light.nearest(query, "another-model", 2) == []


def test_filters_apply_before_ranking(tmp_path: Path) -> None:
    _, light = snapshot_store(tmp_path)
    query = FakeEmbedder("fake-model").embed_query("cors react")
    (only,) = light.nearest(query, "fake-model", 1, Filters(path_prefix="tasks"))
    assert only.chunk.document == "tasks.md"


def test_similarities_and_models(tmp_path: Path) -> None:
    full, light = snapshot_store(tmp_path)
    ids = [c.id for c in full.chunks()]
    query = FakeEmbedder("fake-model").embed_query("background tasks")
    want = full.similarities(query, "fake-model", ids)
    got = light.similarities(query, "fake-model", [*ids, "unknown"])
    assert got.keys() == want.keys()
    assert all(abs(got[i] - want[i]) < 1e-5 for i in ids)
    assert light.similarities(query, "other", ids) == {}
    assert light.vector_models() == {"fake-model": 2}


def test_retrieve_works_on_the_snapshot(tmp_path: Path) -> None:
    _, light = snapshot_store(tmp_path)
    result = retrieve(light, FakeEmbedder("fake-model"), "CORSMiddleware React app", 3)
    assert result.hits[0].file == "cors.md"


def test_snapshot_store_cannot_write(tmp_path: Path) -> None:
    _, light = snapshot_store(tmp_path)
    with pytest.raises(Exception, match=r"readonly|read-only|query_only|attempt to write"):
        light._db.execute("DELETE FROM chunks")


def test_assets_have_no_vec_table_and_a_stable_fingerprint(tmp_path: Path) -> None:
    source = tmp_path / "source.db"
    make_index(source)
    first = build_assets(source, tmp_path / "a")
    second = build_assets(source, tmp_path / "b")
    assert first.fingerprint == second.fingerprint == read_info(tmp_path / "a").fingerprint
    assert (first.documents, first.chunks) == (2, 2)
    _, light = snapshot_store(tmp_path / "c")
    names = {r[0] for r in light._db.execute("SELECT name FROM sqlite_master")}
    assert "chunk_vectors" not in names


def test_snapshot_validation() -> None:
    with pytest.raises(ValueError, match="no vectors"):
        VectorSnapshot.build("m", [])
    snap = VectorSnapshot.build("m", [("a", np.array([3.0, 4.0], dtype=np.float32).tobytes())])
    assert snap.matrix[0].tolist() == pytest.approx([0.6, 0.8])
    with pytest.raises(ValueError, match="wrong size"):
        snap.nearest([1.0, 0.0, 0.0], 1)
    with pytest.raises(ValueError, match="does not match"):
        VectorSnapshot("m", ("a", "b"), snap.matrix)


def test_snapshot_file_version_is_checked(tmp_path: Path) -> None:
    snap = VectorSnapshot.build("m", [("a", np.ones(2, dtype=np.float32).tobytes())])
    path = tmp_path / "v.npz"
    snap.save(path)
    assert VectorSnapshot.load(path).ids == ("a",)
    np.savez(
        path, version=np.array(99), model=np.array("m"), ids=np.array(["a"]), matrix=snap.matrix
    )
    with pytest.raises(ValueError, match="unsupported"):
        VectorSnapshot.load(path)
