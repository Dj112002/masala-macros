"""Database tables (SQLAlchemy 2.x ORM models). See Architecture §6.2.

Each class below is one table; each attribute is one column. For example, after the app has
looked up "rice, white, cooked" on USDA, the `food_items` table holds a row like:

    key="rice white cooked", canonical_name="Rice, white, long-grain, regular, enriched, cooked",
    source_type="usda", fdc_id=168878, per_100g={"kcal": {"value": 130, "min": 130, "max": 130}, ...},
    hit_count=12

The tables are created by `app.db.init_db()`. Nothing here contains personal data: no names,
profiles, photos or free-text notes from users.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """The current time in UTC (always store UTC in the database, convert for display later)."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Parent class of all tables. `Base.metadata` knows every table, so `create_all` can build them."""


class FoodItem(Base):
    """One entry of the local food table (the cache in front of USDA and the web search).

    The same food can be stored under several keys (e.g. "lentils cooked" and "dal"): each key is
    its own row holding a copy of the nutrition, and `aliases` lists all keys saved together.
    """

    __tablename__ = "food_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(200), unique=True, index=True)  # normalized, see normalize_key()
    canonical_name: Mapped[str] = mapped_column(String(300))
    aliases: Mapped[list] = mapped_column(JSON, default=list)        # e.g. ["lentils cooked", "dal tadka"]
    per_100g: Mapped[dict] = mapped_column(JSON)                     # {"kcal": {"value", "min", "max"}, ...}
    source_type: Mapped[str] = mapped_column(String(20))             # "usda" or "web" (never "llm_estimate")
    sources: Mapped[list] = mapped_column(JSON, default=list)        # [{"name", "url", "detail"}, ...]
    confidence: Mapped[str] = mapped_column(String(10))              # high / medium / low
    fdc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)


class FeedbackEvent(Base):
    """One user correction on a result (OPS-6), e.g. rice portion changed from "160" to "220".

    Used later to measure how often the AI gets names and portions wrong. No personal data.
    """

    __tablename__ = "feedback_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[str] = mapped_column(String(64), index=True)
    event_type: Mapped[str] = mapped_column(String(20))  # rename / portion_change / add / remove / include / exclude
    item: Mapped[str] = mapped_column(String(80))
    before: Mapped[str | None] = mapped_column(String(80), nullable=True)
    after: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LookupMiss(Base):
    """"We searched for this food at this step and found nothing", remembered for a while.

    Why: a failed trusted-web search still costs about $0.01-0.04 and 5-12 s. Without this table, every
    photo of the same pizza paid that again. Example row: key="dish veg pizza", step="web".
    The lookup chain skips that step for the key until the entry is older than MISS_TTL (food_table.py).
    """

    __tablename__ = "lookup_misses"
    __table_args__ = (UniqueConstraint("key", "step"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(200), index=True)  # normalized, like FoodItem.key
    step: Mapped[str] = mapped_column(String(20))             # "usda" or "web"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
