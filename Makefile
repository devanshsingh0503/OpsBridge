.PHONY: up down logs migrate seed test test-int lint typecheck api worker

up:
	docker compose -f infra/docker-compose.yml up -d postgres redis

up-all:
	docker compose -f infra/docker-compose.yml up -d --build

down:
	docker compose -f infra/docker-compose.yml down

logs:
	docker compose -f infra/docker-compose.yml logs -f

migrate:
	uv run alembic -c packages/shared/alembic.ini upgrade head

seed:
	uv run python -m opsbridge_shared.seed

api:
	uv run uvicorn app.main:app --app-dir services/api --reload --host 0.0.0.0 --port 8000

worker:
	PYTHONPATH=services/worker uv run python -m app.main

test:
	uv run pytest packages/shared/tests -v
	PYTHONPATH=services/api uv run pytest services/api/tests -m "not integration" -v
	PYTHONPATH=services/worker uv run pytest services/worker/tests -m "not integration" -v

test-int:
	PYTHONPATH=services/api uv run pytest services/api/tests -m integration -v
	PYTHONPATH=services/worker uv run pytest services/worker/tests -m integration -v

lint:
	uv run ruff check .

typecheck:
	uv run mypy packages/shared/opsbridge_shared
	uv run mypy services/api/app
	uv run mypy services/worker/app
