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
