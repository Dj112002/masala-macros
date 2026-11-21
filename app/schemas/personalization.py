"""Personalization contracts (milestone 7): allergen/diet warnings and the one-line advice."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.nutrition import NutrientValue


class MealItemSummary(BaseModel):
    """One eaten item, as the advice step sees it."""

    name: str
    grams: float
    nutrients: dict[str, NutrientValue]   # for this portion (already scaled)
    assumptions: list[str] = Field(default_factory=list)


class MealSummary(BaseModel):
    dish_title: str
    items: list[MealItemSummary]
    totals: dict[str, NutrientValue]
    pct_of_daily: dict[str, float]         # e.g. {"kcal": 23.4, "sodium_mg": 61.0}; % of the person's daily target
    assumptions: list[str] = Field(default_factory=list)


class AllergenWarning(BaseModel):
    allergen: str                          # id from config/profile_options.yaml, e.g. "dairy"
    label: str                             # e.g. "Dairy / lactose"
    items: list[str]                       # item names that may contain it
    source: Literal["rules", "ai", "both"]


class DietWarning(BaseModel):
    diet: str                              # e.g. "vegan", "halal"
    label: str
    items: list[str]
    reason: str                            # e.g. "Contains chicken"


class AdviceResult(BaseModel):
    line: str                              # ONE short sentence of personal advice
    answer: str | None = None              # answer to the user's question in their note, if they asked one
    guardrail_triggers: list[str] = Field(default_factory=list)  # e.g. ["MEDICATION_MENTION_REPLACED"]


class PersonalizationResult(BaseModel):
    advice: AdviceResult
    allergen_warnings: list[AllergenWarning] = Field(default_factory=list)
    diet_warnings: list[DietWarning] = Field(default_factory=list)
