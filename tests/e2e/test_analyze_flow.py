"""End-to-end tests for the Analyze page. The /api/analyze call is intercepted (no real AI calls)."""

import json

import pytest

from tests.e2e.test_profile_flow import browser, live_server, page, playwright_sync  # noqa: F401 (fixtures)
from tests.fakes import make_image_bytes

expect = playwright_sync.expect

PROFILE_STATE = {"schema_version": 2, "active_id": "p_1", "profiles": [{
    "id": "p_1", "name": "Mom", "age": 62, "sex": "female", "height_cm": 158, "weight_kg": 68,
    "activity_level": "sedentary", "conditions": ["diabetes"], "conditions_other": "", "allergies": [],
    "diets": [], "allergies_other": "", "weight_goal": "maintain_weight", "extra_goals": [], "goals_other": "",
    "computed": None}]}

ANALYSIS = {
    "analysis_id": "abc123", "dish_title": "Dal tadka with rice and cucumber", "image_quality": "good",
    "items": [
        {"id": "item1", "name": "Cooked white rice", "usda_query": "rice, white, cooked", "is_composite_dish": False,
         "est_grams": 160, "household_unit": "about 1 cup", "confidence": "high", "likely_eaten": True, "cooking_method": "boiled"},
        {"id": "item2", "name": "Dal tadka", "usda_query": "lentils, cooked", "is_composite_dish": True,
         "est_grams": 150, "household_unit": "1 katori", "confidence": "medium", "likely_eaten": True, "cooking_method": None},
        {"id": "item3", "name": "Jalebi", "usda_query": "jalebi", "is_composite_dish": True,
         "est_grams": 120, "household_unit": "3 pieces", "confidence": "high", "likely_eaten": False, "cooking_method": "fried"},
    ],
    "assumptions": ["Assumed the dal is tempered with about 1 tsp of ghee"],
    "debug": {"model": "gpt-6-luna", "cost_usd": 0.0003},
}


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "lunch.jpg"
    path.write_bytes(make_image_bytes(size=(1200, 900)))
    return path


@pytest.fixture
def analyze_page(page, live_server):
    page.goto(f"{live_server}/about")
    page.evaluate("s => localStorage.setItem('ng_profiles', JSON.stringify(s))", PROFILE_STATE)
    page.goto(f"{live_server}/analyze")
    expect(page.get_by_text("What is Mom eating?")).to_be_visible()
    return page


def test_upload_analyze_and_start_over(analyze_page, photo):
    page = analyze_page
    requests = []

    def handle(route):
        requests.append(route.request)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(ANALYSIS))

    page.route("**/api/analyze", handle)

    page.get_by_test_id("file-input").set_input_files(str(photo))
    expect(page.get_by_alt_text("Your meal photo").first).to_be_visible()     # preview
    page.get_by_label("Anything we should know?").fill("cooked in ghee")
    page.get_by_role("button", name="Analyze meal").click()

    result = page.get_by_test_id("result")
    expect(result.get_by_role("heading", name="Dal tadka with rice and cucumber")).to_be_visible()
    expect(result.get_by_text("Analyzed for Mom")).to_be_visible()
    expect(page.get_by_test_id("detected-item")).to_have_count(2)
    expect(page.get_by_test_id("detected-item").first).to_contain_text("~160 g")
    expect(page.get_by_test_id("detected-item").first).to_contain_text("high confidence")
    expect(page.get_by_test_id("maybe-item")).to_contain_text("Jalebi")       # background item shown separately
    expect(result.get_by_text("Assumed the dal is tempered")).to_be_visible()

    # The browser sent the photo and the note as a multipart form
    body = requests[0].post_data_buffer
    assert b'name="image"; filename="lunch.jpg"' in body
    assert b"cooked in ghee" in body
    assert b"Mom" not in body  # the nickname is never sent

    page.get_by_role("button", name="Analyze another photo").click()
    expect(page.get_by_text("Choose a meal photo")).to_be_visible()
    assert page.console_errors == []


def test_not_food_error_shown_and_user_can_retry(analyze_page, photo):
    page = analyze_page
    page.route("**/api/analyze", lambda route: route.fulfill(
        status=422, content_type="application/json",
        body=json.dumps({"error": {"status": 422, "code": "not_food",
                                   "message": "We couldn't spot any food in this photo. Try a clearer photo of your meal."}})))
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
