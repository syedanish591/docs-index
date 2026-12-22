"""The demo's About numbers must be the ones in eval/results.md."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_about_json_is_generated_from_the_evaluation_results() -> None:
    result = subprocess.run(  # noqa: S603 (fixed arguments)
        [sys.executable, str(ROOT / "scripts" / "update_about.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
