import pytest

from app import create_app
from app.config import Settings


def make_settings(**overrides) -> Settings:
    """Settings isolated from the developer's real .env and environment."""
    base = {"app_env": "testing", "_env_file": None}
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def app(monkeypatch):
    # Make sure real API keys in the shell can't leak into tests.
    for var in ("OPENAI_API_KEY", "USDA_API_KEY", "TAVILY_API_KEY", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "APP_ENV"):
        monkeypatch.delenv(var, raising=False)
    return create_app(make_settings())


@pytest.fixture
def client(app):
    return app.test_client()
