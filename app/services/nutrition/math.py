"""Portion math. Mirrored in the browser (app/static/js/nutrition-math.js) for instant edits.

Example: rice per 100 g = 130 kcal; portion 180 g -> 130 × 180 / 100 = 234 kcal.
Ranges scale the same way: {value 250, min 220, max 280} × 2 = {500, 440, 560}.
"""

from __future__ import annotations

from collections.abc import Iterable

from app.schemas.nutrition import NUTRIENT_KEYS, NutrientValue


def scale(per_100g: dict[str, NutrientValue], grams: float) -> dict[str, NutrientValue]:
    """Nutrients for a portion of `grams`."""
    f = max(grams, 0) / 100
    return {k: NutrientValue(value=round(v.value * f, 3), min=round(v.min * f, 3), max=round(v.max * f, 3))
            for k, v in per_100g.items()}


def add_up(portions: Iterable[dict[str, NutrientValue]]) -> dict[str, NutrientValue]:
    """Sum several portions. A nutrient appears in the total only if EVERY portion has it
    (otherwise the total would silently undercount; e.g. if one web source has no fiber value)."""
    portions = list(portions)
    if not portions:
        return {}
    totals: dict[str, NutrientValue] = {}
    for key in NUTRIENT_KEYS:
        if all(key in p for p in portions):
            totals[key] = NutrientValue(
                value=round(sum(p[key].value for p in portions), 3),
                min=round(sum(p[key].min for p in portions), 3),
                max=round(sum(p[key].max for p in portions), 3),
            )
    return totals
