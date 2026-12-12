"""LLM providers: requests, retries, backoff, fallback, caching, settings. No real network."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from docs_index.llm import (
    AllProvidersFailed,
    FallbackChain,
    Message,
    OpenAICompatProvider,
    ProviderError,
    ResponseCache,
    build_chain,
    prompt_hash,
)
from docs_index.settings import Settings
from tests.fake_llm import FakeLLM

MESSAGES = [Message("system", "be brief"), Message("user", "hello")]


def ok(text: str = '{"found": true}') -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


class Server:
    """A mock endpoint that plays a list of responses and records the requests it gets."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses[min(len(self.requests), len(self.responses)) - 1]
        if isinstance(response, Exception):
            raise response
        return response


def provider(
    server: Server, key: str | None = "secret-key", **kwargs: object
) -> tuple[OpenAICompatProvider, list[float]]:
    sleeps: list[float] = []
    options: dict[str, object] = {
        "sleep": sleeps.append,
        "jitter": lambda: 1.0,
        "client": httpx.Client(transport=httpx.MockTransport(server)),
    }
    options.update(kwargs)
    made = OpenAICompatProvider("p", "http://llm.test/v1/", "m-1", key, **options)  # type: ignore[arg-type]
    return made, sleeps


def test_request_shape_and_auth_header() -> None:
    server = Server(ok("hi"))
    llm, _ = provider(server)
    result = llm.complete(MESSAGES)
    assert (result.text, result.provider, result.model, result.cached) == ("hi", "p", "m-1", False)
    request = server.requests[0]
    assert str(request.url) == "http://llm.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer secret-key"
    body = json.loads(request.content)
    assert body["model"] == "m-1" and body["temperature"] == 0
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "hello"},
    ]


def test_no_auth_header_without_a_key_and_no_json_mode_when_off() -> None:
    server = Server(ok("hi"))
    llm, _ = provider(server, key=None)
    llm.complete(MESSAGES, json_mode=False)
    assert "authorization" not in server.requests[0].headers
    assert "response_format" not in json.loads(server.requests[0].content)


def test_rate_limit_is_retried_with_backoff_and_jitter() -> None:
    server = Server(httpx.Response(429), httpx.Response(503), ok("fine"))
    llm, sleeps = provider(server, jitter=lambda: 0.0)
    assert llm.complete(MESSAGES).text == "fine"
    assert len(server.requests) == 3
    assert sleeps == [0.5, 1.0]  # base 1s and 2s, each at 50% with the lowest jitter
    llm, sleeps = provider(Server(httpx.Response(500), ok()), jitter=lambda: 1.0)
    llm.complete(MESSAGES)
    assert sleeps == [1.0]  # full delay with the highest jitter


def test_retry_after_is_honoured() -> None:
    server = Server(httpx.Response(429, headers={"retry-after": "3"}), ok("fine"))
    llm, sleeps = provider(server)
    assert llm.complete(MESSAGES).text == "fine"
    assert sleeps == [3.0]


def test_a_long_retry_after_fails_over_instead_of_waiting() -> None:
    server = Server(httpx.Response(429, headers={"retry-after": "3600"}))
    llm, sleeps = provider(server)
    with pytest.raises(ProviderError, match="HTTP 429") as caught:
        llm.complete(MESSAGES)
    assert caught.value.retryable
    assert len(server.requests) == 1 and sleeps == []


def test_gives_up_after_max_attempts() -> None:
    server = Server(httpx.Response(500, text="boom"))
    llm, sleeps = provider(server, max_attempts=3)
    with pytest.raises(ProviderError, match="HTTP 500: boom"):
        llm.complete(MESSAGES)
    assert len(server.requests) == 3 and len(sleeps) == 2


def test_client_errors_are_not_retried_and_never_echo_the_key() -> None:
    server = Server(httpx.Response(401, text="invalid key"))
    llm, sleeps = provider(server)
    with pytest.raises(ProviderError) as caught:
        llm.complete(MESSAGES)
    assert len(server.requests) == 1 and sleeps == []
    assert not caught.value.retryable
    assert "secret-key" not in str(caught.value)
    assert "secret-key" not in repr(llm)


def test_error_bodies_are_scrubbed_of_keys_and_account_ids() -> None:
    body = (
        "Rate limit for organization `org_01m3p7zk22erz8c10s9ph1hena`; "
        "key secret-key; also gsk_abcdefghijk and AIzaSyABCDEFGH; header Bearer secret-key"
    )
    llm, _ = provider(Server(httpx.Response(403, text=body)))
    with pytest.raises(ProviderError) as caught:
        llm.complete(MESSAGES)
    message = str(caught.value)
    for leaked in ("org_01m3", "secret-key", "gsk_abc", "AIzaSy", "Bearer"):
        assert leaked not in message
    assert message.startswith("HTTP 403: Rate limit for organization")


def test_timeouts_are_retried_but_a_refused_connection_is_not() -> None:
    timed_out = Server(httpx.ReadTimeout("slow"), ok("late"))
    llm, sleeps = provider(timed_out)
    assert llm.complete(MESSAGES).text == "late" and len(sleeps) == 1
    refused = Server(httpx.ConnectError("no"))
    llm, sleeps = provider(refused)
    with pytest.raises(ProviderError, match="cannot connect"):
        llm.complete(MESSAGES)
    assert len(refused.requests) == 1 and sleeps == []
    other = Server(httpx.DecodingError("bad"), ok("x"))
    llm, _ = provider(other)
    assert llm.complete(MESSAGES).text == "x"


