"""Structured JSON logs with request ids, and the rules that keep secrets and text out of them.

One line per event, one JSON object per line, on stderr (stdout belongs to the MCP protocol on
stdio). Every line carries ``ts``, ``level``, ``logger``, ``event`` and, inside a request, the
``request_id`` that ties a search, its LLM call and its HTTP request together.

What may be logged is decided here, not at each call site:

* fields named like document text or credentials (``text``, ``content``, ``prompt``, ``token``,
  ``api_key``, ``authorization`` ...) are replaced by ``[redacted]`` whatever their value;
* every string is cut to ``MAX_FIELD_CHARS`` and scrubbed of anything shaped like an API key or a
  bearer token, and of any secret registered with ``register_secret`` (the configured MCP token and
  API keys), so a value that slips into a message is still masked;
* the query is logged (cut to ``MAX_QUERY_LOG_CHARS``): it is the user's own input and the main
  thing needed to debug retrieval. Chosen chunks are logged as id, file, location and score only.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import re
import secrets
import sys
from collections.abc import Generator, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, TextIO, cast

MAX_FIELD_CHARS = 300
MAX_QUERY_LOG_CHARS = 200
MAX_LIST_ITEMS = 50
REDACTED = "[redacted]"

# Field names that can carry document text, prompts or credentials. Matched on the whole name or any
# underscore-separated part of it ("api_key", "auth_token", "chunk_text"), so a new field with such
# a name is masked without anyone remembering to list it.
_FORBIDDEN_PARTS = frozenset(
    {
        "text", "content", "prompt", "messages", "quote", "snippet", "body", "answer",
        "token", "secret", "password", "authorization", "cookie", "key", "credentials",
    }
)  # fmt: skip
# Names that contain a forbidden part but are safe: counts and ids, never values.
_ALLOWED_FIELDS = frozenset(
    {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "chunk_ids",
        "answer_status",
        "key_count",
    }
)
SECRET_SHAPES = re.compile(
    r"\b(?:org_|gsk_|sk-|AIza|ghp_|github_pat_|xox[bap]-)[\w-]{6,}|Bearer\s+\S+", re.IGNORECASE
)
_REQUEST_ID_OK = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
_secrets: set[str] = set()


def register_secret(value: str | None) -> None:
    """Mask this exact value wherever a log line has it (ignored when too short to be a secret)."""
    if value and len(value) >= 8:
        _secrets.add(value)


def new_request_id() -> str:
    return secrets.token_hex(8)


def valid_request_id(candidate: str | None) -> str | None:
    """A client-supplied id when it is short and plain (it goes into logs), else None."""
    return candidate if candidate and _REQUEST_ID_OK.match(candidate) else None


def current_request_id() -> str | None:
    return _request_id.get()


@contextlib.contextmanager
def request_context(request_id: str | None = None) -> Generator[str]:
    """Bind a request id for the duration of the block; nested use keeps the outer id."""
    existing = _request_id.get()
    chosen = request_id or existing or new_request_id()
    token = _request_id.set(chosen)
    try:
        yield chosen
    finally:
        _request_id.reset(token)


def scrub(text: str) -> str:
    """``text`` without anything that looks like a credential, cut to ``MAX_FIELD_CHARS``."""
    for secret in _secrets:
        text = text.replace(secret, REDACTED)
    text = SECRET_SHAPES.sub(REDACTED, text)
    return text if len(text) <= MAX_FIELD_CHARS else text[: MAX_FIELD_CHARS - 1] + "…"


def _forbidden(name: str) -> bool:
    lowered = name.lower()
    return lowered not in _ALLOWED_FIELDS and any(
        part in _FORBIDDEN_PARTS for part in re.split(r"[_\-.]", lowered)
    )


def clean(value: Any, name: str = "") -> Any:
    """``value`` made safe to write: forbidden names masked, strings scrubbed, containers walked."""
    if name and _forbidden(name):
        return REDACTED
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, bool | int | float) or value is None:
        return value
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return {str(k): clean(v, str(k)) for k, v in list(mapping.items())[:MAX_LIST_ITEMS]}
    if isinstance(value, list | tuple | set | frozenset):
        items = list(cast("Iterable[object]", value))
        return [clean(v) for v in items[:MAX_LIST_ITEMS]]
    return scrub(repr(value))


class JsonFormatter(logging.Formatter):
    """One JSON object per record; extra fields come from ``log_event`` and are cleaned here."""

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": getattr(record, "event", "log"),
        }
        request_id = getattr(record, "request_id", None) or _request_id.get()
        if request_id:
            line["request_id"] = request_id
        if not hasattr(record, "event"):
            line["message"] = scrub(record.getMessage())
        fields: Mapping[str, Any] = getattr(record, "fields", {})
        for name, value in fields.items():
            line.setdefault(name, clean(value, name))
        if record.exc_info and record.exc_info[0] is not None:
            line["exc_type"] = record.exc_info[0].__name__  # not the traceback: it quotes code
            line["exc_message"] = scrub(str(record.exc_info[1]))
        return json.dumps(line, ensure_ascii=False, default=str)


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    """Write one structured event; ``fields`` are cleaned by the formatter."""
    if logger.isEnabledFor(level):
        logger.log(
            level,
            event,
            extra={"event": event, "fields": fields, "request_id": _request_id.get()},
        )


def configure_logging(
    fmt: str = "json", level: int = logging.INFO, stream: TextIO | None = None
) -> None:
    """Send every log record to ``stream`` (stderr) as JSON lines, or as plain text."""
    handler = logging.StreamHandler(stream or sys.stderr)
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("httpx", "httpcore"):  # their INFO lines carry full request URLs
        logging.getLogger(noisy).setLevel(logging.WARNING)


_log_query_text = True


def set_query_logging(enabled: bool) -> None:
    """Off for a public service: questions are then logged as a short hash and a length."""
    global _log_query_text
    _log_query_text = enabled


def query_for_log(query: str) -> str:
    normal = " ".join(query.split())
    if not _log_query_text:
        return f"sha256:{hashlib.sha256(normal.encode()).hexdigest()[:12]} ({len(normal)} chars)"
    return scrub(normal[:MAX_QUERY_LOG_CHARS])
