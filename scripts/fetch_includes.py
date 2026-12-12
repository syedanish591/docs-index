"""Download the code files that the corpus pages include, at the pinned FastAPI commit.

Dev tool, standard library only. It reads every ``{* path *}`` / ``{!> path !}`` directive in
``corpus/fastapi``, and saves each referenced file to ``corpus/includes/<path>`` (leading ``../``
removed), the layout ``docs-index`` looks for. Only files that a page actually references are
fetched. Run again after changing the pin:

    uv run python scripts/fetch_includes.py
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from pathlib import Path

from docs_index.parsers.includes import include_paths

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "corpus" / "fastapi"
OUT = ROOT / "corpus" / "includes"
COMMIT = "a11076c7e22a1d756f3641e7e4a8d8b4b886b229"  # tag 0.168.0, see corpus/SOURCES.md
BASE = f"https://raw.githubusercontent.com/fastapi/fastapi/{COMMIT}/"


def main() -> int:
    wanted = sorted({p for page in PAGES.rglob("*.md") for p in include_paths(page.read_bytes())})
    missing: list[str] = []
    for path in wanted:
        target = OUT / path
        if target.exists():
            continue
        try:
            with urllib.request.urlopen(BASE + path, timeout=30) as response:  # noqa: S310
                body = response.read()
        except urllib.error.URLError as error:
            print(f"missing: {path}: {error}", file=sys.stderr)
            missing.append(path)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    print(f"{len(wanted) - len(missing)} files in {OUT.relative_to(ROOT)}, {len(missing)} missing")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
