"""End-to-end test: a real Chrome browser clicks through the profile wizard.

Uses the locally installed Google Chrome via Playwright (no browser download).
Skipped automatically if Playwright or Chrome is not available.
"""

import json
import threading

import pytest

from app import create_app
from tests.conftest import make_settings

playwright_sync = pytest.importorskip("playwright.sync_api")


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


def test_full_profile_flow(page, live_server):
    expect = playwright_sync.expect
    sent_bodies = []
    page.on("request", lambda r: "/api/profile/compute" in r.url and sent_bodies.append(r.post_data or ""))

    # 1. No profile yet -> Analyze page asks to set one up
    page.goto(f"{live_server}/analyze")
    expect(page.get_by_text("Set up your profile first")).to_be_visible()

    # 2. Step 1: validation, then name + age
    page.goto(f"{live_server}/profile")
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_text("Please enter your age in whole years.")).to_be_visible()
    page.get_by_label("Your name").fill("Sara")
    page.get_by_label("Age", exact=True).fill("30")
    page.get_by_role("button", name="Next").click()

    # 3. Step 2: body, with live BMI preview
    expect(page.get_by_text("Step 2 of 6")).to_be_visible()
    page.get_by_label("Male", exact=True).check()
    page.get_by_label("Height (cm)").fill("175")
    page.get_by_label("Weight (kg)").fill("70")
    page.get_by_label("Moderately active").check()
    expect(page.get_by_text("Healthy weight")).to_be_visible()
    page.get_by_role("button", name="Next").click()

    # 4. Step 3 + 4: condition and allergy
    page.get_by_label("High blood pressure").check()
    page.get_by_role("button", name="Next").click()
    page.get_by_label("Sesame").check()
    page.get_by_role("button", name="Next").click()

    # 5. Step 5: lose weight + build muscle -> Review
    page.get_by_label("Lose weight").check()
    page.get_by_label("Build muscle").check()
    page.get_by_role("button", name="Review").click()

    # 6. Review shows calculated targets
    expect(page.get_by_text("Review your profile")).to_be_visible()
    review = page.locator("section[x-show=\"mode === 'wizard'\"]")
    expect(review.get_by_text("2,170", exact=True)).to_be_visible()     # 2555.6 * 0.85
    expect(review.get_by_text("112", exact=True)).to_be_visible()       # protein 1.6 g/kg * 70
    expect(review.get_by_text("1,500", exact=True)).to_be_visible()     # sodium, hypertension
    expect(review.get_by_role("definition").filter(has_text="High blood pressure")).to_be_visible()

    # 7. Save -> Analyze page greets by name and shows targets
    page.get_by_role("button", name="Save profile").click()
    page.wait_for_url("**/analyze")
    expect(page.get_by_text("Hi Sara, what are you eating?")).to_be_visible()
    expect(page.get_by_text("2,170")).to_be_visible()

    stored = json.loads(page.evaluate("localStorage.getItem('ng_profile')"))
    assert stored["name"] == "Sara"
    assert stored["allergies"] == ["sesame"]
    assert stored["computed"]["targets"]["calories"] == 2170

    # Privacy: the name was never sent to the server
    assert sent_bodies, "expected calls to /api/profile/compute"
    assert all("Sara" not in body for body in sent_bodies)

    # 8. Returning visitor on the welcome page -> straight to Analyze
    page.goto(f"{live_server}/")
    page.wait_for_url("**/analyze")

    # 9. Profile view -> Edit -> Cancel -> Delete
    page.goto(f"{live_server}/profile")
    expect(page.get_by_role("heading", name="Your profile")).to_be_visible()
    page.get_by_role("button", name="Edit profile").click()
    expect(page.get_by_text("Step 1 of 6")).to_be_visible()
    page.get_by_role("button", name="Cancel").click()
    page.once("dialog", lambda d: d.accept())
    page.get_by_role("button", name="Delete my profile").click()
    expect(page.get_by_text("Your profile was deleted from this browser.")).to_be_visible()
    assert page.evaluate("localStorage.getItem('ng_profile')") is None

    # No JavaScript errors or CSP violations anywhere along the way
    assert page.console_errors == []


def test_server_side_validation_error_shown(page, live_server):
    """If the server rejects the profile, the message is shown (defence in depth)."""
    expect = playwright_sync.expect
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
