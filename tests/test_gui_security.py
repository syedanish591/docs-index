"""One test group per row of the Security table in docs/plans/m11-local-gui.md.

Rows whose control arrives with a later route are covered where that route lands:
reading files outside a folder, connecting a sensitive folder, opening files (PR B and C),
prompt injection through the ask route (PR C), the cloud confirm (PR B), folder limits (PR B).
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from docs_index.gui import security
from docs_index.gui.paths import tighten
from docs_index.gui.registry import Registry
from docs_index.gui.security import RESTART_HINT, cookie_name
from tests.gui_support import BASE, GEMINI_KEY, GROQ_KEY, PORT, TOKEN, make_client, sign_in


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return make_client(tmp_path / "data")


@pytest.fixture
def signed_in(client: TestClient) -> TestClient:
    sign_in(client)
    return client


def headers_of(response) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {k.lower(): v for k, v in response.headers.items()}


# --- Row 1: cross-site request from a page you visit ---


def test_no_cookie_is_401_with_the_restart_hint(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 401
    assert "docs-index ui again" in page.text and "Ctrl+C" in page.text
    api = client.get("/api/settings")
    assert api.status_code == 401
    assert api.json()["message"] == RESTART_HINT
    assert TOKEN not in page.text + api.text


def test_foreign_origin_is_403_even_with_the_cookie(signed_in: TestClient) -> None:
    for origin in (
        "https://evil.example",
        "http://127.0.0.1:9999",
        "http://localhost:8790",
        "null",
    ):
        assert signed_in.get("/api/settings", headers={"origin": origin}).status_code == 403
        post = signed_in.post("/api/x", json={}, headers={"origin": origin})
        assert post.status_code == 403


def test_own_origin_is_accepted(signed_in: TestClient) -> None:
    assert signed_in.get("/api/settings", headers={"origin": BASE}).status_code == 200


def test_cross_site_fetch_metadata_is_403(signed_in: TestClient) -> None:
    for site in ("cross-site", "same-site"):
        assert signed_in.get("/api/settings", headers={"sec-fetch-site": site}).status_code == 403
    assert (
        signed_in.get("/api/settings", headers={"sec-fetch-site": "same-origin"}).status_code == 200
    )


def test_form_post_is_415(signed_in: TestClient) -> None:
    form = signed_in.post("/api/folders", data={"path": "/Users/me/.ssh"})
    assert form.status_code == 415
    plain = signed_in.post("/api/folders", content="{}", headers={"content-type": "text/plain"})
    assert plain.status_code == 415
    for method in ("PATCH", "PUT", "DELETE"):
        assert signed_in.request(method, "/api/folders/x").status_code == 415


def test_json_post_passes_the_gate(signed_in: TestClient) -> None:
    # No such route yet: the router answers 404/405, which proves the gatekeeper let it through.
    assert signed_in.post("/api/folders", json={}).status_code in {404, 405}
    mixed = signed_in.post(
        "/api/folders", content="{}", headers={"content-type": "Application/JSON; charset=utf-8"}
    )
    assert mixed.status_code in {404, 405}


def test_no_cors_headers_anywhere(client: TestClient) -> None:
    responses = [
        client.get("/"),
        client.get("/api/settings", headers={"origin": "https://evil.example"}),
        client.options(
            "/api/folders",
            headers={"origin": "https://evil.example", "access-control-request-method": "POST"},
        ),
    ]
    sign_in(client)
    responses += [client.get("/api/settings"), client.get("/health"), client.get("/nope")]
    for response in responses:
        assert not [h for h in response.headers if h.lower().startswith("access-control-")]


def test_session_cookie_flags_and_name(client: TestClient) -> None:
    response = client.get(f"/?token={TOKEN}")
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{cookie_name(PORT)}=") and cookie_name(PORT) == "docs_index_8790"
    assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
    assert (
        "max-age" not in cookie.lower() and "expires" not in cookie.lower()
    )  # dies with the browser
    assert TOKEN not in cookie  # the cookie is a different secret from the launch token


def test_cookie_of_another_port_is_not_accepted(tmp_path: Path) -> None:
    other = make_client(tmp_path / "a", port=8791)
    value = sign_in(other, port=8791)
    mine = make_client(tmp_path / "b")
    sign_in(mine)
    mine.cookies.clear()
    assert (
        mine.get("/api/settings", headers={"cookie": f"docs_index_8791={value}"}).status_code == 401
    )
    assert (
        mine.get("/api/settings", headers={"cookie": f"docs_index_8790={value}"}).status_code == 401
    )


# --- Row 2: DNS rebinding ---


@pytest.mark.parametrize(
    "host", ["evil.example:8790", "127.0.0.1", "127.0.0.1:9999", "localhost", "", "[::1]:8790"]
)
def test_wrong_host_is_403(signed_in: TestClient, host: str) -> None:
    assert signed_in.get("/api/history", headers={"host": host}).status_code == 403
    assert signed_in.get("/health", headers={"host": host}).status_code == 403
    assert signed_in.get("/", headers={"host": host}).status_code == 403


def test_localhost_is_redirected_to_127_0_0_1(client: TestClient) -> None:
    response = client.get(f"http://localhost:{PORT}/?token={TOKEN}")
    assert response.status_code == 307
    assert response.headers["location"] == f"{BASE}/?token={TOKEN}"
    again = client.get(f"http://localhost:{PORT}/api/settings")
    assert again.status_code == 307 and again.headers["location"] == f"{BASE}/api/settings"
    assert client.get(f"/?token={TOKEN}").status_code == 303  # the redirect did not use the token
    assert client.post(f"http://localhost:{PORT}/api/folders", json={}).status_code == 403


def test_redirect_cannot_be_pointed_at_another_host(client: TestClient) -> None:
    response = client.get(f"http://localhost:{PORT}//evil.example/x")
    assert response.headers["location"].startswith(f"{BASE}/")


def test_health_passes_the_host_check_and_says_only_ok(client: TestClient) -> None:
    for url in (f"{BASE}/health", f"http://localhost:{PORT}/health"):
        response = client.get(url)
        assert response.status_code == 200 and response.text == "ok"
        assert response.headers["content-type"].startswith("text/plain")
    assert client.get("/health", headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/health", json={}).status_code == 401  # only GET is the health check


# --- Row 3: another program on the Mac ---


def test_token_works_once(client: TestClient, tmp_path: Path) -> None:
    assert client.get(f"/?token={TOKEN}").status_code == 303
    stranger = TestClient(client.app, base_url=BASE, follow_redirects=False)
    replay = stranger.get(f"/?token={TOKEN}")
    assert replay.status_code == 401 and "set-cookie" not in replay.headers
    assert stranger.get("/api/settings").status_code == 401


def test_wrong_and_malformed_tokens_are_refused(client: TestClient) -> None:
    for query in (
        "token=nope",
        "token=",
        "token",
        f"token={TOKEN}&token={TOKEN}",
        f"token={TOKEN}x",
    ):
        response = client.get(f"/?{query}")
        assert response.status_code == 401, query
    assert client.get(f"/?token={TOKEN}").status_code == 303  # none of them used it up


def test_token_is_only_exchanged_at_the_root(client: TestClient) -> None:
    assert client.get(f"/api/settings?token={TOKEN}").status_code == 401
    assert client.get(f"/app.js?token={TOKEN}").status_code == 401
    assert client.post(f"/?token={TOKEN}", json={}).status_code == 401
    assert client.get(f"/?token={TOKEN}").status_code == 303


def test_signed_in_browser_reopening_the_used_link_just_goes_home(signed_in: TestClient) -> None:
    response = signed_in.get(f"/?token={TOKEN}")
    assert response.status_code == 303 and response.headers["location"] == "/"
    assert "set-cookie" not in response.headers


def test_a_forged_session_value_is_refused(signed_in: TestClient) -> None:
    signed_in.cookies.clear()
    forged = {"cookie": f"{cookie_name(PORT)}=guess"}
    assert signed_in.get("/api/settings", headers=forged).status_code == 401


def test_secrets_are_compared_in_constant_time(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    real = security.hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append(1)
        return real(a, b)

    monkeypatch.setattr(security.hmac, "compare_digest", spy)
    sign_in(client)
    client.get("/api/settings")
    assert len(calls) >= 2  # the token, then the session cookie


def test_the_server_listens_on_loopback_only(tmp_path: Path) -> None:
    from docs_index.gui.launch import prepare

    launch = prepare(0, tmp_path / "data")
    try:
        assert launch.sock.getsockname()[0] == "127.0.0.1"
        assert launch.launch_url.startswith(f"http://127.0.0.1:{launch.port}/?token=")
    finally:
        launch.sock.close()


# --- Row 7: script injected through document text (the parts that exist in PR A) ---


def test_csp_and_hardening_headers_on_every_response(client: TestClient) -> None:
    sign_in(client)
    big = client.post("/api/x", content=b"x" * 70_000, headers={"content-type": "application/json"})
    responses = [
        client.get("/"), client.get("/app.js"), client.get("/styles.css"),
        client.get("/api/settings"), client.get("/health"), client.get("/nope"),
        big, client.post("/api/x", data={"a": "b"}),
        client.get("/", headers={"host": "evil.example"}),
        client.get("/api/settings", headers={"origin": "https://evil.example"}),
        TestClient(client.app, base_url=BASE).get("/"),  # a 401
    ]  # fmt: skip
    assert big.status_code == 413
    for response in responses:
        h = headers_of(response)
        csp = h["content-security-policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
        assert h["x-content-type-options"] == "nosniff"
        assert h["referrer-policy"] == "no-referrer"
        assert h["cache-control"] == "no-store"


def test_page_has_no_inline_script_or_handlers_and_js_never_writes_html() -> None:
    import re

    static = Path(security.__file__).parent / "static"
    html = (static / "index.html").read_text()
    js = (static / "app.js").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"\son\w+\s*=", html) and "style=" not in html and "<style" not in html
    for banned in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert banned not in js, banned
    assert sum(len(p.read_bytes()) for p in static.iterdir()) < 60_000


# --- Row 11: leaking keys or history ---


def test_settings_never_returns_key_values(signed_in: TestClient) -> None:
    response = signed_in.get("/api/settings")
    assert response.status_code == 200
    body = response.json()
    assert body["keys"] == {"gemini": True, "groq": True}
    assert GEMINI_KEY not in response.text and GROQ_KEY not in response.text
    assert set(body) == {"version", "data_dir", "keys", "models"}


def test_blank_keys_count_as_not_configured(tmp_path: Path) -> None:
    from pydantic import SecretStr

    from docs_index.gui.app import UiConfig, create_app
    from docs_index.gui.paths import ensure_data_dir
    from docs_index.settings import Settings

    root = ensure_data_dir(tmp_path / "d")
    settings = Settings(_env_file=None, gemini_api_key=SecretStr("  "))  # type: ignore[call-arg]  # pyright: ignore[reportCallIssue]
    client = TestClient(create_app(UiConfig(root, PORT, TOKEN, settings)), base_url=BASE)
    client.get(f"/?token={TOKEN}", follow_redirects=False)
    assert client.get("/api/settings").json()["keys"] == {"gemini": False, "groq": False}


def test_logs_never_hold_keys_token_or_session(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    session = sign_in(client)
    client.get("/api/settings")
    client.get("/", headers={"host": "evil.example"})
    client.get(f"/?token={TOKEN}x")
    client.get("/health")
    ours = [r for r in caplog.records if r.name.startswith("docs_index")]  # not the test client's
    assert {"session_started", "request_refused", "http_request"} <= {r.getMessage() for r in ours}
    text = " ".join(f"{r.getMessage()} {vars(r)}" for r in ours)
    for secret in (GEMINI_KEY, GROQ_KEY, TOKEN, session):
        assert secret not in text


def test_data_folder_and_files_are_private(signed_in: TestClient, tmp_path: Path) -> None:
    root = tmp_path / "data"
    registry = Registry.open(root / "app.db")  # a second connection writing, as the app will
    with registry._db:  # pyright: ignore[reportPrivateUsage]
        registry._db.execute("INSERT INTO settings VALUES ('a', 'b')")  # pyright: ignore[reportPrivateUsage]
    registry.close()
    tighten(root)
    seen = [root, *root.rglob("*")]
    assert {p.name for p in seen} >= {"data", "indexes", "models", "app.db"}
    for path in seen:
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == (0o700 if path.is_dir() else 0o600), f"{path}: {oct(mode)}"


def test_wal_files_are_born_private(tmp_path: Path) -> None:
    previous = os.umask(0o022)  # a permissive umask must not matter
    try:
        registry = Registry.open(tmp_path / "app.db")
        registry._db.execute("INSERT INTO settings VALUES ('a', 'b')")  # pyright: ignore[reportPrivateUsage]
        registry._db.commit()  # pyright: ignore[reportPrivateUsage]
        for path in tmp_path.iterdir():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
        registry.close()
    finally:
        os.umask(previous)
