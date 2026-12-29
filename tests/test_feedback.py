"""Feedback events (POST /api/feedback contract, Architecture §17): validation and storage."""

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.db import init_db
from app.models import FeedbackEvent
from app.services.feedback import FeedbackEventIn, FeedbackRepo


@pytest.fixture
def Session(tmp_path):
    return init_db(f"sqlite:///{tmp_path / 'test.db'}")


def stored(Session):
    with Session() as s:
        return s.scalars(select(FeedbackEvent).order_by(FeedbackEvent.id)).all()


def test_stores_valid_events(Session):
    events = [
        {"type": "portion_change", "item": "Rice", "before": "160", "after": "220"},
        {"type": "rename", "item": "Chana", "before": "Chana", "after": "Chickpeas"},
        {"type": "remove", "item": "Raita", "before": None, "after": None},
        FeedbackEventIn(type="add", item="Salad"),
    ]
    assert FeedbackRepo(Session).add_events("abc123", events) == 4
    rows = stored(Session)
    assert [(r.analysis_id, r.event_type, r.item, r.before, r.after) for r in rows] == [
        ("abc123", "portion_change", "Rice", "160", "220"),
        ("abc123", "rename", "Chana", "Chana", "Chickpeas"),
        ("abc123", "remove", "Raita", None, None),
        ("abc123", "add", "Salad", None, None),
    ]
    assert rows[0].created_at is not None


def test_text_is_tidied(Session):
    FeedbackRepo(Session).add_events("a1", [{"type": "rename", "item": "  Dal\n tadka ", "before": "", "after": " x "}])
    row = stored(Session)[0]
    assert (row.item, row.before, row.after) == ("Dal tadka", None, "x")


def test_empty_list_stores_nothing(Session):
    assert FeedbackRepo(Session).add_events("a1", []) == 0
    assert stored(Session) == []


@pytest.mark.parametrize("analysis_id, events", [
    ("a1", [{"type": "delete", "item": "Rice"}]),                                   # unknown type
    ("a1", [{"type": "rename", "item": ""}]),                                       # empty item
    ("a1", [{"type": "rename", "item": "x" * 81}]),                                 # item too long
    ("a1", [{"type": "rename", "item": "Rice", "after": "y" * 81}]),                # after too long
    ("a1", [{"type": "rename", "item": "Rice", "before": 160}]),                    # not a string
    ("a1", [{"type": "rename", "item": "Rice", "email": "me@example.com"}]),        # unexpected field
    ("a1", [{"type": "add", "item": "Rice"}] * 51),                                 # too many events
    ("a1", None),                                                                   # events missing
    ("a1", "rename Rice"),                                                          # events not a list
    ("", [{"type": "add", "item": "Rice"}]),                                        # empty analysis id
    ("not an id!", [{"type": "add", "item": "Rice"}]),                              # junk analysis id
    (None, [{"type": "add", "item": "Rice"}]),
])
def test_invalid_requests_are_rejected_and_nothing_is_stored(Session, analysis_id, events):
    good = {"type": "add", "item": "Salad"}
    batch = [good, *events] if isinstance(events, list) and len(events) < 50 else events
    with pytest.raises(ValidationError):
        FeedbackRepo(Session).add_events(analysis_id, batch)
    assert stored(Session) == []


def test_fifty_events_is_the_limit(Session):
    assert FeedbackRepo(Session).add_events("a1", [{"type": "include", "item": "Rice"}] * 50) == 50


# ---- where corrections are kept (review: "keep user feedback in permanent storage") -----------

def test_feedback_survives_a_cache_reset(tmp_path, monkeypatch):
    """Corrections go to their own database; wiping the food-table cache doesn't lose them."""
    from app import create_app
    from tests.conftest import make_settings

    for var in ("OPENAI_API_KEY", "USDA_API_KEY", "TAVILY_API_KEY", "APP_ENV"):
        monkeypatch.delenv(var, raising=False)
    cache, kept = tmp_path / "cache.db", tmp_path / "feedback.db"
    settings = make_settings(database_url=f"sqlite:///{cache}", feedback_database_url=f"sqlite:///{kept}")
    client = create_app(settings).test_client()
    body = {"analysis_id": "abc123", "events": [{"type": "portion_change", "item": "Rice", "before": "160", "after": "220"}]}
    assert client.post("/api/feedback", json=body).status_code < 300

    for f in tmp_path.glob("cache.db*"):  # the cache resets (Azure restart, new container...)
        f.unlink()
    app = create_app(settings)
    rows = stored(app.extensions["ng"]["feedback_db"])
    assert [(r.item, r.after) for r in rows] == [("Rice", "220")]
    with init_db(f"sqlite:///{cache}")() as s:  # and the cache never held it
        assert s.scalars(select(FeedbackEvent)).all() == []


def test_old_feedback_is_copied_once_from_the_cache_database(tmp_path):
    from app.services.feedback import copy_old_feedback

    old = init_db(f"sqlite:///{tmp_path / 'old.db'}")  # before the split: feedback lived in the cache db
    FeedbackRepo(old).add_events("a1", [{"type": "rename", "item": "Chana", "before": "Chana", "after": "Chickpeas"}])
    new = init_db(f"sqlite:///{tmp_path / 'new.db'}", tables=[FeedbackEvent.__table__])
    assert copy_old_feedback(old, new) == 1
    assert copy_old_feedback(old, new) == 0  # never twice
    assert [r.after for r in stored(new)] == ["Chickpeas"]


def test_feedback_location_defaults(monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.delenv("WEBSITE_SITE_NAME", raising=False)
    monkeypatch.delenv("FEEDBACK_DATABASE_URL", raising=False)
    local = Settings(_env_file=None, instance_dir=tmp_path)
    assert local.feedback_db_url == f"sqlite:///{tmp_path / 'feedback.db'}"
    monkeypatch.setenv("WEBSITE_SITE_NAME", "masala-macros")  # Azure App Service
    assert Settings(_env_file=None).feedback_db_url == "sqlite:////home/data/feedback.db"
    explicit = Settings(_env_file=None, feedback_database_url="postgresql://db/ng")
    assert explicit.feedback_db_url == "postgresql://db/ng"
