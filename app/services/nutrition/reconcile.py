"""Combine valid web results into ONE FoodNutrition (Architecture §5.2).

Rule, applied separately to each nutrient (all values already per 100 g):
  - sources agree (within the threshold, default 15%) -> one value: their average
  - sources disagree                                  -> a range: lowest to highest value
  - only one source has the nutrient                  -> that single value

Confidence for the whole food:
  - "high"   at least two sources and they agree on calories, protein, carbs and fat
  - "medium" a single source, or sources that disagree (the range shows the uncertainty)

Example (two pages for masala dosa):
    nutritionix: 168 kcal, fat 7.2 g      fatsecret: 175 kcal, fat 9.1 g
    kcal: 168 vs 175 differ by 4%  -> NutrientValue.exact(171.5)
    fat:  7.2 vs 9.1 differ by 21% -> NutrientValue.between(7.2, 9.1)  (value 8.15, min 7.2, max 9.1)
    confidence "medium" (fat disagrees), sources = [Nutritionix, FatSecret]
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from app.config import TrustedSources
from app.schemas.nutrition import NUTRIENT_KEYS, REQUIRED_NUTRIENTS, FoodNutrition, NutrientValue, SourceRef
from app.services.nutrition.validate import WebResult, hostname_of, matching_domain

# Tiny absolute differences count as agreement even if the percentage is big:
# 0.2 g vs 0.3 g of fat is "50% apart" but meaningless. Grams, kcal and mg have their own floor.
AGREE_ABS_FLOOR = {"kcal": 5.0, "_g": 0.5, "_mg": 5.0}


def domain_names(trusted_sources: TrustedSources) -> dict[str, str]:
    """Map every allowlisted domain to its display name, from config/trusted_sources.yaml.

    Example: {"fatsecret.com": "FatSecret", "fdc.nal.usda.gov": "USDA FoodData Central", ...}
    """
    return {d.lower(): s.name for s in trusted_sources.sources for d in s.domains}


def source_name(url: str, names: Mapping[str, str]) -> str:
    """Display name for a URL, e.g. 'https://foods.fatsecret.com/...' -> 'FatSecret'.

    Falls back to the host name if the domain is not in `names`.
    """
    domain = matching_domain(url, names.keys())
    if domain is not None:
        return names[domain]
    return hostname_of(url) or url


def values_agree(values: list[float], key: str, threshold_pct: float) -> bool:
    """True if the lowest and highest value are within `threshold_pct` of the highest one
    (or within a tiny absolute difference, see AGREE_ABS_FLOOR).

    Example: [168, 175] -> (175-168)/175 = 4% -> agree at 15%.
    """
    lo, hi = min(values), max(values)
    floor = next(v for suffix, v in AGREE_ABS_FLOOR.items() if key.endswith(suffix))
    if hi - lo <= floor:
        return True
    return (hi - lo) / hi * 100 <= threshold_pct


def reconcile(name: str, results: Iterable[WebResult], threshold_pct: float,
              source_names: Mapping[str, str] | None = None) -> FoodNutrition | None:
    """Merge the VALID results into one FoodNutrition, or None if nothing usable is left.

    name:         the dish name we searched for (becomes canonical_name)
    results:      candidates from validate_result(); invalid ones are skipped here
    threshold_pct: agreement threshold, e.g. 15 (config/nutrition_defaults.yaml)
    source_names: domain -> display name (see domain_names); optional
    """
    valid = [r for r in results if r.is_valid]
    if not valid:
        return None
    names = source_names or {}

    per_100g: dict[str, NutrientValue] = {}
    disagreements: list[str] = []
    for key in NUTRIENT_KEYS:
        values = [r.per_100g[key] for r in valid if r.per_100g.get(key) is not None]
        if not values:
            continue  # no source has this nutrient: leave it out rather than invent it
        if len(values) == 1 or values_agree(values, key, threshold_pct):
            per_100g[key] = NutrientValue.exact(sum(values) / len(values))
        else:
            per_100g[key] = NutrientValue.between(min(values), max(values))
            disagreements.append(key)

    if any(k not in per_100g for k in REQUIRED_NUTRIENTS):
        return None  # can't happen with validated results, but never return a half-filled food

    agree_on_basics = not any(k in REQUIRED_NUTRIENTS for k in disagreements)
    confidence = "high" if len(valid) >= 2 and agree_on_basics else "medium"
    sources = [SourceRef(name=source_name(r.url, names), url=r.url, detail=r.basis_detail()) for r in valid]
    if len(valid) == 1:
        sources[0].detail = f"{sources[0].detail}; single source"
    return FoodNutrition(canonical_name=name, per_100g=per_100g, source_type="web",
                         sources=sources, confidence=confidence)
