.PHONY: install index serve app test eval docker lint typecheck fmt check

install:
	uv sync

index:
	@echo "not implemented until milestone 2" >&2; exit 1

serve:
	@echo "not implemented until milestone 5" >&2; exit 1

app:
	@echo "not implemented until milestone 9" >&2; exit 1

test:
	uv run pytest

eval:
	@echo "not implemented until milestone 1" >&2; exit 1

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
