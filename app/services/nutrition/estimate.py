"""Last-resort AI estimate of a food's nutrition (Architecture §5.1 step D).

Used only when the local table, USDA and trusted websites all found nothing. The LLM gives
typical values per 100 g from general knowledge. Because nothing backs these numbers up, the
result is always clearly labelled:
  source_type="llm_estimate", confidence="low",
  sources=[SourceRef(name="AI estimate", detail="Not from a database. Treat as a rough guess.")]
and the lookup chain does NOT save it as trusted (so the food is looked up again next time).

The same plausibility + energy checks as web results (validate.check_values) still apply:
an estimate with impossible numbers is thrown away (None) rather than shown.

Example:
    food = estimate_with_llm(LookupQuery(name="Aloo sabzi", usda_query="potato curry",
                                         is_composite_dish=True),
                             llm=llm, prompt=prompts.get("nutrition_estimate"), trace_id="abc123")
    # -> FoodNutrition(canonical_name="Aloo sabzi", source_type="llm_estimate", confidence="low",
    #                  per_100g={"kcal": NutrientValue.exact(110), "protein_g": ..., ...}, ...)
"""

from __future__ import annotations

import logging

from pydantic import BaseModel

from app.llm.client import LLMError
from app.llm.prompts import Prompt
from app.schemas.nutrition import FoodNutrition, LookupQuery, NutrientValue, SourceRef
from app.services.nutrition.validate import check_values

log = logging.getLogger(__name__)

AI_ESTIMATE_SOURCE = SourceRef(name="AI estimate", detail="Not from a database. Treat as a rough guess.")


class EstimatedNutrients(BaseModel):
    """Per 100 g. The four basics are required; the rest may be null."""

    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float
    fiber_g: float | None
    sugar_g: float | None
    sat_fat_g: float | None
    sodium_mg: float | None
    calcium_mg: float | None
    iron_mg: float | None
    potassium_mg: float | None
    vitamin_c_mg: float | None


class NutritionEstimate(BaseModel):
    """What the LLM returns (structured output)."""

    is_food: bool
    nutrients: EstimatedNutrients
    basis: str   # one sentence on the assumptions, e.g. "Home-style, 1 tbsp oil per serving"


def estimate_with_llm(query: LookupQuery, *, llm, prompt: Prompt, trace_id: str) -> FoodNutrition | None:
    """Ask the LLM for typical values per 100 g. Returns None on any failure or implausible numbers."""
    if llm is None:
        return None
    user_text = prompt.render_user(food_name=query.name, cooking_method=query.cooking_method or "not specified")
    try:
        estimate, _record = llm.parse(prompt, NutritionEstimate, user_text=user_text,
                                      image_jpeg=None, trace_id=trace_id)
    except LLMError as exc:
        log.warning("nutrition_estimate failed kind=%s trace=%s", exc.kind, trace_id)
        return None

    if not estimate.is_food:
        log.info("nutrition_estimate: not a food trace=%s", trace_id)
        return None
    values = {k: v for k, v in estimate.nutrients.model_dump().items() if v is not None}
    problems = check_values(values)
    if problems:
        log.warning("nutrition_estimate rejected reasons=%s trace=%s", problems, trace_id)
        return None

    return FoodNutrition(
        canonical_name=query.name,
        per_100g={k: NutrientValue.exact(v) for k, v in values.items()},
        source_type="llm_estimate",
        sources=[AI_ESTIMATE_SOURCE.model_copy()],
        confidence="low",
    )
