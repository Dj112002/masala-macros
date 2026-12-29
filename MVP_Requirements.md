# Nutrition Guide: MVP Requirements

> **Status:** Draft v0.7  |  **Last updated:** 2026-11-20
> Living document. Add notes under the relevant section or in **Section 18 (Open Notes)**.
> Decisions made so far are recorded in **Section 16 (Decision Log)**.

---

## 1. Overview

A Flask-based web app where a user can **analyze a meal photo without creating a profile** or optionally create a quick health profile for personalized guidance. The app identifies foods, estimates portions, and shows the **nutritional content** (calories, macros, key micronutrients) in a clean, simple UI. Users can choose an existing photo or capture one with their device camera.

With an optional profile, it also gives **one line of personalized advice** based on health conditions, allergies, and goals (general guidance only, never diagnosis or treatment; see Section 3).

**One-line pitch:** *Snap your plate, know your nutrition.*

---

## 2. Goals (MVP)

- G1: User can analyze a food image without a profile, using gallery / files / photo library or device camera.
- G2: System identifies food items in the image and estimates portion sizes.
- G3: System shows nutritional breakdown per item and in total.
- G4: User can **correct** detected items and portions, and the nutrition updates.
- G5: A one-time profile optionally personalizes results with daily targets, conditions, allergies and goals; core meal nutrition works without a profile.
- G6: Clean, modern UI designed primarily for **desktop and iPad (tablet)**, and fully usable in **mobile browsers** (responsive).
- G7: Built with LLMOps practices from day one (logging, evals, prompt versioning, guardrails).

## 3. Non-Goals (out of scope for MVP)

- Full user accounts / login / social features
- Long-term meal planning or diet programs
- **Medical diagnosis, medication/dosing, or treatment advice.** General, condition-aware guidance *is* in scope (e.g., "This meal is high in carbs (~60 g); if you're managing diabetes, consider a smaller rice portion.")
- Native mobile apps
- Barcode scanning (future phase)
- Languages other than English
- Imperial units (metric only)

---

## 4. Target Users

| Persona | Need |
|---|---|
| Health-conscious adult | Quick view of "what's in my plate" |
| Fitness / goal-oriented user | Calories and protein at a glance, vs. daily targets |
| User managing a condition (e.g., diabetes, hypertension) | Simple, condition-aware guidance on a meal |
| User with allergies | Clear warnings if a meal likely contains an allergen |
| Curious eater (any cuisine) | Learn about nutrition of everyday and regional foods |

**Cuisine coverage:** all cuisines should work (Western, South Asian, Middle Eastern, East Asian, etc.).

> _Add/adjust personas here:_

---

## 5. Core User Flow

```
FIRST VISIT ONLY
[Welcome / Greeting]
   → Name (optional), Age (required)
   → Sex, Height (cm), Weight (kg), Activity level
   → App calculates and shows BMI, BMR, daily calorie and macro targets
   → Health conditions (checklist + "Other" free text)
   → Allergies / dietary preferences (checklist + "Other" free text)
   → Health goals (checklist + "Other" free text)
   → Save profile → go to Upload page

EVERY VISIT
[Upload page]
   → Upload image (gallery / files / photo library)
   → [Preview & confirm image] (replace if needed)
   → Optional: add comment or question (e.g., "cooked in ghee", "Is this OK before gym?")
   → [Analyzing…]
   → [Results page] (see Section 7 wireframe)
   → [Edit items / portions] → nutrition recalculates instantly
   → [Save to today's log] (MVP+)

ANYTIME
   → [Edit profile] from header/menu
```

---

## 6. Functional Requirements

