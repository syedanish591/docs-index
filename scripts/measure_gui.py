"""Measure `docs-index ui` end to end (memory, time to index).

    uv run python scripts/measure_gui.py [--files 1000] [--folders 3] [--out FILE.md]

It starts the real app (real embedding model, real file watcher) on a temporary data folder and
temporary synthetic folders, connects them through the HTTP API exactly like the page does, and
samples the app's resident memory (RSS, from `ps`) while it works. The embedding model is copied
from the repo's local cache when there is one, so the timing has no download in it. Everything
it creates lives in one temporary folder under your home (removed at the end); the repo's corpus
is copied first, and nothing else is read or written.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
MODEL_CACHE = ROOT / ".docs-index" / "models"
MODEL_DIR = "models--Qdrant--bge-small-en-v1.5-onnx-Q"  # the app's default embedding model
PORT = 18790


def rss_mb(pid: int) -> float:
    out = subprocess.run(  # noqa: S603
        ["ps", "-o", "rss=", "-p", str(pid)],  # noqa: S607
        capture_output=True,
        text=True,
    )
    return int(out.stdout.strip() or 0) / 1024


class Sampler(threading.Thread):
    """Samples the app's RSS every half second; ``peak`` is the largest value since ``reset``."""

    def __init__(self, pid: int) -> None:
        super().__init__(daemon=True)
        self.pid, self.peak, self.halt = pid, 0.0, threading.Event()

    def run(self) -> None:
        while not self.halt.is_set():
            self.peak = max(self.peak, rss_mb(self.pid))
            time.sleep(0.5)

    def reset(self) -> None:
        self.peak = rss_mb(self.pid)


def paragraphs() -> list[str]:
    """Real prose to build synthetic files from: paragraphs of the repo's own docs."""
    found: list[str] = []
    pages = sorted((ROOT / "docs").glob("*.md")) + sorted((ROOT / "corpus").rglob("*.md"))
    for page in pages:
        text = page.read_text("utf-8", errors="ignore")
        for part in re.split(r"\n\s*\n", text):
            if 200 < len(part.strip()) < 1200 and "```" not in part:
                found.append(part.strip())
        if len(found) > 3000:
            break
    return found


def make_folder(path: Path, count: int, seed: int, pool: list[str]) -> int:
    rng = random.Random(seed)  # noqa: S311 - synthetic test data
    path.mkdir(parents=True)
    total = 0
    for n in range(count):
        body = f"# Note {seed}-{n}\n\n" + "\n\n".join(rng.sample(pool, 3))
        body += f"\n\nReference {seed}-{n}-{rng.random():.6f}\n"
        (path / f"d{n // 100:02d}").mkdir(exist_ok=True)
        (path / f"d{n // 100:02d}" / f"note{n:04d}.md").write_text(body, "utf-8")
        total += len(body)
    return total


def wait_ready(client: httpx.Client, folder_id: str, timeout: float = 1800) -> dict[str, float]:
    started = time.monotonic()
    first_indexing: float | None = None
    while time.monotonic() - started < timeout:
        folders = client.get("/api/folders").json()["folders"]
        item = next(f for f in folders if f["id"] == folder_id)
        if item["status"] == "indexing" and first_indexing is None:
            first_indexing = time.monotonic()
        if item["status"] in {"watching", "ready"}:
            now = time.monotonic()
            began = first_indexing if first_indexing is not None else now
            return {
                "total_s": now - started,
                "indexing_s": now - began,
                "waiting_s": began - started,
                "documents": item["documents"],
                "chunks": item["chunks"],
                "failed": item["failed"],
            }
        if item["status"] == "error":
            raise SystemExit(f"folder failed: {item['error']}")
        time.sleep(0.25)
    raise SystemExit("timed out")


def record(
    name: str, size: int, timing: dict[str, float], sampler: Sampler, pid: int
) -> dict[str, object]:
    row: dict[str, object] = {"folder": name, "mb": round(size / 1e6, 2)}
    row.update({key: round(value, 1) for key, value in timing.items()})
    row["rss_peak_mb"], row["rss_after_mb"] = round(sampler.peak, 1), round(rss_mb(pid), 1)
    return row


def connect(client: httpx.Client, path: Path, name: str) -> str:
    body = {"path": str(path), "name": name, "cloud_ack": True}
    reply = client.post("/api/folders", json=body)
    if reply.status_code != 202:
        raise SystemExit(reply.text)
    return str(reply.json()["id"])


