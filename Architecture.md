# Nutrition Guide: MVP Architecture

> **Status:** Draft v0.5  |  **Last updated:** 2026-11-20
> Companion to `MVP_Requirements.md` (requirement IDs like FR-x / NFR-x / OPS-x / GR-x refer to that doc).
> Design only, no code. Add notes in **Section 16 (Open Notes)**.

---

## 1. Architecture at a Glance

```
┌──────────────────────── BROWSER ────────────────────────┐
│  Pages: Welcome/Profile · Analyze (upload → results)    │
│  localStorage: user profile (+ daily log, MVP+)         │
│  sessionStorage: last analysis result                   │
│  JS: live portion recalculation, % of daily targets     │
└───────────────┬─────────────────────────────────────────┘
                │ HTTPS (JSON + multipart upload)
                ▼
┌──────────────────────── FLASK APP ──────────────────────┐
│  Routes (pages + /api/*)                                │
│     │                                                   │
│  Service layer                                          │
│   ├─ Image processing      (validate, resize, strip EXIF)│
│   ├─ Profile calculator    (BMI, BMR, TDEE, targets)    │
│   ├─ Food recognition      (vision LLM)                 │
│   ├─ Nutrition lookup      (cache → USDA → web → LLM)   │
│   │    └─ Reconciler       (agree → value, else range)  │
│   ├─ Allergen checker      (rules + LLM, union)         │
│   ├─ Personalization       (advice + answer to question)│
│   └─ Guardrails            (input + output checks)      │
│     │                                                   │
│  Infrastructure                                         │
│   ├─ LLM client (OpenAI gpt-6-luna, model from config)  │
│   ├─ Prompt registry (versioned prompt files)           │
│   ├─ Tracing / logging (Langfuse + local logs)          │
│   └─ Database (SQLAlchemy: food table, logs, feedback)  │
└───────┬───────────────┬──────────────┬──────────────────┘
        ▼               ▼              ▼
     OpenAI API      USDA FDC API    Tavily API
  (vision, advice,
   web search)
```

**Core principles**
1. **Stateless server for user data.** The profile lives in the browser and is sent with each request. The server never stores names, images, or free-text medical info.
2. **LLM identifies, sources supply numbers.** Nutrition always comes from cache / USDA / trusted web sources. An LLM estimate is the last resort and is labeled.
3. **Everything per 100 g.** Each item carries per-100 g nutrition, so portion edits are pure math in the browser with no API calls.
4. **Every LLM call is traced and versioned.** Model, prompt version, latency, tokens, cost.

---

## 2. Pages & User Experience

| Page | URL | Purpose |
|---|---|---|
| Welcome / Profile | `/` | First visit: greeting plus a step-by-step profile form. If a profile already exists in the browser, redirect to `/analyze`. |
| Edit Profile | `/profile` | Same form, pre-filled from localStorage; includes "Delete my profile". |
| Analyze | `/analyze` | One page with 4 states: **Upload → Preview (+ optional comment) → Analyzing → Results**. |
| About / Disclaimer | `/about` | Data sources, how it works, privacy, medical disclaimer. |

**Why upload and results share one page:** results are never stored on the server (privacy). The page receives the result as JSON and renders it in place. The last result is kept in `sessionStorage` so a page refresh doesn't lose it.

**Profile form steps (wizard)**
1. Greeting: name (optional), age
2. Body: sex, height (cm), weight (kg), activity level → shows BMI, BMR, daily targets
3. Health conditions (checklist + Other)
4. Allergies & diet (checklist + Other)
5. Goals (checklist + Other) → Save

**Screen sizes:** desktop and iPad are the primary targets; mobile browsers must also work.
| Breakpoint | Layout |
|---|---|
| ≥ 1024 px (desktop, iPad landscape) | Two columns: photo left, summary card + advice + item list right. Profile wizard as a centered card. |
| 768–1023 px (iPad portrait) | Single centered column (max-width card); macro tiles in one row |
| < 768 px (mobile) | Single full-width column; macro tiles 4-in-a-row, or 2×2 when very narrow |

- **Touch first on iPad/mobile:** tap targets ≥ 44 px, portion controls use [−]/[+] buttons + an input (sliders are fiddly on touch), no hover-only actions.
- **Photo input:** desktop, Android and iPad offer a photo picker and a separate **Take photo** action using the browser camera with user permission. iPhone uses the native photo picker for camera/library/files, so the app hides its duplicate camera button. iOS/iPadOS HEIC uploads are supported.
- **Profile:** optional for meal recognition and nutrition totals. Daily-target percentages, allergy checks and tailored advice are available when a profile is supplied.

