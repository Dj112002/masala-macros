"""Local food table: our own cache of nutrition we already looked up (Architecture §5.4).

Looking a food up on USDA or the web takes 1-20 seconds; reading it from our own database takes
about a millisecond. So every good result is saved here, and the next time someone eats rice we
answer from the table instead.

    table = FoodTable(Session)
    table.put(["rice white cooked", "rice"], rice_nutrition)   # save under two keys
    table.get("Rice, white, cooked")   # -> the same FoodNutrition, with from_cache=True
                                        #    (the text is normalized to "rice white cooked" first)

Rules:
- USDA entries never expire (USDA values rarely change).
- Web entries older than WEB_MAX_AGE (90 days) count as a miss, so they get looked up again.
- AI estimates (source_type "llm_estimate") are NEVER stored: they're guesses, and we want a
  real source to be tried again next time.
- Failed searches ("USDA/web had nothing for veg pizza") are remembered for MISS_TTL (24 h) with
  remember_miss()/recent_miss(), so we don't pay for the same failed web search on every photo.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models import FoodItem, LookupMiss, utcnow
from app.schemas.nutrition import FoodNutrition

log = logging.getLogger(__name__)

WEB_MAX_AGE = timedelta(days=90)
MISS_TTL = timedelta(hours=24)
MAX_KEY_CHARS = 200  # matches the column size in app/models.py

# Anything that is not a letter, digit or whitespace counts as punctuation.
# (\w also matches "_", so underscores are removed separately.)
_PUNCTUATION = re.compile(r"[^\w\s]|_")


def normalize_key(text: str) -> str:
    """Turn a food name into a lookup key, so small spelling differences still find the same row.

    Lowercase, punctuation becomes a space, runs of whitespace become one space, ends trimmed.
    Examples:
        "Rice, white, cooked"   -> "rice white cooked"
        "  Dal  Tadka (lentils)" -> "dal tadka lentils"
        "Stir-fried TOFU!"      -> "stir fried tofu"
        "Crème brûlée"          -> "crème brûlée"   (accented letters are kept)

    We deliberately do NOT turn plurals into singulars ("lentils" -> "lentil"): simple rules
    break words like "hummus" or "couscous", and USDA itself uses plurals ("Lentils, ...").
    """
    text = unicodedata.normalize("NFKC", text).lower()
    text = _PUNCTUATION.sub(" ", text)
    return " ".join(text.split())[:MAX_KEY_CHARS]


def _as_utc(moment: datetime) -> datetime:
    """SQLite gives dates back without a timezone; we always stored UTC, so label them as UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


class FoodTable:
    def __init__(self, session_factory: sessionmaker[Session], web_max_age: timedelta = WEB_MAX_AGE):
        self._sessions = session_factory
        self._web_max_age = web_max_age

    def get(self, key: str) -> FoodNutrition | None:
        """The cached nutrition for this food name, or None (not found, or a web entry that is too old)."""
        key = normalize_key(key)
        if not key:
            return None
        with self._sessions() as session:
            row = session.scalars(select(FoodItem).where(FoodItem.key == key)).first()
            if row is None:
                return None
            if row.source_type == "web" and utcnow() - _as_utc(row.refreshed_at) > self._web_max_age:
                return None  # stale: the caller looks it up again and put() refreshes this row
            # Count the hit in the database itself ("hit_count + 1"), so two threads can't overwrite each other.
            session.execute(update(FoodItem).where(FoodItem.id == row.id).values(hit_count=FoodItem.hit_count + 1))
            session.commit()
            return FoodNutrition(
                canonical_name=row.canonical_name,
                per_100g=row.per_100g,  # Pydantic turns the stored dicts back into NutrientValue objects
                source_type=row.source_type,
                sources=row.sources,
                confidence=row.confidence,
                fdc_id=row.fdc_id,
                from_cache=True,
            )

    def remember_miss(self, keys: list[str], step: str) -> None:
        """Note that `step` ("usda" or "web") found nothing for these keys (refreshes the timestamp)."""
        for key in dict.fromkeys(k for k in (normalize_key(x) for x in keys) if k):
            try:
                with self._sessions() as session:
                    row = session.scalars(select(LookupMiss).where(LookupMiss.key == key,
                                                                   LookupMiss.step == step)).first()
                    if row is None:
                        session.add(LookupMiss(key=key, step=step))
                    else:
                        row.created_at = utcnow()
                    session.commit()
            except IntegrityError:
                pass  # another thread recorded the same miss a moment ago: that's fine

    def recent_miss(self, keys: list[str], step: str, ttl: timedelta = MISS_TTL) -> bool:
        """True if `step` found nothing for ANY of these keys within the last `ttl`."""
        normalized = [k for k in (normalize_key(x) for x in keys) if k]
        if not normalized:
            return False
        cutoff = utcnow() - ttl
        with self._sessions() as session:
            rows = session.scalars(select(LookupMiss).where(LookupMiss.key.in_(normalized),
                                                            LookupMiss.step == step)).all()
        return any(_as_utc(r.created_at) >= cutoff for r in rows)

    def put(self, keys: list[str], food: FoodNutrition) -> None:
        """Save (or refresh) `food` under every key. AI estimates are silently ignored."""
        if food.source_type == "llm_estimate":
            return
        # Normalize, drop empty keys and duplicates, keep the original order.
        normalized = list(dict.fromkeys(k for k in (normalize_key(x) for x in keys) if k))
        for key in normalized:
            try:
                self._upsert(key, normalized, food)
            except IntegrityError:
                # Another thread inserted the same key a moment ago. Now the row exists, so retry as an update.
                self._upsert(key, normalized, food)

    def _upsert(self, key: str, aliases: list[str], food: FoodNutrition) -> None:
        values = {
            "canonical_name": food.canonical_name[:300],
            "aliases": aliases,
            "per_100g": {k: v.model_dump() for k, v in food.per_100g.items()},
            "source_type": food.source_type,
            "sources": [s.model_dump() for s in food.sources],
            "confidence": food.confidence,
            "fdc_id": food.fdc_id,
            "refreshed_at": utcnow(),
        }
        with self._sessions() as session:
            row = session.scalars(select(FoodItem).where(FoodItem.key == key)).first()
            if row is None:
                session.add(FoodItem(key=key, hit_count=0, **values))
            else:
                for name, value in values.items():
                    setattr(row, name, value)
            session.commit()
