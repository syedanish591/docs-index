"""Write demo/about.json (the demo's About panel) from eval/results.md, so the numbers on the page
are the ones in the evaluation and are never copied by hand.

    uv run python scripts/update_about.py          # rewrite demo/about.json
    uv run python scripts/update_about.py --check  # exit 1 if it is out of date (used by a test)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "results.md"
ABOUT = ROOT / "demo" / "about.json"
DEV_QUESTIONS = re.compile(r"## Dev questions \((\d+): (\d+) answerable")


def cell(text: str, label: str) -> str:
    """The value cell of the first table row whose label cell is exactly ``label``."""
    for line in text.splitlines():
        parts = [p.strip() for p in line.strip().strip("|").split("|")]
        if len(parts) == 2 and parts[0] == label:
            return parts[1]
    raise KeyError(f"no row labelled {label!r} in {RESULTS.name}")


def percent(value: str) -> str:
    """'0.939 (31/33)' -> '94% (31 of 33)'; '1.000 (205/205)' -> '100% (205 of 205)'."""
    match = re.fullmatch(r"([0-9.]+)(?: \((\d+)/(\d+)\))?", value)
    if not match:
        raise ValueError(f"cannot read {value!r}")
    shown = f"{round(float(match.group(1)) * 100)}%"
    return f"{shown} ({match.group(2)} of {match.group(3)})" if match.group(2) else shown


def invalid(value: str) -> str:
    """'1.000 (48/48)' -> '0 of 48'."""
    ok, total = re.search(r"\((\d+)/(\d+)\)", value).groups()  # type: ignore[union-attr]
    return f"{int(total) - int(ok)} of {total}"


def build(text: str) -> dict[str, object]:
    questions = DEV_QUESTIONS.search(text)
    if not questions:
        raise KeyError("no 'Dev questions' heading in results.md")
    total, answerable = questions.groups()
    answers = text[text.index("System under test") :]  # the answer metrics, not the search ones
    dropped, left = (
        n.strip()
        for n in cell(
            text, "Quotes not found in their chunk: dropped by the check / left in final answers"
        ).split("/")
    )
    return {
        "caption": (
            f"Measured on {total} development questions ({answerable} answerable), "
            "FastAPI docs 0.168.0 (eval/results.md)"
        ),
        "rows": [
            ["Right file in the top 5 results", percent(cell(text, "Hit rate @5 (correct file)"))],
            [
                "Right section in the top 5 results",
                percent(cell(text, "Location hit @5 (correct file and page/section)")),
            ],
            [
                "Questions needing two documents: both right sections found",
                percent(cell(text, "Multi-document, all locations in top 5")),
            ],
            [
                "Answerable questions wrongly refused",
                percent(cell(answers, "False refusal (answerable questions)")),
            ],
            [
                "Questions outside the docs correctly refused",
                percent(cell(answers, "Correct refusal (unanswerable questions)")),
            ],
            [
                "Invalid citations in answers (file or location does not exist)",
                invalid(cell(answers, "Citation validity")),
            ],
            ["Quotes dropped / left unverified in final answers", f"{dropped} / {left}"],
        ],
    }


def render(text: str) -> str:
    return json.dumps(build(text), indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    wanted = render(RESULTS.read_text(encoding="utf-8"))
    if args.check:
        if ABOUT.read_text(encoding="utf-8") != wanted:
            print("demo/about.json is out of date: run scripts/update_about.py", file=sys.stderr)
            return 1
        return 0
    ABOUT.write_text(wanted, encoding="utf-8")
    print(f"wrote {ABOUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
