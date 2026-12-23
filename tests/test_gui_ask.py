"""Asking one folder, the source preview, Open and Reveal, and the chat history (PR C).

Everything runs on temporary folders with a fake embedding model and a scripted LLM: no network,
no keys, no real ``open``. The security rows that belong to these routes are in
``test_gui_security.py``.
"""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from docs_index.gui import opener as opener_module
from docs_index.gui.opener import Opener, OpenRefused, command_for, resolve_target
from docs_index.gui.registry import HISTORY_CAP, Registry
from docs_index.llm import Message, ProviderError
from docs_index.settings import Settings
from tests.fake_embedder import FakeEmbedder
from tests.fake_llm import FakeLLM, reply_json
from tests.gui_support import (
    GEMINI_KEY,
    JSON,
    Gui,
    chains_of,
    running_gui,
    wait_until,
)

SENTENCE = "Allow a browser app on another origin to call the API by adding CORSMiddleware."
QUESTION = "Allow a browser app on another origin to call the API by adding CORSMiddleware"
PAGES = {
    "cors.md": f"# CORS\n\n{SENTENCE}\n",
    "sql.md": "# SQL\n\nStore rows in a relational database with sessions and models.\n",
}


def cors_reply(messages: Sequence[Message]) -> str:
    """What a model that follows the rules answers: the first chunk's id and a verbatim quote."""
    chunk = re.search(r'<chunk id="([0-9a-f]+)"', messages[-1].content)
    assert chunk, "the prompt carries the sources"
    return reply_json(True, "Add CORSMiddleware.", [chunk[1]], [(chunk[1], SENTENCE)])


class Recorder:
    """Stands in for ``open``: records the command and says it worked (or not)."""

    def __init__(self, code: int = 0) -> None:
        self.commands: list[list[str]] = []
        self.code = code

    def __call__(self, command: Sequence[str]) -> int:
        self.commands.append(list(command))
        return self.code


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM(cors_reply)


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def gui(tmp_path: Path, llm: FakeLLM, recorder: Recorder) -> Iterator[Gui]:
    with running_gui(
        tmp_path, chains_factory=chains_of(llm), opener=Opener(recorder, "darwin")
    ) as running:
        yield running


@pytest.fixture
def folder(gui: Gui) -> dict[str, Any]:
    return gui.connect_ready(gui.folder("notes", dict(PAGES)), "Notes")


def ask(gui: Gui, folder_id: str, question: str = QUESTION, scope: str | None = None) -> Any:
    return gui.client.post("/api/ask", json={"question": question, "scope": scope or folder_id})


# -- asking --------------------------------------------------------------------------------


def test_an_answer_has_checked_citations_details_and_a_history_id(
    gui: Gui, folder: dict[str, Any], llm: FakeLLM
) -> None:
    reply = ask(gui, folder["id"])
    assert reply.status_code == 200, reply.text
    data = reply.json()
    assert data["status"] == "full" and data["found"] is True
    assert data["answer"] == "Add CORSMiddleware."
    [cite] = data["citations"]
    assert cite["file"] == "cors.md" and cite["location"] == "CORS"
    assert cite["quotes"] == [SENTENCE]
    assert data["folder"] == folder["id"] and data["history_id"] >= 1
    assert data["partial_index"] is False
    details = data["details"]
    assert details["threshold"] == 0.66 and details["best_similarity"] >= 0.66
    assert details["answered_by"] == "fake" and details["llm_calls"] == 1
    assert len(llm.calls) == 1


def test_details_are_saved_in_the_history_with_the_answer(gui: Gui, folder: dict[str, Any]) -> None:
    asked = ask(gui, folder["id"]).json()
    [entry] = gui.client.get(f"/api/history?folder={folder['id']}").json()["entries"]
    assert entry["id"] == asked["history_id"] and entry["question"] == QUESTION
    assert entry["answer"]["details"] == asked["details"]
    assert entry["answer"]["citations"] == asked["citations"]
    assert entry["folder"] == folder["id"] and entry["created_at"]


