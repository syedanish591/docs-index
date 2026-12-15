"""Smoke test of the live demo: python scripts/smoke_test.py https://<id>.lambda-url.<region>.on.aws

Checks, using only the standard library: the page and its security headers, /health (a canary
search through the model, the index and the vectors), and three of the prepared example questions
(each must come back with a status, a non-empty answer and, unless "none", citations whose
verified quotes are present). Prepared examples cost no LLM quota. Exit code 0 only if all pass.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from typing import Any

TIMEOUT = 60  # a cold start loads the model: allow for it
REQUIRED_HEADERS = ("content-security-policy", "x-content-type-options")


def call(base: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any, Any]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json", "User-Agent": "docs-index-smoke/1"}
    request = urllib.request.Request(base + path, data=data, headers=headers)  # noqa: S310 (scheme checked in main)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
            raw, status, response_headers = response.read(), response.status, response.headers
    except urllib.error.HTTPError as error:
        raw, status, response_headers = error.read(), error.code, error.headers
    try:
        parsed: Any = json.loads(raw)
    except ValueError:
        parsed = raw.decode("utf-8", "replace")
    return status, parsed, response_headers


def check(condition: bool, message: str, failures: list[str]) -> None:
    print(("ok   " if condition else "FAIL ") + message)
    if not condition:
        failures.append(message)


def main(argv: list[str]) -> int:
    local = ("http://localhost", "http://127.0.0.1")
    if len(argv) != 2 or not argv[1].startswith(("https://", *local)):
        print(__doc__, file=sys.stderr)
        return 2
    base = argv[1].rstrip("/")
    failures: list[str] = []

    started = time.perf_counter()
    status, body, headers = call(base, "/health")
    check(status == 200 and body.get("status") == "ok", f"/health ok ({status})", failures)
    print(f"     health took {time.perf_counter() - started:.1f}s")
    status, page, headers = call(base, "/")
    check(status == 200 and "Ask a question" in str(page), "the chat page is served", failures)
    for name in REQUIRED_HEADERS:
        check(name in {k.lower() for k in headers}, f"header {name} present", failures)

    status, info, _ = call(base, "/api/info")
    examples = info.get("examples", []) if status == 200 else []
    check(len(examples) >= 3, f"at least 3 example questions ({len(examples)})", failures)
    for question in examples[:3]:
        status, answer, _ = call(base, "/api/ask", {"question": question})
        ok = status == 200 and isinstance(answer, dict)
        check(ok, f"example answered: {question[:60]}", failures)
        if not ok:
            continue
        check(
            answer["status"] in ("full", "partial", "none") and bool(answer["answer"]),
            f"  has a status ({answer['status']}) and an answer",
            failures,
        )
        if answer["status"] != "none":
            cites = answer.get("citations", [])
            check(
                bool(cites) and all(c["quotes"] for c in cites),
                f"  {len(cites)} citation(s), each with a verified quote",
                failures,
            )
            first = cites[0]["chunk_id"] if cites else ""
            status, source, _ = call(base, f"/api/source/{first}")
            check(status == 200 and bool(source.get("text")), "  the cited source opens", failures)

    print("FAILED: " + "; ".join(failures) if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
