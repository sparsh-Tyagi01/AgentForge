.PHONY: install lint typecheck test contracts build up down integration evaluations
install:
	uv sync --frozen
	npm ci --ignore-scripts
lint:
	uv run --frozen ruff check .
	uv run --frozen ruff format --check .
	npm run lint
typecheck:
	uv run --frozen mypy
	npm run typecheck
test:
	uv run --frozen pytest -m 'not integration'
	npm test
contracts:
	uv run --frozen python scripts/export_openapi.py
	npm run contracts:generate
build:
	npm run build
up:
	docker compose up --build -d --wait --wait-timeout 240
down:
	docker compose down
integration:
	AGENTFORGE_INTEGRATION=1 AGENTFORGE_ENVIRONMENT=test uv run --frozen pytest -m integration

evaluations:
	uv run --frozen python scripts/evaluate.py
