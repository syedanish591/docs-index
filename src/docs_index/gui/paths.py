"""Where the app keeps its data, and the file modes it keeps it with.

Personal indexes and chat history live outside the git repo, in a folder only the owner can read:
directories are 0700 and files 0600 (docs/plans/m11-local-gui.md, Security table).
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from docs_index.indexer import MAX_FILE_BYTES, load_ignore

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


def env_file_exposed(root: Path) -> Path | None:
    """``<root>/.env`` when it exists and group or others can read it (never looks inside)."""
    env = root.expanduser() / ".env"
    try:
        mode = env.stat().st_mode
    except OSError:
        return None
    return env if mode & (stat.S_IRGRP | stat.S_IROTH) else None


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


# -- which folders may be connected -----------------------------------------------------------

MAX_FOLDERS = 10
MAX_FILES = 20_000
MAX_NAME_CHARS = 60
BROWSE_LIMIT = 500
PREVIEW_ENTRY_CAP = 200_000  # directory entries looked at before the preview gives up

# Never connectable, wherever they are (after symlinks are resolved). macOS names first, then Linux.
SYSTEM_ROOTS = tuple(
    Path(p)
    for p in (
        "/System", "/Library", "/Applications", "/usr", "/bin", "/sbin", "/etc", "/var",
        "/private", "/dev", "/cores", "/opt", "/proc", "/sys", "/boot", "/run", "/lib", "/lib64",
    )
)  # fmt: skip
# Inside ~/Library these are the cloud-synced folders the app supports (iCloud Drive, and the
# providers macOS keeps under CloudStorage: Dropbox, Google Drive, OneDrive). Everything else in
# ~/Library stays blocked.
LIBRARY_ALLOWED = (
    Path("Library/Mobile Documents/com~apple~CloudDocs"),
    Path("Library/CloudStorage"),
)
PRIVACY_HINT = (
    "permission denied; allow your terminal under System Settings > Privacy & Security > "
    "Files and Folders (or Full Disk Access), then try again"
)


@dataclass(frozen=True)
class Verdict:
    ok: bool
    path: Path
    reason: str | None = None


@dataclass(frozen=True)
class ConnectedFolder:
    id: str
    name: str
    path: Path


@dataclass(frozen=True)
class Preview:
    supported_files: int
    total_bytes: int
    oversized: list[tuple[str, int]]  # files over the per-file limit, which will not be indexed
    by_type: dict[str, int]
    too_many: bool  # more than MAX_FILES supported files: refused
    incomplete: bool  # the walk hit its entry cap before finishing: refused


class PathPolicy:
    """Decides which folders can be connected. Production uses ``PathPolicy(data_dir)`` as is.

    ``system_exempt`` is a test-only hook: folders under those roots skip the *system folder*
    rule (macOS puts pytest's temporary folders under /private). Nothing the user can reach sets
    it: not a command-line flag, not an environment variable, not a setting. Only code that builds
    ``UiConfig`` itself (tests) can, and a test proves the shipped app still refuses /private.
    """

    def __init__(
        self,
        data_dir: Path,
        home: Path | None = None,
        system_exempt: tuple[Path, ...] = (),
    ) -> None:
        self._data_dir = data_dir.resolve()
        self._home = (home if home is not None else Path.home()).resolve()
        self._exempt = tuple(p.resolve() for p in system_exempt)

    @property
    def home(self) -> Path:
        return self._home

    def expand(self, text: str) -> Path:
        """``~`` means this policy's home folder (not whatever the environment says)."""
        if text == "~" or text.startswith("~/"):
            return self._home / text[2:]
        return Path(text)

    def check(self, raw: str | Path, connected: Sequence[ConnectedFolder] = ()) -> Verdict:
        """Resolve ``raw`` (symlinks too) and say whether it may be connected, and why not."""
        text = str(raw).strip()
        if not text or "\x00" in text:
            return Verdict(False, Path(), "enter a folder path")
        expanded = self.expand(text)
        if not expanded.is_absolute():
            return Verdict(False, expanded, "use a full path that starts with /")
        try:
            resolved = expanded.resolve(strict=True)
        except (OSError, RuntimeError):
            return Verdict(False, expanded, "that folder does not exist")
        reason = self._blocked(expanded, resolved)
        if reason is None:
            reason = _overlap(resolved, connected)
        if reason is None and not resolved.is_dir():
            reason = "that is a file, not a folder"
        if reason is None and not os.access(resolved, os.R_OK | os.X_OK):
            reason = PRIVACY_HINT
        return Verdict(reason is None, resolved, reason)

    def _blocked(self, given: Path, resolved: Path) -> str | None:
        if resolved == Path(resolved.anchor):
            return "this is the whole disk"
        if resolved == self._home:
            return "this is your whole home folder; pick a folder inside it"
        for system in SYSTEM_ROOTS:
            if resolved.is_relative_to(system) and not any(
                resolved.is_relative_to(e) for e in self._exempt
            ):
                return f"{system} is a system folder"
        if resolved.is_relative_to(self._data_dir) or self._data_dir.is_relative_to(resolved):
            return "this holds docs-index's own data"
        if self._hidden(given) or self._hidden(resolved):
            return "hidden folders are never indexed"
        if resolved.is_relative_to(self._home / "Library") and not any(
            resolved.is_relative_to(self._home / allowed) for allowed in LIBRARY_ALLOWED
        ):
            return (
                "your Library folder holds app data and is blocked; iCloud Drive and "
                "CloudStorage (Dropbox, Google Drive, OneDrive) are allowed"
            )
        return None

    def _hidden(self, path: Path) -> bool:
        """A folder whose own name, or any parent below the home folder, starts with a dot."""
        base = self._home if path.is_relative_to(self._home) else Path(path.anchor)
        return any(part.startswith(".") for part in path.relative_to(base).parts)


def _overlap(path: Path, connected: Sequence[ConnectedFolder]) -> str | None:
    for other in connected:
        if path == other.path:
            return f"already connected as “{other.name}”"
        if path.is_relative_to(other.path):
            return f"inside “{other.name}”, which is already connected"
        if other.path.is_relative_to(path):
            return f"contains “{other.name}”, which is already connected"
    return None


def browse(
    policy: PathPolicy, raw: str | None, connected: Sequence[ConnectedFolder] = ()
) -> dict[str, object]:
    """Subfolders of one folder (never files or hidden ones), each flagged if not selectable."""
    start = policy.home if not raw else policy.expand(raw)
    if not start.is_absolute():
        raise ValueError("use a full path that starts with /")
    try:
        here = start.resolve(strict=True)
        entries = sorted(os.scandir(here), key=lambda e: e.name.lower())
    except OSError as error:
        raise ValueError(
            PRIVACY_HINT if isinstance(error, PermissionError) else "that folder cannot be read"
        ) from None
    rows: list[dict[str, object]] = []
    truncated = False
    for entry in entries:
        if entry.name.startswith(".") or not _is_dir(entry):
            continue
        if len(rows) >= BROWSE_LIMIT:
            truncated = True
            break
        verdict = policy.check(entry.path, connected)
        row: dict[str, object] = {"name": entry.name, "path": entry.path}
        row["blocked"], row["reason"] = not verdict.ok, verdict.reason
        rows.append(row)
    crumbs = [
        {"name": part or "/", "path": str(Path(*here.parts[: i + 1]))}
        for i, part in enumerate(here.parts)
    ]
    parent = None if here == Path(here.anchor) else str(here.parent)
    return {
        "path": str(here),
        "parent": parent,
        "breadcrumbs": crumbs,
        "entries": rows,
        "truncated": truncated,
    }


def _is_dir(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_dir()
    except OSError:
        return False


def preview(
    root: Path,
    supported: Collection[str],
    max_files: int = MAX_FILES,
    max_bytes: int = MAX_FILE_BYTES,
) -> Preview:
    """Count what would be indexed without reading any file: a bounded walk that gives up early.

    Hidden folders, symlinked folders and anything the indexer's ignore rules skip are not
    counted, so the numbers match what the index will hold.
    """
    ignore = load_ignore(root)
    files = total = visited = 0
    by_type: dict[str, int] = {}
    oversized: list[tuple[str, int]] = []
    too_many = incomplete = False
    for current, dirs, names in os.walk(root, followlinks=False):
        base = Path(current)
        relative_dir = base.relative_to(root)
        dirs[:] = [
            d for d in sorted(dirs)
            if not d.startswith(".") and not ignore.match_file((relative_dir / d).as_posix() + "/")
        ]  # fmt: skip
        for name in sorted(names):
            visited += 1
            if visited > PREVIEW_ENTRY_CAP:
                incomplete = True
                break
            suffix = Path(name).suffix.lower()
            relative = (relative_dir / name).as_posix()
            if suffix not in supported or ignore.match_file(relative):
                continue
            try:
                size = (base / name).stat().st_size
            except OSError:
                continue
            files += 1
            by_type[suffix] = by_type.get(suffix, 0) + 1
            if size > max_bytes:
                if len(oversized) < 20:
                    oversized.append((relative, size))
            else:
                total += size
            if files > max_files:
                too_many = True
                break
        if too_many or incomplete:
            break
    return Preview(files, total, oversized, by_type, too_many, incomplete)
