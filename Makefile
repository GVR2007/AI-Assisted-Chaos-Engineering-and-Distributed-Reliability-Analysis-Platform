# Chaos Platform - top-level developer commands.
#
# `make test` is the single entry point required by task 1: it runs the backend
# pytest suite with its 80% coverage gate and the frontend vitest suite with its
# 80% per-file component and hook thresholds.

PYTHON ?= python3
# CI overrides this with `npm ci` so the committed lockfile is authoritative.
NPM_INSTALL ?= npm install --no-audit --no-fund

BACKEND_VENV := backend/.venv
BACKEND_PY := $(BACKEND_VENV)/bin/python
# Stamps, not directories: a directory exists the moment `venv` runs, so using
# it as the target would mark a half-finished install as complete.
BACKEND_STAMP := $(BACKEND_VENV)/.install-stamp
FRONTEND_STAMP := frontend/node_modules/.install-stamp

.PHONY: help install test test-backend test-frontend build typecheck migrate clean
.DEFAULT_GOAL := help

help: ## Show the available commands
	grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: $(BACKEND_STAMP) $(FRONTEND_STAMP) ## Install backend and frontend dependencies

$(BACKEND_STAMP): backend/pyproject.toml
	$(PYTHON) -m venv $(BACKEND_VENV)
	$(BACKEND_PY) -m pip install --quiet --upgrade pip
	$(BACKEND_PY) -m pip install --quiet -e './backend[dev]'
	touch $@

$(FRONTEND_STAMP): frontend/package.json frontend/package-lock.json
	cd frontend && $(NPM_INSTALL)
	touch $@

test: test-backend test-frontend ## Run every test suite and its coverage gate

test-backend: $(BACKEND_STAMP) ## Run backend pytest with the 80% coverage gate
	cd backend && ../$(BACKEND_PY) -m pytest

test-frontend: $(FRONTEND_STAMP) ## Run frontend vitest with the 80% per-file thresholds
	cd frontend && npm run test

migrate: $(BACKEND_STAMP) ## Apply database migrations to CHAOS_PLATFORM_DATABASE_URL
	cd backend && ../$(BACKEND_PY) -m alembic upgrade head

build: $(FRONTEND_STAMP) ## Build the frontend for production
	cd frontend && npm run build

typecheck: $(FRONTEND_STAMP) ## Type-check the frontend
	cd frontend && npm run typecheck

clean: ## Remove build outputs, caches and installed dependencies
	rm -rf $(BACKEND_VENV) frontend/node_modules frontend/dist frontend/coverage
	rm -rf backend/.pytest_cache backend/.coverage backend/htmlcov
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
