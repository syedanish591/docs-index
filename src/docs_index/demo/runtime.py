"""Everything the demo app needs at run time, built once per Lambda container (or local process)."""

from __future__ import annotations

import importlib
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from docs_index.answer import Answer, EscalationPolicy, answer_question
from docs_index.demo.assets import MODEL_DIR_NAME, VECTORS_NAME, AssetInfo, read_info
from docs_index.demo.payload import Payload, normalise_question
from docs_index.demo.quota import DynamoTable, Limits, MemoryTable, Quota
from docs_index.embeddings import DEFAULT_MODEL, Embedder, FastEmbedder
from docs_index.llm import LLMProvider, build_chain
from docs_index.observability import register_secret, set_query_logging
from docs_index.search import SearchOptions
from docs_index.settings import Settings
from docs_index.snapshot import VectorSnapshot
from docs_index.store import Store

log = logging.getLogger(__name__)

EXAMPLES_NAME = "examples.json"
ABOUT_NAME = "about.json"


@dataclass(slots=True)
class Runtime:
    store: Store
    embedder: Embedder
    llm: LLMProvider | None  # None: no provider has a key, every live question is refused
    strong_llm: LLMProvider | None
    escalation: EscalationPolicy
    threshold: float
    options: SearchOptions
    quota: Quota
    info: AssetInfo
    about: dict[str, Any]
    examples: dict[str, Payload] = field(default_factory=lambda: {})
    example_questions: list[str] = field(default_factory=lambda: [])

    def ask(self, question: str) -> Answer:
        """A live answer: retrieval, one LLM call (rarely two), verified quotes."""
        if self.llm is None:
            raise RuntimeError("no LLM provider is configured")
        return answer_question(
            question,
            self.store,
            self.embedder,
            self.llm,
            threshold=self.threshold,
            options=self.options,
            strong_llm=self.strong_llm,
            escalation=self.escalation,
        )

    def example(self, question: str) -> Payload | None:
        return self.examples.get(normalise_question(question))


def load_examples(path: Path, fingerprint: str) -> tuple[dict[str, Payload], list[str]]:
    """The answers prepared at build time, keyed by normalised question; stale ones are ignored."""
    if not path.is_file():
        return {}, []
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("fingerprint") != fingerprint:
        log.warning("examples.json was made from a different index and is ignored")
        return {}, []
    answers: list[Payload] = data["answers"]
    return (
        {normalise_question(a["question"]): {**a, "source": "example"} for a in answers},
        [a["question"] for a in answers],
    )


def build_runtime(assets: Path, settings: Settings, quota: Quota) -> Runtime:
    """Open the packaged index and model, and the LLM chain the settings describe."""
    info = read_info(assets)
    vectors = VectorSnapshot.load(assets / VECTORS_NAME)
    store = Store.open_snapshot(assets / "index.db", vectors)
    embedder = FastEmbedder(DEFAULT_MODEL, model_path=assets / MODEL_DIR_NAME)
    chain = build_chain(settings)
    strong = build_chain(settings, strong=True) if settings.escalation_enabled else None
    examples, questions = load_examples(assets / EXAMPLES_NAME, info.fingerprint)
    about_file = assets / ABOUT_NAME
    about: dict[str, Any] = (
        json.loads(about_file.read_text(encoding="utf-8")) if about_file.is_file() else {}
    )
    return Runtime(
        store=store,
        embedder=embedder,
        llm=chain if chain.providers else None,
        strong_llm=strong if strong is not None and strong.providers else None,
        escalation=EscalationPolicy(
            settings.escalation_min_similarity, settings.escalation_min_coverage
        ),
        threshold=settings.refusal_threshold,
        options=settings.search_options(),
        quota=quota,
        info=info,
        about=about,
        examples=examples,
        example_questions=questions,
    )


def load_secrets_from_ssm(env: Mapping[str, str]) -> dict[str, str]:
    """Read the SecureString parameters named in ``SSM_*`` variables; returns name -> value."""
    names = {
        "GEMINI_API_KEY": env.get("SSM_GEMINI_API_KEY"),
        "GROQ_API_KEY": env.get("SSM_GROQ_API_KEY"),
        "VISITOR_SALT": env.get("SSM_VISITOR_SALT"),
    }
    wanted = {k: v for k, v in names.items() if v}
    if not wanted:
        return {}
    boto3: Any = importlib.import_module("boto3")  # in the Lambda runtime, not a dependency
    client: Any = boto3.client("ssm")
    response: dict[str, Any] = client.get_parameters(
        Names=list(wanted.values()), WithDecryption=True
    )
    by_name: dict[str, str] = {p["Name"]: p["Value"] for p in response["Parameters"]}
    return {key: by_name[name] for key, name in wanted.items() if name in by_name}


def runtime_from_environment(env: Mapping[str, str] | None = None) -> Runtime:
    """Lambda start-up: secrets from SSM, table from ``TABLE_NAME``, files from ``ASSETS_DIR``."""
    env = os.environ if env is None else env
    secrets = load_secrets_from_ssm(env)
    for value in secrets.values():
        register_secret(value)
    for name in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        if name in secrets:
            os.environ[name] = secrets[name]
    salt = secrets.get("VISITOR_SALT") or env.get("VISITOR_SALT", "")
    set_query_logging(False)
    table_name = env.get("TABLE_NAME")
    if table_name:
        boto3: Any = importlib.import_module("boto3")
        config: Any = importlib.import_module("botocore.config").Config(
            retries={"max_attempts": 2}, connect_timeout=2, read_timeout=3
        )
        client: Any = boto3.client("dynamodb", config=config)
        table: Any = DynamoTable(client, table_name)
    else:
        table = MemoryTable()  # local use: limits apply per process only
    base = Limits()
    limits = Limits(
        visitor_requests=int(env.get("LIMIT_VISITOR_REQUESTS", base.visitor_requests)),
        visitor_answers=int(env.get("LIMIT_VISITOR_ANSWERS", base.visitor_answers)),
        global_requests=int(env.get("LIMIT_GLOBAL_REQUESTS", base.global_requests)),
        global_answers=int(env.get("LIMIT_GLOBAL_ANSWERS", base.global_answers)),
    )
    if table_name and not salt:
        raise RuntimeError("the visitor-hash salt is missing; refusing to start without limits")
    quota = Quota(table, salt or "local-demo-salt", limits)
    assets = Path(env.get("ASSETS_DIR", "assets"))
    return build_runtime(assets, Settings(), quota)
