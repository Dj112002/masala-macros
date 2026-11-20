from app import create_app
from tests.conftest import make_settings


def test_health_ok_with_details_outside_production(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "ok"
    assert body["model"] == "gpt-6-luna"
    assert body["checks"]["config_files"] == "ok"
    assert body["checks"]["trusted_domains"] > 0
    assert body["checks"]["api_keys"] == {
        "openai": "missing", "usda": "missing", "tavily": "missing", "langfuse": "missing",
    }


def test_health_reports_configured_keys_without_leaking_values():
    app = create_app(make_settings(openai_api_key="sk-test-secret"))
    resp = app.test_client().get("/health")
    assert resp.get_json()["checks"]["api_keys"]["openai"] == "configured"
    assert b"sk-test-secret" not in resp.data


def test_health_hides_details_in_production():
    app = create_app(make_settings(app_env="production", secret_key="x" * 48))
    body = app.test_client().get("/health").get_json()
    assert body == {"status": "ok", "version": body["version"]}
