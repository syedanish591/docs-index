"""A scripted LLM provider for unit tests: no network, no keys."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence

from docs_index.llm import Completion, Message, ProviderError

Reply = str | ProviderError | Callable[[Sequence[Message]], str]


class FakeLLM:
    """Returns scripted replies in order (the last one repeats) and records every call."""

    def __init__(self, *replies: Reply, name: str = "fake", model: str = "fake-1") -> None:
        self._replies = list(replies)
        self._name, self._model = name, model
        self.calls: list[list[Message]] = []

    @property
    def name(self) -> str:
        return self._name

    @property
    def model(self) -> str:
        return self._model

    def complete(self, messages: Sequence[Message], *, json_mode: bool = True) -> Completion:
        self.calls.append(list(messages))
        reply = self._replies[min(len(self.calls), len(self._replies)) - 1]
        if isinstance(reply, ProviderError):
            raise reply
        text = reply(messages) if callable(reply) else reply
        return Completion(text, self._name, self._model, 0.5)


def reply_json(found: bool, answer: str = "", citations: Sequence[str] = ()) -> str:
    return json.dumps({"found": found, "answer": answer, "citations": list(citations)})