@pytest.mark.parametrize(
    "bad",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": "  "}}]}),
    ],
)
def test_malformed_or_empty_responses_are_retried_then_fail(bad: httpx.Response) -> None:
    server = Server(bad)
    llm, _ = provider(server, max_attempts=2)
    with pytest.raises(ProviderError, match=r"malformed|empty"):
        llm.complete(MESSAGES)
    assert len(server.requests) == 2


def test_requests_are_throttled_to_the_minimum_interval() -> None:
    now = [100.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    llm, _ = provider(Server(ok()), min_interval=5.0, clock=lambda: now[0], sleep=sleep)
    llm.complete(MESSAGES)
    assert sleeps == []  # the first request goes straight out
    now[0] += 2.0
    llm.complete(MESSAGES)
    assert sleeps == [pytest.approx(3.0)]  # only the rest of the gap
    now[0] += 10.0
    llm.complete(MESSAGES)
    assert sleeps == [pytest.approx(3.0)]  # long enough since the last one


def test_chain_falls_back_in_order_and_names_who_answered() -> None:
    first = FakeLLM(ProviderError("rate limited", retryable=True), name="gemini", model="g")
    second = FakeLLM("from groq", name="groq", model="q")
    third = FakeLLM("never", name="ollama", model="o")
    result = FallbackChain([first, second, third]).complete(MESSAGES)
    assert (result.text, result.provider, result.model) == ("from groq", "groq", "q")
    assert len(first.calls) == 1 and len(second.calls) == 1 and not third.calls


def test_chain_raises_when_every_provider_fails() -> None:
    chain = FallbackChain(
        [FakeLLM(ProviderError("a down"), name="a"), FakeLLM(ProviderError("b down"), name="b")]
    )
    with pytest.raises(AllProvidersFailed, match="a: a down; b: b down"):
        chain.complete(MESSAGES)
    with pytest.raises(AllProvidersFailed, match="none configured"):
        FallbackChain([]).complete(MESSAGES)
    assert FallbackChain([]).name == "none"


def test_cache_returns_the_stored_reply_without_calling_a_provider(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path / "sub" / "c.db")
    llm = FakeLLM("first", name="gemini", model="g")
    chain = FallbackChain([llm], cache)
    fresh = chain.complete(MESSAGES)
    again = chain.complete(MESSAGES)
    assert (fresh.cached, again.cached) == (False, True)
    assert again.text == "first" and again.provider == "gemini"
    assert again.latency_seconds == fresh.latency_seconds  # the original latency is kept
    assert len(llm.calls) == 1
    other = chain.complete([Message("user", "different")])
    assert not other.cached and len(llm.calls) == 2
    assert chain.name == "gemini" and chain.model == "g"
    cache.close()


def test_cache_is_keyed_by_model_and_found_across_the_chain() -> None:
    cache = ResponseCache(":memory:")
    primary = FakeLLM(ProviderError("rate limited"), name="gemini", model="g")
    backup = FakeLLM("backup reply", name="groq", model="q")
    chain = FallbackChain([primary, backup], cache)
    assert chain.complete(MESSAGES).provider == "groq"
    primary.calls.clear()
    replay = chain.complete(MESSAGES)  # the rerun does not even try gemini again
    assert (replay.cached, replay.provider, len(primary.calls)) == (True, "groq", 0)
    key = prompt_hash(MESSAGES, True)
    assert cache.get(key, "q") is not None and cache.get(key, "g") is None
    assert prompt_hash(MESSAGES, True) != prompt_hash(MESSAGES, False)
    assert prompt_hash(MESSAGES, True) != prompt_hash(MESSAGES[:1], True)


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg,arg-type]


def test_build_chain_skips_providers_without_keys() -> None:
    chain = build_chain(settings(groq_api_key="k"))
    assert [p.name for p in chain.providers] == ["groq", "ollama"]
    both = build_chain(settings(gemini_api_key="g", groq_api_key="k"))
    assert [p.model for p in both.providers] == [
        "gemini-3.5-flash-lite",
        "openai/gpt-oss-20b",
        "phi3:mini",
    ]
    assert [p.name for p in build_chain(settings(llm_providers=["ollama"])).providers] == ["ollama"]


def test_a_blank_key_counts_as_no_key() -> None:
    chain = build_chain(settings(gemini_api_key="", groq_api_key="  "))
    assert [p.name for p in chain.providers] == ["ollama"]


def test_build_chain_rejects_an_unknown_provider() -> None:
    with pytest.raises(ValueError, match="unknown LLM provider 'openai'"):
        build_chain(settings(llm_providers=["openai"]))


def test_build_chain_sends_each_key_only_to_its_own_provider() -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.host] = request.headers.get("authorization")
        return ok("x")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    chain = build_chain(settings(gemini_api_key="G-KEY", groq_api_key="Q-KEY"), client=client)
    for llm in chain.providers:
        llm.complete(MESSAGES)
    assert seen == {
        "generativelanguage.googleapis.com": "Bearer G-KEY",
        "api.groq.com": "Bearer Q-KEY",
        "localhost": None,
    }


def test_settings_read_dotenv_and_hide_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(
        "GEMINI_API_KEY=abc123\nGROQ_MODEL=some/model\nUNRELATED=1\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    loaded = Settings()
    assert isinstance(loaded.gemini_api_key, SecretStr)
    assert loaded.gemini_api_key.get_secret_value() == "abc123"
    assert loaded.groq_model == "some/model"
    assert "abc123" not in repr(loaded) and "abc123" not in str(loaded)
    monkeypatch.setenv("GROQ_MODEL", "from/env")
    assert Settings().groq_model == "from/env"  # the environment beats .env


def test_invalid_settings_are_rejected() -> None:
    with pytest.raises(ValueError, match="llm_max_attempts"):
        settings(llm_max_attempts=0)
    with pytest.raises(ValueError, match="refusal_threshold"):
        settings(refusal_threshold=2)
