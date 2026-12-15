"""Lambda start-up: secrets from SSM, the Function URL event shape, and who counts as a visitor."""

from __future__ import annotations

import json
import os
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import docs_index.demo.handler as handler_module
from docs_index.demo import runtime as runtime_module
from docs_index.demo.assets import build_assets
from docs_index.observability import current_request_id, query_for_log, set_query_logging
from tests.demo_support import make_index
from tests.fake_embedder import FakeEmbedder


def url_event(
    method: str, path: str, ip: str, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    headers = {
        "content-type": "application/json",
        "x-forwarded-for": "9.9.9.9",
        "host": "x.lambda-url",
    }
    return {
        "version": "2.0",
        "rawPath": path,
        "rawQueryString": "",
        "headers": headers,
        "requestContext": {
            "http": {
                "method": method,
                "path": path,
                "protocol": "HTTP/1.1",
                "sourceIp": ip,
                "userAgent": "test",
            },
            "stage": "$default",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


class FakeSSM:
    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []

    def get_parameters(self, **kw: Any) -> dict[str, Any]:
        self.asked.append(kw)
        return {"Parameters": [{"Name": n, "Value": f"value-of-{n}-xxxxxxxx"} for n in kw["Names"]]}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    monkeypatch.chdir(tmp_path)  # so a developer's .env is never read
    for name in ("GEMINI_API_KEY", "GROQ_API_KEY", "TABLE_NAME", "VISITOR_SALT"):
        monkeypatch.delenv(name, raising=False)
    make_index(tmp_path / "source.db")
    build_assets(tmp_path / "source.db", tmp_path / "assets")
    monkeypatch.setattr(runtime_module, "FastEmbedder", lambda *a, **k: FakeEmbedder("fake-model"))
    monkeypatch.setattr(handler_module, "_adapter", None)
    monkeypatch.setenv("ASSETS_DIR", str(tmp_path / "assets"))
    monkeypatch.setenv("VISITOR_SALT", "a-long-enough-salt")
    monkeypatch.setenv("LIMIT_VISITOR_REQUESTS", "1")
    monkeypatch.setenv("LLM_PROVIDERS", '["gemini","groq"]')
    yield {}
    set_query_logging(True)
    for name in ("GEMINI_API_KEY", "GROQ_API_KEY"):  # runtime_from_environment sets these itself
        os.environ.pop(name, None)


def test_function_url_event_is_served_and_the_page_has_its_headers(env: dict[str, str]) -> None:
    response = handler_module.handler(url_event("GET", "/health", "1.1.1.1"), None)
    assert response["statusCode"] == 200 and json.loads(response["body"])["status"] == "ok"
    page = handler_module.handler(url_event("GET", "/", "1.1.1.1"), None)
    assert page["statusCode"] == 200
    assert "default-src 'none'" in page["headers"]["content-security-policy"]


def test_visitor_is_the_function_url_source_ip_not_a_header_the_client_sets(
    env: dict[str, str],
) -> None:
    ask = {"question": "How do I allow another domain to call my API?"}
    first = handler_module.handler(url_event("POST", "/api/ask", "1.1.1.1", ask), None)
    again = handler_module.handler(
        url_event("POST", "/api/ask", "1.1.1.1", {"question": "A second, different question?"}),
        None,
    )
    other = handler_module.handler(url_event("POST", "/api/ask", "2.2.2.2", ask), None)
    assert first["statusCode"] == 503  # counted, then refused: no LLM key in this test
    assert again["statusCode"] == 429
    assert other["statusCode"] == 503  # a different address has its own share
    assert "9.9.9.9" not in json.dumps([first, again, other])


def test_keys_come_from_ssm_and_are_registered_as_secrets(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ssm = FakeSSM()
    fake = types.SimpleNamespace(client=lambda name, **kw: ssm)
    monkeypatch.setitem(sys.modules, "boto3", fake)
    monkeypatch.setenv("SSM_GEMINI_API_KEY", "/demo/gemini")
    monkeypatch.setenv("SSM_VISITOR_SALT", "/demo/salt")
    monkeypatch.delenv("VISITOR_SALT")
    runtime = runtime_module.runtime_from_environment()
    assert ssm.asked[0]["WithDecryption"] is True
    assert sorted(ssm.asked[0]["Names"]) == ["/demo/gemini", "/demo/salt"]
    assert runtime.llm is not None  # the Gemini key was found and a provider built
    assert runtime.quota.visitor("1.1.1.1")  # the salt was accepted
    assert os.environ["GEMINI_API_KEY"] == "value-of-/demo/gemini-xxxxxxxx"


def test_questions_are_not_logged_in_the_demo(env: dict[str, str]) -> None:
    runtime_module.runtime_from_environment()
    text = query_for_log("a secret-ish question about passwords")
    assert "secret" not in text and text.startswith("sha256:")
    assert current_request_id() is None


def test_stale_examples_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "examples.json"
    path.write_text(json.dumps({"fingerprint": "old", "answers": [{"question": "q?"}]}))
    assert runtime_module.load_examples(path, "new") == ({}, [])
    assert runtime_module.load_examples(tmp_path / "missing.json", "new") == ({}, [])
    answers, questions = runtime_module.load_examples(path, "old")
    assert questions == ["q?"] and answers["q"]["source"] == "example"


def test_no_ssm_names_means_no_aws_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "boto3", None)  # an import would fail
    assert runtime_module.load_secrets_from_ssm({}) == {}


def test_a_deployment_without_a_salt_refuses_to_start(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Dynamo:
        pass

    fake = types.SimpleNamespace(client=lambda name, **kw: Dynamo())
    monkeypatch.setitem(sys.modules, "boto3", fake)
    monkeypatch.setitem(
        sys.modules, "botocore.config", types.SimpleNamespace(Config=lambda **kw: None)
    )
    monkeypatch.delenv("VISITOR_SALT")
    monkeypatch.setenv("TABLE_NAME", "t")
    with pytest.raises(RuntimeError, match="salt"):
        runtime_module.runtime_from_environment()
