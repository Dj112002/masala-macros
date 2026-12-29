"""User corrections ("feedback events", OPS-6): what people fix in our results.

When someone renames "Chana" to "Chickpeas" or changes the rice portion from 160 g to 220 g, the
browser sends POST /api/feedback (Architecture §17):

    {"analysis_id": "3f2a9c...", "events": [
        {"type": "portion_change", "item": "Rice", "before": "160", "after": "220"},
        {"type": "rename", "item": "Chana", "before": "Chana", "after": "Chickpeas"}]}

We store one row per event in `feedback_events`. Later these rows tell us how often the AI gets
names and portions wrong, and which foods to add to the evaluation set. No personal data is stored.

Storage: corrections live in their OWN database (FEEDBACK_DATABASE_URL, on Azure /home/data/feedback.db),
not in the food-table cache, which may reset. `copy_old_feedback` moves rows from the cache database
into the feedback database once, so corrections saved before this split are kept.

Usage in a route:
    repo = FeedbackRepo(Session)
    try:
        repo.add_events(data.get("analysis_id"), data.get("events"))
    except ValidationError:
        ... return 422
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import FeedbackEvent

MAX_EVENTS = 50
MAX_TEXT_CHARS = 80
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

EventType = Literal["rename", "portion_change", "add", "remove", "include", "exclude"]


def _clean(text: str | None) -> str | None:
    """Remove invisible control characters (e.g. newlines) and extra spaces. Empty text becomes None."""
    if text is None:
        return None
    text = " ".join(_CONTROL_CHARS.sub(" ", text).split())
    return text or None


class FeedbackEventIn(BaseModel):
    """One event as sent by the browser. Unknown extra fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    type: EventType
    item: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    before: str | None = Field(default=None, max_length=MAX_TEXT_CHARS)
    after: str | None = Field(default=None, max_length=MAX_TEXT_CHARS)

    # mode="before": clean the text BEFORE the length checks above run.
    @field_validator("item", "before", "after", mode="before")
    @classmethod
    def _tidy(cls, value):
        return _clean(value) if isinstance(value, str) else value


class FeedbackRequest(BaseModel):
    """The whole POST /api/feedback body."""

    # analysis_id is our own random id (letters, digits, "-" and "_"), never free text.
    analysis_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    events: list[FeedbackEventIn] = Field(max_length=MAX_EVENTS)


class FeedbackRepo:
    def __init__(self, session_factory: sessionmaker[Session]):
        self._sessions = session_factory

    def add_events(self, analysis_id: str, events: list) -> int:
        """Validate and store the events; return how many were stored.

        Raises pydantic.ValidationError (-> HTTP 422) if anything is invalid; then nothing is stored.
        `events` may be plain dicts (straight from the JSON body) or FeedbackEventIn objects.
        """
        if isinstance(events, list):
            events = [e.model_dump() if isinstance(e, FeedbackEventIn) else e for e in events]
        # Anything that isn't a list (None, a string, ...) is passed on as-is so Pydantic rejects it.
        request = FeedbackRequest.model_validate({"analysis_id": analysis_id, "events": events})
        if not request.events:
            return 0
        with self._sessions() as session:
            session.add_all(
                FeedbackEvent(analysis_id=request.analysis_id, event_type=e.type,
                              item=e.item, before=e.before, after=e.after)
                for e in request.events
            )
            session.commit()
        return len(request.events)


def copy_old_feedback(cache_sessions: sessionmaker[Session], feedback_sessions: sessionmaker[Session]) -> int:
    """One-time move: if the feedback database is still empty, copy any rows the cache database holds.
    Returns how many rows were copied (0 when there is nothing to do)."""
    with feedback_sessions() as target:
        if target.scalar(select(func.count()).select_from(FeedbackEvent)):
            return 0
        with cache_sessions() as source:
            try:
                rows = source.scalars(select(FeedbackEvent).order_by(FeedbackEvent.id)).all()
            except Exception:  # noqa: BLE001 - no feedback table in the cache database: nothing to copy
                return 0
            target.add_all(FeedbackEvent(analysis_id=r.analysis_id, event_type=r.event_type, item=r.item,
                                         before=r.before, after=r.after, created_at=r.created_at) for r in rows)
        target.commit()
        return len(rows)
