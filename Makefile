.DEFAULT_GOAL := help
.PHONY: help install check lint types test format

# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its packages ahead
# of the virtual environment's.
unexport PYTHONPATH

TEST_PROCESSES ?= 4

help:
	@echo "  install        install dependencies from uv.lock"
	@echo "  check          format, lint, import rules, types, tests, coverage"
	@echo "  format         format and auto-fix lint findings"

# --- to change it --------------------------------------------------------------------------------

install:
	uv sync --locked

# Side by side, each with its output in one piece.
check:
	@$(MAKE) --no-print-directory --jobs --output-sync=target lint types test

lint:
	uv run ruff format --check .
	uv run ruff check .
	uv run lint-imports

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