### 6.1 User Profile (one-time onboarding)
| ID | Requirement | Priority |
|---|---|---|
| FR-P1 | Collect a **nickname** (required, unique, max 30 chars; first profile defaults to "Me"). Used only to tell profiles apart; never sent to the server | Must |
| FR-P2 | Collect age (**required**) during greeting | Must |
| FR-P3 | Collect sex (Male / Female / Prefer not to say) for BMR calculation | Must |
| FR-P4 | Collect height (cm) and weight (kg) | Must |
| FR-P5 | Collect activity level (Sedentary / Light / Moderate / Active / Very active) | Must |
| FR-P6 | Calculate and show **BMI** and **BMR** (Mifflin-St Jeor); if "Prefer not to say", use average of male/female formulas | Must |
| FR-P7 | Calculate daily calorie target (TDEE = BMR × activity factor, adjusted for goal) and macro targets | Must |
| FR-P8 | Health conditions **checklist + "Other"** (e.g., Diabetes, Pre-diabetes, Hypertension, High cholesterol, PCOS, Thyroid, Kidney disease, Heart disease, Pregnancy, None) | Must |
| FR-P9 | Allergies / diet **checklist + "Other"** (Tree nuts, Peanuts, Dairy/Lactose, Gluten, Eggs, Soy, Shellfish, Fish, Sesame; Vegetarian, Vegan, Halal, Keto/low-carb) | Must |
| FR-P10 | Goals: **one main weight goal** (Lose / Maintain / Gain; sets calories) **+ optional extras checklist** (Build muscle, Eat healthier, Manage a health condition) **+ "Other"**. Extras adjust protein and advice only. | Must |
| FR-P11 | Profile is entered **once** and remembered on return visits | Must |
| FR-P12 | User can view/edit/delete their profile anytime | Must |
| FR-P13 | Age-based handling: users under 18 see nutrition info but **no calorie-deficit / weight-loss targets** | Must |
| FR-P14 | **Multiple profiles** (up to 10) in one browser, e.g. family members; add / view / edit / delete each | Must |
| FR-P15 | **"Analyzing for" switcher** in the header (desktop/iPad) and mobile menu; the Analyze page follows the active person | Must |
| FR-P16 | Consent note when adding someone else: only with their permission or as parent/guardian | Must |

### 6.2 Image Input
| ID | Requirement | Priority |
|---|---|---|
| FR-1 | Upload image from device: gallery / files / photo library (JPG, PNG, HEIC, WEBP) | Must |
| FR-2 | Capture a meal photo with the device camera from the Analyze page on desktop and mobile browsers | Must |
| FR-3 | Image preview before submitting, with replace option | Must |
| FR-4 | Max file size limit (e.g., 10 MB) and auto-resize/compress | Must |
| FR-5 | Reject non-food / unclear images with a friendly message | Should |

### 6.3 User Comment / Question (optional)
| ID | Requirement | Priority |
|---|---|---|
| FR-10 | Optional text box before analysis | Should |
| FR-10a | Comment is used as **context to improve analysis** (e.g., "cooked in ghee", "no sugar", "half portion") | Should |
| FR-10b | If a question is asked, the **answer is shown on the results page** | Should |

### 6.4 Food Recognition
| ID | Requirement | Priority |
|---|---|---|
| FR-6 | Detect multiple food items in one image | Must |
| FR-7 | Estimate portion size per item (grams + household unit: cup, piece, bowl) | Must |
| FR-8 | Provide a confidence level per detected item | Should |
| FR-9 | Support **all cuisines**, including regional/cultural dishes | Must |
| FR-9a | Generate a short dish title for the whole plate (e.g., "Roasted pumpkin, quinoa, tomatoes & greens salad") | Must |

### 6.5 Nutrition Output
| ID | Requirement | Priority |
|---|---|---|
| FR-11 | Show calories, protein, carbs, fat, fiber: per item and total | Must |
| FR-12 | Show sugar, sodium | Should |
| FR-13 | Show key micronutrients (iron, calcium, vitamin C, etc.) | Could |
| FR-14 | Visual summary (macro icons as in sample, optional pie/bar chart) | Should |
| FR-15 | Show data source(s) for nutrition values (e.g., "USDA", or web source names) | Must |
| FR-15a | When sources disagree, show a **range** (e.g., "240–280 kcal") with the sources listed; see Section 8 | Must |
| FR-16 | Display disclaimer: "Estimates only, not medical advice" | Must |

### 6.6 User Correction (critical for accuracy)
| ID | Requirement | Priority |
|---|---|---|
| FR-17 | Edit / rename a detected food item (triggers a new nutrition lookup for that item) | Must |
| FR-18 | Adjust portion size (slider or input), with nutrition recalculating **instantly** (local scaling, no new search) | Must |
| FR-19 | Add a missed item or remove a wrong one | Must |

### 6.7 Personalization (promoted to MVP)
| ID | Feature | Priority |
|---|---|---|
| FR-21 | **Daily targets (with profile):** show meal as "% of your daily needs" (calories, protein, carbs, fat, fiber) | Must |
| FR-22 | **One-line personalized advice (with profile)** based on conditions + goals + meal (e.g., "High in sodium; keep an eye on it with hypertension") | Must |
| FR-24 | **Allergen / diet warnings (with profile):** prominent alert if meal likely contains a user's allergen or conflicts with diet (vegan, halal, etc.) | Must |

