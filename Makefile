.PHONY: install index serve app test eval tune-threshold docker lint typecheck fmt check

install:
	uv sync

index:
	uv run docs-index index corpus/ --db .docs-index/index.db

serve:
	@echo "not implemented until milestone 5" >&2; exit 1

app:
	@echo "not implemented until milestone 9" >&2; exit 1

test:
	uv run pytest

eval: index
	uv run python -m eval.verify_questions
	uv run python -m eval.run
	uv run python -m eval.answers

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

check: lint typecheck test
