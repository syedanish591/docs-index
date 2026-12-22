"""The demo's HTTP behaviour with a real (tiny) index and a scripted model."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docs_index.demo.app import create_app
from docs_index.demo.quota import Limits, MemoryTable
from docs_index.llm import ProviderError
from docs_index.store import Store
from tests.demo_support import SENTENCE, evidence_reply, make_runtime
from tests.fake_llm import FakeLLM

ASK = "/api/ask"
Q = "How do I let my React app on another domain call the API?"


def chunk_id(path: Path) -> str:
    return next(c.id for c in Store.open_readonly(path).chunks() if c.document == "cors.md")


@pytest.fixture
def source_id(tmp_path: Path) -> str:
    from tests.demo_support import make_index

    make_index(tmp_path / "s.db")
    return chunk_id(tmp_path / "s.db")


def client_for(tmp_path: Path, llm: FakeLLM | None, **kw: object) -> tuple[TestClient, object]:
    runtime = make_runtime(tmp_path, llm, **kw)  # type: ignore[arg-type]
    return TestClient(create_app(runtime)), runtime


def test_a_live_answer_has_verified_citations_and_is_then_cached(
    tmp_path: Path, source_id: str
) -> None:
    llm = FakeLLM(evidence_reply(source_id))
    client, _ = client_for(tmp_path, llm)
    first = client.post(ASK, json={"question": Q})
    assert first.status_code == 200
    body = first.json()
    assert body["status"] == "full" and body["source"] == "live" and body["found"]
    (citation,) = body["citations"]
    assert citation["file"] == "cors.md" and citation["quotes"] == [SENTENCE]
    second = client.post(ASK, json={"question": Q.lower().rstrip("?")})
    assert second.json()["source"] == "cache" and len(llm.calls) == 1


def test_example_questions_cost_nothing(tmp_path: Path) -> None:
    table = MemoryTable()
    example = {"question": "What is CORS?", "status": "full", "answer": "x", "citations": []}
    client, _ = client_for(tmp_path, FakeLLM("{}"), table=table, examples=[example])
    response = client.post(ASK, json={"question": "what is cors"})
    assert response.json()["source"] == "example"
    assert table.counters == {} and table.values == {}
    info = client.get("/api/info").json()
    assert info["examples"] == ["What is CORS?"] and info["live"] is True


def test_per_visitor_limit_gives_a_polite_429(tmp_path: Path, source_id: str) -> None:
    llm = FakeLLM(evidence_reply(source_id))
    client, _ = client_for(tmp_path, llm, limits=Limits(visitor_answers=1))
    assert client.post(ASK, json={"question": Q}).status_code == 200
    blocked = client.post(ASK, json={"question": "A different question about the same docs?"})
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "visitor_limit"
    assert "tomorrow" in blocked.json()["message"] and blocked.headers["retry-after"]
    assert len(llm.calls) == 1  # the refused question never reached the model


def test_global_limit_blocks_every_visitor(tmp_path: Path, source_id: str) -> None:
    client, _ = client_for(
        tmp_path, FakeLLM(evidence_reply(source_id)), limits=Limits(global_answers=0)
    )
    response = client.post(ASK, json={"question": Q})
    assert response.status_code == 429 and response.json()["error"] == "global_limit"


def test_provider_outage_is_a_503_and_refunds_the_slot(tmp_path: Path) -> None:
    llm = FakeLLM(ProviderError("down"))
    table = MemoryTable()
    client, _ = client_for(tmp_path, llm, table=table, limits=Limits(visitor_answers=1))
    response = client.post(ASK, json={"question": Q})
    assert response.status_code == 503
    assert all(v == 0 for k, v in table.counters.items() if k.startswith("llm"))
    assert not any(k.startswith("cache#") for k in table.values)


def test_no_llm_configured_means_examples_only(tmp_path: Path) -> None:
    client, _ = client_for(tmp_path, None)
    assert client.post(ASK, json={"question": Q}).status_code == 503
    assert client.get("/api/info").json()["live"] is False


@pytest.mark.parametrize(
    "payload", [{}, {"question": ""}, {"question": "x" * 700}, {"question": "ok?", "extra": 1}]
)
def test_bad_input_is_rejected_without_work(tmp_path: Path, payload: dict[str, object]) -> None:
    llm = FakeLLM("{}")
    client, _ = client_for(tmp_path, llm)
    assert client.post(ASK, json=payload).status_code in (400, 422)
    assert llm.calls == []


def test_oversized_body_is_refused_early(tmp_path: Path) -> None:
    client, _ = client_for(tmp_path, FakeLLM("{}"))
    response = client.post(ASK, content=b"x" * 5000, headers={"content-type": "application/json"})
    assert response.status_code == 413


def test_source_preview_and_its_validation(tmp_path: Path, source_id: str) -> None:
    client, _ = client_for(tmp_path, FakeLLM("{}"))
    ok = client.get(f"/api/source/{source_id}")
    assert ok.status_code == 200
    assert ok.json()["file"] == "cors.md" and SENTENCE in ok.json()["text"]
    assert ok.json()["location"] == "Guide > cors.md"
    assert client.get("/api/source/" + "0" * 20).status_code == 404
    assert client.get("/api/source/" + "z" * 20).status_code == 404
    assert client.get("/api/source/short").status_code == 422
    assert client.get("/api/source/..%2F..%2Fetc%2Fpasswd").status_code in (404, 422)


def test_page_assets_and_security_headers(tmp_path: Path) -> None:
    client, _ = client_for(tmp_path, FakeLLM("{}"))
    page = client.get("/")
    assert page.status_code == 200 and "Ask a question" in page.text
    assert "text/html" in page.headers["content-type"]
    csp = page.headers["content-security-policy"]
    assert (
        "script-src 'self'" in csp
        and "unsafe-inline" not in csp
        and "frame-ancestors 'none'" in csp
    )
    assert page.headers["x-content-type-options"] == "nosniff"
    assert "<script>" not in page.text and " onclick=" not in page.text
    assert client.get("/app.js").status_code == 200 and client.get("/app.css").status_code == 200
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404
    health = client.get("/health").json()
    assert health["status"] == "ok"  # includes a canary search through model, index and vectors


def test_startup_failure_is_a_503_not_a_traceback() -> None:
    def broken() -> object:
        raise RuntimeError("secret detail")

    client = TestClient(create_app(broken))  # type: ignore[arg-type]
    health = client.get("/health")
    assert health.status_code == 503 and "secret" not in health.text


def test_answers_never_contain_chunk_text_beyond_verified_quotes(
    tmp_path: Path, source_id: str
) -> None:
    llm = FakeLLM(evidence_reply(source_id, "an invented quote the source never says"))
    client, _ = client_for(tmp_path, llm)
    body = client.post(ASK, json={"question": Q}).json()
    assert body["status"] == "none" and body["citations"] == []