### 6.8 Pairing Features (MVP+, later)
| ID | Feature | Value | Priority |
|---|---|---|---|
| FR-20 | **Daily log:** save analyzed meals and see the day's totals (stored in the browser, like the profile) | Turns a one-off tool into a habit | Should |
| FR-23 | **Healthier swap suggestions:** e.g., "Swap fried paratha for whole-wheat roti to save ~150 kcal" | High user value | Could |
| FR-25 | **Ask about this meal:** chat follow-up after results | Natural LLM extension | Could |
| FR-26 | **Text-only logging:** type "2 rotis + daal" when no photo is available | Fallback input path | Could |

> _Add more pairing ideas here:_

---

## 7. Results Page Layout

Based on `sample_output.png`. Summary card on top, details below.

```
┌─────────────────────────────────────────┐
│                                         │
│            [ Meal photo ]               │
│                                         │
├─────────────────────────────────────────┤
│ Roasted pumpkin, quinoa, tomatoes       │
│ & greens salad.                         │
│ 261 Cal   (13% of your daily needs)     │
│                                         │
│  [icon]    [icon]    [icon]    [icon]   │
│  8.6 g     33.3 g    11.7 g    7.5 g    │
│ Protein    Carbs     Fats      Fiber    │
├─────────────────────────────────────────┤
│ ⚠ Allergen alert: contains nuts         │  ← only if relevant
├─────────────────────────────────────────┤
│ 💡 Good fiber and low fat: a solid      │  ← one-line advice
│    choice for your weight-loss goal.    │
├─────────────────────────────────────────┤
│ 💬 Your question: "OK before gym?"      │  ← only if asked
│    Answer: ...                          │
├─────────────────────────────────────────┤
│ ▼ Items detected (4)                    │  ← expandable
│   Quinoa     ~80 g  [−][+]  110 kcal ✎ ✕│
│   Chickpeas  ~50 g  [−][+]   82 kcal ✎ ✕│
│   ...                                   │
│   [+ Add item]                          │
├─────────────────────────────────────────┤
│ Sources: USDA, ...   ·   Estimates only,│
│ not medical advice.                     │
└─────────────────────────────────────────┘
```

**UI notes:** clean, light, rounded cards, soft shadows, icon tiles for macros (as in sample).

**Screen sizes (priority order):**
| Priority | Device | Layout |
|---|---|---|
| 1 | Desktop / laptop (≥ 1024 px) | Two columns: photo on left, summary + details on right |
| 1 | iPad landscape (~1024–1366 px) | Two columns, same as desktop |
| 1 | iPad portrait (~768–1023 px) | Single centered column, wider card; macro tiles stay in one row |
| 2 | Mobile browser (< 768 px) | Single full-width column; macro tiles in one row (2×2 if very narrow) |

- Touch-friendly controls everywhere (iPad + mobile): tap targets ≥ 44 px, no hover-only actions.
- Desktop: drag-and-drop upload plus "Choose file". iPad/mobile: tap opens the photo library / files.

**Advice updates:** after the user edits items or portions, the advice line and allergen warnings **update automatically** (shortly after the user stops editing).

---

## 8. Processing Pipeline

```
Image (+ optional user comment) + user profile
  │
  ▼
[1] Pre-process: validate type/size, resize, compress, strip EXIF/location data
  │
  ▼
[2] Vision LLM (OpenAI gpt-6-luna): structured JSON
      { dish_title, items: [{ food_name, est_grams, household_unit, confidence }] }
      (user comment included as context)
  │
  ▼
[3] Nutrition lookup, per item, run in parallel:
      a. Cache / local food table: hit → use it (fast, consistent)
      b. USDA FoodData Central: good match → use it
      c. Fallback (regional/uncommon dishes, or no good USDA match):
           OpenAI web search  ┐ both restricted to the trusted-source
           Tavily search      ┘ allowlist (Section 9)
         → cross-check the two results:
             • agree (within ~15%) → show single value (average)
             • disagree            → show range (min–max) + list sources
         → save result to local food table (so next time is instant)
  │
  ▼
[4] Compute totals: per item and per meal (values stored per 100 g, scaled by grams)
  │
  ▼
[5] Personalization LLM call:
      meal nutrition + profile (conditions, allergies, goals, targets) + user question
      → { advice_line, allergen_warnings[], answer_to_question }
      → guardrails applied (Section 11)
  │
  ▼
UI results + edit controls
```

