# Chaos Platform - top-level developer commands.
#
# `make test` is the single entry point required by task 1: it runs the backend
# pytest suite with its 80% coverage gate and the frontend vitest suite with its
# 80% component and hook thresholds.

PYTHON ?= python3
BACKEND_VENV := backend/.venv
BACKEND_PY := $(BACKEND_VENV)/bin/python
FRONTEND_MODULES := frontend/node_modules

.PHONY: help install test test-backend test-frontend lint typecheck clean
.DEFAULT_GOAL := help

help: ## Show the available commands
	grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: $(BACKEND_PY) $(FRONTEND_MODULES) ## Install backend and frontend dependencies

$(BACKEND_PY):
	$(PYTHON) -m venv $(BACKEND_VENV)
	$(BACKEND_PY) -m pip install --quiet --upgrade pip
	$(BACKEND_PY) -m pip install --quiet -e './backend[dev]'

$(FRONTEND_MODULES): frontend/package.json
	cd frontend && npm install --no-audit --no-fund
	touch $(FRONTEND_MODULES)

test: test-backend test-frontend ## Run every test suite and its coverage gate

test-backend: $(BACKEND_PY) ## Run backend pytest with the 80% coverage gate
	cd backend && ../$(BACKEND_PY) -m pytest

test-frontend: $(FRONTEND_MODULES) ## Run frontend vitest with the 80% component and hook thresholds
	cd frontend && npm run test

typecheck: $(FRONTEND_MODULES) ## Type-check the frontend
	cd frontend && npm run typecheck

clean: ## Remove build outputs, caches and installed dependencies
	rm -rf $(BACKEND_VENV) $(FRONTEND_MODULES) frontend/dist frontend/coverage
	rm -rf backend/.pytest_cache backend/.coverage backend/htmlcov
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
