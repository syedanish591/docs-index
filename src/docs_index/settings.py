"""Configuration: environment variables and ``.env``, validated once by pydantic-settings.

API keys are ``SecretStr``, so printing or logging a ``Settings`` shows ``**********``, never the
key. Model names, URLs, timeouts and the refusal threshold are plain settings so nothing about a
provider is hard-coded in the code that uses it.
"""

from __future__ import annotations

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from docs_index.http_layer import HttpLimits
from docs_index.rerank import DEFAULT_RERANK_MODEL
from docs_index.search import CHANGELOG_WORDS, DEFAULT_WHOLE_LEAD, SearchOptions

# Every provider speaks the OpenAI-compatible chat completions protocol (checked 2026-12-13).
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
OLLAMA_BASE_URL = "http://localhost:11434/v1"

# Chosen from each provider's /models list on 2026-12-13; gemini-2.5-flash answers 404 for new
# users. Override in .env when a provider retires a model.
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
DEFAULT_OLLAMA_MODEL = "phi3:mini"
# The stronger models used for the one escalation retry (ADR 0010); both are on the free tiers.
DEFAULT_GEMINI_STRONG_MODEL = "gemini-3.5-flash"
DEFAULT_GROQ_STRONG_MODEL = "openai/gpt-oss-120b"

# Best retrieval cosine similarity below which no answer is attempted: the highest value (on a 0.02
# grid) that wrongly refuses no answerable dev question. Tuned on the dev questions only
# (eval/tune_threshold.py, ADR 0006). It is tied to the default embedding model.
DEFAULT_REFUSAL_THRESHOLD = 0.66
# Retrieval confidence that justifies the escalation retry: no unanswerable dev question reaches it
# (their best is 0.78; 0.02 of margin), 14 of 33 answerable ones do (eval/tune_escalation.py).
DEFAULT_ESCALATION_SIMILARITY = 0.80
DEFAULT_ESCALATION_COVERAGE = 0.4


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    gemini_model: str = DEFAULT_GEMINI_MODEL
    groq_model: str = DEFAULT_GROQ_MODEL
    ollama_model: str = DEFAULT_OLLAMA_MODEL
    gemini_base_url: str = GEMINI_BASE_URL
    groq_base_url: str = GROQ_BASE_URL
    ollama_base_url: str = OLLAMA_BASE_URL

    # The order is the fallback order; a provider without a key is skipped.
    llm_providers: list[str] = Field(default_factory=lambda: ["gemini", "groq", "ollama"])
    llm_timeout_seconds: float = Field(default=30.0, gt=0)
    ollama_timeout_seconds: float = Field(default=120.0, gt=0)  # a 3-4B model on a CPU is slow
    llm_max_attempts: int = Field(default=3, ge=1, le=10)
    # Minimum gap between two requests to one provider, to stay inside free-tier rate limits.
    # Groq's free tier allows 8,000 tokens a minute for the default model (measured 2026-12-13);
    # a prompt is about 2,500 tokens, so about 3 requests a minute. The gap only applies between
    # requests in one process: a single `ask` never waits.
    gemini_min_interval_seconds: float = Field(default=4.0, ge=0)
    groq_min_interval_seconds: float = Field(default=20.0, ge=0)
    ollama_min_interval_seconds: float = Field(default=0.0, ge=0)

    # Bearer token for the HTTP transport; blank counts as unset. At least 16 characters.
    mcp_token: SecretStr | None = None
    mcp_host: str = "127.0.0.1"
    mcp_port: int = Field(default=8765, ge=1, le=65535)
    # HTTP protection (docs/security.md). One client is one peer address; set TRUST_FORWARDED_FOR
    # only behind a proxy that appends the real address (Cloud Run does).
    http_max_body_bytes: int = Field(default=64 * 1024, ge=1024, le=10 * 1024 * 1024)
    http_requests_per_minute: float = Field(default=120.0, gt=0)
    http_rate_burst: int = Field(default=30, ge=1)
    trust_forwarded_for: bool = False

    # "json" (one object per line, for servers) or "text" (for reading in a terminal).
    log_format: str = Field(default="json", pattern="^(json|text)$")
    log_level: str = Field(default="INFO", pattern="^(DEBUG|INFO|WARNING|ERROR)$")

    refusal_threshold: float = Field(default=DEFAULT_REFUSAL_THRESHOLD, ge=-1, le=1)

    # Search pipeline (ADR 0009). The RRF weight is a fallback: 1.0 treats the keyword and vector
    # lists equally; above 1.0 the vector list counts more (it lowered hit rate on the dev set).
    rrf_vector_weight: float = Field(default=1.0, gt=0)
    decompose_questions: bool = True
    # Multi-part questions: words that mark a changelog document by its path (a "which version"
    # part also searches those alone; [] turns that off), and how many of the whole question's best
    # hits come first. The defaults were chosen on the FastAPI dev set (ADR 0009 addendum); a
    # corpus with another layout may need its own words, e.g. CHANGELOG_PATH_PATTERNS='["news"]'.
    changelog_path_patterns: list[str] = Field(default_factory=lambda: list(CHANGELOG_WORDS))
    whole_question_lead: int = Field(default=DEFAULT_WHOLE_LEAD, ge=0, le=20)

    # When the model answers "none" although retrieval looks confident, ask the stronger models once
    # more. Confidence = best vector similarity and share of the question's words found in the
    # sources, both tuned on the dev set (eval/tune_escalation.py, ADR 0010).
    gemini_strong_model: str = DEFAULT_GEMINI_STRONG_MODEL
    groq_strong_model: str = DEFAULT_GROQ_STRONG_MODEL
    escalation_enabled: bool = True
    escalation_min_similarity: float = Field(default=DEFAULT_ESCALATION_SIMILARITY, ge=0, le=1)
    escalation_min_coverage: float = Field(default=DEFAULT_ESCALATION_COVERAGE, ge=0, le=1)

    def http_limits(self) -> HttpLimits:
        return HttpLimits(
            max_body_bytes=self.http_max_body_bytes,
            requests_per_minute=self.http_requests_per_minute,
            burst=self.http_rate_burst,
            trust_forwarded_for=self.trust_forwarded_for,
        )

    def search_options(self) -> SearchOptions:
        """The search pipeline these settings describe."""
        return SearchOptions(
            vector_weight=self.rrf_vector_weight,
            decompose=self.decompose_questions,
            whole_lead=self.whole_question_lead,
            changelog_paths=tuple(w for w in self.changelog_path_patterns if w.strip()),
        )

    # Cross-encoder rescoring of the best fused candidates. Off by default: on the dev set it cost
    # 0.4 to 1.7 s a query and did not improve hit rate or location hit (ADR 0009).
    rerank_enabled: bool = False
    rerank_model: str = DEFAULT_RERANK_MODEL
