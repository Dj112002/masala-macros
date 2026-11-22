"""Tests for merging web results: agree -> one value, disagree -> range (Architecture §5.2)."""

import pytest

from app.config import BASE_DIR, load_domain_config
from app.services.nutrition.reconcile import domain_names, reconcile, source_name, values_agree
from app.services.nutrition.validate import WebResult

NAMES = {"nutritionix.com": "Nutritionix", "fatsecret.com": "FatSecret"}


def result(url, per_100g, basis="per_100g", serving_g=None, label=None, rejected=None):
    return WebResult(source="tavily", url=url, basis=basis, stated=per_100g, serving_g=serving_g,
                     serving_label=label, per_100g=per_100g, rejected=rejected or [])


A = result("https://www.nutritionix.com/food/masala-dosa",
           {"kcal": 168, "protein_g": 3.9, "carbs_g": 25.0, "fat_g": 7.2, "fiber_g": 1.5},
           basis="per_serving", serving_g=200, label="1 dosa")
B = result("https://foods.fatsecret.com/masala-dosa",
           {"kcal": 175, "protein_g": 4.1, "carbs_g": 24.0, "fat_g": 9.1, "sodium_mg": 300})


def test_two_sources_agree_and_disagree_per_nutrient():
    food = reconcile("Masala dosa", [A, B], threshold_pct=15, source_names=NAMES)
    assert food.source_type == "web" and food.canonical_name == "Masala dosa"
    assert not food.per_100g["kcal"].is_range and food.per_100g["kcal"].value == pytest.approx(171.5)
    fat = food.per_100g["fat_g"]
    assert fat.is_range and (fat.min, fat.max, fat.value) == (7.2, 9.1, 8.15)
    assert food.confidence == "medium"  # fat (a basic nutrient) disagrees
    # nutrients present in only one source are still included, as exact values
    assert food.per_100g["fiber_g"].value == 1.5 and food.per_100g["sodium_mg"].value == 300
    assert [s.name for s in food.sources] == ["Nutritionix", "FatSecret"]
    assert food.sources[0].detail == "per 1 dosa (200 g), converted to 100 g"
    assert food.sources[1].detail == "per 100 g"


def test_two_agreeing_sources_give_high_confidence():
    b = result(B.url, {"kcal": 175, "protein_g": 4.1, "carbs_g": 24.0, "fat_g": 7.6})
    food = reconcile("Masala dosa", [A, b], 15, NAMES)
    assert food.confidence == "high" and not food.is_range


def test_single_source_is_exact_medium_and_labelled():
    food = reconcile("Masala dosa", [B], 15, NAMES)
    assert food.confidence == "medium" and not food.is_range
    assert food.per_100g["kcal"].value == 175
    assert "single source" in food.sources[0].detail


def test_invalid_results_are_ignored():
    bad = result("https://www.nutritionix.com/x", {"kcal": 900, "protein_g": 0, "carbs_g": 0, "fat_g": 100},
                 rejected=["energy mismatch"])
    food = reconcile("Masala dosa", [bad, B], 15, NAMES)
    assert len(food.sources) == 1 and food.per_100g["kcal"].value == 175


def test_no_valid_results_gives_none():
    assert reconcile("x", [], 15) is None
    unconverted = WebResult(source="tavily", url="https://fatsecret.com/x", basis="per_serving",
                            stated={"kcal": 1}, per_100g=None)
    assert reconcile("x", [unconverted], 15) is None


def test_missing_required_nutrient_gives_none():
    partial = result("https://fatsecret.com/x", {"kcal": 100, "protein_g": 1, "carbs_g": 20})
    assert reconcile("x", [partial], 15) is None


def test_small_absolute_differences_count_as_agreement():
    assert values_agree([0.2, 0.3], "fat_g", 15)       # 50% apart but only 0.1 g
    assert not values_agree([2.0, 3.0], "fat_g", 15)
    assert values_agree([168, 175], "kcal", 15)
    assert not values_agree([100, 130], "kcal", 15)


def test_three_sources_range_spans_min_to_max():
    c = result("https://www.fatsecret.com/other",
               {"kcal": 230, "protein_g": 4.0, "carbs_g": 30, "fat_g": 11})
    food = reconcile("x", [A, B, c], 15, NAMES)
    assert (food.per_100g["kcal"].min, food.per_100g["kcal"].max) == (168, 230)


def test_source_names_from_trusted_sources_yaml():
    names = domain_names(load_domain_config(BASE_DIR / "config").trusted_sources)
    assert source_name("https://foods.fatsecret.com/x", names) == "FatSecret"
    assert source_name("https://fdc.nal.usda.gov/food-details/1", names) == "USDA FoodData Central"
    assert source_name("https://example.org/x", names) == "example.org"
