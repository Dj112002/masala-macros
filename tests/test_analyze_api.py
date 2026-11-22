"""Tests for POST /api/analyze, using a fake LLM (no real API calls)."""

import io

import pytest

from app import create_app
from app.llm.client import LLMError
from tests.conftest import make_settings
from tests.fakes import FakeLLM, make_image_bytes, recognition


def client_with(answer, **settings):
    llm = FakeLLM(answer)
    app = create_app(make_settings(**settings), llm_client=llm)
    return app.test_client(), llm


def upload(client, data=None, filename="meal.jpg", comment=None):
    form = {"image": (io.BytesIO(data if data is not None else make_image_bytes()), filename)}
    if comment is not None:
        form["comment"] = comment
    return client.post("/api/analyze", data=form, content_type="multipart/form-data")


def test_success_returns_items_and_debug_info():
    client, llm = client_with(recognition())
    resp = upload(client, comment="cooked in ghee")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["dish_title"] == "Rice with dal"
    assert [i["id"] for i in body["items"]] == ["item1", "item2"]
    assert body["items"][0]["est_grams"] == 160
    assert body["analysis_id"] == resp.headers["X-Request-ID"]
    assert body["debug"]["recognition_prompt"].startswith("food_recognition/v")
    # Contract (Architecture §17): nutrition always present (null when not found); no profile -> no personalization
    assert all("nutrition" in i for i in body["items"])
    assert body["personalization"] is None and body["targets"] is None
    assert body["disclaimer"] == "Estimates only, not medical advice."
    assert "cooked in ghee" in llm.calls[0]["user_text"]


def test_debug_info_hidden_in_production():
    client, _ = client_with(recognition(), app_env="production", secret_key="x" * 48)
    assert "debug" not in upload(client).get_json()


def test_missing_image():
    client, llm = client_with(recognition())
    resp = client.post("/api/analyze", data={}, content_type="multipart/form-data")
    assert resp.status_code == 400
    assert resp.get_json()["error"]["code"] == "no_image"
    assert llm.calls == []  # no money spent


def test_not_an_image():
    client, llm = client_with(recognition())
    resp = upload(client, data=b"definitely not a photo", filename="meal.jpg")
    assert resp.status_code == 415
    assert llm.calls == []


def test_too_large_upload_rejected_before_processing():
    client, llm = client_with(recognition(), max_upload_mb=1)
    resp = upload(client, data=b"x" * (3 * 1024 * 1024))
    assert resp.status_code == 413
    assert "under 1 MB" in resp.get_json()["error"]["message"]
    assert llm.calls == []


def test_comment_too_long():
    client, llm = client_with(recognition())
    resp = upload(client, comment="a" * 301)
    assert resp.status_code == 400
    assert resp.get_json()["error"]["code"] == "comment_too_long"
    assert llm.calls == []


def test_not_food():
    client, _ = client_with(recognition(items=[], is_food=False, title=""))
    resp = upload(client)
    assert resp.status_code == 422
    assert resp.get_json()["error"]["code"] == "not_food"


@pytest.mark.parametrize("kind,status", [
    ("timeout", 504), ("rate_limited", 503), ("auth", 503), ("bad_output", 502), ("unavailable", 502), ("refused", 422),
])
def test_llm_errors_become_friendly_messages(kind, status):
    client, _ = client_with(LLMError(kind, "provider said no"))
    resp = upload(client)
    assert resp.status_code == status
    err = resp.get_json()["error"]
    assert err["code"] == f"llm_{kind}"
    assert "provider said no" not in err["message"]  # internal details never shown to users


def test_no_api_key_configured():
    app = create_app(make_settings())  # no key, no fake
    resp = upload(app.test_client())
    assert resp.status_code == 503
    assert resp.get_json()["error"]["code"] == "llm_not_configured"


def test_rate_limit_per_ip():
    client, llm = client_with(recognition(), analyze_rate_limit="2 per minute")
    assert upload(client).status_code == 200
    assert upload(client).status_code == 200
    resp = upload(client)
    assert resp.status_code == 429
    assert "Too many requests" in resp.get_json()["error"]["message"]
    recognitions = [c for c in llm.calls if c["prompt"].name == "food_recognition"]
    assert len(recognitions) == 2  # the 3rd request never reached the paid API


def test_other_endpoints_not_rate_limited():
    client, _ = client_with(recognition(), analyze_rate_limit="1 per minute")
    for _ in range(5):
        assert client.get("/health").status_code == 200