def start_server(data: Path) -> tuple[subprocess.Popen[str], str]:
    code = "from docs_index.cli import main; raise SystemExit(main())"
    server = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-c",
            code,
            "ui",
            "--no-browser",
            "--port",
            str(PORT),
            "--data-dir",
            str(data),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    stream = server.stdout
    if stream is None:
        raise SystemExit("no server output")
    link = ""
    for line in stream:
        if "?token=" in line:
            link = line.strip()
            break
    threading.Thread(target=lambda: [None for _ in stream], daemon=True).start()
    return server, link


def measure(files: int, folders: int) -> dict[str, object]:
    pool = paragraphs()
    # Under the home folder, because the app (rightly) refuses macOS temp folders under /private.
    with tempfile.TemporaryDirectory(prefix="docs-index-measure-", dir=Path.home()) as tmp_name:
        tmp = Path(tmp_name)
        data = tmp / "data"
        (data / "models").mkdir(parents=True)
        cached = (MODEL_CACHE / MODEL_DIR).is_dir()
        if cached:
            shutil.copytree(MODEL_CACHE / MODEL_DIR, data / "models" / MODEL_DIR)
        sizes = [make_folder(tmp / "home" / f"set{n}", files, n, pool) for n in range(folders)]
        corpus = tmp / "home" / "corpus"
        shutil.copytree(ROOT / "corpus", corpus, ignore=shutil.ignore_patterns("includes"))
        server, link = start_server(data)
        sampler = Sampler(server.pid)
        sampler.start()
        results: dict[str, object] = {"files_per_folder": files, "model_was_cached": cached}
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{PORT}", timeout=60) as client:
                entered = client.get(link.replace(f"http://127.0.0.1:{PORT}", ""))
                if entered.status_code != 303 and not entered.is_redirect:
                    raise SystemExit("could not sign in")
                time.sleep(2)
                results["rss_idle_mb"] = round(rss_mb(server.pid), 1)
                steps: list[dict[str, object]] = []
                for n in range(folders):
                    sampler.reset()
                    folder_id = connect(client, tmp / "home" / f"set{n}", f"set{n}")
                    timing = wait_ready(client, folder_id)
                    time.sleep(1.5)
                    steps.append(record(str(n + 1), sizes[n], timing, sampler, server.pid))
                sampler.reset()
                timing = wait_ready(client, connect(client, corpus, "corpus"))
                time.sleep(1.5)
                steps.append(record("corpus (repo docs, copied)", 0, timing, sampler, server.pid))
                results["steps"] = steps
        finally:
            sampler.halt.set()
            started = time.monotonic()
            server.send_signal(signal.SIGINT)
            try:
                server.wait(15)
                results["shutdown_s"] = round(time.monotonic() - started, 1)
            except subprocess.TimeoutExpired:
                server.kill()
                results["shutdown_s"] = None
    return results


def render(results: dict[str, object]) -> str:
    steps = results["steps"]
    if not isinstance(steps, list):
        raise TypeError("steps")
    source = "from the local cache" if results["model_was_cached"] else "downloaded"
    lines = [
        "# Milestone 11, PR B: measurements",
        "",
        "Measured with `scripts/measure_gui.py` on the owner's Mac: the real `docs-index ui`",
        f"process, the real embedding model ({source}), synthetic Markdown files",
        f"({results['files_per_folder']} per folder, built from paragraphs of the repo's docs),",
        "connected through the HTTP API one after another. RSS is the resident memory of the app",
        "process (`ps`), sampled every 0.5 s.",
        "",
        f"Idle (started, no folder): **{results['rss_idle_mb']} MB**.",
        "",
        "| Folder | Files | Chunks | Failed | Wait s | Indexing s | Total s | RSS peak MB "
        "| RSS after MB |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for step in steps:
        cells = [
            step["folder"], f"{step['documents']:.0f}", f"{step['chunks']:.0f}",
            f"{step['failed']:.0f}", step["waiting_s"], step["indexing_s"], step["total_s"],
            step["rss_peak_mb"], step["rss_after_mb"],
        ]  # fmt: skip
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    lines += ["", f"Shutdown with Ctrl+C: {results['shutdown_s']} s.", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--files", type=int, default=1000)
    parser.add_argument("--folders", type=int, default=3)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    results = measure(args.files, args.folders)
    print(json.dumps(results, indent=2))
    if args.out:
        args.out.write_text(render(results), "utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
