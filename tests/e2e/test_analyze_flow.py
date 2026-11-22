"""End-to-end tests for the Analyze page and the editable results screen.

All four APIs (/api/analyze, /api/lookup, /api/advice, /api/feedback) are intercepted with
page.route, so no real AI / USDA / web calls are made. The mocked numbers are chosen so the
expected totals are easy to check by hand (see MEAL below).
"""

import json

import pytest

from app.schemas.nutrition import NUTRIENT_KEYS
from tests.fakes import make_image_bytes

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

# Fixtures (live_server, browser, page) live in tests/e2e/conftest.py.

PROFILE_STATE = {"schema_version": 2, "active_id": "p_1", "profiles": [{
    "id": "p_1", "name": "Mom", "age": 62, "sex": "female", "height_cm": 158, "weight_kg": 68,
    "activity_level": "sedentary", "conditions": ["diabetes"], "conditions_other": "", "allergies": ["dairy"],
    "diets": ["vegetarian"], "allergies_other": "", "weight_goal": "maintain_weight", "extra_goals": [],
    "goals_other": "", "computed": None}]}

PROFILE_FIELDS = {"age", "sex", "height_cm", "weight_kg", "activity_level", "weight_goal", "extra_goals", "conditions",
                  "conditions_other", "allergies", "diets", "allergies_other", "goals_other"}


def nv(value, lo=None, hi=None):
    """NutrientValue JSON. nv(130) is exact; nv(120, 100, 140) is a range."""
    return {"value": value, "min": value if lo is None else lo, "max": value if hi is None else hi}


def per100(kcal, protein, carbs, fat, fiber=None, sodium=None):
    d = {"kcal": nv(*kcal) if isinstance(kcal, tuple) else nv(kcal), "protein_g": nv(protein), "carbs_g": nv(carbs),
         "fat_g": nv(*fat) if isinstance(fat, tuple) else nv(fat)}
    if fiber is not None:
        d["fiber_g"] = nv(fiber)
    if sodium is not None:
        d["sodium_mg"] = nv(sodium)
    return d


USDA_RICE = {"canonical_name": "Rice, white, long-grain, cooked", "source_type": "usda", "confidence": "high",
             "per_100g": per100(130, 2.7, 28, 0.3, fiber=0.4, sodium=1), "fdc_id": 168878, "from_cache": False,
             "sources": [{"name": "USDA FoodData Central", "url": "https://fdc.nal.usda.gov/food-details/168878/nutrients",
                          "detail": "SR Legacy #168878"}]}
WEB_DAL = {"canonical_name": "Dal tadka", "source_type": "web", "confidence": "medium", "fdc_id": None, "from_cache": False,
           "per_100g": per100((120, 100, 140), 6, 15, (4, 3, 5), fiber=4, sodium=300),
           "sources": [{"name": "Tarla Dalal", "url": "https://www.tarladalal.com/dal-tadka", "detail": None},
                       {"name": "NDTV Food", "url": "https://food.ndtv.com/recipe-dal-tadka", "detail": None}]}
AI_RAITA = {"canonical_name": "Cucumber raita", "source_type": "llm_estimate", "confidence": "low", "fdc_id": None,
            "from_cache": False, "per_100g": per100(60, 3, 5, 3, fiber=0.2, sodium=210), "sources": []}
WEB_JAMUN = {"canonical_name": "Gulab jamun", "source_type": "web", "confidence": "medium", "fdc_id": None,
             "from_cache": False, "per_100g": per100(300, 4, 50, 10, fiber=0.5, sodium=40),
             "sources": [{"name": "Nutritionix", "url": "https://www.nutritionix.com/food/gulab-jamun", "detail": None}]}

