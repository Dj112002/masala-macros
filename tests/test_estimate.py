"""Tests for the last-resort AI estimate (Architecture §5.1 step D)."""

from app.llm.client import LLMError
from app.llm.prompts import Prompt
from app.schemas.nutrition import LookupQuery
from app.services.nutrition.estimate import EstimatedNutrients, NutritionEstimate, estimate_with_llm
from tests.fakes import FakeLLM

PROMPT = Prompt(name="nutrition_estimate", version="v1", instructions="Estimate.",
                user_template="Food: $food_name\nCooking method: $cooking_method")
QUERY = LookupQuery(name="Aloo sabzi", usda_query="potato curry", is_composite_dish=True, cooking_method="fried")


def estimate(is_food=True, **values):
    nutrients = dict(kcal=110, protein_g=2.0, carbs_g=15.0, fat_g=4.5, fiber_g=2.0, sugar_g=None,
                     sat_fat_g=None, sodium_mg=300, calcium_mg=None, iron_mg=None, potassium_mg=None,
                     vitamin_c_mg=None)
    nutrients.update(values)
    return NutritionEstimate(is_food=is_food, nutrients=EstimatedNutrients(**nutrients), basis="Home-style.")


def test_estimate_is_clearly_labelled_low_confidence():
    llm = FakeLLM(estimate())
    food = estimate_with_llm(QUERY, llm=llm, prompt=PROMPT, trace_id="t1")
    assert food.source_type == "llm_estimate" and food.confidence == "low"
    assert food.sources[0].name == "AI estimate"
    assert food.sources[0].detail == "Not from a database. Treat as a rough guess."
    assert food.canonical_name == "Aloo sabzi"
    assert food.per_100g["kcal"].value == 110 and not food.is_range
    assert "sugar_g" not in food.per_100g  # null values are left out, not set to 0
    assert "Cooking method: fried" in llm.calls[0]["user_text"]


def test_implausible_estimate_is_dropped():
    assert estimate_with_llm(QUERY, llm=FakeLLM(estimate(kcal=1200)), prompt=PROMPT, trace_id="t") is None
    # macros (2*4 + 15*4 + 4.5*9 = 108 kcal) far from the stated 400 kcal
    assert estimate_with_llm(QUERY, llm=FakeLLM(estimate(kcal=400)), prompt=PROMPT, trace_id="t") is None


def test_not_a_food_gives_none():
    assert estimate_with_llm(QUERY, llm=FakeLLM(estimate(is_food=False)), prompt=PROMPT, trace_id="t") is None


def test_llm_error_gives_none():
    assert estimate_with_llm(QUERY, llm=FakeLLM(LLMError("timeout")), prompt=PROMPT, trace_id="t") is None
    assert estimate_with_llm(QUERY, llm=None, prompt=PROMPT, trace_id="t") is None


def test_missing_cooking_method_is_explicit():
    llm = FakeLLM(estimate())
    estimate_with_llm(LookupQuery(name="Sambar", usda_query="sambar", is_composite_dish=True),
                      llm=llm, prompt=PROMPT, trace_id="t")
    assert "Cooking method: not specified" in llm.calls[0]["user_text"]
