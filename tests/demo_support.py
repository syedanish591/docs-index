"""Build a tiny demo index (real Store, fake embedder, scripted LLM) for the demo tests."""

from __future__ import annotations

import json
from pathlib import Path

from docs_index.answer import EscalationPolicy
from docs_index.chunker import chunk_blocks
from docs_index.demo.assets import build_assets
from docs_index.demo.quota import Limits, MemoryTable, Quota
from docs_index.demo.runtime import Runtime
from docs_index.llm import LLMProvider
from docs_index.models import Document, DocumentType
from docs_index.parsers.base import Block, BlockKind
from docs_index.search import SearchOptions
from docs_index.snapshot import VectorSnapshot
from docs_index.store import Store, VectorRecord
from tests.fake_embedder import FakeEmbedder

SENTENCE = "Use CORSMiddleware to allow a React app on another domain to call your API."
OTHER = "Background tasks run after the response has been sent to the client."


def make_index(path: Path) -> None:
    store = Store.open(path)
    embedder = FakeEmbedder("fake-model")
    for name, text in (("cors.md", SENTENCE), ("tasks.md", OTHER)):
        chunks = chunk_blocks(
            name, [Block(BlockKind.PARAGRAPH, text, ("Guide", name), paragraph=1)]
        )
        vectors = [
            VectorRecord(c.id, embedder.name, embedder.embed_documents([c.text])[0]) for c in chunks
        ]
        store.save_document(
            Document(name, f"h-{name}", DocumentType.MARKDOWN, len(text), 1), chunks, vectors
        )
    store.close()


def make_runtime(
    tmp_path: Path,
    llm: LLMProvider | None,
    table: MemoryTable | None = None,
    limits: Limits = Limits(),  # noqa: B008
    examples: list[dict[str, object]] | None = None,
) -> Runtime:
    source = tmp_path / "source.db"
    make_index(source)
    info = build_assets(source, tmp_path / "assets")
    store = Store.open_snapshot(
        tmp_path / "assets" / "index.db", VectorSnapshot.load(tmp_path / "assets" / "vectors.npz")
    )
    runtime = Runtime(
        store=store,
        embedder=FakeEmbedder("fake-model"),
        llm=llm,
        strong_llm=None,
        escalation=EscalationPolicy(0.9, 0.9),
        threshold=0.0,
        options=SearchOptions(),
        quota=Quota(table if table is not None else MemoryTable(), "test-salt-123", limits),
        info=info,
        about={"rows": [["a", "b"]]},
    )
    if examples:
        from docs_index.demo.payload import normalise_question

        runtime.examples = {normalise_question(str(e["question"])): e for e in examples}
        runtime.example_questions = [str(e["question"]) for e in examples]
    return runtime


def evidence_reply(chunk_id: str, quote: str = SENTENCE) -> str:
    return json.dumps(
        {
            "status": "full",
            "evidence": [{"chunk_id": chunk_id, "quote": quote}],
            "answer": "Use CORSMiddleware.",
            "missing": "",
            "citations": [chunk_id],
        }
    )
