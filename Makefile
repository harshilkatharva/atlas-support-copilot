.PHONY: up down ingest test eval lint format typecheck

PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
PYTEST := $(if $(wildcard .venv/bin/pytest),.venv/bin/pytest,pytest)
RUFF := $(if $(wildcard .venv/bin/ruff),.venv/bin/ruff,ruff)
MYPY := $(if $(wildcard .venv/bin/mypy),.venv/bin/mypy,mypy)

up:
	docker compose up --build -d

down:
	docker compose down

ingest:
	$(PYTHON) -m ingest.cli --path kb --tenant all

test:
	$(PYTEST) -q

eval:
	$(PYTHON) -m eval.run_eval

lint:
	$(RUFF) check .

format:
	$(RUFF) format .

typecheck:
	$(MYPY) .
