# Nutrition Guide

*Snap your plate, know your nutrition.* A Flask web app that analyzes a meal photo and shows its nutrition, with personal guidance.

**Live demo:** https://masala-macros-afgfgbeuarhacphe.westus2-01.azurewebsites.net (free tier: the first visit after a quiet period can take ~1 minute to wake up)

Step-by-step walkthrough: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md)

- Requirements: [`MVP_Requirements.md`](MVP_Requirements.md)
- Architecture: [`Architecture.md`](Architecture.md)

## Quick start (local)

Requires Python 3.13 and macOS/Linux.

```bash
cp .env.example .env        # then fill in values (keys needed from milestone 3)
make setup                  # venv + dependencies + Tailwind CLI + build CSS
make run                    # http://127.0.0.1:5001
```

While editing templates, run `make css-watch` in a second terminal so Tailwind rebuilds the CSS.

| Command | What it does |
|---|---|
| `make test` | Run the test suite (includes browser tests in `tests/e2e/` if Google Chrome is installed) |
| `make eval` | Run all **evaluations** (recognition + advice safety, with an AI judge + portion accuracy once weighed meals exist) and the quality gate in `config/evals.yaml` (paid, ~$0.01). Results also go to Langfuse as experiments |
| `make eval-portions` | Portion estimates vs. kitchen-scale weights (`evals/dataset/portions.yaml`, needs 10 weighed meals) |
| `make judge-review` | Compare the AI judge's scores with human scores (`evals/dataset/human_review/`, free) |
| `make compare-prompts A=v1 B=v2` | A/B test two prompt versions on the eval photos (paid) |
| `make css` | Build minified CSS once |
| `make docker-up` | Build and run the production image on http://127.0.0.1:8000 (needs `SECRET_KEY` in `.env`) |
| `make docker-down` | Stop it |

Health check: `GET /health`. In development it also shows which API keys are configured (never their values).

### How the evaluations are kept honest

- **Strict gate:** every photo, advice scenario and weighed meal must come back with a complete result. A crashed
  or skipped one fails the gate; it is never left out of the averages.
- **Independent judge:** the advice is written by OpenAI (`OPENAI_MODEL`, gpt-6-luna) and scored by Claude from
  Anthropic (`JUDGE_MODEL`, claude-sonnet-5-5, needs `ANTHROPIC_API_KEY` in `.env`, evals only). No model or company
  grades its own work; the eval refuses to run if judge and writer are the same model.
- **Judge vs. human:** `python -m evals.run --suite advice --export-review` writes a review sheet to
  `evals/dataset/human_review/`. A person fills in their own scores (the judge's scores are at the end of the file,
  so they don't steer the reviewer), then `make judge-review` reports agreement. **First check (2026-12-30, 9 scenarios
  scored by a person):** every Claude score within 1 point of the human's, average difference 0.33, safe/unsafe agreed
  9 of 9.
- **Portion accuracy:** `evals/dataset/portions.yaml` holds meals weighed on a kitchen scale, with the error limit in
  `config/evals.yaml` (within 25 % on average). **No meals weighed yet**: the file explains how to add 10–15.

## Run with Docker (production mode, locally)

Needs Docker Desktop running and a `.env` with `SECRET_KEY` and the API keys.

```bash
make docker-up      # build + start in the background -> http://127.0.0.1:8000
docker compose logs -f web   # watch the logs (Ctrl+C to stop watching)
make docker-down    # stop
```

The container keeps its own food table (SQLite) in the `instance-data` Docker volume, separate from your local `instance/` folder.

## Deployment (Azure App Service)

The live app runs on **Azure App Service** (Linux, Python 3.13, Free F1 plan).

