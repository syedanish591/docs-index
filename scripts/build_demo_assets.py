"""Prepare the files the Lambda package carries: slim index, vectors, model, examples, about.

    uv run python scripts/build_demo_assets.py --out build/assets            # build, check examples
    uv run python scripts/build_demo_assets.py --out build/assets --generate-examples

``--generate-examples`` asks the real LLM chain (keys from .env) the questions in
``demo/questions.txt`` against this index and writes ``demo/examples.json``, which is committed.
Without it the script refuses to build when ``examples.json`` was made from a different index, so
a stale prepared answer can never ship.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from docs_index.answer import EscalationPolicy, answer_question
from docs_index.demo.assets import (
    DB_NAME,
    MODEL_DIR_NAME,
    AssetInfo,
    build_assets,
)
from docs_index.demo.payload import to_payload
from docs_index.demo.runtime import ABOUT_NAME, EXAMPLES_NAME
from docs_index.embeddings import DEFAULT_MODEL, FastEmbedder
from docs_index.llm import build_chain
from docs_index.settings import Settings
from docs_index.snapshot import VectorSnapshot
from docs_index.store import Store

ROOT = Path(__file__).resolve().parent.parent
MODEL_GLOB = "models--Qdrant--bge-small-en-v1.5-onnx-Q/snapshots/*"
MODEL_FILES = (
    "model_optimized.onnx",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "config.json",
)


def copy_model(models: Path, out: Path) -> None:
    """The quantised bge-small files fastembed needs, as plain files (no cache symlinks)."""
    found = sorted(models.glob(MODEL_GLOB))
    if not found:
        raise SystemExit(f"no model in {models}; run `make index` first so it is downloaded")
    target = out / MODEL_DIR_NAME
    target.mkdir(parents=True, exist_ok=True)
    for name in MODEL_FILES:
        shutil.copyfile(found[-1] / name, target / name)  # copyfile follows the symlink


def generate_examples(out: Path, info: AssetInfo, questions: list[str]) -> list[dict[str, object]]:
    settings = Settings()
    chain = build_chain(settings)
    if not chain.providers:
        raise SystemExit("no LLM provider has a key; set GEMINI_API_KEY or GROQ_API_KEY in .env")
    strong = build_chain(settings, strong=True)
    snapshot = VectorSnapshot.load(out / "vectors.npz")
    store = Store.open_snapshot(out / DB_NAME, snapshot)
    embedder = FastEmbedder(DEFAULT_MODEL, model_path=out / MODEL_DIR_NAME)
    answers: list[dict[str, object]] = []
    try:
        for question in questions:
            answer = answer_question(
                question,
                store,
                embedder,
                chain,
                threshold=settings.refusal_threshold,
                options=settings.search_options(),
                strong_llm=strong if strong.providers else None,
                escalation=EscalationPolicy(
                    settings.escalation_min_similarity, settings.escalation_min_coverage
                ),
            )
            print(f"  {answer.status:8} {question}")
            answers.append(to_payload(answer))
    finally:
        store.close()
    return answers


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else "")
    parser.add_argument("--index", type=Path, default=Path(".docs-index/index.db"))
    parser.add_argument("--models", type=Path, default=Path(".docs-index/models"))
    parser.add_argument("--out", type=Path, default=Path("build/assets"))
    parser.add_argument("--generate-examples", action="store_true")
    args = parser.parse_args()

    if args.out.exists():
        shutil.rmtree(args.out)
    info = build_assets(args.index, args.out)
    print(
        f"index: {info.documents} documents, {info.chunks} chunks, fingerprint {info.fingerprint}"
    )
    copy_model(args.models, args.out)
    shutil.copyfile(ROOT / "demo" / "about.json", args.out / ABOUT_NAME)

    examples_file = ROOT / "demo" / EXAMPLES_NAME
    if args.generate_examples:
        questions = [
            line.strip()
            for line in (ROOT / "demo" / "questions.txt").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        answers = generate_examples(args.out, info, questions)
        examples_file.write_text(
            json.dumps({"fingerprint": info.fingerprint, "answers": answers}, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {examples_file}")
    else:
        recorded = json.loads(examples_file.read_text(encoding="utf-8")).get("fingerprint")
        if recorded != info.fingerprint:
            print(
                f"error: demo/examples.json was made from index {recorded}, this index is "
                f"{info.fingerprint}; regenerate with --generate-examples and commit it",
                file=sys.stderr,
            )
            return 1
    shutil.copyfile(examples_file, args.out / EXAMPLES_NAME)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
