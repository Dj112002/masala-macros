"""End-to-end tests: a real Chrome browser clicks through the profiles feature.

Uses the locally installed Google Chrome via Playwright (no browser download).
Skipped automatically if Playwright or Chrome is not available.
"""

import json
import threading

import pytest

from app import create_app
from tests.conftest import make_settings

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect


@pytest.fixture(scope="module")
def live_server():
    from werkzeug.serving import make_server

    app = create_app(make_settings())
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    with playwright_sync.sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # Chrome not installed (e.g. CI / Docker)
            pytest.skip(f"Chrome not available: {exc}")
        yield b
        b.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    pg = context.new_page()
    pg.console_errors = []
    pg.on("console", lambda m: m.type == "error" and pg.console_errors.append(m.text))
    pg.on("pageerror", lambda e: pg.console_errors.append(str(e)))
    yield pg
    context.close()


def stored(page):
    return json.loads(page.evaluate("localStorage.getItem('ng_profiles')") or "null")


def fill_wizard(page, *, name=None, age, sex, height, weight, activity,
                conditions=(), allergies=(), goal="Maintain weight", extras=()):
    if name is not None:
        page.get_by_label("Nickname").fill(name)
    page.get_by_label("Age", exact=True).fill(str(age))
    page.get_by_role("button", name="Next").click()
    page.get_by_label(sex, exact=True).check()
    page.get_by_label("Height (cm)").fill(str(height))
    page.get_by_label("Weight (kg)").fill(str(weight))
    page.get_by_label(activity).check()
    page.get_by_role("button", name="Next").click()
    for c in conditions:
        page.get_by_label(c).check()
    page.get_by_role("button", name="Next").click()
    for a in allergies:
        page.get_by_label(a).check()
    page.get_by_role("button", name="Next").click()
    page.get_by_label(goal).check()
    for e in extras:
        page.get_by_label(e).check()
    page.get_by_role("button", name="Review").click()
    expect(page.get_by_text("Review your profile")).to_be_visible()


def test_first_profile_then_family_member(page, live_server):
    sent_bodies = []
    page.on("request", lambda r: "/api/profile/compute" in r.url and sent_bodies.append(r.post_data or ""))

    # No profile yet -> Analyze asks to set one up
    page.goto(f"{live_server}/analyze")
    expect(page.get_by_text("Set up your profile first")).to_be_visible()

    # First profile: nickname defaults to "Me"; validation on empty age
    page.goto(f"{live_server}/profile")
    expect(page.get_by_label("Nickname")).to_have_value("Me")
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_text("Please enter the age in whole years.")).to_be_visible()

    page.get_by_label("Age", exact=True).fill("30")
    page.get_by_role("button", name="Next").click()
    page.get_by_label("Male", exact=True).check()
    page.get_by_label("Height (cm)").fill("175")
    page.get_by_label("Weight (kg)").fill("70")
    page.get_by_label("Moderately active").check()
    expect(page.get_by_text("Healthy weight")).to_be_visible()          # live preview
    for _ in range(3):
        page.get_by_role("button", name="Next").click()
    page.get_by_label("Lose weight").check()
    page.get_by_label("Build muscle").check()
    page.get_by_role("button", name="Review").click()
    wizard = page.locator("section[x-show=\"mode === 'wizard'\"]")
    expect(wizard.get_by_text("2,170", exact=True)).to_be_visible()     # 2555.6 * 0.85
    expect(wizard.get_by_text("112", exact=True)).to_be_visible()       # protein 1.6 g/kg * 70
    page.get_by_role("button", name="Save profile").click()

    page.wait_for_url("**/analyze")
    expect(page.get_by_text("What are you eating?")).to_be_visible()

    # Add a second person via the header switcher
    page.get_by_test_id("switcher-button").click()
    page.get_by_role("menuitem", name="+ Add a person").click()
    expect(page.get_by_role("heading", name="Add a person")).to_be_visible()
    expect(page.get_by_label("Nickname")).to_have_value("")

    # Duplicate nickname is rejected (case-insensitive)
    page.get_by_label("Nickname").fill("me")
    page.get_by_label("Age", exact=True).fill("62")
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_text('There\'s already a profile called "me".')).to_be_visible()

    fill_wizard(page, name="Mom", age=62, sex="Female", height=158, weight=68,
                activity="Sedentary", conditions=["Diabetes (type 1 or 2)", "High blood pressure"])
    page.get_by_role("button", name="Save profile").click()

    # New person becomes active
    page.wait_for_url("**/analyze")
    expect(page.get_by_text("What is Mom eating?")).to_be_visible()
    expect(page.get_by_text("Mom's daily targets")).to_be_visible()
    expect(page.get_by_text("1,500")).to_be_visible()                   # sodium for hypertension

    # Switch back to "Me" from the header: page updates without reload
    page.get_by_test_id("switcher-button").click()
    page.get_by_role("menuitemradio", name="Me").click()
    expect(page.get_by_text("What are you eating?")).to_be_visible()
    expect(page.get_by_text("2,170")).to_be_visible()

    state = stored(page)
    assert [p["name"] for p in state["profiles"]] == ["Me", "Mom"]
    assert state["active_id"] == state["profiles"][0]["id"]

    # Privacy: nicknames are never sent to the server
    assert sent_bodies
    assert all('"Mom"' not in b and '"Me"' not in b for b in sent_bodies)

    # Profiles page: list, details, delete Mom
    page.goto(f"{live_server}/profile")
    expect(page.get_by_test_id("profile-card")).to_have_count(2)
    page.get_by_test_id("profile-card").filter(has_text="Mom").get_by_role("button", name="Details").click()
    expect(page.get_by_role("definition").filter(has_text="Diabetes (type 1 or 2), High blood pressure")).to_be_visible()
    page.get_by_role("button", name="← All profiles").click()
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name="Delete Mom").click()
    expect(page.get_by_text("Mom's profile was deleted.")).to_be_visible()
    expect(page.get_by_test_id("profile-card")).to_have_count(1)

    # Returning visitor on the welcome page -> straight to Analyze
    page.goto(f"{live_server}/")
    page.wait_for_url("**/analyze")

    assert page.console_errors == []


