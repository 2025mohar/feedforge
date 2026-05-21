.PHONY: up down install ingest embed serve train ui logs psql

up:
	docker compose -f infra/docker-compose.yml up -d

down:
	docker compose -f infra/docker-compose.yml down

install:
	pip install -e ".[dev]"

ingest:
	python -m services.ingestion.worker

embed:
	python -m services.embedder.worker

serve:
	python -m services.api

serve-dev:
	uvicorn services.api.app:app --reload --server-header=false --host 127.0.0.1 --port 8000

train:
	python -m services.trainer.train

logs:
	docker compose -f infra/docker-compose.yml logs -f

psql:
	docker compose -f infra/docker-compose.yml exec postgres psql -U feedforge -d feedforge