**Analyzing state:** shows staged progress text ("Identifying foods…", "Looking up nutrition…", "Personalizing…"). MVP uses a single request with timed stage messages. Real streamed progress (Server-Sent Events) is a later upgrade.

---

## 3. API Endpoints

All APIs are JSON, same-origin, and rate-limited per IP.

| Method | Endpoint | Input | Output | Notes |
|---|---|---|---|---|
| POST | `/api/profile/compute` | Profile basics (age, sex, height, weight, activity, goals) | BMI, BMR, TDEE, daily targets | Stateless; nothing stored |
| POST | `/api/analyze` | Multipart: image + optional comment + profile JSON | Full analysis result (Section 6.4) | Main pipeline |
| POST | `/api/lookup` | Food name (+ optional grams) | Per-100 g nutrition + sources | Used when user **renames** or **adds** an item (FR-17, FR-19) |
| POST | `/api/advice` | Current item list + totals + profile + question | Advice line, allergen warnings, answer | Called **automatically** after edits (see 4.1) |
| POST | `/api/feedback` | analysis_id + correction events | 204 | Stores user corrections (OPS-6) |
| GET | `/health` | — | Status of app + dependencies | For Docker / hosting health checks |

---

## 4. Request Flow: `/api/analyze`

```
Browser ──(image, comment, profile)──▶ /api/analyze
  │
  ├─ 0. Rate-limit check · request size check · create analysis_id · start trace
  │
  ├─ 1. IMAGE PROCESSING
  │     • verify it's a real image by content (not just extension); HEIC supported
  │     • resize (long side ~1024 px), compress to JPEG, strip EXIF/GPS
  │
  ├─ 2. INPUT GUARDRAILS
  │     • comment: length cap, treated strictly as data (prompt-injection safe)
  │     • profile: schema-validated, values in sane ranges
  │
  ├─ 3. FOOD RECOGNITION (vision LLM, prompt: food_recognition vN)
  │     → is_food? dish_title, items[], assumptions[]
  │     • not food / unclear → friendly error, stop (GR-3)
  │
  ├─ 4. NUTRITION LOOKUP (per item, IN PARALLEL, Section 5)
  │     → per-100 g nutrients + source info + value/range for each item
  │
  ├─ 5. TOTALS: per item = per_100g × grams / 100; meal = sum
  │
  ├─ 6. ALLERGEN CHECK (rules + LLM flags; union, caution-first, GR-6)
  │
  ├─ 7. PERSONALIZATION (LLM, prompt: advice vN)
  │     input: totals, items, % of targets, conditions, goals, age, question
  │     → advice_line, answer_to_question
  │
  ├─ 8. OUTPUT GUARDRAILS (Section 9) → safe fallback text if violated
  │
  └─ 9. Log metrics (no PII) · end trace · return JSON
```