**Key design principles:**
- The LLM **identifies** food. **Trusted data sources supply the numbers.** The LLM never invents nutrition values directly.
- Nutrition values are stored **per 100 g**, so portion edits recalculate instantly without new API calls.
- Every number shown is traceable to a source.

**Model:** OpenAI `gpt-6-luna` (image input + structured JSON output). Keep the model name in config (OPS-9) so it can be swapped easily.

`TODO:` Build a small test set of ~30 known meals across cuisines to benchmark accuracy.

---

## 9. Data Sources

### 9.1 Lookup order
| Order | Source | Use | Notes |
|---|---|---|---|
| 1 | Local food table / cache | Previously looked-up foods | Grows over time; instant and consistent |
| 2 | USDA FoodData Central | Primary nutrition values | Free API, comprehensive, weaker on regional dishes |
| 3 | OpenAI web search + Tavily | Fallback for regional / uncommon dishes | Restricted to trusted allowlist; results cross-checked |
| 4 | LLM estimate | Last resort only | Must be clearly labeled "AI estimate" in UI |

### 9.2 Trusted-source allowlist (initial, editable)
Criteria: widely used (millions of users), well regarded, and preferably backed by lab-measured or official data.

| Source | Type |
|---|---|
| USDA FoodData Central (fdc.nal.usda.gov) | Official (US) |
| Nutritionix | Large verified food database |
| FatSecret | Large food database |
| Cronometer | Curated, lab-sourced data |
| Open Food Facts | Open packaged-food database |
| UK CoFID (McCance & Widdowson) | Official (UK) |
| Indian Food Composition Tables (IFCT, NIN) | Official (India / South Asia) |
| Canadian Nutrient File | Official (Canada) |
| AUSNUT / NUTTAB (FSANZ) | Official (Australia / NZ) |
| Healthline, WebMD, Mayo Clinic | Reputable health publishers (articles) |

> Note: **user-generated** databases (e.g., community-entered entries) are popular but often inaccurate. Exclude them or give them lower weight.
> _Add/remove sources here:_

---

## 10. Data & Privacy

| Item | Decision |
|---|---|
| Accounts | None for MVP |
| Profile storage | Stored in the user's browser (localStorage) and sent with each analysis request. No medical data stored on the server. Switching device/browser means re-entering the profile. |
| Images | Processed in memory, **not stored** by default; EXIF/location stripped |
| Logs | LLMOps logs store **no name** and minimal profile info (e.g., condition flags only, no free text) |
| Delete | "Delete my profile" button clears everything |

---

## 11. Guardrails

| ID | Rule |
|---|---|
| GR-1 | No diagnosis, no medication/dosing advice, no treatment plans |
| GR-2 | Advice is general and condition-aware, with a "consult your doctor" note where appropriate |
| GR-3 | Reject non-food images politely |
| GR-4 | If BMI is underweight and the goal is "lose weight", do not encourage a calorie deficit; show a gentle, supportive message instead |
| GR-5 | Users under 18: no weight-loss / calorie-deficit advice |
| GR-6 | Allergen warnings must err on the side of caution ("may contain") |
| GR-8 | Pregnancy selected: no calorie-deficit targets; note to follow doctor/midwife guidance |
| GR-7 | Disclaimer always visible on results |

---

## 12. Non-Functional Requirements

| ID | Requirement |
|---|---|
| NFR-1 | **Performance:** result in < 10 s typical (cache/USDA hits); < 20 s when web-search fallback is needed. Show progress states. |
| NFR-2 | **Responsive UI:** designed for desktop and iPad first; fully usable on mobile browsers (see Section 7) |
| NFR-3 | **HTTPS** in deployment (security; also required later for camera feature) |
| NFR-4 | **Privacy:** see Section 10 |
| NFR-5 | **Cost control:** image compression, caching/local food table, rate limits |
| NFR-6 | **Accessibility:** readable contrast, alt text, keyboard navigable |
| NFR-7 | **Reliability:** graceful errors and fallbacks if OpenAI / USDA / Tavily fails |
| NFR-8 | **Units:** metric only (cm, kg, g, kcal) |
| NFR-9 | **Language:** English only |

---

## 13. LLMOps Requirements

