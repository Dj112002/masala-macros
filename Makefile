# Nutrition Guide: developer commands. Run `make help` for the list.

PYTHON  ?= python3.13
VENV    := .venv
PY      := $(VENV)/bin/python
TW      := bin/tailwindcss
CSS_IN  := app/static/src/input.css
CSS_OUT := app/static/css/app.css
# 5000 is taken by AirPlay Receiver on macOS, so default to 5001.
PORT    ?= 5001

.PHONY: help setup css css-watch run test eval eval-recognition eval-advice eval-portions judge-review compare-prompts docker-build docker-up docker-down clean

help:
	@echo "make setup        Create venv, install deps, install Tailwind CLI, build CSS"
	@echo "make css          Build CSS once (minified)"
	@echo "make css-watch    Rebuild CSS on template changes (run in a 2nd terminal)"
	@echo "make run          Start Flask dev server on http://127.0.0.1:$(PORT)"
	@echo "make test         Run the test suite"
	@echo "make eval         Run all evaluations + quality gate (paid, ~$$0.01; results in Langfuse if configured)"
	@echo "make eval-recognition / make eval-advice / make eval-portions   Run one suite"
	@echo "make judge-review  Compare the AI judge with human scores (evals/dataset/human_review/, free)"
	@echo "make compare-prompts A=v1 B=v2  A/B test two prompt versions (paid)"
	@echo "make docker-build Build the production Docker image"
	@echo "make docker-up    Run the app in Docker on http://127.0.0.1:8000"
	@echo "make docker-down  Stop the Docker app"

$(PY):
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --upgrade pip

setup: $(PY)
	$(PY) -m pip install -r requirements-dev.txt
	sh scripts/install_tailwind.sh
	$(MAKE) css

css:
	$(TW) -i $(CSS_IN) -o $(CSS_OUT) --minify

css-watch:
	$(TW) -i $(CSS_IN) -o $(CSS_OUT) --watch

run:
	$(VENV)/bin/flask --app wsgi run --debug --port $(PORT)

test:
	$(PY) -m pytest

eval:
	$(PY) -m evals.run

eval-recognition:
	$(PY) -m evals.run --suite recognition

eval-advice:
	$(PY) -m evals.run --suite advice

eval-portions:
	$(PY) -m evals.run --suite portions

judge-review:
	$(PY) -m evals.judge_review

# Usage: make compare-prompts A=v1 B=v2
compare-prompts:
	$(PY) scripts/compare_prompts.py $(A) $(B)

docker-build:
	docker compose build

docker-up:
	docker compose up --build -d
	@echo "App running at http://127.0.0.1:8000 (health: /health)"

docker-down:
	docker compose down

clean:
	rm -rf .pytest_cache $(CSS_OUT)
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
