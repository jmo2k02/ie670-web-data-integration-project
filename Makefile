DAGSTER_PORT ?= 3000
DEV_PROJECT ?= wdi-dev
PROD_PROJECT ?= wdi-prod
TEST_PROJECT ?= wdi-test

DEV_COMPOSE := docker compose -p $(DEV_PROJECT) -f compose.dev.yaml --env-file .env.dev
PROD_COMPOSE := docker compose -p $(PROD_PROJECT) -f compose.yaml --env-file .env.prod
TEST_COMPOSE := docker compose -p $(TEST_PROJECT) -f compose.yaml -f compose.test.yaml --env-file .env.test

.DEFAULT_GOAL := help
.PHONY: help setup dev run-demo up down test test-stack-up test-stack-down

help:
	@echo "Available targets:"
	@echo "  make setup           Create .env.dev (ready to run) and .env.prod (from .env.example) if missing"
	@echo "  make dev             Start self-contained local dev stack (Dagster UI on http://localhost:$(DAGSTER_PORT))"
	@echo "  make run-demo        Seed demo fixtures and run all 5 pipeline groups end-to-end in the dev stack"
	@echo "  make up              Start production stack using .env.prod (Dagster UI on http://localhost:$(DAGSTER_PORT))"
	@echo "  make down            Stop local dev and prod Docker Compose stacks cleanly"
	@echo "  make test            Run offline unit tests (main suite + recent_works_collector)"
	@echo "  make test-stack-up   Start isolated integration test stack on http://localhost:3001"
	@echo "  make test-stack-down Stop isolated integration test stack"

setup:
	@if [ ! -f .env.dev ]; then \
		cp demo/env.dev.template .env.dev; \
		echo "Created .env.dev with local defaults."; \
	else \
		echo ".env.dev already exists (kept unchanged)."; \
	fi
	@if [ ! -f .env.prod ]; then \
		cp .env.example .env.prod; \
		echo "Created .env.prod from .env.example (fill in external credentials before 'make up')."; \
	else \
		echo ".env.prod already exists (kept unchanged)."; \
	fi

dev:
	@test -f .env.dev || (echo "Missing .env.dev — run 'make setup' first." >&2; exit 1)
	@mkdir -p data-dev
	DAGSTER_PORT=$(DAGSTER_PORT) $(DEV_COMPOSE) up -d --build --wait
	@echo ""
	@echo "Dagster UI is ready at http://localhost:$(DAGSTER_PORT)"

run-demo:
	@test -f .env.dev || (echo "Missing .env.dev — run 'make setup' and 'make dev' first." >&2; exit 1)
	@$(DEV_COMPOSE) ps --status running --services | grep -qx dagster || \
		(echo "Dev stack is not running — run 'make dev' first." >&2; exit 1)
	$(DEV_COMPOSE) exec -T dagster python demo/run_demo.py
	@echo ""
	@echo "Demo complete! Open Dagster UI at http://localhost:$(DAGSTER_PORT)"

up:
	@test -f .env.prod || (echo "Missing .env.prod — run 'make setup' and fill in external credentials first." >&2; exit 1)
	@mkdir -p data
	DAGSTER_PORT=$(DAGSTER_PORT) $(PROD_COMPOSE) up -d --build --wait
	@echo ""
	@echo "Dagster UI (prod) is ready at http://localhost:$(DAGSTER_PORT)"

down:
	@docker compose -p $(DEV_PROJECT) -f compose.dev.yaml down --remove-orphans
	@docker compose -p $(PROD_PROJECT) -f compose.yaml down --remove-orphans

test:
	uv run pytest tests/ --ignore=tests/test_orchestration.py
	@if [ -d auxiliary-datasets/recent_works_collector/tests ]; then \
		PYTHONPATH=auxiliary-datasets/recent_works_collector uv run pytest auxiliary-datasets/recent_works_collector/tests; \
	elif [ -d recent_works_collector/tests ]; then \
		PYTHONPATH=recent_works_collector uv run pytest recent_works_collector/tests; \
	fi

test-stack-up:
	$(TEST_COMPOSE) up -d --build --wait
	@echo "Test stack UI is ready at http://localhost:3001"

test-stack-down:
	$(TEST_COMPOSE) down -v --remove-orphans
