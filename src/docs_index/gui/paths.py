"""Where the app keeps its data, and the file modes it keeps it with.

Personal indexes and chat history live outside the git repo, in a folder only the owner can read:
directories are 0700 and files 0600 (docs/plans/m11-local-gui.md, Security table).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

DIR_MODE = 0o700
FILE_MODE = 0o600
SUBDIRS = ("indexes", "models")  # one SQLite file per folder; the embedding model cache


class DataDirError(RuntimeError):
    """The data folder cannot be used safely."""


def default_data_dir(home: Path | None = None, platform: str | None = None) -> Path:
    base = home if home is not None else Path.home()
    if (platform or sys.platform) == "darwin":
        return base / "Library" / "Application Support" / "docs-index"
    return base / ".local" / "share" / "docs-index"


def ensure_data_dir(root: Path) -> Path:
    """Create the data folder (0700) with its subfolders; tighten the modes of one that exists."""
    root = root.expanduser().resolve()
    try:
        root.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    except (FileExistsError, NotADirectoryError):
        raise DataDirError(f"{root} is not a folder") from None
    if root.stat().st_uid != os.getuid():
        raise DataDirError(f"{root} belongs to another user")
    root.chmod(DIR_MODE)
    for name in SUBDIRS:
        sub = root / name
        sub.mkdir(exist_ok=True, mode=DIR_MODE)
        sub.chmod(DIR_MODE)
    return root


def create_private_file(path: Path) -> None:
    """Create ``path`` empty with mode 0600 if it is missing, before anything else opens it."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, FILE_MODE)
    os.close(descriptor)
    path.chmod(FILE_MODE)


def tighten(root: Path) -> None:
    """Set 0700 on every folder and 0600 on every file below ``root`` (SQLite -wal and -shm too)."""
    for current, dirs, files in os.walk(root):
        Path(current).chmod(DIR_MODE)
        for name in dirs:
            (Path(current) / name).chmod(DIR_MODE)
        for name in files:
            (Path(current) / name).chmod(FILE_MODE)
