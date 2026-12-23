"""Ask one connected folder a question (ADR 0013): the checks, the answer and the history entry.

Order of work, each step refusing before the next one costs anything:

1. the question (length, control characters),
2. the folder exists and has a stored cloud acknowledgement (read from the registry, not from a
   copy in memory, so a missing acknowledgement can never be bypassed),
3. the folder is not being rebuilt and its index holds at least one ready document,
4. one question at a time: a second one gets "busy" instead of burning free-tier quota in parallel,
5. the LLM chain exists and answers; then the answer is saved to the history.

Document text is untrusted: it only ever reaches the model as quoted context inside
``answer_question``; nothing here can call a tool or open a file because of it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from docs_index.answer import EscalationPolicy, answer_question
from docs_index.demo.payload import Payload, QuestionError, clean_question, to_payload
from docs_index.gui.registry import Registry
from docs_index.gui.workspace import WorkspaceManager
from docs_index.llm import AllProvidersFailed, LLMProvider, ProviderError, build_chain
from docs_index.models import Status
from docs_index.search import ModelMismatchError
from docs_index.settings import Settings
from docs_index.store import Store

log = logging.getLogger(__name__)

INDEXING_STATUSES = frozenset({"indexing", "waiting", "starting", "downloading_model"})
NO_KEY_MESSAGE = (
    "No answer service is set up. Add GEMINI_API_KEY (and optionally GROQ_API_KEY) to a .env file "
    "in the docs-index data folder, then stop docs-index ui and start it again. "
    "Searching and indexing work without a key."
)


class AskError(Exception):
    """A question that cannot be answered as sent; ``message`` is safe to show as it is."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass(frozen=True)
class Chains:
    llm: LLMProvider | None
    strong: LLMProvider | None


def build_chains(settings: Settings) -> Chains:
    chain = build_chain(settings)
    strong = build_chain(settings, strong=True) if settings.escalation_enabled else None
    return Chains(
        chain if chain.providers else None,
        strong if strong is not None and strong.providers else None,
    )


class AskService:
    def __init__(
        self,
        registry: Registry,
        manager: WorkspaceManager,
        settings: Settings,
        chains_factory: Callable[[Settings], Chains] = build_chains,
    ) -> None:
        self._registry = registry
        self._manager = manager
        self._settings = settings
        self._chains_factory = chains_factory
        self._chains: Chains | None = None
        self._running = threading.Lock()

    def _llm(self) -> Chains:
        if self._chains is None:  # built once: the providers' request spacing lives in them
            self._chains = self._chains_factory(self._settings)
        return self._chains

    def _has_cloud_key(self) -> bool:
        s = self._settings
        return any(
            key is not None and key.get_secret_value().strip()
            for key in (s.gemini_api_key, s.groq_api_key)
        )

    def ask(self, folder_id: str, raw_question: str) -> Payload:
        try:
            question = clean_question(raw_question)
        except QuestionError as error:
            raise AskError(400, "bad_question", str(error)) from None
        record = self._registry.folder(folder_id)
        if record is None:
            raise AskError(404, "not_found", "No such folder.")
        if not record.cloud_ack_at.strip():
            raise AskError(
                403,
                "cloud_ack_required",
                "This folder has no stored confirmation of the cloud notice, so it cannot be "
                "asked. Remove it and connect it again to confirm.",
            )
        item = self._manager.item(folder_id)
        if item["rebuilding"]:
            raise AskError(
                409, "rebuilding", "This folder is being re-indexed. Answers are unavailable until "
                "it finishes."
            )  # fmt: skip
        if not self._running.acquire(blocking=False):
            raise AskError(
                429, "busy", "Another question is still being answered. Try again in a moment."
            )
        try:
            return self._answer(folder_id, question, bool(item["status"] in INDEXING_STATUSES))
        finally:
            self._running.release()

    def _answer(self, folder_id: str, question: str, partial_index: bool) -> Payload:
        started = time.perf_counter()
        settings = self._settings
        try:
            store = Store.open_readonly(self._manager.index_path(folder_id))
        except Exception:  # no index file yet, or it is being created
            raise AskError(409, "not_ready", "Nothing from this folder is indexed yet.") from None
        try:
            if store.status_counts()[Status.READY.value] == 0:
                raise AskError(409, "not_ready", "Nothing from this folder is indexed yet.")
            chains = self._llm()
            if chains.llm is None:
                raise AskError(503, "no_key", NO_KEY_MESSAGE)
            try:
                answer = answer_question(
                    question,
                    store,
                    self._manager.shared_embedder,
                    chains.llm,
                    threshold=settings.refusal_threshold,
                    options=settings.search_options(),
                    strong_llm=chains.strong,
                    escalation=EscalationPolicy(
                        settings.escalation_min_similarity, settings.escalation_min_coverage
                    ),
                )
            except (AllProvidersFailed, ProviderError) as error:
                log.warning("no provider answered: %s", type(error).__name__)
                if not self._has_cloud_key():
                    raise AskError(503, "no_key", NO_KEY_MESSAGE) from None
                raise AskError(
                    502,
                    "provider_failed",
                    "No answer service responded (the free tiers may be busy or out of quota). "
                    "Try again in a minute.",
                ) from None
            except ModelMismatchError:
                raise AskError(
                    409,
                    "model_mismatch",
                    "This folder was indexed with another embedding model. Re-index it.",
                ) from None
        finally:
            store.close()
        elapsed = round(time.perf_counter() - started, 2)
        payload: dict[str, Any] = to_payload(answer)
        payload["folder"] = folder_id
        payload["partial_index"] = partial_index
        payload["details"] = {
            # The number the refusal rule looks at, next to the rule (plan, Risks and defaults).
            "best_similarity": round(answer.top_score, 4),
            "threshold": settings.refusal_threshold,
            "answered_by": answer.provider,
            "model": answer.model,
            "llm_calls": answer.llm_calls,
            "llm_seconds": round(answer.latency_seconds, 2),
            "total_seconds": elapsed,
            "escalated": answer.escalated,
        }
        payload["history_id"] = self._registry.add_history(folder_id, question, payload)
        return payload