# Hand-checked totals for the eaten items at their estimates (papad has no nutrition, jamun is a "maybe"):
#   rice 200 g: 260 kcal, 5.4 g protein, 56 g carbs, 0.6 g fat, 0.8 g fiber
#   dal  150 g: 180 kcal (150–210), 9 g protein, 22.5 g carbs, 6 g fat (4.5–7.5), 6 g fiber
#   raita 100 g: 60 kcal, 3 g protein, 5 g carbs, 3 g fat, 0.2 g fiber
#   total: 500 kcal (470–530) = 25% of 2,000; protein 17.4 g = 35% of 50 g
TARGETS = {"calories": 2000, "protein_g": 50, "carbs_g": 250, "fat_g": 70, "fiber_g": 25, "sodium_mg": 1500}


def detected(id_, name, grams, nutrition, eaten=True, unit=""):
    return {"id": id_, "name": name, "usda_query": name.lower(), "is_composite_dish": False, "est_grams": grams,
            "household_unit": unit, "confidence": "high", "likely_eaten": eaten, "cooking_method": None,
            "nutrition": nutrition}


ANALYSIS = {
    "analysis_id": "abc123", "dish_title": "Dal tadka thali with rice and raita", "image_quality": "good",
    "items": [
        detected("item1", "Cooked white rice", 200, USDA_RICE, unit="about 1 cup"),
        detected("item2", "Dal tadka", 150, WEB_DAL, unit="1 katori"),
        detected("item3", "Raita", 100, AI_RAITA, unit="1 small bowl"),
        detected("item4", "Papad", 15, None, unit="1 piece"),
        detected("item5", "Gulab jamun", 50, WEB_JAMUN, eaten=False, unit="1 piece"),
    ],
    "totals": {"kcal": nv(500, 470, 530)},
    "targets": TARGETS,
    "pct_of_daily": {"kcal": 25.0, "protein_g": 34.8},
    "personalization": {
        "advice": {"line": "Good protein from the dal; keep the rice to one cup for steady blood sugar.",
                   "answer": "Yes, this is fine before an evening walk.", "guardrail_triggers": []},
        "allergen_warnings": [{"allergen": "dairy", "label": "Dairy / lactose", "items": ["Raita"], "source": "rules"}],
        "diet_warnings": [],
    },
    "assumptions": ["Assumed the dal is tempered with about 1 tsp of ghee"],
    "disclaimer": "Estimates only, not medical advice.",
    "debug": {"model": "gpt-6-luna", "cost_usd": 0.0003},
}

LOOKUPS = {
    "roasted papad": {"canonical_name": "Papad, roasted", "source_type": "web", "confidence": "medium", "fdc_id": None,
                      "from_cache": False, "per_100g": per100(370, 25, 60, 3, fiber=10, sodium=1500),
                      "sources": [{"name": "Tarla Dalal", "url": "https://www.tarladalal.com/papad", "detail": None}]},
    "mango pickle": {"canonical_name": "Mango pickle", "source_type": "llm_estimate", "confidence": "low",
                     "fdc_id": None, "from_cache": False, "per_100g": per100(200, 1, 10, 17, fiber=2, sodium=2500),
                     "sources": []},
}

NEW_ADVICE = {"personalization": {
    "advice": {"line": "That's a bigger rice portion: pair it with a walk after the meal.", "answer": None,
               "guardrail_triggers": []},
    "allergen_warnings": [{"allergen": "dairy", "label": "Dairy / lactose", "items": ["Raita"], "source": "rules"}],
    "diet_warnings": []},
    "totals": {}, "pct_of_daily": {}, "targets": TARGETS}


