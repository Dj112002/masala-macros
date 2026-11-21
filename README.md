# Nutrition Guide

*Snap your plate, know your nutrition.* A Flask web app that analyzes a meal photo and shows its nutrition, with personal guidance.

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
| `make try-recognition` | Run **real** food recognition on `evals/dataset/images/` and grade it (paid, ~$0.0003/photo) |
| `make compare-prompts A=v1 B=v2` | A/B test two prompt versions on the eval photos (paid) |
| `make css` | Build minified CSS once |
| `make docker-up` | Build and run the production image on http://127.0.0.1:8000 (needs `SECRET_KEY` in `.env`) |
| `make docker-down` | Stop it |

Health check: `GET /health`. In development it also shows which API keys are configured (never their values).

## Project layout

```
app/
  __init__.py      app factory (security headers, request IDs, blueprints)
  config.py        Settings (env vars) + validated YAML config loaders
  errors.py        JSON errors for /api/*, friendly HTML pages otherwise
  security.py      CSP and other security headers
  routes/          pages.py (HTML), api.py (JSON)
  templates/       Jinja templates (base layout, partials, pages)
  static/          src/input.css (Tailwind source), js/, vendor/ (Alpine.js), img/
config/            trusted_sources, nutrition_defaults, allergens, pricing (YAML)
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
| 4 | USDA lookup + food table | ⏳ Next |
| 5 | Results UI + edits | |
| 6 | Web fallback | |
| 7 | Personalization + guardrails | |
| 8 | LLMOps | |
| 9 | Deploy | |
