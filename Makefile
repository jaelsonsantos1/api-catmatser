.PHONY: up down logs shell-api shell-db ingest up-prod down-prod logs-prod build-prod

COMPOSE ?= docker compose
COMPOSE_PROD ?= docker compose -f docker-compose.prod.yml

# Development targets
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

# Production targets
build-prod:
	$(COMPOSE) build --no-cache api

build-prod-image:
	docker build -t catmat-api:latest .

up-prod: build-prod-image
	$(COMPOSE_PROD) up -d

down-prod:
	$(COMPOSE_PROD) down

logs-prod:
	$(COMPOSE_PROD) logs -f --tail=200

shell-api-prod:
	$(COMPOSE_PROD) exec api sh
