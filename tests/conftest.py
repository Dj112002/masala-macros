import tempfile

import pytest

from app import create_app
from app.config import Settings


def make_settings(**overrides) -> Settings:
    """Settings isolated from the developer's real .env and environment."""
    # Each test app gets its own throwaway SQLite file, never the real instance/ database.
    tmp = tempfile.mkdtemp(prefix='ng_test_')
    base = {"app_env": "testing", "_env_file": None,
            "database_url": f"sqlite:///{tmp}/test.db", "feedback_database_url": f"sqlite:///{tmp}/feedback.db"}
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