def test_old_single_profile_is_migrated(page, live_server):
    """Profiles saved by milestone 2 (one profile under 'ng_profile') are converted, not lost."""
    legacy = {
        "schema_version": 1, "name": "", "age": 40, "sex": "female", "height_cm": 165, "weight_kg": 60,
        "activity_level": "light", "conditions": [], "conditions_other": "", "allergies": ["sesame"],
        "diets": [], "allergies_other": "", "weight_goal": "maintain_weight", "extra_goals": [],
        "goals_other": "", "computed": None,
    }
    page.goto(f"{live_server}/about")
    page.evaluate("data => localStorage.setItem('ng_profile', JSON.stringify(data))", legacy)

    page.goto(f"{live_server}/profile")
    card = page.get_by_test_id("profile-card")
    expect(card).to_have_count(1)
    expect(card.get_by_role("heading", name="Me")).to_be_visible()     # empty name -> "Me"
    expect(card.get_by_text("kcal/day")).to_be_visible()
    page.wait_for_function("JSON.parse(localStorage.getItem('ng_profiles')).profiles[0].computed !== null")

    state = stored(page)
    assert state["schema_version"] == 2
    assert state["profiles"][0]["allergies"] == ["sesame"]
    assert state["profiles"][0]["computed"]["targets"]["calories"] > 0  # recalculated on load
    assert page.evaluate("localStorage.getItem('ng_profile')") is None   # old key removed
    assert page.console_errors == []


def test_server_side_validation_error_shown(page, live_server):
    """If the server rejects the profile, the message is shown (defence in depth)."""
    page.route("**/api/profile/compute", lambda route: route.fulfill(
        status=422, content_type="application/json",
        body=json.dumps({"error": {"message": "Some profile details need fixing.",
                                   "fields": {"weight_kg": "Must be at most 400."}}}),
    ))
    page.goto(f"{live_server}/profile")
    page.get_by_label("Age", exact=True).fill("30")
    page.get_by_role("button", name="Next").click()
    page.get_by_label("Female").check()
    page.get_by_label("Height (cm)").fill("160")
    page.get_by_label("Weight (kg)").fill("60")
    page.get_by_label("Sedentary").check()
    for _ in range(3):
        page.get_by_role("button", name="Next").click()
    page.get_by_role("button", name="Review").click()
    expect(page.get_by_text("Some profile details need fixing.")).to_be_visible()
    expect(page.get_by_text("Must be at most 400.")).to_be_visible()  # jumped back to step 2
    expect(page.get_by_text("Step 2 of 6")).to_be_visible()
