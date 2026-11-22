"""The structured format the vision model MUST answer in (OPS-2).

The OpenAI SDK turns these Pydantic models into a JSON Schema and the model is forced to
fill it in, like a form with fixed boxes. Ranges (e.g. grams > 0) are checked again in
app/services/recognition.py, because "valid JSON" doesn't mean "sensible values".
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class DetectedItem(BaseModel):
    name: str
    dish_key: str  # short standard name, the same every time, e.g. "dal tadka" (used for the saved-food table)
    usda_query: str
    is_composite_dish: bool
    est_grams: float
    household_unit: str
    confidence: Literal["high", "medium", "low"]
    likely_eaten: bool
    cooking_method: str | None


class RecognitionResult(BaseModel):
    is_food: bool
    image_quality: Literal["good", "fair", "poor"]
    dish_title: str
    items: list[DetectedItem]
    assumptions: list[str]
