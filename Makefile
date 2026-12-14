.PHONY: audit sync-loop install index serve app test eval tune-threshold docker lint typecheck fmt check

install:
	uv sync

index:
	uv run docs-index index corpus/ --db .docs-index/index.db

serve:
	uv run docs-index serve --db .docs-index/index.db

app:
	@echo "not implemented until milestone 9" >&2; exit 1

test:
	uv run pytest

eval: index
	uv run python -m eval.verify_questions
	uv run python -m eval.run
	uv run python -m eval.answers

sync-loop:
	scripts/flaky_check.sh 20

tune-threshold: index
	uv run python -m eval.tune_threshold

docker:
	@echo "not implemented until milestone 9" >&2; exit 1

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run pyright

fmt:
	uv run ruff check --fix .
	uv run ruff format .

audit:
	uv export --locked --no-emit-project --no-hashes -o .docs-index/requirements-audit.txt
	uvx pip-audit==2.10.1 -r .docs-index/requirements-audit.txt --no-deps --disable-pip --strict

check: lint typecheck test
