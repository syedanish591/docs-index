"""Daily limits and the answer cache, kept in DynamoDB (or in memory for tests and local runs).

Every limit is a counter item ``<kind>#<scope>#<UTC date>`` that is only incremented while it is
below its limit, in one conditional write, so two concurrent requests cannot both take the last
slot. Items expire by DynamoDB TTL. Visitors are identified by an HMAC of their address with a
secret salt and the date: the table never holds an address, and a hash cannot be linked across days.
Any storage error means "refuse": the limits fail closed (docs/security.md).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from docs_index.demo.payload import Payload

log = logging.getLogger(__name__)

DAY = 24 * 3600


class Verdict(StrEnum):
    OK = "ok"
    VISITOR_LIMIT = "visitor_limit"  # this visitor used their share today
    GLOBAL_LIMIT = "global_limit"  # everyone together used today's share
    UNAVAILABLE = "unavailable"  # the counters could not be read: refuse


@dataclass(frozen=True, slots=True)
class Limits:
    """Defaults sized for a portfolio demo (ADR 0012): well inside the free LLM tiers."""

    visitor_requests: int = 60  # questions of any kind per visitor per day (cache hits included)
    visitor_answers: int = 6  # questions that need a live LLM call per visitor per day
    global_requests: int = 2_000
    global_answers: int = 100
    cache_days: int = 14


class Table(Protocol):
    def consume(self, key: str, limit: int, expires_at: int) -> bool:
        """Add one to the counter unless it has reached ``limit``; True when it was added."""
        ...

    def release(self, key: str) -> None: ...

    def get(self, key: str) -> str | None: ...

    def put(self, key: str, value: str, expires_at: int) -> None: ...


class MemoryTable:
    def __init__(self) -> None:
        self.counters: dict[str, int] = {}
        self.values: dict[str, str] = {}

    def consume(self, key: str, limit: int, expires_at: int) -> bool:
        if self.counters.get(key, 0) >= limit:
            return False
        self.counters[key] = self.counters.get(key, 0) + 1
        return True

    def release(self, key: str) -> None:
        if self.counters.get(key, 0) > 0:
            self.counters[key] -= 1

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def put(self, key: str, value: str, expires_at: int) -> None:
        self.values[key] = value


class DynamoTable:
    """One DynamoDB table with partition key ``pk``; ``client`` is a boto3 DynamoDB client."""

    def __init__(self, client: Any, table: str) -> None:
        self._client = client
        self._table = table

    def consume(self, key: str, limit: int, expires_at: int) -> bool:
        try:
            self._client.update_item(
                TableName=self._table,
                Key={"pk": {"S": key}},
                UpdateExpression="SET #n = if_not_exists(#n, :zero) + :one, #t = :ttl",
                ConditionExpression="attribute_not_exists(#n) OR #n < :limit",
                ExpressionAttributeNames={"#n": "n", "#t": "ttl"},
                ExpressionAttributeValues={
                    ":zero": {"N": "0"},
                    ":one": {"N": "1"},
                    ":limit": {"N": str(limit)},
                    ":ttl": {"N": str(expires_at)},
                },
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def release(self, key: str) -> None:
        try:
            self._client.update_item(
                TableName=self._table,
                Key={"pk": {"S": key}},
                UpdateExpression="ADD #n :minus",
                ConditionExpression="#n > :zero",
                ExpressionAttributeNames={"#n": "n"},
                ExpressionAttributeValues={":minus": {"N": "-1"}, ":zero": {"N": "0"}},
            )
        except Exception:  # a refund that fails only costs the visitor one slot
            log.warning("could not release a quota slot", exc_info=True)

    def get(self, key: str) -> str | None:
        response = self._client.get_item(
            TableName=self._table, Key={"pk": {"S": key}}, ConsistentRead=False
        )
        item = response.get("Item")
        if not item or "v" not in item:
            return None
        if int(item.get("ttl", {"N": "0"})["N"]) < time.time():  # TTL deletion can lag by days
            return None
        return str(item["v"]["S"])

    def put(self, key: str, value: str, expires_at: int) -> None:
        self._client.put_item(
            TableName=self._table,
            Item={"pk": {"S": key}, "v": {"S": value}, "ttl": {"N": str(expires_at)}},
        )


class Quota:
    """The visitor and global limits plus the answer cache."""

    def __init__(
        self,
        table: Table,
        salt: str,
        limits: Limits = Limits(),
        clock: Any = time.time,
    ) -> None:
        if len(salt) < 8:
            raise ValueError("the visitor-hash salt must be at least 8 characters")
        self._table = table
        self._salt = salt.encode()
        self.limits = limits
        self._clock = clock

    def _day(self) -> str:
        return datetime.fromtimestamp(self._clock(), UTC).strftime("%Y%m%d")

    def visitor(self, address: str) -> str:
        """A short keyed hash of the address and the day (never the address itself)."""
        message = f"{self._day()}\0{address}".encode()
        return hmac.new(self._salt, message, hashlib.sha256).hexdigest()[:20]

    def _keys(self, kind: str, visitor: str) -> tuple[str, str]:
        day = self._day()
        return f"{kind}#v#{visitor}#{day}", f"{kind}#all#{day}"

    def _take(self, kind: str, visitor: str, per_visitor: int, overall: int) -> Verdict:
        mine, everyone = self._keys(kind, visitor)
        expires = int(self._clock()) + 3 * DAY
        try:
            if not self._table.consume(mine, per_visitor, expires):
                return Verdict.VISITOR_LIMIT
            if not self._table.consume(everyone, overall, expires):
                self._table.release(mine)
                return Verdict.GLOBAL_LIMIT
        except Exception:
            log.warning("quota storage failed; refusing the request", exc_info=True)
            return Verdict.UNAVAILABLE
        return Verdict.OK

    def admit_request(self, visitor: str) -> Verdict:
        """Count a question of any kind."""
        return self._take("ask", visitor, self.limits.visitor_requests, self.limits.global_requests)

    def admit_answer(self, visitor: str) -> Verdict:
        """Count a question that needs a live LLM call."""
        return self._take("llm", visitor, self.limits.visitor_answers, self.limits.global_answers)

    def refund_answer(self, visitor: str) -> None:
        mine, everyone = self._keys("llm", visitor)
        self._table.release(mine)
        self._table.release(everyone)

    def cached(self, key: str) -> Payload | None:
        try:
            raw = self._table.get(f"cache#{key}")
        except Exception:
            log.warning("cache read failed", exc_info=True)
            return None
        if raw is None:
            return None
        try:
            value = json.loads(raw)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None  # type: ignore[return-value]

    def remember(self, key: str, payload: Payload) -> None:
        expires = int(self._clock()) + self.limits.cache_days * DAY
        try:
            self._table.put(f"cache#{key}", json.dumps(payload, separators=(",", ":")), expires)
        except Exception:
            log.warning("cache write failed", exc_info=True)