| ID | Requirement |
|---|---|
| OPS-1 | **Prompt versioning:** prompts stored as versioned files/config, not hardcoded |
| OPS-2 | **Structured output:** LLM returns validated JSON (schema-checked) |
| OPS-3 | **Logging/tracing:** log each request (model, prompt version, latency, tokens, cost, sources used, result) |
| OPS-4 | **Evaluation dataset:** labeled food images across many cuisines (start ~30, grow to 100+) with known items/portions/nutrition |
| OPS-5 | **Eval metrics:** item detection accuracy, portion error %, calorie error %, source-agreement rate |
| OPS-6 | **User feedback capture:** user corrections (FR-17 to FR-19) stored as feedback signal |
| OPS-7 | **Guardrails:** see Section 11; guardrail triggers logged |
| OPS-8 | **Monitoring dashboard:** usage, latency, cost, error rates, cache hit rate, fallback rate |
| OPS-9 | **Model abstraction:** easy to swap vision model/provider |

---

## 14. Tech Stack

| Layer | Choice | Status |
|---|---|---|
| Backend | Flask (Python) | ✅ Decided |
| Vision + advice LLM | OpenAI `gpt-6-luna` | ✅ Decided |
| Data validation | Pydantic | ✅ Decided |
| Web search | OpenAI web search + Tavily API | ✅ Decided |
| Nutrition data | USDA FoodData Central + local food table | ✅ Decided |
| Frontend | Jinja templates + Alpine.js | ✅ Decided |
| Styling | Tailwind CSS | ✅ Decided |
| Database | SQLite (dev), Postgres (production), via SQLAlchemy | ✅ Decided |
| Observability | Langfuse | ✅ Decided |
| Deployment | Docker on Render or Railway | ✅ Decided (pick one at deploy time) |

---

## 15. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Portion estimation is inherently imprecise (size of the error not yet measured; weighed-meal eval added 2026-12-30, limit 25 %) | Editable portions, confidence shown, user comment as context |
| Hidden ingredients (oil, butter, sugar) not visible | User comment (FR-10a); cooking-style assumptions shown to user |
| Regional dishes poorly covered by USDA | Web-search fallback + local food table that grows over time |
| Web sources disagree on values | Cross-check two search providers; show range + sources |
| Slow web-search fallback | Parallel lookups, caching, progress UI |
| LLM hallucinating nutrition values | Source-first lookup; LLM numbers only as labeled last resort |
| API cost growth (OpenAI + Tavily) | Compression, caching, rate limits |
| Sensitive health data | Browser-side profile storage, minimal logging, delete option |
| Users treating output as medical advice | Guardrails (Section 11) and disclaimers |
| No minimum age, so children may use the app | Under-18 rules (FR-P13, GR-5); data stays in the browser; no adult BMI category labels for under-18s |

---

## 16. Decision Log

