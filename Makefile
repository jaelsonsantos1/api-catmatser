.PHONY: \
	help \
	build-local-image build-local-container up-local build-run-local \
	build-prod-image build-prod-container up-prod build-run-prod \
	down down-prod logs logs-prod shell-api shell-api-prod shell-db \
	build-api build-prod ingest ingest-prod up

COMPOSE_LOCAL ?= docker compose
COMPOSE_PROD ?= docker compose -f docker-compose.prod.yml
IMAGE_NAME ?= catmat-api:latest

.DEFAULT_GOAL := help

help:
	@echo "Comandos principais:"
	@echo "  make build-run-local  -> builda imagem + builda container + sobe local"
	@echo "  make build-run-prod   -> builda imagem + builda container + sobe prod"
	@echo "  make down             -> derruba ambiente local"
	@echo "  make down-prod        -> derruba ambiente prod"
	@echo "  make logs             -> logs local"
	@echo "  make logs-prod        -> logs prod"

# Local
build-local-image:
	docker build -t $(IMAGE_NAME) .

build-local-container:
	$(COMPOSE_LOCAL) build api

up-local:
	$(COMPOSE_LOCAL) up -d

build-run-local: build-local-image build-local-container up-local

# Produção
build-prod-image:
	docker build -t $(IMAGE_NAME) .

build-prod-container:
	$(COMPOSE_PROD) build --no-cache api

up-prod:
	$(COMPOSE_PROD) up -d

build-run-prod: build-prod-image build-prod-container up-prod

# Utilitários
down:
	$(COMPOSE_LOCAL) down

down-prod:
	$(COMPOSE_PROD) down

logs:
	$(COMPOSE_LOCAL) logs -f --tail=200

logs-prod:
	$(COMPOSE_PROD) logs -f --tail=200

shell-api:
	$(COMPOSE_LOCAL) exec api sh

shell-api-prod:
	$(COMPOSE_PROD) exec api sh

shell-db:
	$(COMPOSE_LOCAL) exec postgres sh -lc 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

build-api: build-local-container

build-prod: build-prod-container

up: build-run-local

ingest:
	$(COMPOSE_LOCAL) build api
	$(COMPOSE_LOCAL) run --rm --no-deps api python -m ingestion.run_ingestion

ingest-prod:
	$(COMPOSE_PROD) build api
	$(COMPOSE_PROD) up -d redis
	$(COMPOSE_PROD) run --rm --no-deps api python -m ingestion.run_ingestion