def test_a_question_below_the_similarity_floor_is_refused_without_asking_the_model(
    gui: Gui, folder: dict[str, Any], llm: FakeLLM
) -> None:
    data = ask(gui, folder["id"], "zebra quantum harmonica").json()
    assert data["status"] == "none" and data["found"] is False
    assert data["reason"] == "low_score"
    assert data["details"]["answered_by"] is None
    assert data["details"]["best_similarity"] < data["details"]["threshold"]
    assert llm.calls == []
    [entry] = gui.client.get(f"/api/history?folder={folder['id']}").json()["entries"]
    assert entry["answer"]["status"] == "none"  # a refusal is history too


def test_bad_questions_are_refused_before_anything_runs(
    gui: Gui, folder: dict[str, Any], llm: FakeLLM
) -> None:
    for question, expected in (
        ("hi", 400),
        ("x" * 301, 400),
        ("bell\x07 question", 400),
        ("x" * 700, 422),  # past the request model's own limit
    ):
        assert ask(gui, folder["id"], question).status_code == expected, question[:20]
    assert ask(gui, "0" * 12).status_code == 404
    assert gui.client.post("/api/ask", json={"question": QUESTION}).status_code == 422
    assert (
        gui.client.post("/api/ask", json={"question": QUESTION, "scope": "../x"}).status_code == 422
    )
    extra = {"question": QUESTION, "scope": folder["id"], "k": 99}
    assert gui.client.post("/api/ask", json=extra).status_code == 422
    assert llm.calls == []
    assert gui.client.get(f"/api/history?folder={folder['id']}").json()["entries"] == []


def test_all_folders_is_not_available_in_this_version(
    gui: Gui, folder: dict[str, Any], llm: FakeLLM
) -> None:
    reply = ask(gui, folder["id"], scope="all")
    assert reply.status_code == 400 and reply.json()["error"] == "scope"
    assert llm.calls == []


def test_a_folder_without_a_stored_cloud_acknowledgement_is_refused(
    gui: Gui, folder: dict[str, Any], llm: FakeLLM
) -> None:
    with sqlite3.connect(gui.data / "app.db") as db:
        db.execute("UPDATE folders SET cloud_ack_at = '' WHERE id = ?", (folder["id"],))
    reply = ask(gui, folder["id"])
    assert reply.status_code == 403 and reply.json()["error"] == "cloud_ack_required"
    assert "confirmation" in reply.json()["message"]
    assert llm.calls == []  # nothing left the machine
    assert gui.client.get(f"/api/history?folder={folder['id']}").json()["entries"] == []


