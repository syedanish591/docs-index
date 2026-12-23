"""Start ``docs-index ui``: bind 127.0.0.1 only, print the single-use link, open the browser."""

from __future__ import annotations

import socket
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path

import uvicorn

from docs_index.gui.app import UiConfig, create_app
from docs_index.gui.paths import (
    DataDirError,
    default_data_dir,
    ensure_data_dir,
    env_file_exposed,
)
from docs_index.gui.registry import RegistryError
from docs_index.gui.security import new_token
from docs_index.observability import configure_logging

LOOPBACK = "127.0.0.1"


@dataclass
class Launch:
    server: uvicorn.Server
    sock: socket.socket
    port: int
    data_dir: Path
    launch_url: str


def bind_loopback(port: int) -> socket.socket:
    """A socket on 127.0.0.1 only (port 0 picks a free one): nothing else on the network sees it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Lets a restart right after Ctrl+C reuse the port while old connections sit in TIME_WAIT.
    # It does not allow binding a port that another program is still listening on.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((LOOPBACK, port))
    except OSError:
        sock.close()
        raise
    return sock


def prepare(port: int, data_dir: Path | None = None) -> Launch:
    root = ensure_data_dir(data_dir if data_dir is not None else default_data_dir())
    sock = bind_loopback(port)
    actual = int(sock.getsockname()[1])
    token = new_token()
    try:
        app = create_app(UiConfig(data_dir=root, port=actual, token=token))
    except BaseException:
        sock.close()
        raise
    config = uvicorn.Config(
        app,
        log_config=None,
        access_log=False,
        server_header=False,
        date_header=False,
        timeout_graceful_shutdown=2,  # an open event stream must not keep Ctrl+C waiting
    )
    return Launch(
        uvicorn.Server(config), sock, actual, root, f"http://{LOOPBACK}:{actual}/?token={token}"
    )


def _open_when_ready(launch: Launch) -> None:
    deadline = time.monotonic() + 20
    while not launch.server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    if not (launch.server.started and webbrowser.open(launch.launch_url)):
        print("Could not open a browser; open the link above yourself.")


def run(port: int, data_dir: Path | None, open_browser: bool) -> int:
    configure_logging("text")
    # Looked at before the app starts: starting it tightens every file in the data folder.
    exposed = env_file_exposed(data_dir if data_dir is not None else default_data_dir())
    try:
        launch = prepare(port, data_dir)
    except OSError as error:
        print(f"error: cannot listen on {LOOPBACK}:{port}: {error.strerror or error}")
        return 2
    except (DataDirError, RegistryError) as error:
        print(f"error: {error}")
        return 2
    print(f"docs-index ui is running. Data folder: {launch.data_dir}", flush=True)
    if exposed is not None:
        print(
            f"warning: {exposed} could be read by other users of this computer. It holds API "
            "keys, so docs-index has restricted it to your account (chmod 600).",
            flush=True,
        )
    print(f"Open this single-use link in your browser:\n  {launch.launch_url}", flush=True)
    print(
        "Stop with Ctrl+C. If the page says the session is not valid, press Ctrl+C here and run "
        "docs-index ui again.",
        flush=True,
    )
    if open_browser:
        threading.Thread(target=_open_when_ready, args=(launch,), daemon=True).start()
    try:
        launch.server.run(sockets=[launch.sock])
    finally:
        launch.sock.close()
    return 0
