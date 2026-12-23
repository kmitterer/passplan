# passplan task runner. On Windows without make, use scripts/dev.ps1 (same targets).
SYSML_IMAGE ?= passplan-sysml-validator:0.64.0

# uv, Python and the uv cache live in .tools/ of the main checkout (shared by its worktrees),
# never in the user profile. Override with PASSPLAN_TOOLS_DIR.
MAIN_CHECKOUT := $(abspath $(dir $(shell git rev-parse --path-format=absolute --git-common-dir)))
PASSPLAN_TOOLS_DIR ?= $(MAIN_CHECKOUT)/.tools
UV ?= $(firstword $(wildcard $(PASSPLAN_TOOLS_DIR)/venv/bin/uv $(PASSPLAN_TOOLS_DIR)/venv/Scripts/uv.exe) uv)
export UV_CACHE_DIR ?= $(PASSPLAN_TOOLS_DIR)/uv-cache
export UV_PYTHON_INSTALL_DIR ?= $(PASSPLAN_TOOLS_DIR)/python
export UV_PYTHON_INSTALL_BIN ?= 0
export UV_PYTHON_INSTALL_REGISTRY ?= 0
export UV_PYTHON_PREFERENCE ?= only-managed

COMPOSE_DIR := deploy/compose
ENV_FILE := $(COMPOSE_DIR)/.env
COMPOSE := docker compose --env-file $(ENV_FILE) -f $(COMPOSE_DIR)/docker-compose.yml

.PHONY: help setup lint format typecheck test openapi diagrams coverage-check acceptance env build up down \
        clean logs ps model-image model-validate model-validate-verbose

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-24s %s\n",$$1,$$2}'

setup: ## Install Python 3.13 and every dependency from the lockfile into .venv
	$(UV) sync --frozen

lint: ## ruff lint and format check
	$(UV) run --frozen ruff check .
	$(UV) run --frozen ruff format --check .

format: ## Format the code with ruff
	$(UV) run --frozen ruff format .
	$(UV) run --frozen ruff check --fix .

typecheck: ## mypy (strict)
	$(UV) run --frozen mypy

test: ## Unit and smoke tests (no Docker needed)
	$(UV) run --frozen pytest

openapi: ## Write api/<app>.openapi.json from the code (a test fails when they are stale)
	$(UV) run --frozen python tools/openapi/export_openapi.py

diagrams: ## Write the docs drawn from the model (states, structure, activities, use cases, components, deployment) (a test fails when they are stale)
	$(UV) run --frozen python tools/diagrams/model_diagrams.py

coverage-check: ## Every requirement has a test case; list test cases without a test
	$(UV) run --frozen python tests/tools/coverage_check.py

acceptance: ## Acceptance tests against the running demo (make up first)
	$(UV) run --project tests/acceptance pytest tests/acceptance

env: $(ENV_FILE)
$(ENV_FILE):
	cp $(COMPOSE_DIR)/.env.example $(ENV_FILE)
	@echo "Created $(ENV_FILE) from .env.example (placeholder values; change them there)."

build: env ## Build the eight application images
	$(COMPOSE) build

up: env ## Start the demo and wait until every container is healthy
	mkdir -p data/loads
	chmod a+rwx data/loads  # the apps run as uid 10001; load files hold no secrets
	$(COMPOSE) up -d --build --wait --wait-timeout 240

down: env ## Stop the demo (keeps the data volumes)
	$(COMPOSE) down

clean: env ## Stop the demo and delete its data volumes
	$(COMPOSE) down -v

logs: env ## Follow the logs of every container
	$(COMPOSE) logs -f --tail 100

ps: env ## Show the containers and their health
	$(COMPOSE) ps

model-image: ## Build the SysML v2 validator image (OMG Pilot Implementation)
	docker build -t $(SYSML_IMAGE) tools/sysml

model-validate: model-image ## Validate all model/*.sysml files
	docker run --rm --read-only --tmpfs /tmp --network none -v "$(CURDIR)/model:/model:ro" $(SYSML_IMAGE)

model-validate-verbose: model-image ## Validate and print the Pilot's full output
	docker run --rm --read-only --tmpfs /tmp --network none -e SYSML_VALIDATE_VERBOSE=1 -v "$(CURDIR)/model:/model:ro" $(SYSML_IMAGE)
