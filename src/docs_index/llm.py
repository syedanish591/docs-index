"""LLM providers behind one interface, with retries, fallback and a response cache.

Gemini, Groq and Ollama all expose the OpenAI-compatible ``/chat/completions`` endpoint, so one
small ``httpx`` client class serves all three; only the base URL, model and key differ. No vendor
SDKs. ``FallbackChain`` tries the providers in order and moves on when one fails after its retries
(rate limit, server error, timeout, bad key, model gone) and says which one answered.

Keys are only ever sent in the ``Authorization`` header. They are never logged, never put in an
error message and are not part of any ``repr``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, cast

import httpx
from pydantic import SecretStr

from docs_index.observability import SECRET_SHAPES, log_event
from docs_index.settings import Settings

log = logging.getLogger(__name__)

DEFAULT_CACHE = Path(".docs-index/llm-cache.db")
_BODY_EXCERPT = 200  # characters of an error body to keep in a message
# Error bodies can echo account identifiers or key fragments; none of that belongs in a log line.


@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    provider: str
    model: str
    latency_seconds: float  # of the request that produced the text (original, if cached)
    cached: bool = False
    prompt_tokens: int = 0  # as reported by the provider; 0 when it reports none or on a cache hit
    completion_tokens: int = 0


class ProviderError(Exception):
    """One provider could not answer. ``retryable``: asking the same provider again may work."""

    def __init__(
        self, message: str, *, retryable: bool = False, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


class AllProvidersFailed(Exception):
    """Every provider in the chain failed (or none is configured)."""

    def __init__(self, errors: Sequence[str]) -> None:
        super().__init__("no LLM provider answered: " + ("; ".join(errors) or "none configured"))
        self.errors = list(errors)


class LLMProvider(Protocol):
    """Anything that turns chat messages into text."""

    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str: ...

    def complete(self, messages: Sequence[Message], *, json_mode: bool = True) -> Completion: ...


class OpenAICompatProvider:
    """A chat-completions endpoint spoken to with plain HTTP."""

    def __init__(
        self,
        name: str,
        base_url: str,
        model: str,
        api_key: str | None = None,
        *,
        timeout: float = 30.0,
        max_attempts: int = 3,
        min_interval: float = 0.0,
        max_wait: float = 10.0,
        backoff_base: float = 1.0,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._name, self._model = name, model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._timeout = timeout
        self._max_attempts = max_attempts
        self._min_interval = min_interval
        self._max_wait = max_wait
        self._backoff_base = backoff_base
        self._client = client or httpx.Client()
        self._sleep, self._clock, self._jitter = sleep, clock, jitter
        self._last_request: float | None = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def model(self) -> str:
        return self._model

    def __repr__(self) -> str:  # never show the key
        return f"OpenAICompatProvider({self._name!r}, model={self._model!r})"

    def complete(self, messages: Sequence[Message], *, json_mode: bool = True) -> Completion:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": 0,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        for attempt in range(1, self._max_attempts + 1):
            self._throttle()
            started = self._clock()
            try:
                text, prompt_tokens, completion_tokens = self._request(payload)
            except ProviderError as error:
                wait = self._wait(attempt, error)
                if wait is None:
                    raise
                log.warning(
                    "%s: %s (attempt %d of %d), retrying in %.1fs",
                    self._name, error, attempt, self._max_attempts, wait,
                )  # fmt: skip
                self._sleep(wait)
                continue
            return Completion(
                text, self._name, self._model, self._clock() - started, False,
                prompt_tokens, completion_tokens,
            )  # fmt: skip
        raise AssertionError("unreachable")  # pragma: no cover

    def _throttle(self) -> None:
        if self._last_request is not None and self._min_interval > 0:
            remaining = self._min_interval - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()

    def _wait(self, attempt: int, error: ProviderError) -> float | None:
        """Seconds to wait before another attempt, or None to give up and let the chain move on."""
        if not error.retryable or attempt >= self._max_attempts:
            return None
        if error.retry_after is not None:
            # A server asking for a long pause (a daily quota) will not be sat out: fail over.
            return error.retry_after if error.retry_after <= self._max_wait else None
        delay = min(self._max_wait, self._backoff_base * 2 ** (attempt - 1))
        return delay * (0.5 + self._jitter() / 2)  # 50-100% of the delay, so clients spread out

    def _redact(self, text: str) -> str:
        if self._api_key:
            text = text.replace(self._api_key, "***")
        return SECRET_SHAPES.sub("***", text)

    def _request(self, payload: dict[str, Any]) -> tuple[str, int, int]:
        try:
            response = self._client.post(
                self._url, json=payload, headers=self._headers, timeout=self._timeout
            )
        except httpx.ConnectError as error:
            raise ProviderError(f"cannot connect to {self._url}") from error
        except httpx.TimeoutException as error:
            raise ProviderError(f"timed out after {self._timeout:g}s", retryable=True) from error
        except httpx.HTTPError as error:
            raise ProviderError(f"network error: {type(error).__name__}", retryable=True) from error
        status = response.status_code
        if status >= 400:
            excerpt = self._redact(" ".join(response.text.split()))[:_BODY_EXCERPT]
            retryable = status in (408, 429) or status >= 500
            raise ProviderError(
                f"HTTP {status}: {excerpt}",
                retryable=retryable,
                retry_after=_retry_after(response) if retryable else None,
            )
        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise ProviderError("malformed response", retryable=True) from error
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("empty response", retryable=True)
        usage: dict[str, object] = {}
        if isinstance(body, dict):
            reported = cast("dict[str, object]", body).get("usage")
            if isinstance(reported, dict):
                usage = cast("dict[str, object]", reported)
        return content, _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return max(0.0, float(response.headers["retry-after"]))
    except (KeyError, ValueError):
        return None


def prompt_hash(messages: Sequence[Message], json_mode: bool) -> str:
    canonical = json.dumps(
        {"messages": [[m.role, m.content] for m in messages], "json": json_mode},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ResponseCache:
    """Responses keyed by prompt hash + model, so re-running an evaluation costs nothing.

    Only the prompt text (which the corpus already makes public) and the reply are stored.
    """

    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS responses (prompt_hash TEXT NOT NULL, model TEXT NOT NULL,"
            " provider TEXT NOT NULL, text TEXT NOT NULL, latency REAL NOT NULL,"
            " PRIMARY KEY (prompt_hash, model))"
        )

    def get(self, key: str, model: str) -> Completion | None:
        row = self._db.execute(
            "SELECT provider, text, latency FROM responses WHERE prompt_hash = ? AND model = ?",
            (key, model),
        ).fetchone()
        return Completion(row[1], row[0], model, row[2], cached=True) if row else None

    def put(self, key: str, completion: Completion) -> None:
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO responses VALUES (?, ?, ?, ?, ?)",
                (
                    key,
                    completion.model,
                    completion.provider,
                    completion.text,
                    completion.latency_seconds,
                ),
            )

    def close(self) -> None:
        self._db.close()


@dataclass
class FallbackChain:
    """Try each provider in order until one answers. Satisfies ``LLMProvider`` structurally."""

    providers: Sequence[LLMProvider]
    cache: ResponseCache | None = None

    @property
    def name(self) -> str:
        return "+".join(p.name for p in self.providers) or "none"

    @property
    def model(self) -> str:
        return ",".join(p.model for p in self.providers)

    def complete(self, messages: Sequence[Message], *, json_mode: bool = True) -> Completion:
        key = prompt_hash(messages, json_mode)
        if self.cache is not None:
            for provider in self.providers:  # any provider's earlier answer will do
                if (hit := self.cache.get(key, provider.model)) is not None:
                    log_event(log, "llm_call", provider=hit.provider, model=hit.model, cached=True)
                    return hit
        errors: list[str] = []
        for provider in self.providers:
            try:
                completion = provider.complete(messages, json_mode=json_mode)
            except ProviderError as error:
                log.warning("%s failed, falling back: %s", provider.name, error)
                errors.append(f"{provider.name}: {error}")
                continue
            log_event(
                log, "llm_call",
                provider=completion.provider, model=completion.model,
                latency_ms=round(completion.latency_seconds * 1000),
                prompt_tokens=completion.prompt_tokens,
                completion_tokens=completion.completion_tokens,
                fallbacks=len(errors),
            )  # fmt: skip
            if self.cache is not None:
                self.cache.put(key, completion)
            return completion
        raise AllProvidersFailed(errors)


def build_chain(
    settings: Settings,
    cache: ResponseCache | None = None,
    client: httpx.Client | None = None,
    *,
    strong: bool = False,
) -> FallbackChain:
    """The configured providers in order; Gemini and Groq are skipped when they have no key.

    ``strong`` builds the chain used for the one escalation retry: the same providers with their
    stronger models, and no local Ollama model (it is the weakest, not a stronger second opinion).
    """
    s = settings
    gemini_model = s.gemini_strong_model if strong else s.gemini_model
    groq_model = s.groq_strong_model if strong else s.groq_model
    # name -> (base url, model, key or None, timeout, minimum seconds between requests)
    table: dict[str, tuple[str, str, SecretStr | None, float, float]] = {
        "gemini": (s.gemini_base_url, gemini_model, s.gemini_api_key, s.llm_timeout_seconds,
                   s.gemini_min_interval_seconds),
        "groq": (s.groq_base_url, groq_model, s.groq_api_key, s.llm_timeout_seconds,
                 s.groq_min_interval_seconds),
        "ollama": (s.ollama_base_url, s.ollama_model, None, s.ollama_timeout_seconds,
                   s.ollama_min_interval_seconds),
    }  # fmt: skip
    providers: list[LLMProvider] = []
    for name in s.llm_providers:
        if strong and name == "ollama":
            continue
        if name not in table:
            raise ValueError(f"unknown LLM provider {name!r}; expected one of {sorted(table)}")
        url, model, key, timeout, interval = table[name]
        if name != "ollama" and (key is None or not key.get_secret_value().strip()):
            log.info("%s skipped: no API key configured", name)
            continue
        providers.append(
            OpenAICompatProvider(
                name,
                url,
                model,
                key.get_secret_value() if key is not None else None,
                timeout=timeout,
                max_attempts=s.llm_max_attempts,
                min_interval=interval,
                client=client,
            )
        )
    return FallbackChain(providers, cache)
