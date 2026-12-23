"""Open a cited file in its default app, or reveal it in Finder (ADR 0013, Security table).

A citation names a file the index knows; that is not enough to run it. ``resolve_target`` follows
symlinks first and only then applies the checks, so a ``notes.md`` that is really a link to an
``install.command`` (or to a file outside the folder) is judged by what it points at:

1. the resolved path must stay inside the folder,
2. it must be a regular file,
3. its own extension (not the link's) must be one of the document types we index.

``open`` is called with an argument list (never a shell) and an absolute path, so a name that
starts with ``-`` cannot be read as an option.
"""

from __future__ import annotations

import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from docs_index.service import ToolInputError, clean_relative_path

OPENABLE_SUFFIXES = frozenset({".md", ".txt", ".pdf", ".docx", ".xlsx"})
OPEN_TIMEOUT_SECONDS = 10

Runner = Callable[[Sequence[str]], int]


class OpenRefused(Exception):
    """The file may not be opened; the message is safe to show (it holds no absolute path)."""


def resolve_target(root: Path, relative: str) -> Path:
    """The real, absolute path of ``relative`` under ``root``, or ``OpenRefused``."""
    try:
        name = clean_relative_path(relative)
    except ToolInputError as error:
        raise OpenRefused(str(error)) from None
    base = root.resolve()
    target = (base / name).resolve()  # symlinks are followed here, before any check
    if not target.is_relative_to(base):
        raise OpenRefused("that file resolves outside the folder")
    try:
        mode = target.stat().st_mode
    except OSError:
        raise OpenRefused("that file no longer exists on disk") from None
    if not stat.S_ISREG(mode):
        raise OpenRefused("only regular files can be opened")
    if target.suffix.lower() not in OPENABLE_SUFFIXES:
        raise OpenRefused(
            "only " + ", ".join(sorted(OPENABLE_SUFFIXES)) + " files can be opened from here"
        )
    return target


def command_for(target: Path, reveal: bool, platform: str | None = None) -> list[str]:
    """The argument list to run: macOS ``open`` / ``open -R``, ``xdg-open`` elsewhere."""
    if (platform or sys.platform) == "darwin":
        return ["open", "-R", str(target)] if reveal else ["open", str(target)]
    # Linux has no "reveal a file"; show its folder.
    return ["xdg-open", str(target.parent if reveal else target)]


def _run(command: Sequence[str]) -> int:
    done = subprocess.run(  # noqa: S603 - a fixed program and an absolute path, no shell
        list(command),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=OPEN_TIMEOUT_SECONDS,
        check=False,
    )
    return done.returncode


class Opener:
    def __init__(self, runner: Runner | None = None, platform: str | None = None) -> None:
        self._runner = runner or _run
        self._platform = platform

    def open(self, root: Path, relative: str, reveal: bool) -> None:
        target = resolve_target(root, relative)
        try:
            code = self._runner(command_for(target, reveal, self._platform))
        except (OSError, subprocess.TimeoutExpired):
            raise OpenRefused("this computer could not open the file") from None
        if code != 0:
            raise OpenRefused("this computer could not open the file")
