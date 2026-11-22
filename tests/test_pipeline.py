"""End-to-end pipeline tests at the API level, with fakes for every paid/external service.

Photo -> recognition (fake LLM) -> USDA (fake client) / web (fake finder) -> totals -> advice (fake LLM).
"""

import io
import json

from app import create_app
from app.schemas.nutrition import FoodNutrition, NutrientValue, SourceRef
from app.schemas.recognition import RecognitionResult
from app.services.nutrition.matcher import UsdaMatchOutput
from app.services.nutrition.usda_client import UsdaCandidate
from app.services.personalization import AdviceOutput
from tests.conftest import make_settings
from tests.fakes import FakeLLM, item, make_image_bytes, recognition

PROFILE = {"age": 62, "sex": "female", "height_cm": 158, "weight_kg": 68, "activity_level": "sedentary",
           "weight_goal": "maintain_weight", "extra_goals": [], "conditions": ["diabetes", "hypertension"],
           "conditions_other": "", "allergies": ["dairy"], "diets": [], "allergies_other": "", "goals_other": ""}

RICE = UsdaCandidate(fdc_id=168878, description="Rice, white, long-grain, regular, enriched, cooked",
                     data_type="SR Legacy",
                     per_100g={"kcal": 130, "protein_g": 2.69, "carbs_g": 28.2, "fat_g": 0.28, "fiber_g": 0.4, "sodium_mg": 1})


class FakeUsda:
    def __init__(self):
        self.queries = []

    def search(self, query, page_size=10):
        self.queries.append(query)
        return [RICE] if "rice" in query else []


def web_biryani(query, trace_id):
    """Fake trusted-web finder: two sources that disagree on kcal -> a range."""
    if "biryani" not in query.name.lower():
        return None
    return FoodNutrition(canonical_name="Chicken biryani", source_type="web", confidence="medium",
                         per_100g={"kcal": NutrientValue.between(139, 149), "protein_g": NutrientValue.exact(8),
                                   "carbs_g": NutrientValue.exact(16), "fat_g": NutrientValue.exact(5),
                                   "sodium_mg": NutrientValue.exact(400)},
                         sources=[SourceRef(name="FatSecret", url="https://www.fatsecret.com/x"),
                                  SourceRef(name="Nutritionix", url="https://www.nutritionix.com/y")])


MEAL = recognition(title="Chicken biryani with rice and raita", items=[
    item("Chicken biryani", 350, is_composite_dish=True, usda_query="chicken biryani"),
    item("Steamed rice", 100, usda_query="rice, white, cooked"),
    item("Raita", 80, is_composite_dish=True, usda_query="raita"),
    item("Jalebi", 120, eaten=False, is_composite_dish=True),
])
ADVICE = AdviceOutput(advice_line="This meal has about 120 g of carbs; with diabetes, consider a smaller rice portion.",
                      answer=None, may_contain=[], mentions_medication=False, mentions_diagnosis=False)


def build(llm_answers=None):
    llm = FakeLLM(llm_answers or {
        RecognitionResult: MEAL,
        UsdaMatchOutput: UsdaMatchOutput(fdc_id=168878, confidence="high", reason="plain cooked white rice"),
        AdviceOutput: ADVICE,
    })
    app = create_app(make_settings(), llm_client=llm, usda_client=FakeUsda(), web_finder=web_biryani)
    return app.test_client(), llm


def analyze(client, profile=PROFILE, comment=None):
    form = {"image": (io.BytesIO(make_image_bytes()), "meal.jpg")}
    if profile is not None:
        form["profile"] = json.dumps(profile)
    if comment:
        form["comment"] = comment
    return client.post("/api/analyze", data=form, content_type="multipart/form-data")


