"""Daily limits, the visitor hash, the answer cache and the DynamoDB adapter (against a fake)."""

from __future__ import annotations

from typing import Any

import pytest

from docs_index.demo.payload import (
    QuestionError,
    clean_question,
    normalise_question,
    question_key,
)
from docs_index.demo.quota import DAY, DynamoTable, Limits, MemoryTable, Quota, Verdict


class Conditional(Exception):
    pass


class FakeDynamo:
    """Just enough of the DynamoDB client for the three expressions the adapter sends."""

    class exceptions:
        ConditionalCheckFailedException = Conditional

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.calls = 0

    def update_item(self, **kw: Any) -> None:
        self.calls += 1
        key = kw["Key"]["pk"]["S"]
        values = kw["ExpressionAttributeValues"]
        item = self.items.setdefault(key, {})
        count = item.get("n", 0)
        if ":limit" in values:
            if "n" in item and count >= int(values[":limit"]["N"]):
                raise Conditional
            item["n"], item["ttl"] = count + 1, int(values[":ttl"]["N"])
        else:
            if count <= 0:
                raise Conditional
            item["n"] = count - 1

    def get_item(self, **kw: Any) -> dict[str, Any]:
        item = self.items.get(kw["Key"]["pk"]["S"])
        if not item or "v" not in item:
            return {}
        return {"Item": {"v": {"S": item["v"]}, "ttl": {"N": str(item["ttl"])}}}

    def put_item(self, **kw: Any) -> None:
        item = kw["Item"]
        self.items[item["pk"]["S"]] = {"v": item["v"]["S"], "ttl": int(item["ttl"]["N"])}


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def quota(limits: Limits, table: Any = None, clock: Clock | None = None) -> Quota:
    return Quota(table or MemoryTable(), "salty-salt", limits, clock or Clock())


@pytest.mark.parametrize("make", [MemoryTable, lambda: DynamoTable(FakeDynamo(), "t")])
def test_visitor_limit_then_global_limit(make: Any) -> None:
    q = quota(Limits(visitor_answers=2, global_answers=3), make())
    a, b = q.visitor("1.1.1.1"), q.visitor("2.2.2.2")
    assert [q.admit_answer(a) for _ in range(3)] == [Verdict.OK, Verdict.OK, Verdict.VISITOR_LIMIT]
    assert q.admit_answer(b) == Verdict.OK
    assert q.admit_answer(b) == Verdict.GLOBAL_LIMIT  # 3 used overall
    # the refused global attempt must not have used up b's own share
    q2 = quota(Limits(visitor_answers=2, global_answers=1), make())
    c, d = q2.visitor("3.3.3.3"), q2.visitor("4.4.4.4")
    assert q2.admit_answer(c) == Verdict.OK
    assert q2.admit_answer(d) == Verdict.GLOBAL_LIMIT
    assert q2.admit_answer(d) == Verdict.GLOBAL_LIMIT


def test_request_counters_are_separate_from_answer_counters() -> None:
    q = quota(Limits(visitor_requests=1, visitor_answers=5))
    v = q.visitor("1.1.1.1")
    assert q.admit_request(v) == Verdict.OK
    assert q.admit_request(v) == Verdict.VISITOR_LIMIT
    assert q.admit_answer(v) == Verdict.OK


def test_refund_gives_the_slot_back() -> None:
    q = quota(Limits(visitor_answers=1, global_answers=1))
    v = q.visitor("1.1.1.1")
    assert q.admit_answer(v) == Verdict.OK
    q.refund_answer(v)
    assert q.admit_answer(v) == Verdict.OK


def test_limits_reset_the_next_utc_day_and_visitor_hash_changes() -> None:
    clock = Clock()
    q = quota(Limits(visitor_answers=1), clock=clock)
    first = q.visitor("1.1.1.1")
    assert q.admit_answer(first) == Verdict.OK
    assert q.admit_answer(first) == Verdict.VISITOR_LIMIT
    clock.now += DAY
    second = q.visitor("1.1.1.1")
    assert second != first
    assert q.admit_answer(second) == Verdict.OK


def test_the_hash_hides_the_address_and_depends_on_the_salt() -> None:
    a = Quota(MemoryTable(), "salt-number-1").visitor("203.0.113.9")
    b = Quota(MemoryTable(), "salt-number-2").visitor("203.0.113.9")
    assert "203" not in a and a != b and len(a) == 20


def test_storage_failure_refuses() -> None:
    class Broken(MemoryTable):
        def consume(self, key: str, limit: int, expires_at: int) -> bool:
            raise RuntimeError("throttled")

    q = quota(Limits(), Broken())
    assert q.admit_request("v") == Verdict.UNAVAILABLE
    assert q.admit_answer("v") == Verdict.UNAVAILABLE


def test_short_salt_is_refused() -> None:
    with pytest.raises(ValueError, match="salt"):
        Quota(MemoryTable(), "short")


@pytest.mark.parametrize("make", [MemoryTable, lambda: DynamoTable(FakeDynamo(), "t")])
def test_cache_roundtrip_and_expiry(make: Any) -> None:
    clock = Clock()
    table = make()
    q = quota(Limits(cache_days=1), table, clock)
    assert q.cached("k") is None
    q.remember("k", {"a": 1})
    assert q.cached("k") == {"a": 1}
    if isinstance(table, DynamoTable):  # TTL deletion lags, so reads check the expiry themselves
        clock.now += 2 * DAY
        import time

        real_now = time.time
        try:
            time.time = lambda: clock.now  # type: ignore[assignment]
            assert q.cached("k") is None
        finally:
            time.time = real_now


def test_cache_ignores_garbage_and_survives_errors() -> None:
    table = MemoryTable()
    q = quota(Limits(), table)
    table.values["cache#bad"] = "not json"
    table.values["cache#list"] = "[1]"
    assert q.cached("bad") is None and q.cached("list") is None

    class Broken(MemoryTable):
        def get(self, key: str) -> str | None:
            raise RuntimeError("down")

        def put(self, key: str, value: str, expires_at: int) -> None:
            raise RuntimeError("down")

    broken = quota(Limits(), Broken())
    assert broken.cached("k") is None
    broken.remember("k", {})  # must not raise


def test_dynamo_release_never_raises() -> None:
    client = FakeDynamo()
    table = DynamoTable(client, "t")
    table.release("missing")  # the condition fails, which is fine


def test_question_cleaning_and_keys() -> None:
    assert clean_question("  How   do I\tdo it?  ") == "How do I do it?"
    for bad in ("", "  ", "ab", "x" * 301, "bad\x00char"):
        with pytest.raises(QuestionError):
            clean_question(bad)
    assert normalise_question("How do I do it?!") == normalise_question("how  do i do IT")
    assert question_key("A b?", "f1") == question_key("a   B", "f1")
    assert question_key("a b", "f1") != question_key("a b", "f2")
