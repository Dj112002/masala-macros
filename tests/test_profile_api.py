"""Tests for POST /api/profile/compute and the profile page."""

VALID = {"age": 30, "sex": "male", "height_cm": 175, "weight_kg": 70, "activity_level": "moderate"}


def test_compute_returns_targets(client):
    resp = client.post("/api/profile/compute", json=VALID)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["bmr"] == 1649
    assert body["targets"]["calories"] == 2560
    assert body["calc_version"] == 1


def test_name_is_ignored_and_never_echoed(client):
    resp = client.post("/api/profile/compute", json={**VALID, "name": "Sara Secret"})
    assert resp.status_code == 200
    assert b"Sara Secret" not in resp.data


def test_invalid_fields_return_friendly_messages(client):
    resp = client.post("/api/profile/compute", json={**VALID, "age": 300, "sex": "robot", "conditions": ["flu"]})
    assert resp.status_code == 422
    fields = resp.get_json()["error"]["fields"]
    assert fields["age"] == "Must be at most 120."
    assert fields["sex"] == "Please choose one of the options."
    assert "flu" in fields["conditions"]


def test_missing_field(client):
    body = {k: v for k, v in VALID.items() if k != "age"}
    fields = client.post("/api/profile/compute", json=body).get_json()["error"]["fields"]
    assert fields["age"] == "This field is required."


def test_non_json_body_rejected(client):
    resp = client.post("/api/profile/compute", data="hello", content_type="text/plain")
    assert resp.status_code == 400


def test_get_not_allowed(client):
    assert client.get("/api/profile/compute").status_code == 405


def test_profile_page_renders_all_options(client):
    html = client.get("/profile").get_data(as_text=True)
    for label in ("Prefer not to say", "Moderately active", "High blood pressure", "Sesame",
                  "Halal", "Lose weight", "Build muscle"):
        assert label in html, label
    assert 'x-data="profilePage"' in html
    assert "js/profile.js" in html


def test_welcome_has_returning_user_redirect(client):
    html = client.get("/").get_data(as_text=True)
    assert "js/welcome-redirect.js" in html
    assert 'data-target="/analyze"' in html