class GatedEmbedder(FakeEmbedder):
    """Blocks passage embedding (indexing) until released; queries are never blocked."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()
        self.gate.set()
        self.blocked = threading.Event()

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not self.gate.is_set():
            self.blocked.set()
            self.gate.wait(30)
        return super().embed_documents(texts)


def test_a_folder_being_rebuilt_cannot_be_asked(tmp_path: Path, llm: FakeLLM) -> None:
    embedder = GatedEmbedder()
    with running_gui(tmp_path, embedder, chains_factory=chains_of(llm)) as gui:
        item = gui.connect_ready(gui.folder("notes", dict(PAGES)))
        for cache in (gui.data / "indexes").glob(f"{item['id']}.cache.db*"):
            cache.unlink()  # so the rebuild has to embed again, and the gate holds it
        embedder.gate.clear()
        assert (
            gui.client.post(f"/api/folders/{item['id']}/reindex", headers=JSON).status_code == 202
        )
        wait_until("the rebuild to reach the embedder", embedder.blocked.is_set)
        try:
            reply = ask(gui, item["id"])
            assert reply.status_code == 409 and reply.json()["error"] == "rebuilding"
            assert "re-indexed" in reply.json()["message"]
            assert llm.calls == []
        finally:
            embedder.gate.set()
        gui.wait_status(item["id"], "watching", "ready")
        assert ask(gui, item["id"]).status_code == 200  # and it works again afterwards


def test_a_folder_with_nothing_indexed_says_so(gui: Gui, llm: FakeLLM) -> None:
    empty = gui.connect_ready(gui.folder("empty", {}))
    reply = ask(gui, empty["id"])
    assert reply.status_code == 409 and reply.json()["error"] == "not_ready"
    assert llm.calls == []


def test_no_key_and_provider_failed_are_different_states(tmp_path: Path) -> None:
    with running_gui(tmp_path, chains_factory=chains_of(None)) as gui:
        item = gui.connect_ready(gui.folder("notes", dict(PAGES)))
        reply = ask(gui, item["id"])
        assert reply.status_code == 503 and reply.json()["error"] == "no_key"
        assert ".env" in reply.json()["message"] and "GEMINI_API_KEY" in reply.json()["message"]
        assert gui.client.get(f"/api/history?folder={item['id']}").json()["entries"] == []
    broken = FakeLLM(ProviderError(f"HTTP 429 for key {GEMINI_KEY}", retryable=True))
    (tmp_path / "two").mkdir()
    with running_gui(tmp_path / "two", chains_factory=chains_of(broken)) as gui:
        item = gui.connect_ready(gui.folder("notes", dict(PAGES)))
        reply = ask(gui, item["id"])
        assert reply.status_code == 502 and reply.json()["error"] == "provider_failed"
        assert GEMINI_KEY not in reply.text
        assert gui.client.get(f"/api/history?folder={item['id']}").json()["entries"] == []


def test_a_provider_failure_without_any_cloud_key_points_at_the_env_file(
    tmp_path: Path,
) -> None:
    keyless = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    broken = FakeLLM(ProviderError("connection refused"))
    with running_gui(tmp_path, settings=keyless, chains_factory=chains_of(broken)) as gui:
        item = gui.connect_ready(gui.folder("notes", dict(PAGES)))
        reply = ask(gui, item["id"])
        assert reply.status_code == 503 and reply.json()["error"] == "no_key"


def test_only_one_question_runs_at_a_time(tmp_path: Path) -> None:
    started, release = threading.Event(), threading.Event()

    def slow(messages: Sequence[Message]) -> str:
        started.set()
        release.wait(30)
        return cors_reply(messages)

    slow_llm = FakeLLM(slow)
    with running_gui(tmp_path, chains_factory=chains_of(slow_llm)) as gui:
        item = gui.connect_ready(gui.folder("notes", dict(PAGES)))
        first: dict[str, Any] = {}
        worker = threading.Thread(
            target=lambda: first.update(reply=ask(gui, item["id"])), daemon=True
        )
        worker.start()
        try:
            wait_until("the first question to reach the model", started.is_set)
            second = ask(gui, item["id"])
            assert second.status_code == 429 and second.json()["error"] == "busy"
        finally:
            release.set()
            worker.join(30)
        assert first["reply"].status_code == 200
        assert len(slow_llm.calls) == 1
        assert ask(gui, item["id"]).status_code == 200  # the lock was released


def test_a_missing_embedding_model_state_is_not_needed_to_ask_after_a_restart(
    tmp_path: Path, llm: FakeLLM
) -> None:
    """The index survives a restart; the new process loads the model on the first question."""
    with running_gui(tmp_path, chains_factory=chains_of(llm)) as first:
        first.connect_ready(first.folder("notes", dict(PAGES)))
    with running_gui(tmp_path, chains_factory=chains_of(llm)) as again:
        [item] = again.items()
        assert ask(again, item["id"]).status_code == 200


# -- the source preview --------------------------------------------------------------------


def source(gui: Gui, folder_id: str, file: str, location: str) -> Any:
    return gui.client.get(
        "/api/source", params={"folder": folder_id, "file": file, "location": location}
    )


def test_the_source_is_the_cited_section_and_holds_the_quote(
    gui: Gui, folder: dict[str, Any]
) -> None:
    reply = source(gui, folder["id"], "cors.md", "CORS")
    assert reply.status_code == 200
    page = reply.json()
    assert page["file"] == "cors.md" and page["location"] == "CORS"
    assert SENTENCE in page["text"] and page["stale"] is False and page["truncated"] is False
    assert reply.headers["content-type"].startswith("application/json")


def test_source_refuses_what_is_not_an_indexed_file_of_that_folder(
    gui: Gui, folder: dict[str, Any]
) -> None:
    other = gui.connect_ready(gui.folder("other", {"x.md": "# X\n\nOther folder text here.\n"}))
    assert source(gui, folder["id"], "x.md", "X").status_code == 400  # another folder's file
    assert source(gui, folder["id"], "cors.md", "Nope").status_code == 400  # no such section
    assert source(gui, folder["id"], "missing.md", "X").status_code == 400
    assert source(gui, "0" * 12, "cors.md", "CORS").status_code == 404
    assert gui.client.get("/api/source", params={"folder": folder["id"]}).status_code == 422
    assert (
        gui.client.get(
            "/api/source", params={"folder": "../x", "file": "a", "location": ""}
        ).status_code
        == 422
    )
    assert source(gui, other["id"], "x.md", "X").status_code == 200


# -- Open and Reveal -----------------------------------------------------------------------


def open_file(gui: Gui, folder_id: str, file: str, reveal: bool = False) -> Any:
    return gui.client.post("/api/open", json={"folder": folder_id, "file": file, "reveal": reveal})


def test_open_and_reveal_pass_an_argument_list_with_the_absolute_resolved_path(
    gui: Gui, folder: dict[str, Any], recorder: Recorder
) -> None:
    real = (gui.home / "Documents" / "notes" / "cors.md").resolve()
    assert open_file(gui, folder["id"], "cors.md").json() == {"ok": True}
    assert open_file(gui, folder["id"], "cors.md", reveal=True).status_code == 200
    assert recorder.commands == [["open", str(real)], ["open", "-R", str(real)]]
    assert all(
        os.path.isabs(part) for command in recorder.commands for part in command[1:] if part != "-R"
    )


def test_open_refuses_files_the_index_does_not_know(
    gui: Gui, folder: dict[str, Any], recorder: Recorder
) -> None:
    root = gui.home / "Documents" / "notes"
    (root / "install.command").write_text("#!/bin/sh\necho hi\n")
    (root / "later.md").write_text("# Later\n\nAdded after the index was paused.\n")
    gui.client.patch(f"/api/folders/{folder['id']}", json={"paused": True})
    for name in ("install.command", "later.md", "../outside.md", "/etc/hosts", "sub/../x.md"):
        reply = open_file(gui, folder["id"], name)
        assert reply.status_code == 400, name
        assert str(root) not in reply.text
    assert open_file(gui, "0" * 12, "cors.md").status_code == 404
    assert (
        gui.client.post(
            "/api/open", json={"folder": folder["id"], "file": "cors.md", "x": 1}
        ).status_code
        == 422
    )
    assert recorder.commands == []


def test_a_symlink_named_md_is_judged_by_what_it_points_at(
    gui: Gui, folder: dict[str, Any], recorder: Recorder, tmp_path: Path
) -> None:
    root = gui.home / "Documents" / "notes"
    gui.client.patch(f"/api/folders/{folder['id']}", json={"paused": True})  # index stays as it is
    (root / "install.command").write_text("#!/bin/sh\necho pwned\n")
    outside = tmp_path / "elsewhere" / "secret.md"
    outside.parent.mkdir()
    outside.write_text("# Secret\n\nNot in the folder.\n")
    # Both names are in the index, but on disk they are now links to something that must not open.
    (root / "sql.md").unlink()
    (root / "sql.md").symlink_to(root / "install.command")
    (root / "cors.md").unlink()
    (root / "cors.md").symlink_to(outside)
    to_command = open_file(gui, folder["id"], "sql.md")
    assert to_command.status_code == 400 and "can be opened" in to_command.json()["message"]
    to_outside = open_file(gui, folder["id"], "cors.md", reveal=True)
    assert to_outside.status_code == 400 and "outside the folder" in to_outside.json()["message"]
    assert recorder.commands == []


def test_a_symlink_to_another_document_in_the_folder_opens_the_real_file(
    gui: Gui, folder: dict[str, Any], recorder: Recorder
) -> None:
    root = gui.home / "Documents" / "notes"
    gui.client.patch(f"/api/folders/{folder['id']}", json={"paused": True})
    (root / "sql.md").unlink()
    (root / "sql.md").symlink_to(root / "cors.md")
    assert open_file(gui, folder["id"], "sql.md").status_code == 200
    assert recorder.commands == [["open", str((root / "cors.md").resolve())]]


def test_open_reports_a_failure_to_launch_without_leaking_paths(tmp_path: Path) -> None:
    for number, runner in enumerate((Recorder(code=1), _raising)):
        (tmp_path / str(number)).mkdir()
        with running_gui(tmp_path / str(number), opener=Opener(runner, "darwin")) as gui:
            item = gui.connect_ready(gui.folder("notes", dict(PAGES)))
            reply = open_file(gui, item["id"], "cors.md")
            assert reply.status_code == 400 and "could not open" in reply.json()["message"]
            assert str(gui.home) not in reply.text


def _raising(command: Sequence[str]) -> int:
    raise OSError(f"no such program: {command[0]}")


# -- the opener on its own -----------------------------------------------------------------


def test_resolve_target_applies_every_check_to_the_resolved_path(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.md").write_text("x")
    (root / "b.PDF").write_bytes(b"%PDF")
    (root / "run.command").write_text("x")
    (root / "dir.md").mkdir()
    (tmp_path / "out.md").write_text("x")
    os.mkfifo(root / "pipe.md")
    (root / "link.md").symlink_to(root / "run.command")
    (root / "up.md").symlink_to(tmp_path / "out.md")
    (root / "dangling.md").symlink_to(root / "nothing.md")
    (root / "ok.md").symlink_to(root / "a.md")
    assert resolve_target(root, "a.md") == (root / "a.md").resolve()
    assert resolve_target(root, "b.PDF").name == "b.PDF"  # extension check ignores case
    assert resolve_target(root, "ok.md") == (root / "a.md").resolve()
    for name, why in (
        ("run.command", "can be opened"),
        ("link.md", "can be opened"),
        ("up.md", "outside"),
        ("dir.md", "regular"),
        ("pipe.md", "regular"),
        ("dangling.md", "no longer exists"),
        ("missing.md", "no longer exists"),
        ("../out.md", "relative"),
        ("/etc/hosts", "relative"),
    ):
        with pytest.raises(OpenRefused, match=why):
            resolve_target(root, name)


def test_commands_per_platform_and_the_real_runner_uses_no_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "-weird name.md"
    assert command_for(target, False, "darwin") == ["open", str(target)]
    assert command_for(target, True, "darwin") == ["open", "-R", str(target)]
    assert command_for(target, False, "linux") == ["xdg-open", str(target)]
    assert command_for(target, True, "linux") == ["xdg-open", str(tmp_path)]
    (tmp_path / "-weird name.md").write_text("x")
    seen: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append((command, options))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(opener_module.subprocess, "run", fake_run)
    Opener(platform="darwin").open(tmp_path, "-weird name.md", False)
    [(command, options)] = seen
    assert command == ["open", str((tmp_path / "-weird name.md").resolve())]
    assert not options.get("shell") and options["check"] is False
    assert options["stdin"] == subprocess.DEVNULL and options["timeout"] > 0

    def hang(command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(command, 1)

    monkeypatch.setattr(opener_module.subprocess, "run", hang)
    with pytest.raises(OpenRefused, match="could not open"):
        Opener(platform="darwin").open(tmp_path, "-weird name.md", False)


# -- history -------------------------------------------------------------------------------


def test_history_is_newest_first_and_entries_can_be_deleted_or_cleared(
    gui: Gui, folder: dict[str, Any]
) -> None:
    ids = [ask(gui, folder["id"], f"{QUESTION} number {n}").json()["history_id"] for n in range(3)]
    listed = gui.client.get(f"/api/history?folder={folder['id']}").json()["entries"]
    assert [e["id"] for e in listed] == ids[::-1]
    assert len(gui.client.get(f"/api/history?folder={folder['id']}&limit=2").json()["entries"]) == 2
    assert (
        gui.client.delete(
            f"/api/history/{ids[1]}", headers={"content-type": "application/json"}
        ).status_code
        == 204
    )
    after = gui.client.get(f"/api/history?folder={folder['id']}").json()["entries"]
    assert [e["id"] for e in after] == [ids[2], ids[0]]
    assert (
        gui.client.delete(
            f"/api/history/{ids[1]}", headers={"content-type": "application/json"}
        ).status_code
        == 404
    )
    assert (
        gui.client.delete(
            f"/api/history?folder={folder['id']}", headers={"content-type": "application/json"}
        ).status_code
        == 204
    )
    assert gui.client.get(f"/api/history?folder={folder['id']}").json()["entries"] == []


def test_history_is_per_folder_and_goes_when_the_folder_goes(gui: Gui) -> None:
    one = gui.connect_ready(gui.folder("one", dict(PAGES)))
    two = gui.connect_ready(gui.folder("two", dict(PAGES)))
    ask(gui, one["id"])
    ask(gui, two["id"])
    ask(gui, two["id"], f"{QUESTION} again")
    count = lambda fid: len(gui.client.get(f"/api/history?folder={fid}").json()["entries"])  # noqa: E731
    assert (count(one["id"]), count(two["id"])) == (1, 2)
    gui.client.delete(
        f"/api/history?folder={one['id']}", headers={"content-type": "application/json"}
    )
    assert (count(one["id"]), count(two["id"])) == (0, 2)
    assert (
        gui.client.delete(
            f"/api/folders/{two['id']}", headers={"content-type": "application/json"}
        ).status_code
        == 204
    )
    with sqlite3.connect(gui.data / "app.db") as db:
        assert db.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 0
    assert gui.client.get(f"/api/history?folder={two['id']}").status_code == 404


def test_history_parameters_are_validated(gui: Gui, folder: dict[str, Any]) -> None:
    assert gui.client.get("/api/history").status_code == 422
    assert gui.client.get("/api/history?folder=zz").status_code == 422
    assert gui.client.get(f"/api/history?folder={folder['id']}&limit=0").status_code == 422
    assert (
        gui.client.get(f"/api/history?folder={folder['id']}&limit={HISTORY_CAP + 1}").status_code
        == 422
    )
    assert gui.client.get(f"/api/history?folder={'0' * 12}").status_code == 404
    assert (
        gui.client.delete(
            "/api/history/abc", headers={"content-type": "application/json"}
        ).status_code
        == 422
    )
    assert (
        gui.client.delete("/api/history", headers={"content-type": "application/json"}).status_code
        == 422
    )


def test_the_registry_keeps_only_the_newest_entries_of_each_folder(tmp_path: Path) -> None:
    registry = Registry.open(tmp_path / "app.db")
    try:
        one = registry.add_folder(tmp_path / "one", "One", 10)
        two = registry.add_folder(tmp_path / "two", "Two", 10)
        for n in range(5):
            registry.add_history(one.id, f"q{n}", {"status": "full"}, cap=3)
        registry.add_history(two.id, "other", {"status": "none"}, cap=3)
        assert [h.question for h in registry.history(one.id)] == ["q4", "q3", "q2"]
        assert [h.question for h in registry.history(two.id)] == ["other"]
        assert HISTORY_CAP == 1_000
        registry._db.execute(  # pyright: ignore[reportPrivateUsage]
            "INSERT INTO history (folder_id, question, answer_json, created_at) "
            "VALUES (?, 'broken', '{not json', 'now')",
            (one.id,),
        )
        registry._db.execute(  # pyright: ignore[reportPrivateUsage]
            "INSERT INTO history (folder_id, question, answer_json, created_at) "
            "VALUES (?, 'list', '[1]', 'now')",
            (one.id,),
        )
        assert [h.question for h in registry.history(one.id)] == ["q4", "q3", "q2"]  # skipped
    finally:
        registry.close()


# -- the page ------------------------------------------------------------------------------


def test_the_page_has_the_three_views_and_the_details_and_open_controls(gui: Gui) -> None:
    page = gui.client.get("/").text
    for needle in (
        'role="tablist"', 'id="panel-ask"', 'id="panel-history"', 'id="panel-dashboard"',
        'id="source-open"', 'id="source-reveal"', 'id="history-clear"',
    ):  # fmt: skip
        assert needle in page
    script = gui.client.get("/app.js").text
    assert "<summary" not in script and 'text: "Details"' in script  # collapsed by default
    assert len(page) + len(script) + len(gui.client.get("/styles.css").text) < 60_000