def json_response(route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "lunch.jpg"
    path.write_bytes(make_image_bytes(size=(1200, 900)))
    return path


@pytest.fixture
def api(page):
    """Mock all four APIs. Returns a dict of the requests each one received."""
    calls = {"analyze": [], "lookup": [], "advice": [], "feedback": []}

    def analyze(route):
        calls["analyze"].append(route.request)
        json_response(route, ANALYSIS)

    def lookup(route):
        body = route.request.post_data_json
        calls["lookup"].append(body)
        json_response(route, {"nutrition": LOOKUPS.get(body["name"].lower())})

    def advice(route):
        calls["advice"].append(route.request.post_data_json)
        json_response(route, NEW_ADVICE)

    def feedback(route):
        calls["feedback"].append(route.request.post_data_json)
        route.fulfill(status=204, body="")

    page.route("**/api/analyze", analyze)
    page.route("**/api/lookup", lookup)
    page.route("**/api/advice", advice)
    page.route("**/api/feedback", feedback)
    yield calls
    # Send any pending feedback now, while the mock is still in place (closing the tab would
    # otherwise send it to the real server).
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")


@pytest.fixture
def analyze_page(page, live_server):
    page.goto(f"{live_server}/about")
    page.evaluate("s => localStorage.setItem('ng_profiles', JSON.stringify(s))", PROFILE_STATE)
    page.goto(f"{live_server}/analyze")
    expect(page.get_by_text("What is Mom eating?")).to_be_visible()
    return page


@pytest.fixture
def result_page(analyze_page, api, photo):
    """The results screen for ANALYSIS, ready to edit."""
    page = analyze_page
    page.get_by_test_id("file-input").set_input_files(str(photo))
    page.get_by_label("Anything we should know?").fill("OK before my evening walk?")
    page.get_by_role("button", name="Analyze meal").click()
    expect(page.get_by_test_id("result").get_by_role("heading", name=ANALYSIS["dish_title"])).to_be_visible()
    return page


def item_row(page, name):
    return page.get_by_test_id("detected-item").filter(has=page.get_by_test_id("item-name").get_by_text(name, exact=True))


def total_kcal(page):
    return page.get_by_test_id("total-kcal")


# ---------------------------------------------------------------------------
# Upload and the first result
# ---------------------------------------------------------------------------

def test_profile_sent_without_nickname_and_result_rendered(result_page, api):
    page = result_page

    # The form carried the photo, the note and the profile (all fields, but never the nickname)
    body = api["analyze"][0].post_data_buffer
    assert b'name="image"; filename="lunch.jpg"' in body
    assert b"OK before my evening walk?" in body
    assert b"Mom" not in body
    profile_json = body.split(b'name="profile"\r\n\r\n')[1].split(b"\r\n--")[0]
    profile = json.loads(profile_json)
    assert set(profile) == PROFILE_FIELDS
    assert profile["allergies"] == ["dairy"] and profile["age"] == 62

    # Summary: totals and % of daily match the hand-checked numbers
    result = page.get_by_test_id("result")
    expect(result.get_by_text("Analyzed for Mom")).to_be_visible()
    expect(total_kcal(page)).to_have_text("470–530 kcal")                       # range from the dal
    expect(page.get_by_test_id("pct-kcal")).to_have_text("25% of Mom's daily calories")
    expect(page.get_by_test_id("tile-protein_g")).to_contain_text("17 g")       # 17.4 g
    expect(page.get_by_test_id("tile-protein_g")).to_contain_text("35% daily")  # 34.8%
    expect(page.get_by_test_id("tile-fat_g")).to_contain_text("8.1–11 g")       # 8.1–11.1 g
    expect(page.get_by_test_id("tile-fiber_g")).to_contain_text("7 g")

    # Personal: allergen alert, advice, answer to the note
    expect(page.get_by_test_id("allergen-alert")).to_contain_text("Allergen alert: Dairy / lactose")
    expect(page.get_by_test_id("allergen-alert")).to_contain_text("Raita")
    expect(page.get_by_test_id("advice")).to_contain_text("Good protein from the dal")
    expect(page.get_by_test_id("answer")).to_contain_text("fine before an evening walk")

    # Items: source badges, range, links, "not found" item, "maybe" item
    expect(page.get_by_test_id("detected-item")).to_have_count(4)
    expect(item_row(page, "Cooked white rice").get_by_test_id("source-badge")).to_have_text("USDA")
    dal = item_row(page, "Dal tadka")
    expect(dal.get_by_test_id("item-kcal")).to_have_text("150–210 kcal")
    expect(dal.get_by_test_id("source-badge")).to_have_text("Web · 2 sources")
    expect(dal.get_by_test_id("range-note")).to_be_visible()
    link = dal.get_by_role("link", name="Tarla Dalal")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    expect(item_row(page, "Raita").get_by_test_id("source-badge")).to_have_text("AI estimate")
    expect(item_row(page, "Papad").get_by_test_id("not-found")).to_be_visible()
    expect(page.get_by_test_id("missing-note")).to_contain_text("1 item has no nutrition data")
    expect(page.get_by_test_id("maybe-item")).to_contain_text("Gulab jamun")

    expect(page.get_by_test_id("sources-summary")).to_contain_text("USDA FoodData Central")
    expect(page.get_by_test_id("sources-summary")).to_contain_text("AI estimate")
    expect(result.get_by_text("Assumed the dal is tempered")).to_be_visible()

    page.get_by_role("button", name="Analyze another photo").click()
    expect(page.get_by_text("Choose a meal photo")).to_be_visible()
    assert page.console_errors == []


def test_more_nutrients_only_when_known_for_every_item(result_page):
    page = result_page
    page.get_by_role("button", name="More nutrients").click()
    rows = page.get_by_test_id("more-nutrient")
    expect(rows).to_have_count(1)                                 # only sodium is known for all 3 counted items
    expect(rows.first).to_contain_text("Sodium")
    expect(rows.first).to_contain_text("662 mg")                  # 2 + 450 + 210
    expect(rows.first).to_contain_text("44% of daily limit")      # 662 / 1,500 = 44.1%


# ---------------------------------------------------------------------------
# Editing: everything recalculates instantly
# ---------------------------------------------------------------------------

def test_portion_edits_recalculate(result_page):
    page = result_page
    rice = item_row(page, "Cooked white rice")
    expect(rice.get_by_test_id("item-kcal")).to_have_text("260 kcal")

    # Typing grams: 200 -> 400 doubles the rice calories
    rice.get_by_test_id("grams-input").fill("400")
    expect(rice.get_by_test_id("item-kcal")).to_have_text("520 kcal")
    expect(total_kcal(page)).to_have_text("730–790 kcal")            # 470+260 … 530+260

    # [+] / [−]: 10% of the original 200 g estimate = 20 g per tap
    rice.get_by_role("button", name="Less Cooked white rice").click()
    expect(rice.get_by_test_id("grams-input")).to_have_value("380")
    rice.get_by_test_id("grams-input").fill("200")
    rice.get_by_role("button", name="More Cooked white rice").click()
    expect(rice.get_by_test_id("grams-input")).to_have_value("220")
    expect(rice.get_by_test_id("item-kcal")).to_have_text("286 kcal")
    for _ in range(2):
        rice.get_by_role("button", name="Less Cooked white rice").click()
    expect(rice.get_by_test_id("item-kcal")).to_have_text("234 kcal")   # 180 g

    # "I ate ½": half of every ORIGINAL estimate (rice 100 g, dal 75 g, raita 50 g)
    page.get_by_role("button", name="I ate ½").click()
    expect(rice.get_by_test_id("grams-input")).to_have_value("100")
    expect(item_row(page, "Dal tadka").get_by_test_id("grams-input")).to_have_value("75")
    expect(total_kcal(page)).to_have_text("235–265 kcal")
    expect(page.get_by_role("button", name="I ate ½")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("pct-kcal")).to_have_text("13% of Mom's daily calories")  # 250 / 2,000 = 12.5%
    page.get_by_role("button", name="I ate all of it").click()
    expect(total_kcal(page)).to_have_text("470–530 kcal")
    assert page.console_errors == []


def test_remove_include_add_and_rename(result_page, api):
    page = result_page

    # Remove raita: its calories leave the total and its dairy alert disappears
    page.get_by_role("button", name="Remove Raita").click()
    expect(page.get_by_test_id("detected-item")).to_have_count(3)
    expect(total_kcal(page)).to_have_text("410–470 kcal")
    expect(page.get_by_test_id("allergen-alert")).to_have_count(0)

    # Include the "maybe" gulab jamun: +150 kcal (300 per 100 g × 50 g)
    page.get_by_role("button", name="Include Gulab jamun").click()
    expect(page.get_by_test_id("maybe-item")).to_have_count(0)
    expect(total_kcal(page)).to_have_text("560–620 kcal")
    # ✕ on an included item sends it back to the "maybe" list
    page.get_by_role("button", name="Remove Gulab jamun").click()
    expect(page.get_by_test_id("maybe-item")).to_have_count(1)
    expect(total_kcal(page)).to_have_text("410–470 kcal")

    # Add "Mango pickle", 20 g -> looked up -> +40 kcal
    page.get_by_role("button", name="+ Add item").click()
    page.get_by_label("Food name").fill("Mango pickle")
    page.get_by_label("Grams", exact=True).fill("20")
    page.get_by_role("button", name="Add", exact=True).click()
    pickle = item_row(page, "Mango pickle")
    expect(pickle.get_by_test_id("item-kcal")).to_have_text("40 kcal")
    expect(pickle.get_by_test_id("source-badge")).to_have_text("AI estimate")
    expect(total_kcal(page)).to_have_text("450–510 kcal")

    # Rename "Papad" (no nutrition) -> "Roasted papad": now found and counted (370 × 15 / 100 = 55.5 kcal)
    expect(page.get_by_test_id("missing-note")).to_be_visible()
    papad_row = page.get_by_test_id("detected-item").nth(2)
    papad_row.get_by_role("button", name="Rename Papad").click()
    papad_row.get_by_label("New name for this food").fill("Roasted papad")
    papad_row.get_by_label("New name for this food").press("Enter")
    papad = item_row(page, "Roasted papad")
    expect(papad.get_by_test_id("item-kcal")).to_have_text("56 kcal")
    expect(page.get_by_test_id("missing-note")).to_be_hidden()
    expect(total_kcal(page)).to_have_text("506–566 kcal")             # 450+55.5 … 510+55.5

    assert [c["name"] for c in api["lookup"]] == ["Mango pickle", "Roasted papad"]
    assert all(c["is_composite_dish"] is None for c in api["lookup"])
    assert page.console_errors == []


# ---------------------------------------------------------------------------
# Automatic advice refresh + feedback events
# ---------------------------------------------------------------------------

def test_advice_refreshes_once_after_rapid_edits_and_skips_tiny_changes(result_page, api):
    page = result_page
    rice = item_row(page, "Cooked white rice")

    # 5 quick taps: 200 -> 300 g (+130 kcal, +26%) -> ONE request after the user stops
    for _ in range(5):
        rice.get_by_role("button", name="More Cooked white rice").click()
    expect(page.get_by_test_id("advice-updating")).to_be_visible()
    expect(page.get_by_test_id("advice")).to_contain_text("bigger rice portion")   # replaced by the new advice
    expect(page.get_by_test_id("advice-updating")).to_be_hidden()
    page.wait_for_timeout(500)
    assert len(api["advice"]) == 1

    sent = api["advice"][0]
    assert sent["dish_title"] == ANALYSIS["dish_title"]
    assert sent["question"] == "OK before my evening walk?"
    assert set(sent["profile"]) == PROFILE_FIELDS                       # no nickname
    assert "Mom" not in json.dumps(sent)
    rice_sent = next(i for i in sent["items"] if i["name"] == "Cooked white rice")
    assert rice_sent["grams"] == 300
    assert rice_sent["per_100g"]["kcal"] == nv(130)
    assert [i["name"] for i in sent["items"]] == ["Cooked white rice", "Dal tadka", "Raita"]  # papad has no data

    # A tiny change (300 -> 305 g of rice, +6.5 kcal = +0.8%) doesn't refresh the advice
    rice.get_by_test_id("grams-input").fill("305")
    expect(page.get_by_test_id("advice-updating")).to_be_hidden()
    page.wait_for_timeout(2200)
    assert len(api["advice"]) == 1
    assert page.console_errors == []


def test_feedback_events_sent_on_analyze_another(result_page, api):
    page = result_page
    rice = item_row(page, "Cooked white rice")
    rice.get_by_role("button", name="More Cooked white rice").click()
    rice.get_by_role("button", name="More Cooked white rice").click()      # merged into one portion_change
    page.get_by_role("button", name="Remove Raita").click()
    page.get_by_role("button", name="Include Gulab jamun").click()

    with page.expect_request("**/api/feedback"):
        page.get_by_role("button", name="Analyze another photo").click()
    page.wait_for_timeout(200)
    assert len(api["feedback"]) == 1
    sent = api["feedback"][0]
    assert sent["analysis_id"] == "abc123"
    assert sent["events"] == [
        {"type": "portion_change", "item": "Cooked white rice", "before": "200", "after": "240"},
        {"type": "remove", "item": "Raita", "before": "100", "after": None},
        {"type": "include", "item": "Gulab jamun", "before": None, "after": "50"},
    ]
    assert page.console_errors == []


# ---------------------------------------------------------------------------
# Errors and the browser-side math
# ---------------------------------------------------------------------------

def test_not_food_error_shown_and_user_can_retry(analyze_page, photo):
    page = analyze_page
    page.route("**/api/analyze", lambda route: json_response(route, {"error": {
        "status": 422, "code": "not_food",
        "message": "We couldn't spot any food in this photo. Try a clearer photo of your meal."}}, status=422))
    page.get_by_test_id("file-input").set_input_files(str(photo))
    page.get_by_role("button", name="Analyze meal").click()
    expect(page.get_by_role("alert")).to_contain_text("We couldn't spot any food")
    expect(page.get_by_role("button", name="Analyze meal")).to_be_enabled()   # still on the preview, can retry


def test_non_image_file_rejected_in_browser(analyze_page, tmp_path):
    page = analyze_page
    sent = []
    page.on("request", lambda r: "/api/analyze" in r.url and sent.append(r))
    notes = tmp_path / "notes.txt"
    notes.write_text("not a photo")
    page.get_by_test_id("file-input").set_input_files(str(notes))
    expect(page.get_by_role("alert")).to_contain_text("isn't a photo")
    assert sent == []  # nothing uploaded


def test_browser_math_mirrors_server(analyze_page):
    """NG.math must behave like app/services/nutrition/math.py."""
    page = analyze_page
    assert page.evaluate("NG.math.KEYS") == list(NUTRIENT_KEYS)
    out = page.evaluate("""() => {
        const m = NG.math;
        const a = m.scale({kcal: {value: 250, min: 220, max: 280}, fiber_g: {value: 2, min: 2, max: 2}}, 200);
        const b = m.scale({kcal: {value: 100, min: 100, max: 100}}, 50);
        return {
            a, total: m.addUp([a, b]),
            pct: m.pctOfDaily({kcal: {value: 520, min: 520, max: 520}}, {calories: 2000, protein_g: 50}),
            f: [m.fmtNutrient({value: 520, min: 480, max: 560}, "kcal"),
                m.fmtNutrient({value: 520.4, min: 520.4, max: 520.4}, "kcal", {approx: true}),
                m.fmtNutrient({value: 8.64, min: 8.64, max: 8.64}, "protein_g"),
                m.fmtNutrient({value: 33.3, min: 33.3, max: 33.3}, "carbs_g"),
                m.fmtNutrient({value: 412.7, min: 412.7, max: 412.7}, "sodium_mg"),
                m.fmtPct(0.3), m.fmtPct(16.3)],
        };
    }""")
    assert out["a"] == {"kcal": nv(500, 440, 560), "fiber_g": nv(4)}
    assert out["total"] == {"kcal": nv(550, 490, 610)}            # fiber dropped: b has no fiber value
    assert out["pct"] == {"kcal": 26}
    assert out["f"] == ["480–560 kcal", "≈ 520 kcal", "8.6 g", "33 g", "413 mg", "<1%", "16%"]