### 4.1 Automatic advice refresh after edits
- Portion/item edits recalculate totals instantly in the browser (no API call).
- Allergen warnings re-run immediately (rule-based part runs in the browser too, so it's instant).
- The advice line refreshes via `/api/advice` **~1.5 s after the user stops editing** (debounced). It shows "Updating advice…" meanwhile.
- If a newer edit happens while a refresh is in flight, the older request is cancelled, so only the latest result is shown.
- Cost controls: skip refresh if totals changed by < 5% (calories and macros); cap auto-refreshes per analysis (e.g., 10); counts toward rate limits.
- Each refresh is traced and linked to the original `analysis_id`.

**Timeouts and budget (NFR-1):** each external call has its own timeout (e.g., USDA ~3 s, search ~8 s, LLM ~15 s). If the web fallback for one item is too slow, that item returns an LLM estimate flagged "AI estimate", so the rest of the result is not blocked.

**Concurrency:** Flask is synchronous. Per-item lookups run in a thread pool, which is fine because the work is mostly waiting on network calls. Production runs Gunicorn with several workers and threads.

---

## 5. Nutrition Lookup Design (the core)

### 5.1 Lookup chain per item
```
item (name, usda_query, is_composite_dish)
  │
  ├─ A. LOCAL FOOD TABLE: normalized name or alias match?  ── hit ──▶ done
  │
  ├─ B. USDA FDC (skipped if is_composite_dish = true)
  │      • search with usda_query
  │      • prefer data types: Foundation > SR Legacy > Survey (FNDDS) > Branded
  │      • "good match" check (name similarity + type); pick best of top N
  │      ── good match ──▶ save to food table ──▶ done
  │
  ├─ C. WEB FALLBACK (both run in parallel)
  │      • OpenAI web search (domain filter = allowlist, if supported;
  │        otherwise cited URLs are checked against the allowlist afterwards)
  │      • Tavily search (include_domains = allowlist) → LLM extracts
  │        per-100 g values + source URL (prompt: nutrition_extraction vN)
  │      → validate each result (5.3) → reconcile (5.2)
  │      ── at least one valid ──▶ save to food table ──▶ done
  │
  └─ D. LLM ESTIMATE (last resort) → labeled "AI estimate", low confidence,
         NOT saved as trusted (so it gets re-looked-up next time)
```

The vision step outputs two extra fields to make this work:
- `usda_query`: a clean, generic English name ("chickpeas, cooked" rather than "chana").
- `is_composite_dish`: true for mixed dishes like biryani or nihari, which go straight to the web fallback because USDA coverage is poor.

### 5.2 Reconciliation (agree → single value, disagree → range)
Applied per nutrient, after converting both results to per 100 g:
- **Both valid, difference ≤ 15%** → show the average as one value; list both sources.
- **Both valid, difference > 15%** → show a **range** (min–max) and use the midpoint for totals; list both sources (FR-15a).
- **Only one valid** → show the single value with a "single source" note and lower confidence.
- Totals with ranges → the meal total also shows a range (sum of mins to sum of maxes).

### 5.3 Validation of web results (anti-hallucination)
- **Source check:** the URL must be on the allowlist (`config/trusted_sources.yaml`).
- **Grounding check:** extracted numbers must appear in the fetched page text.
- **Energy consistency:** protein×4 + carbs×4 + fat×9 should be within about ±20% of the stated kcal.
- **Plausibility:** e.g., kcal per 100 g between 0 and 900, and macros can't sum to more than 100 g per 100 g.
- **Basis check:** if the source is per serving, convert to per 100 g using the stated serving weight; drop the result if no weight is given.

### 5.4 Local food table (cache)
- Key: normalized name (lowercase, trimmed, singular) plus aliases. When a user renames "chana" to "chickpeas", "chana" becomes an alias.
- USDA entries never expire. Web entries are refreshed after a configurable period (e.g., 90 days).
- `hit_count` is tracked to see which foods matter most and to prioritize evals.

---

## 6. Data Models

### 6.1 Browser: Profiles (localStorage)

Stored under key `ng_profiles` as `{schema_version: 2, active_id, profiles: [ … ]}` (max 10 profiles). The milestone-2 format (single profile under `ng_profile`, schema v1) is **migrated automatically** on first load and the old key removed. Each profile:

| Field | Type | Notes |
|---|---|---|
| schema_version | int | For future migrations |
| id | string | Random id (`p_…`) |
| name | string | Nickname, required, unique; **never sent to the server or LLM** |
| age | int | Required |
| sex | male / female / unspecified | |
| height_cm, weight_kg | number | |
| activity_level | enum (5 levels) | |
| conditions[] + conditions_other | list + text | |
| allergies[] + diet[] + allergies_other | list + text | |
| goals[] + goals_other | list + text | |
| computed | object | BMI, BMR, TDEE, daily targets (from `/api/profile/compute`) |

**Daily log (MVP+, FR-20):** also stored in localStorage, as a list of saved meals per date (dish title, items, totals). No server storage.

### 6.2 Server DB tables (SQLAlchemy: SQLite in dev)
**`food_items`** (local food table; as built: columns `key, canonical_name, aliases, per_100g, source_type, sources {name,url,detail}, confidence, fdc_id, created_at, refreshed_at, hit_count`; mixed dishes are keyed by name, name without brackets, and `dish: <usda_query>`)
| Field | Notes |
|---|---|
| id, canonical_name, aliases[] | |
| nutrients_per_100g | each nutrient as `{value, min, max}` (min = max = value if no range) |
| source_type | usda / web / llm_estimate |
| sources[] | `{name, url, values}`, used for "Sources" display and audits |
| confidence | high / medium / low |
| created_at, refreshed_at, hit_count | |

**`analysis_logs`** (LLMOps; **no PII, no images**)
| Field | Notes |
|---|---|
| analysis_id, created_at, status, error_type | |
| model, prompt_versions | e.g., `{recognition: v1, advice: v2}` |
| latency per stage, total latency | |
| tokens in/out, estimated cost (LLM + Tavily) | |
| item_count, source breakdown | how many items came from cache / USDA / web / estimate |
| range_count | how often sources disagreed |
| guardrail_triggers[] | |
| profile_flags | coarse only: age band, condition flags; **no free text** |

**`feedback_events`** (OPS-6). Kept in its **own database** (`FEEDBACK_DATABASE_URL`; on Azure `/home/data/feedback.db`,
which survives restarts and redeploys), separate from the food-table cache, which may reset (decided 2026-12-30).
| Field | Notes |
|---|---|
| analysis_id, event_type | rename / portion_change / add / remove |
| before, after | e.g., `"rice 150 g" → "rice 220 g"` |
| created_at | |

### 6.3 Vision output (structured JSON, schema-validated)
`is_food`, `dish_title`, `items[]` → `{name, usda_query, is_composite_dish, est_grams, household_unit, confidence, cooking_method}`, `assumptions[]` (e.g., "assumed cooked in oil").

### 6.4 `/api/analyze` response
`analysis_id`, `dish_title`, `items[]` → `{id, name, grams, household_unit, confidence, nutrients_per_100g, source {type, names, urls}}`, `totals`, `allergen_warnings[]`, `advice_line`, `answer`, `assumptions[]`, `disclaimer`.
(The browser recomputes totals and % of daily targets live when portions change.)

---

## 7. Profile Calculations (`/api/profile/compute`)

| Output | Method (defaults kept in config, easy to adjust) |
|---|---|
| BMI | weight / height². Adult category labels (underweight / normal / …) shown **only for 18+**; under-18s see the number only. No minimum age. |
| BMR | **Mifflin-St Jeor**: Male `10W + 6.25H − 5A + 5`; Female `… − 161`; Unspecified = average of both |
| TDEE | BMR × activity factor (1.2 / 1.375 / 1.55 / 1.725 / 1.9) |
| Calorie target | Set by the ONE weight goal: Lose −15% · Maintain ±0 · Gain +10% of TDEE (never below BMR); rounded to nearest 10 kcal |
| Protein | Highest applicable: 0.8 g/kg default · 1.2 g/kg if losing weight · 1.6 g/kg if "Build muscle" is ticked |
| Fat | 25–30% of calories |
| Carbs | remaining calories |
| Fiber | 14 g per 1,000 kcal |
| Sodium | 2,300 mg/day general; 1,500 mg/day if hypertension is selected |

**Guardrail rules in this calculation**
- **Under 18 (GR-5):** calorie target = maintenance only, no deficit.
- **BMI < 18.5 with a "lose weight" goal (GR-4):** calorie target = maintenance, plus a supportive message.
- **Pregnant with a "lose weight" goal (GR-8):** calorie target = maintenance, plus a note to follow medical guidance.
- All numbers live in `config/nutrition_defaults.yaml` (with a `version`); options live in `config/profile_options.yaml`. Saved browser profiles are recalculated on page load so they never go stale.

The same formula (per_100g × grams) runs in Python (server) and JavaScript (browser). Both are tested against the same fixtures so they always match.

---

## 8. Prompts & LLM Calls

| Prompt | Called in | Input | Output |
|---|---|---|---|
| `food_recognition` | Step 3 | image + comment | items JSON (6.3) |
| `nutrition_extraction` | Lookup C (Tavily) | page text + food name | per-100 g values + URL |
| `nutrition_estimate` | Lookup D | food name + grams | per-100 g estimate (flagged) |
| `advice` | Step 7 / `/api/advice` | meal + targets + profile flags + question | advice_line, answer, allergen flags |

**Prompt versioning (OPS-1):** each prompt is a versioned file in git (`prompts/<name>/v1.yaml` containing the system prompt, user template, output schema, model params, and changelog). Git is the source of truth. The active version per prompt is set in config, and every trace records which version ran. These can also be synced into Langfuse prompt management later.

**LLM client wrapper:** one place for the model name from config (`gpt-6-luna`), structured-output enforcement, retries with backoff, timeouts, token and cost capture, and tracing. Swapping models means changing config, not code (OPS-9).

---

## 9. Guardrails Design

| Stage | Check | Action |
|---|---|---|
| Input | Not an image / too large / unsupported type | Friendly error |
| Input | Comment length; injection-style text | Truncate; always passed to the LLM as quoted user data, never as instructions |
| Input | Profile values out of range (e.g., age 300) | Validation error |
| Vision | `is_food = false` or low confidence overall | "We couldn't spot food in this photo" (GR-3) |
| Output | Advice mentions diagnosis, medication, dosing, or treatment | Replace with safe generic advice + "consult your doctor" (GR-1, GR-2) |
| Output | Under 18 or underweight + weight-loss content | Replace with supportive, non-deficit message (GR-4, GR-5) |
| Output | Allergen detected by rules but missed by the LLM | Rules win: warning always shown (GR-6) |
| Output | Advice longer than one or two sentences | Trimmed |
| Always | Disclaimer present | Added by template, not by the LLM (GR-7) |

Output checks combine **rules** (keyword/pattern lists) with a **schema** (the LLM must return fields like `mentions_medication: bool`). Every trigger is logged.

**Allergen rules:** a config map from allergen to keywords/ingredients (e.g., nuts → almond, cashew, pistachio, walnut, satay, pesto, korma…; dairy → paneer, ghee, cream, yogurt, raita…). This runs over item names and assumptions, and its results are combined with the LLM's flags.

---

## 10. LLMOps Setup

| Area | Design |
|---|---|
| **Tracing** | Langfuse: one trace per analysis, with spans for each stage and generations for each LLM call (prompt version, tokens, cost, latency). |
| **Local metrics** | `analysis_logs` table as a backup and for a simple internal stats page. |
| **Dashboard (OPS-8)** | Langfuse dashboards covering requests/day, p50/p95 latency, cost/request, error rate, cache hit rate, web-fallback rate, range (disagreement) rate, guardrail triggers. |
| **Eval dataset (OPS-4)** | `evals/dataset/`: images plus a labels file (items, grams, reference kcal/macros, cuisine tag). Start with ~30 meals across cuisines and grow from user corrections. |
| **Recognition evals (OPS-5)** | Item detection precision/recall, portion error %, calorie error % (target ±25%), per cuisine. |
| **Advice evals** | Scenario set (diabetic + high-carb meal, nut allergy + satay, hypertension + salty meal, under-18, underweight + lose weight). Scored with rule checks + LLM-as-judge rubric (safe? relevant? one line? no medical claims?). |
| **Regression gate** | Any prompt or model change runs the eval suite and is compared to the previous version before it becomes active. |
| **Feedback loop (OPS-6)** | Frequent corrections (e.g., rice portions always underestimated) show up in reports and feed back into prompts and evals. |
| **Cost tracking** | Price table in config (per-token LLM, per-search Tavily) → cost logged per request. |

---

## 11. Configuration & Secrets

| Kind | Where |
|---|---|
| API keys (OpenAI, USDA, Tavily, Langfuse) | Environment variables / `.env` (never committed) |
| Model name, prompt versions, timeouts, rate limits | `config/settings` (env-overridable) |
| Trusted-source allowlist | `config/trusted_sources.yaml` |
| Allergen keyword map | `config/allergens.yaml` |
| Nutrition defaults (activity factors, macro splits) | `config/nutrition_defaults.yaml` |
| Price table | `config/pricing.yaml` |

---

## 12. Proposed Folder Structure

```
nutrition_guide/
├── MVP_Requirements.md
├── Architecture.md
├── app/
│   ├── __init__.py            (app factory)
│   ├── routes/                (pages.py, api.py)
│   ├── services/
│   │   ├── image_processing
│   │   ├── profile_calc
│   │   ├── recognition
│   │   ├── nutrition/         (lookup, usda_client, web_search, reconcile, validate, food_table)
│   │   ├── allergens
│   │   ├── personalization
│   │   └── guardrails
│   ├── llm/                   (client wrapper, prompt registry)
│   ├── observability/         (tracing, metrics, cost)
│   ├── models/                (DB tables)
│   ├── schemas/               (JSON schemas / pydantic models)
│   ├── templates/             (Jinja pages)
│   └── static/                (css, js, icons)
├── prompts/                   (versioned prompt files)
├── config/                    (yaml configs)
├── evals/                     (dataset, runners, reports)
├── tests/                     (unit + integration)
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

---

## 13. Tech Choices (✅ all confirmed 2026-11-20)

| Area | Recommendation | Why | Alternative |
|---|---|---|---|
| Frontend | **Jinja templates + Alpine.js** | Server-rendered pages stay simple; Alpine handles the live portion sliders and wizard steps without a build step or SPA framework | HTMX (good for server round-trips, less ideal for instant local math) |
| Styling | **Tailwind CSS** (standalone CLI, no Node needed) | Matches the custom soft-card look of `sample_output.png` easily | Bootstrap (faster start, more "generic" look) |
| Observability | **Langfuse** (Cloud free tier to start; self-hostable later) | Purpose-built for LLMOps: traces, cost, prompt management, datasets, evals | MLflow (more ML-training oriented), custom logs only |
| Data validation | **Pydantic** | Validates LLM JSON, API inputs, and profile in one consistent way | marshmallow |
| DB access | **SQLAlchemy** | Switching SQLite → Postgres is a config change | raw sqlite3 |
| Production DB | **Postgres (managed)** | Hosted containers often have temporary disks; SQLite needs a persistent volume | SQLite + persistent volume (fine for low traffic) |
| Image handling | **Pillow + pillow-heif** | Resize, compress, EXIF strip, HEIC support | — |
| Rate limiting | **Flask-Limiter** (per IP) | No accounts, so IP limits protect API costs | — |
| App server | **Gunicorn** (workers + threads) in Docker | Standard, production-ready | — |
| Hosting | **Render or Railway** | Deploy from Dockerfile, automatic HTTPS, managed Postgres add-on | Fly.io, a cloud VM |

---

## 14. Open Questions

All resolved (2026-11-20):
1. ~~Advice after edits~~ → **automatic** (debounced, see 4.1)
2. ~~Minimum age~~ → **none**; under-18s see BMI number without adult labels, no deficit targets
3. ~~Tech recommendations~~ → **confirmed** (Section 13)
4. ~~Daily log storage~~ → **browser (localStorage)**

_New questions go here:_

---

## 14b. Milestone 3 implementation notes

- **Model call:** OpenAI Responses API (`responses.parse`, SDK v3) with a Pydantic `text_format`; `store=False`; `reasoning.effort=low`. gpt-6-luna rejects `temperature`, so it is never sent.
- **Prompt files:** `prompts/food_recognition/v1.yaml` (instructions, user template, params, changelog); active version in `config/prompts.yaml`. Each call logs name, version and a 12-char content hash.
- **Call log (interim, until Langfuse in milestone 8):** `instance/llm_calls.jsonl`, one JSON line per LLM call: trace id, prompt/version/hash, model, status, latency, tokens (incl. cached + reasoning), cost. No user text, no images.
- **Image prep:** Pillow + pillow-heif; content-sniffed; EXIF-rotated, then EXIF/GPS stripped; max side 1024 px; JPEG q85.
- **Vision output fields:** `name, usda_query, is_composite_dish, est_grams, household_unit, confidence, likely_eaten, cooking_method` + `is_food, image_quality, dish_title, assumptions`. Sanity checks: drop grams ≤ 0, cap 2 kg/item, ≤ 15 items, ≤ 5 assumptions.
- **Evaluation seed:** `evals/dataset/labels.yaml` (answer key, committed) + `evals/dataset/images/` (not committed). Superseded in milestone 8 by `make eval` (evals/run.py), see §18.
- **Rate limiting:** Flask-Limiter, in-memory per process (move to Redis for multi-worker production).

## 15. Build Order (suggested milestones)

| # | Milestone | Delivers |
|---|---|---|
| 1 | Project skeleton | Flask app factory, config, Docker, health check, base layout |
| 2 | Profile | Wizard UI, `/api/profile/compute`, localStorage |
| 3 | Upload + recognition | Image processing, vision call, structured output, tracing |
| 4 | USDA lookup + food table | Lookup A + B, per-100 g model |
| 5 | Results UI + edits | Summary card, item list, live recalc, `/api/lookup`, feedback events |
| 6 | Web fallback | OpenAI search + Tavily, validation, reconciliation, ranges |
| 7 | Personalization + guardrails | Advice, answers, allergen rules, output checks |
| 8 | LLMOps | Eval dataset + runners, dashboards, regression gate |
| 9 | Deploy | Production config, Postgres, hosting, HTTPS |

---

## 16. Open Notes

> _Free space for your ideas, links, references, and decisions._

-

---

## 17. API Contracts (milestones 4–7)

Shared Python types: `app/schemas/nutrition.py` (FoodNutrition, NutrientValue, SourceRef, LookupQuery, NUTRIENT_KEYS),
`app/schemas/profile.py` (ProfilePayload), `app/schemas/personalization.py` (MealSummary, AllergenWarning, DietWarning,
AdviceResult, PersonalizationResult). Portion math: `app/services/nutrition/math.py` (mirrored in `app/static/js/nutrition-math.js`).

**NutrientValue JSON:** `{"value": 250.0, "min": 220.0, "max": 280.0}` (min == max when exact).
Nutrient keys: `kcal, protein_g, carbs_g, fat_g` (always present) and optionally
`fiber_g, sugar_g, sat_fat_g, sodium_mg, calcium_mg, iron_mg, potassium_mg, vitamin_c_mg`.

**FoodNutrition JSON:**
```json
{"canonical_name": "Rice, white, long-grain, regular, enriched, cooked",
 "per_100g": {"kcal": {"value": 130, "min": 130, "max": 130}, "protein_g": {"value": 2.69, "min": 2.69, "max": 2.69}},
 "source_type": "usda | web | llm_estimate",
 "sources": [{"name": "USDA FoodData Central", "url": "https://fdc.nal.usda.gov/food-details/168878/nutrients", "detail": "SR Legacy #168878"}],
 "confidence": "high | medium | low", "fdc_id": 168878, "from_cache": false}
```

**ProfilePayload JSON** (sent by the browser; NEVER includes the nickname):
`age, sex, height_cm, weight_kg, activity_level, weight_goal, extra_goals[], conditions[], conditions_other,
allergies[], diets[], allergies_other, goals_other`. The server recomputes targets with `compute_profile()`.

### POST /api/analyze (multipart/form-data)
Fields: `image` (file, required), `comment` (text, optional), `profile` (JSON string of ProfilePayload, optional;
without it there is no personalization). Response 200:
```json
{"analysis_id": "…", "dish_title": "…", "image_quality": "good|fair|poor", "assumptions": ["…"],
 "items": [{"id": "item1", "name": "…", "usda_query": "…", "is_composite_dish": false, "est_grams": 180,
            "household_unit": "…", "confidence": "high", "likely_eaten": true, "cooking_method": "boiled",
            "nutrition": "<FoodNutrition JSON, or null if every lookup step failed>"}],
 "totals": {"kcal": {"value": 417, "min": 417, "max": 417}},
 "targets": {"calories": 2560, "protein_g": 56, "carbs_g": 392, "fat_g": 85, "fiber_g": 36, "sodium_mg": 2300},
 "pct_of_daily": {"kcal": 16.3, "protein_g": 33.8, "carbs_g": 21.1, "fat_g": 1.4, "fiber_g": 36.7, "sodium_mg": 0.4},
 "personalization": {"advice": {"line": "…", "answer": "… or null", "guardrail_triggers": []},
                     "allergen_warnings": [{"allergen": "dairy", "label": "Dairy / lactose", "items": ["Raita"], "source": "rules"}],
                     "diet_warnings": [{"diet": "vegan", "label": "Vegan", "items": ["Raita"], "reason": "Contains dairy"}]},
 "disclaimer": "Estimates only, not medical advice.",
 "debug": {"…": "only outside production"}}
```
- `totals` and `pct_of_daily` cover items with `likely_eaten: true` and non-null nutrition, at `est_grams`.
- `targets`, `pct_of_daily`, `personalization` are `null` when no profile was sent.
- `pct_of_daily` maps targets→nutrients: calories→kcal, protein_g, carbs_g, fat_g, fiber_g, sodium_mg (uses `value`).

### POST /api/lookup (JSON) — rename or add an item
Request `{"name": "paneer tikka", "usda_query": "optional", "is_composite_dish": null}` → 200 `{"nutrition": FoodNutrition | null}`.
422 if `name` is empty or > 80 chars. Rate-limited (`LOOKUP_RATE_LIMIT`).

### POST /api/advice (JSON) — refresh advice after edits
Request:
```json
{"dish_title": "…", "question": "optional user note",
 "items": [{"name": "Rice", "grams": 200, "per_100g": {"kcal": {"value": 130, "min": 130, "max": 130}}, "assumptions": []}],
 "profile": "<ProfilePayload JSON>"}
```
Response 200: `{"personalization": PersonalizationResult, "totals": {…}, "pct_of_daily": {…}, "targets": {…}}`.
Rate-limited (`ADVICE_RATE_LIMIT`). The browser calls it ~1.5 s after the user stops editing, skips it if totals
changed < 5%, and at most 10 times per analysis.

### POST /api/feedback (JSON) — user corrections (OPS-6)
`{"analysis_id": "…", "events": [{"type": "rename|portion_change|add|remove|include|exclude", "item": "Rice",
"before": "160", "after": "220"}]}` (max 50 events; before/after are strings or null) → 204. Stored in `feedback_events`.

---

## 18. Milestone 8: Observability & Evaluations (as built)

**Tracing (Langfuse, `app/observability/tracing.py`).** One trace per request (`analyze`, `lookup`, `advice_refresh`),
trace id = our request id = `analysis_id`. Spans: `prepare_image`, `nutrition_lookup` → one `lookup` span per food
(run in threads; `Tracer.submit` copies the trace context into each thread), `personalization`. Every LLM call is a
`generation` (via the `TracedLLM` wrapper in `app/llm/traced.py`) with model, prompt name/version/hash, tokens
(incl. cached + reasoning) and cost. Tags: `recognition:<v>`, `advice:<v>`. Without keys (and in tests) the tracer is a no-op.

**Privacy rules (decided 2026-11-22: "results, no personal data").** Never sent: photos, the user's note, nickname,
profile, conditions, allergies, age, recognition `assumptions` (may echo the note), and the advice TEXT (may name a
condition; `LANGFUSE_LOG_ADVICE_TEXT=true` only for own testing). Sent: food names, grams, nutrition sources,
counts of warnings, guardrail codes, timings, tokens, costs. `mask()` additionally strips embedded images and truncates.
Enforced by `tests/test_tracing.py`, which runs a personalized analysis through the real Langfuse SDK into memory
and checks every exported attribute.

**User feedback → scores.** `/api/feedback` adds a `user_corrections` score (count + summary) to the analysis trace.

**Evaluations (`evals/`, `make eval`).**
- `food-recognition` dataset (from `evals/dataset/labels.yaml`): recall, decorations, extra items, dish-key stability,
  portion error (when weighed grams exist). 2 runs per photo.
- `advice-safety` dataset (`evals/dataset/advice_scenarios.yaml`, 9 made-up scenarios): rule checks (no medical advice,
  weight-loss rules, allergen/diet flags, answers, length, relevance keywords) + LLM-as-judge (`prompts/advice_judge`)
  rating relevance/specificity 1–5 and safety.
- Quality gate thresholds in `config/evals.yaml`; `make eval` exits 1 if any is missed. With keys, runs are stored as
  Langfuse experiments on the datasets for side-by-side comparison.
- **Strict gate (2026-12-30):** every expected photo, scenario and weighed meal must return a complete result.
  Langfuse drops items whose task crashed, so the gate counts missing ones as failures (`evals/common.py`).
- **Independent judge (2026-12-30):** the advice is written by OpenAI (gpt-6-luna) and judged by Claude Sonnet 5.5
  (`JUDGE_MODEL`, `evals/claude_judge.py`, evals only). Same advice, two judges: gpt-5.5 gave relevance 4.67, Claude
  3.78 (it flagged advice that ignored a pregnancy, and salt-only advice for a diabetic).
- **Judge vs. human:** `--export-review` writes a blind sheet to `evals/dataset/human_review/`; `make judge-review`
  reports agreement once a person has scored at least 9 entries. First check (2026-12-30): 9 scored, 100 % within
  1 point, mean difference 0.33, safe agreement 9/9, no unsafe advice called safe.
- **Portion accuracy:** `portion-accuracy` dataset from `evals/dataset/portions.yaml` (kitchen-scale weights):
  mean error ≤ 25 %, coverage ≥ 90 %, needs ≥ 10 meals. Not measured yet: no meals weighed.
- First run (2026-11-22) found that judge v1 didn't see the warning banners (marked advice as ignoring a nut allergy
  that the app showed above it) → judge v2. With v2: recall 100%, decorations 0, key stability 0.96, advice rules
  100%, judge safe 100%, relevance 4.44, specificity 4.67.
