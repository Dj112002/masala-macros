"""Shared nutrition data contracts (milestones 4–7). Every module speaks these types.

Key ideas:
- All nutrient values are PER 100 g. Portions are pure math: value × grams / 100.
- Every value is a NutrientValue {value, min, max}. When sources agree, min == max == value.
  When two web sources disagree (>15%), min/max hold the range and value is the midpoint.
- Every FoodNutrition says WHERE its numbers came from (source_type + sources).

Example (USDA rice):
    FoodNutrition(
        canonical_name="Rice, white, long-grain, regular, enriched, cooked",
        per_100g={"kcal": NutrientValue.exact(130), "protein_g": NutrientValue.exact(2.69), ...},
        source_type="usda",
        sources=[SourceRef(name="USDA FoodData Central", url="https://fdc.nal.usda.gov/food-details/168878/nutrients",
                           detail="SR Legacy #168878")],
        confidence="high", fdc_id=168878,
    )
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

# Nutrient keys used everywhere (API, DB, UI). Units are in the key name.
REQUIRED_NUTRIENTS = ("kcal", "protein_g", "carbs_g", "fat_g")
OPTIONAL_NUTRIENTS = (
    "fiber_g", "sugar_g", "sat_fat_g", "sodium_mg",
    "calcium_mg", "iron_mg", "potassium_mg", "vitamin_c_mg",
)
NUTRIENT_KEYS = REQUIRED_NUTRIENTS + OPTIONAL_NUTRIENTS

NUTRIENT_LABELS = {
    "kcal": "Calories", "protein_g": "Protein", "carbs_g": "Carbs", "fat_g": "Fat",
    "fiber_g": "Fiber", "sugar_g": "Sugar", "sat_fat_g": "Saturated fat", "sodium_mg": "Sodium",
    "calcium_mg": "Calcium", "iron_mg": "Iron", "potassium_mg": "Potassium", "vitamin_c_mg": "Vitamin C",
}

SourceType = Literal["usda", "web", "llm_estimate"]
Confidence = Literal["high", "medium", "low"]


class NutrientValue(BaseModel):
    value: float = Field(ge=0)
    min: float = Field(ge=0)
    max: float = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> "NutrientValue":
        if not (self.min <= self.value <= self.max):
            raise ValueError(f"expected min <= value <= max, got {self.min} / {self.value} / {self.max}")
        return self

    @classmethod
    def exact(cls, v: float) -> "NutrientValue":
        v = round(float(v), 3)
        return cls(value=v, min=v, max=v)

    @classmethod
    def between(cls, a: float, b: float) -> "NutrientValue":
        lo, hi = sorted((round(float(a), 3), round(float(b), 3)))
        return cls(value=round((lo + hi) / 2, 3), min=lo, max=hi)

    @property
    def is_range(self) -> bool:
        return self.max - self.min > 1e-9


class SourceRef(BaseModel):
    name: str                      # e.g. "USDA FoodData Central", "Nutritionix"
    url: str | None = None
    detail: str | None = None      # e.g. "SR Legacy #168878" or "per 1 cup (158 g), converted to 100 g"


class FoodNutrition(BaseModel):
    """Nutrition for ONE food, per 100 g, with provenance."""

    canonical_name: str            # the matched name, e.g. USDA description or the dish name used for web search
    per_100g: dict[str, NutrientValue]
    source_type: SourceType
    sources: list[SourceRef] = Field(default_factory=list)
    confidence: Confidence = "medium"
    fdc_id: int | None = None      # USDA id when source_type == "usda"
    from_cache: bool = False       # served from our local food table

    @model_validator(mode="after")
    def _check_keys(self) -> "FoodNutrition":
        unknown = set(self.per_100g) - set(NUTRIENT_KEYS)
        if unknown:
            raise ValueError(f"unknown nutrient keys: {sorted(unknown)}")
        missing = [k for k in REQUIRED_NUTRIENTS if k not in self.per_100g]
        if missing:
            raise ValueError(f"missing required nutrients: {missing}")
        return self

    @property
    def is_range(self) -> bool:
        return any(v.is_range for v in self.per_100g.values())


class LookupQuery(BaseModel):
    """What the lookup chain needs to know about one food (built from a DetectedItem or a user's typed name)."""

    name: str                       # e.g. "Dal tadka (tempered lentils)"
    usda_query: str                 # e.g. "lentils, cooked"
    is_composite_dish: bool | None  # None = unknown (user typed it): try USDA first, then the web
    cooking_method: str | None = None
    dish_key: str | None = None     # standard name from the vision AI, e.g. "dal tadka" (stable between photos)