| Date | Decision |
|---|---|
| 2026-11-20 | Nutrition lookup: cache → USDA → (OpenAI web search + Tavily) fallback → LLM estimate as last resort |
| 2026-11-20 | Both search providers used to cross-check; disagreement shown to user as a range |
| 2026-11-20 | Trusted sources = popular, well-reviewed, widely used sources (allowlist in Section 9.2) |
| 2026-11-20 | General condition-aware advice allowed; no diagnosis/treatment |
| 2026-11-20 | Profile: name optional, age asked in greeting, sex + activity level added; checklist + "Other" for conditions/allergies/goals; entered once |
| 2026-11-20 | Results layout: summary card (per sample) → advice → expandable item list |
| 2026-11-20 | User comment used both as analysis context and answered on results page |
| 2026-11-20 | FR-21, FR-22, FR-24 promoted to Must |
| 2026-11-20 | Camera capture deferred; upload from gallery/files only for MVP |
| 2026-12-09 | Meal analysis is available without a profile; profiles remain optional for daily targets, allergy checks and tailored advice. Add direct camera capture on desktop and mobile browsers. |
| 2026-11-20 | No deadline; all cuisines; English only; metric only |
| 2026-11-20 | Vision/advice model: OpenAI `gpt-6-luna` |
| 2026-11-20 | Profile stored in browser only (localStorage); no medical data on server |
| 2026-11-20 | Under-18 users: nutrition info shown, no calorie-deficit / weight-loss targets |
| 2026-11-20 | Screen priority: desktop + iPad first; mobile browser must also work |
| 2026-11-20 | Advice line updates automatically after item/portion edits |
| 2026-11-20 | No minimum age |
| 2026-11-20 | Tech: Jinja + Alpine.js, Tailwind, Langfuse, Pydantic, SQLAlchemy (SQLite dev / Postgres prod), Docker on Render or Railway |
| 2026-11-20 | Daily log (MVP+) stored in the browser |
| 2026-11-20 | Goals step = one weight goal (sets calories) + optional extras (adjust protein/advice) |
| 2026-11-20 | Sesame added to allergy checklist |
| 2026-11-20 | Pregnancy: no calorie deficit (GR-8) |
| 2026-11-21 | Multiple profiles per browser (up to 10) with an "Analyzing for" switcher; built before milestone 3 so each analysis knows whose meal it is |
| 2026-11-21 | Nickname required (was optional name); first profile defaults to "Me" |
| 2026-11-21 | gpt-6-luna priced at $0.10 / $0.01 cached / $0.50 per 1M tokens (in / cached in / out); measured ~$0.0003 and ~4.5 s per photo |
| 2026-11-21 | Background items (e.g. dessert on a side stand) are listed separately as "maybe not part of this meal"; decorations are not listed |
| 2026-11-21 | Rate limit on /api/analyze: 10 per minute, 100 per day per IP |
| 2026-11-22 | Milestones 4–7 built (USDA + AI matcher, trusted web search with ranges, results screen with editing, advice + allergen/diet warnings + guardrails); runs locally in Docker |
| 2026-11-22 | Milestone 8: Langfuse tracing with privacy rules (no photos, notes, profile, or advice text), feedback as scores, `make eval` with recognition + advice suites, LLM-as-judge and a quality gate |
| 2026-11-22 | Web search uses **OpenAI web search only** (Tavily off via `WEB_SEARCH_USE_TAVILY=false`): ~$0.011 per new dish instead of ~$0.035 |
| 2026-11-22 | food_recognition **v3** active: adds `dish_key` (standard name, e.g. "dal tadka") used by the saved-food table and web search; failed lookups remembered for 24 h |
| 2026-11-22 | Measured cost: ~$0.0004 per photo when foods are already saved; ~$0.03–0.04 extra per NEW mixed dish (web search). Tavily depth "advanced" (basic returned off-topic pages) |
| 2026-12-30 | Review follow-up: quality gate fails if any expected photo/scenario/meal has no complete result (Langfuse drops crashed items, so averages hid failures) |
| 2026-12-30 | Advice judge is Claude Sonnet 5.5 (`JUDGE_MODEL`, Anthropic), a different company from the advice writer (gpt-6-luna, OpenAI); human-review sheets + agreement check added |
| 2026-12-30 | Judge vs human, 9 scenarios scored blind by a person: 100 % of scores within 1 point, mean difference 0.33, safe agreement 9/9 → Claude judge accepted |
| 2026-12-30 | Portion-accuracy eval on weighed meals (`portions.yaml`): limit 25 % mean error, 90 % coverage, needs ≥ 10 meals. Not measured yet: no meals weighed |
| 2026-12-30 | User corrections moved to their own database (Azure: `/home/data/feedback.db`), separate from the food-table cache that may reset; `langfuse==5.2.0` pinned in requirements |
| 2026-11-21 | food_recognition **v2** active: estimate ONE person's serving from shared/serving dishes (A/B test: biryani 600–700 g → 350 g; other dishes unchanged; recall 100% both) |

### Still open
- [x] ~~Exact OpenAI vision model name~~ → `gpt-6-luna`
- [x] ~~Profile storage~~ → browser-only
- [x] ~~Under-18 handling~~ → confirmed (FR-P13 / GR-5)
- [ ] Which MVP+ features (Section 6.8) to include after core MVP
- [x] ~~Frontend + styling~~ → Jinja + Alpine.js, Tailwind
- [x] ~~Observability tool~~ → Langfuse
- [x] ~~Production database + hosting~~ → Postgres; Render or Railway

---

## 17. Future Phases (parking lot)

- Barcode scanning and nutrition-label reading
- User accounts, history, weekly trends
- Meal plan generator and grocery lists
- RAG-based nutrition assistant grounded in WHO/USDA guidelines
- Deeper condition-specific modes (diabetes, hypertension, pregnancy)
- Multi-language support (e.g., Urdu, Arabic)
- PWA (installable on phone)

---

## 18. Open Notes

> _Free space for your ideas, links, references, and decisions._

-