def test_full_pipeline_with_profile():
    client, llm = build()
    resp = analyze(client)
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    items = {i["name"]: i for i in body["items"]}

    # USDA for the simple food, trusted web for the composite dish, nothing found for raita
    assert items["Steamed rice"]["nutrition"]["source_type"] == "usda"
    assert items["Steamed rice"]["nutrition"]["fdc_id"] == 168878
    assert items["Chicken biryani"]["nutrition"]["source_type"] == "web"
    assert items["Raita"]["nutrition"] is None  # the fake estimator has no answer -> not found

    # Totals: biryani 350 g (range 139–149 kcal/100 g) + rice 100 g (130). Raita (no data) and jalebi (not eaten) excluded.
    kcal = body["totals"]["kcal"]
    assert kcal["min"] == 139 * 3.5 + 130 and kcal["max"] == 149 * 3.5 + 130
    assert "fiber_g" not in body["totals"]  # biryani has no fiber value -> total would undercount

    # Personalization: server-computed targets, % of daily, allergen rule (raita = dairy), advice
    assert body["targets"]["sodium_mg"] == 1500                     # hypertension
    assert body["pct_of_daily"]["kcal"] > 0
    pers = body["personalization"]
    assert pers["advice"]["line"].startswith("This meal has about 120 g of carbs")
    assert any(w["allergen"] == "dairy" and "Raita" in w["items"] for w in pers["allergen_warnings"])

    # Debug info shows where each number came from
    assert body["debug"]["nutrition_sources"] == "web, usda, not found, not found"


def test_second_analysis_uses_the_food_table():
    client, _ = build()
    analyze(client)
    body = analyze(client).get_json()
    assert body["items"][1]["nutrition"]["from_cache"] is True
    assert "usda (saved)" in body["debug"]["nutrition_sources"]


def test_without_profile_no_personalization():
    client, llm = build()
    body = analyze(client, profile=None).get_json()
    assert body["personalization"] is None
    assert body["totals"]["kcal"]["value"] > 0
    assert not any(c["schema"] is AdviceOutput for c in llm.calls)  # no advice call made


def test_invalid_profile_rejected_before_spending_money():
    client, llm = build()
    resp = analyze(client, profile={**PROFILE, "age": 500})
    assert resp.status_code == 422
    assert resp.get_json()["error"]["code"] == "profile_invalid"
    assert llm.calls == []


def test_nickname_in_profile_is_ignored():
    client, llm = build()
    resp = analyze(client, profile={**PROFILE, "name": "Mom"})
    assert resp.status_code == 200
    assert all("Mom" not in c["user_text"] for c in llm.calls)


def test_lookup_endpoint():
    client, _ = build()
    resp = client.post("/api/lookup", json={"name": "rice, white, cooked", "is_composite_dish": None})
    assert resp.status_code == 200
    assert resp.get_json()["nutrition"]["fdc_id"] == 168878
    assert client.post("/api/lookup", json={"name": ""}).status_code == 422
    assert client.post("/api/lookup", json={"name": "x" * 81}).status_code == 422
    assert client.post("/api/lookup", json={"name": "rice", "is_composite_dish": "yes"}).status_code == 422


def test_advice_endpoint_after_edits():
    client, _ = build()
    per100 = {"kcal": {"value": 130, "min": 130, "max": 130}, "protein_g": {"value": 2.7, "min": 2.7, "max": 2.7},
              "carbs_g": {"value": 28, "min": 28, "max": 28}, "fat_g": {"value": 0.3, "min": 0.3, "max": 0.3}}
    resp = client.post("/api/advice", json={
        "dish_title": "Rice and raita", "profile": PROFILE,
        "items": [{"name": "Rice", "grams": 200, "per_100g": per100, "assumptions": []},
                  {"name": "Raita", "grams": 80}],   # no nutrition, still checked for allergens
    })
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["totals"]["kcal"]["value"] == 260
    assert body["personalization"]["advice"]["line"]
    assert any(w["allergen"] == "dairy" for w in body["personalization"]["allergen_warnings"])


def test_advice_endpoint_validation():
    client, _ = build()
    assert client.post("/api/advice", json={"items": [], "profile": PROFILE}).status_code == 422
    bad = {"items": [{"name": "Rice", "grams": 100, "per_100g": {"calories": {"value": 1, "min": 1, "max": 1}}}],
           "profile": PROFILE}
    assert client.post("/api/advice", json=bad).status_code == 422


def test_feedback_endpoint():
    client, _ = build()
    ok = client.post("/api/feedback", json={"analysis_id": "abc123", "events": [
        {"type": "portion_change", "item": "Rice", "before": "160", "after": "220"},
        {"type": "remove", "item": "Jalebi", "before": None, "after": None}]})
    assert ok.status_code == 204
    bad = client.post("/api/feedback", json={"analysis_id": "abc123", "events": [{"type": "hack", "item": "x"}]})
    assert bad.status_code == 422