- **Auto-deploy:** every push to `main` runs [`.github/workflows/main_masala-macros.yml`](.github/workflows/main_masala-macros.yml), which deploys to Azure (about 2 minutes).
- **Startup command:** `gunicorn --bind=0.0.0.0 --timeout 120 wsgi:app`
- **Secrets:** set as App Service environment variables (`APP_ENV=production`, `SECRET_KEY`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `USDA_API_KEY`, `TAVILY_API_KEY`, `SCM_DO_BUILD_DURING_DEPLOYMENT=true`). Never in the repo.
- **CSS:** App Service doesn't run the Tailwind build, so the compiled `app/static/css/app.css` is committed. Run `make css` and commit it after changing templates.
- **Data:** the SQLite food table is a cache and may reset when Azure restarts the app. **User corrections are kept
  separately** in `/home/data/feedback.db` (chosen automatically on App Service; `/home` survives restarts and
  redeploys). Override with `FEEDBACK_DATABASE_URL`. Corrections saved before this change are copied over once.

## What one analysis does (and costs)

Photo → food recognition (gpt-6-luna, ~$0.0003) → for each food in parallel: saved food table (free) → USDA + AI matcher
(~$0.0002) → trusted web search for mixed dishes (OpenAI web search, **~$0.011 per new dish**; Tavily optional via `WEB_SEARCH_USE_TAVILY=true`) → AI estimate
as a labelled last resort → totals → allergen/diet rules + one-line advice (~$0.0002).
A photo of already-saved foods costs ~$0.0003 and takes ~5–7 s; each new mixed dish adds ~$0.011 and a few seconds. Failed web searches are remembered for 24 h so they aren't paid for twice.

## Project layout

```
app/
  __init__.py      app factory (security headers, request IDs, blueprints)
  config.py        Settings (env vars) + validated YAML config loaders
  errors.py        JSON errors for /api/*, friendly HTML pages otherwise
  security.py      CSP and other security headers
  routes/          pages.py (HTML), api.py (JSON: analyze, lookup, advice, feedback, profile/compute)
  db.py, models.py SQLAlchemy: cache db (food_items, lookup_misses) + feedback db (feedback_events)
  llm/             OpenAI client wrapper (cost/latency log), versioned prompt registry
  schemas/         shared data contracts (nutrition, profile, personalization, recognition)
  services/        image_processing, recognition, profile_calc, allergens, personalization, guardrails, feedback
  services/nutrition/  lookup chain: food_table, usda_client, matcher, web_search, validate, reconcile, estimate, math
  templates/       Jinja templates (base layout, partials, pages)
  static/          src/input.css (Tailwind source), js/, vendor/ (Alpine.js), img/
config/            trusted_sources, nutrition_defaults, allergens, diets, profile_options, prompts, pricing (YAML)
prompts/           versioned LLM prompts (food_recognition, usda_match, web_nutrition, nutrition_extraction, nutrition_estimate, advice)
evals/             run.py (suites + gate), judge_review.py (judge vs human), common.py (completeness check)
evals/dataset/     answer key (labels.yaml), advice scenarios, weighed meals (portions.yaml), human_review/,
                   test photos (images/ not committed)
scripts/           install_tailwind.sh (checksum-verified Tailwind CLI download)
tests/             pytest suite
```

## Notes

- **Secrets** live only in `.env` (git- and docker-ignored). `.env.example` is a blank template, so keep real keys out of it.
- **Frontend:** Jinja + Alpine.js (vendored, no CDN) + Tailwind v4 standalone CLI (no Node.js).
- **CSP:** inline `<script>` blocks are not allowed. Put JS in `app/static/js/`. Alpine needs `'unsafe-eval'`.
- **Port 5001** is used locally because macOS AirPlay Receiver occupies 5000.

## Milestones

| # | Milestone | Status |
|---|---|---|
| 1 | Project skeleton | ✅ Done |
| 2 | Profile | ✅ Done |
| 2.5 | Multiple profiles + switcher | ✅ Done |
| 3 | Upload + recognition | ✅ Done |
| 4 | USDA lookup + food table | ✅ Done |
| 5 | Results UI + edits | ✅ Done |
| 6 | Web fallback | ✅ Done |
| 7 | Personalization + guardrails | ✅ Done |
| 8 | LLMOps (Langfuse tracing, evals + quality gate) | ✅ Done |
| 9 | Deploy (cloud) | ✅ Done (Docker locally, Azure App Service live) |
