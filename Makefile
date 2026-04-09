.PHONY: up down logs shell-api shell-db ingest

COMPOSE ?= docker compose

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=200

shell-api:
	$(COMPOSE) exec api sh

shell-db:
	$(COMPOSE) exec postgres sh -lc 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

ingest:
	$(COMPOSE) run --rm api python -m ingestion.run_ingestion
