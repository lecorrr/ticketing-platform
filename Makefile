.DEFAULT_GOAL := help
.PHONY: help install services services-down check lint types test format

# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its packages ahead
# of the virtual environment's.
unexport PYTHONPATH

TEST_COMPOSE := docker compose --file compose.test.yaml
TEST_PROCESSES ?= 4
SHELLCHECK := uvx --quiet --from shellcheck-py==0.11.0.1 shellcheck

help:
	@echo "  install        install dependencies from uv.lock"
	@echo "  services       only what the tests need: PostgreSQL, Redis, RabbitMQ, Mailpit"
	@echo "  check          format, lint, import rules, types, tests, coverage"
	@echo "  format         format and auto-fix lint findings"

# --- to change it --------------------------------------------------------------------------------

install:
	uv sync --locked

services:
	$(TEST_COMPOSE) up --detach --wait

services-down:
	$(TEST_COMPOSE) down --volumes

# Side by side, each with its output in one piece.
check:
	@$(MAKE) --no-print-directory --jobs --output-sync=target lint types test

lint:
	uv run ruff format --check .
	uv run ruff check .
	uv run lint-imports
	$(SHELLCHECK) deploy/*/*.sh

types:
	uv run mypy

test:
	uv run coverage erase
	uv run coverage run -m pytest --numprocesses $(TEST_PROCESSES)
	uv run coverage combine --quiet
	uv run coverage report

format:
	uv run ruff format .
	uv run ruff check --fix .
