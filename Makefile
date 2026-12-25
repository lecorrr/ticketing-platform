.DEFAULT_GOAL := help
.PHONY: help env up observe down smoke pages load stress evening drill accident destroy install services \
	services-down check lint types test contract format plans alerts mutate audit doctor deploy \
	rollback backup restore

-include .env
# Where the scripts find the demo. Its ports are in .env.
export SHOP ?= $(or $(TICKETING_PUBLIC_URL),http://localhost:8080)
export SIMULATORS ?= http://localhost:$(or $(SIMULATORS_PORT),8090)
export MAILPIT ?= http://localhost:$(or $(MAILPIT_PORT),8025)
# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its packages ahead
# of the virtual environment's.
unexport PYTHONPATH
# In this folder, so that `make destroy` finds it.
export PLAYWRIGHT_BROWSERS_PATH ?= $(CURDIR)/.browsers

TEST_COMPOSE := docker compose --file compose.test.yaml
TEST_PROCESSES ?= 4
SHELLCHECK := uvx --quiet --from shellcheck-py==0.11.0.1 shellcheck
PROMETHEUS = $(shell sed -n 's/^ *image: \(prom\/prometheus:.*\)$$/\1/p' compose.yaml)

BUYERS ?= 600
WITHIN ?= 30
SEATS ?= 3000
WAITING_ROOM ?= 0
WATCHING ?= 0
ORDERS ?= 200
STEADY ?= 5
HOW ?= repair

help:
	@echo "On a laptop"
	@echo "  env            write .env with new passwords and keys"
	@echo "  up             build and run the whole system, with simulated payment providers"
	@echo "  observe        the same with Prometheus, Grafana and Jaeger beside it, from now on"
	@echo "  smoke          one buyer and one organiser, from the invitation to the refund"
	@echo "  pages          the shop's pages in a real browser (downloads one, 280 MB)"
	@echo "  load           a crowd: BUYERS=2000 WITHIN=30 SEATS=3000 WAITING_ROOM=75 WATCHING=3000"
	@echo "  stress         crowds until this machine is full, and then more, 20 min: STEADY=5"
	@echo "  evening        two events later: one opens its doors, one is cancelled: ORDERS=200"
	@echo "  drill          break one part after another during a sale: ONLY=\"postgres redis\""
	@echo "  accident       every ticket is voided by mistake: HOW=repair or HOW=go-back"
	@echo "  down           stop everything; the data is kept"
	@echo "  destroy        give back all the disk and memory this project has taken"
	@echo
	@echo "To change it"
	@echo "  install        install dependencies from uv.lock"
	@echo "  services       only what the tests need: PostgreSQL, Redis, RabbitMQ, Mailpit"
	@echo "  check          format, lint, import rules, types, tests, coverage"
	@echo "  format         format and auto-fix lint findings"
	@echo "  contract       ask the real payment providers what the tests ask the simulators"
	@echo "  plans          read the query plans on a database with 285,600 orders"
	@echo "  alerts         test the alert rules"
	@echo "  mutate         break the core on purpose, line by line, and see if a test notices"
	@echo "  audit          look for known vulnerabilities in the dependencies"
	@echo
	@echo "On a server (docs/runbook.md)"
	@echo "  env            write .env for a server, to be filled in: FOR=server"
	@echo "  doctor         check the settings and everything the program connects to"
	@echo "  deploy         another version, without a pause: TO=1.1.0"
	@echo "  rollback       the version before"
	@echo "  backup         a copy of the database, read back and sent away"
	@echo "  restore        bring it back beside the running one: AT=2026-12-24T12:02:00Z"

# --- on a laptop ---------------------------------------------------------------------------------

# `make destroy` leaves the images alone that are here before this project's first one.
env:
	@test ! -e .env || { echo ".env exists; move it away to generate a new one"; exit 1; }
	@test -e .images-before || docker image ls --format '{{.Repository}}:{{.Tag}}' > .images-before \
		|| { rm -f .images-before; exit 1; }
	@umask 077 && sh scripts/new-env.sh < .env$(if $(FOR),.$(FOR)).example > .env
	@echo "Wrote .env with new passwords and keys."
	@! grep -n '^[^#].*CHANGE-ME' .env || echo "These lines are yours to fill in."

# A build normally carries a certificate with its time, so every build would be another image and
# restart everything. Without it, what has not changed goes on running. The pipeline keeps it.
up:
	$(if $(REGISTRY),docker compose pull,BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker compose build)
	docker compose up --detach --wait --no-build
	@if docker compose config --services | grep --quiet --line-regexp demo; then \
		ended=$$(docker wait $$(docker compose ps --all --quiet demo)); \
		docker compose logs --no-log-prefix demo; \
		test "$$ended" = 0 || exit 1; \
		echo "Letters to buyers:   $(MAILPIT)"; \
	fi
	@echo "The shop:            $(TICKETING_PUBLIC_URL)"

# Kept in .env, so that a deploy or a restart does not switch it off again.
observe:
	@. ./scripts/settings.sh \
		&& keep_setting COMPOSE_PROFILES observability \
		&& keep_setting TICKETING_OTLP_URL http://jaeger:4318
	@$(MAKE) --no-print-directory up
	@echo "Dashboards:          http://localhost:$(or $(GRAFANA_PORT),3000) (admin, GRAFANA_PASSWORD from .env)"
	@echo "Traces:              http://localhost:$(or $(JAEGER_PORT),16686)"
	@echo "Metrics and alerts:  http://localhost:$(or $(PROMETHEUS_PORT),9090)"

down:
	docker compose --profile '*' down --remove-orphans

smoke:
	uv run python -m scripts.smoke

pages:
	@ls "$(PLAYWRIGHT_BROWSERS_PATH)"/chromium*/INSTALLATION_COMPLETE > /dev/null 2>&1 \
		|| uv run --group browser playwright install --only-shell chromium
	uv run --group browser mypy tests/browser/*.py
	uv run --group browser pytest tests/browser -m browser

load:
	uv run python -m scripts.load --buyers $(BUYERS) --within $(WITHIN) --seats $(SEATS) \
		--waiting-room $(WAITING_ROOM) --watching $(WATCHING)

stress:
	uv run python -m scripts.stress --steady $(STEADY)

evening:
	uv run python -m scripts.evening --orders $(ORDERS)

drill:
	uv run python -m scripts.drill $(ONLY)

accident:
	uv run python -m scripts.accident $(HOW)

destroy:
	scripts/destroy.sh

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
	$(SHELLCHECK) scripts/*.sh deploy/*/*.sh

types:
	uv run mypy

test:
	uv run coverage erase
	uv run coverage run -m pytest --numprocesses $(TEST_PROCESSES)
	uv run coverage combine --quiet
	uv run coverage report

contract:
	@test -f .env.live || { echo "Test accounts are needed: see .env.live.example"; exit 1; }
	uv run --env-file .env.live pytest tests/contract -m "live or not live"

format:
	uv run ruff format .
	uv run ruff check --fix .

plans:
	uv run python -m scripts.plans

alerts:
	docker run --rm --network none --volume "$(CURDIR)/deploy/observability:/rules:ro" \
		--workdir /rules --entrypoint promtool $(PROMETHEUS) test rules alerts.test.yml

# So many breakages may go unnoticed. Each has been looked at: 24 change a wording or nothing at
# all, 7 are in constructors that only the integration tests use. The number only goes down.
UNNOTICED := 31

mutate:
	uv run --group mutation mutmut run
	uv run --group mutation mutmut results > mutants/unnoticed.txt
	@cat mutants/unnoticed.txt
	@test "$$(wc -l < mutants/unnoticed.txt)" -le $(UNNOTICED) || { \
		echo "More than $(UNNOTICED) go unnoticed. To see one: uv run mutmut show NAME"; exit 1; }

# Accepted for now:
#   CVE-2026-137940   ImageMath of Pillow, which fpdf2 brings along, on a crafted picture. This
#                     program opens no pictures. There was no fixed release on 2026-12-24.
audit:
	uv export --quiet --locked --no-default-groups --no-emit-project --output-file .audit.txt
	uvx pip-audit==2.10.1 --disable-pip --require-hashes --requirement .audit.txt \
		--ignore-vuln CVE-2026-137940

# --- on a server ---------------------------------------------------------------------------------

doctor:
	docker compose run --rm tool doctor

deploy:
	@test -n "$(TO)" || { echo "which version? make deploy TO=1.1.0"; exit 1; }
	scripts/deploy.sh $(TO)

rollback:
	scripts/deploy.sh --back

backup:
	scripts/backup.sh

restore:
	scripts/restore.sh $(if $(AT),--to $(AT))
