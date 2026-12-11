.PHONY: help install dev test lint format smoke run web doctor status demo release-artifacts clean

PYTHON ?= python

help:
	@echo "Common commands:"
	@echo "  make install           Install editable package"
	@echo "  make dev               Install dev dependencies"
	@echo "  make test              Run test suite"
	@echo "  make lint              Run ruff + mypy"
	@echo "  make smoke             Quick no-model smoke checks"
	@echo "  make demo              Run hero workflow demo (no model)"
	@echo "  make run               Start interactive CLI"
	@echo "  make web               Start local web UI"
	@echo "  make doctor            Diagnose local setup"
	@echo "  make status            Show JSON status"
	@echo "  make release-artifacts Build source archives + SHA256SUMS"

install:
	$(PYTHON) -m pip install -e .

dev:
	$(PYTHON) -m pip install -e ".[dev]"

test:
	$(PYTHON) scripts/run_tests.py

lint:
	$(PYTHON) -m ruff check hinata tests scripts
	$(PYTHON) -m mypy hinata

format:
	$(PYTHON) -m ruff check --fix hinata tests scripts

smoke:
	$(PYTHON) scripts/smoke_test.py

run:
	$(PYTHON) -m hinata

web:
	$(PYTHON) -m hinata web --open

doctor:
	$(PYTHON) -m hinata doctor

status:
	$(PYTHON) -m hinata status

demo:
	$(PYTHON) scripts/demo_hero_workflow.py

release-artifacts:
	$(PYTHON) scripts/build_release_artifacts.py --version 0.1.0

clean:
	find . -type d -name "__pycache__" -prune -exec rm -rf {} +
	find . -type d -name ".pytest_cache" -prune -exec rm -rf {} +
	find . -type d -name ".mypy_cache" -prune -exec rm -rf {} +
	find . -type d -name ".ruff_cache" -prune -exec rm -rf {} +
