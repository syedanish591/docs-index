"""The gatekeeper: every request passes here before it reaches any route (ADR 0013).

The risk is a web page you visit telling your browser to call 127.0.0.1, not an attacker on the
internet. The checks, in order, each refusing before the next one runs:

1. Host must be ``127.0.0.1:<port>`` or ``localhost:<port>`` (DNS rebinding) -> 403.
2. Origin, when sent, must be this app's own origin; Sec-Fetch-Site, when sent, must be
   same-origin or none -> 403. There are no CORS headers, so no other origin may read a reply.
3. ``GET /health`` answers ``ok`` (it needs no cookie and reveals nothing else).
4. ``localhost:<port>`` is redirected to ``127.0.0.1:<port>``, the one origin the cookie is for.
5. ``GET /?token=...`` swaps the launch token for the session cookie, once.
6. The session cookie must match -> 401, with the hint to restart ``docs-index ui``.
7. A request that changes something must be ``application/json`` -> 415 (a plain HTML form cannot).

Every response, refusals included, carries the security headers. The token and the session id are
registered as secrets, so a log line that held one would be masked.
"""

from __future__ import annotations

import hmac
import logging
import secrets
from urllib.parse import parse_qs, quote

from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.responses import Response as StarletteResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from docs_index.observability import log_event, register_secret

log = logging.getLogger(__name__)

COOKIE_PREFIX = "docs_index_"
RESTART_HINT = (
    "This page's session is not valid. Each launch of docs-index ui gives one single-use link. "
    "Go to Terminal, press Ctrl+C, and run docs-index ui again."
)
SAFE_METHODS = frozenset({"GET", "HEAD"})
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
    "Cache-Control": "no-store",
}
_OWN_HEADERS = frozenset(name.lower().encode() for name in SECURITY_HEADERS)
_UNAUTHORIZED_PAGE = (
    "<!doctype html><html lang=en><meta charset=utf-8><title>docs-index: session not valid</title>"
    f"<h1>Session not valid</h1><p>{RESTART_HINT}</p></html>"
)


def new_token() -> str:
    """32 random bytes, URL-safe: valid for one launch and one exchange."""
    return secrets.token_urlsafe(32)


def cookie_name(port: int) -> str:
    """Cookies are not isolated by port on 127.0.0.1, so the port is part of the name."""
    return f"{COOKIE_PREFIX}{port}"


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def _header(scope: Scope, name: str) -> str:
    wanted = name.encode()
    for key, value in scope.get("headers", []):
        if key == wanted:
            return value.decode("latin-1")
    return ""


class Gatekeeper:
    def __init__(self, app: ASGIApp, *, port: int, token: str) -> None:
        self._app = app
        self._port = port
        self._host = f"127.0.0.1:{port}"
        self._hosts = {self._host, f"localhost:{port}"}
        self._origin = f"http://{self._host}"
        self._cookie = cookie_name(port)
        self._token: str | None = token  # None once used
        self._session: str | None = None
        register_secret(token)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return
        if scope["type"] != "http":  # no WebSocket routes exist; refuse the handshake
            await send({"type": "websocket.close", "code": 1008})
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() not in _OWN_HEADERS
                    and not k.lower().startswith(b"access-control-")
                ]
                headers += [(k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]
                message = {**message, "headers": headers}
            await send(message)

        refusal = self._check(scope)
        if refusal is not None:
            await refusal(scope, receive, with_headers)
            return
        await self._app(scope, receive, with_headers)

    def _check(self, scope: Scope) -> StarletteResponse | None:
        method, path = scope["method"], scope["path"]
        host = _header(scope, "host").lower()
        if host not in self._hosts:
            return self._forbidden("host", scope)
        origin = _header(scope, "origin")
        if origin and origin != self._origin:
            return self._forbidden("origin", scope)
        site = _header(scope, "sec-fetch-site")
        if site and site not in {"same-origin", "none"}:
            return self._forbidden("fetch-site", scope)
        if path == "/health" and method in SAFE_METHODS:
            return PlainTextResponse("ok")
        if host != self._host:
            if method not in SAFE_METHODS:
                return self._forbidden("host", scope)
            return RedirectResponse(self._canonical_url(scope), status_code=307)
        if path == "/" and method == "GET":
            supplied = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("token")
            if supplied is not None:
                return self._exchange(scope, supplied)
        if not self._has_session(scope):
            return self._unauthorized(scope)
        if method not in SAFE_METHODS:
            media_type = _header(scope, "content-type").split(";")[0].strip().lower()
            if media_type != "application/json":
                return PlainTextResponse("send application/json", status_code=415)
        return None

    def _exchange(self, scope: Scope, supplied: list[str]) -> StarletteResponse:
        """Swap the launch token for the session cookie. The token works once."""
        token = self._token
        if token is not None and len(supplied) == 1 and _same(supplied[0], token):
            self._token = None
            self._session = secrets.token_urlsafe(32)
            register_secret(self._session)
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(
                self._cookie, self._session, httponly=True, samesite="strict", path="/"
            )
            log_event(log, "session_started")
            return response
        if self._has_session(scope):
            return RedirectResponse("/", status_code=303)
        return self._unauthorized(scope)

    def _has_session(self, scope: Scope) -> bool:
        session = self._session
        if session is None:
            return False
        for part in _header(scope, "cookie").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self._cookie and _same(value, session):
                return True
        return False

    def _canonical_url(self, scope: Scope) -> str:
        raw = scope.get("raw_path") or quote(scope["path"]).encode()
        url = f"http://{self._host}{raw.decode('latin-1')}"
        query = scope.get("query_string", b"")
        return f"{url}?{query.decode('latin-1')}" if query else url

    def _forbidden(self, reason: str, scope: Scope) -> StarletteResponse:
        log_event(log, "request_refused", logging.WARNING, reason=reason, path=scope["path"])
        return PlainTextResponse("forbidden", status_code=403)

    def _unauthorized(self, scope: Scope) -> StarletteResponse:
        log_event(log, "unauthorized", logging.WARNING, path=scope["path"], hint=RESTART_HINT)
        if scope["path"].startswith("/api/"):
            body = {"error": "unauthorized", "message": RESTART_HINT}
            return JSONResponse(body, status_code=401)
        return HTMLResponse(_UNAUTHORIZED_PAGE, status_code=401)
