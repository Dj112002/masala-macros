"""Tests for the anti-hallucination checks on web nutrition results (Architecture §5.3)."""

import pytest

from app.services.nutrition.validate import (
    WebResult, check_energy, check_grounding, check_plausibility, check_source, check_url_was_seen,
    convert_to_per_100g, matching_domain, number_appears, numbers_in_text, validate_result,
)

ALLOWED = ["fatsecret.com", "nutritionix.com", "usda.gov", "fdc.nal.usda.gov", "gov.uk"]
RICE = {"kcal": 130, "protein_g": 2.7, "carbs_g": 28.2, "fat_g": 0.3}


# --- source check -----------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://fatsecret.com/calories/rice",
    "https://www.fatsecret.com/x",
    "https://foods.fatsecret.com/calories-nutrition/udupi/masala-dosa",
    "http://WWW.NUTRITIONIX.COM/food/rice",
    "https://www.gov.uk/government/publications/composition-of-foods",
    "https://fatsecret.com:443/x",
])
def test_allowed_urls(url):
    assert check_source(url, ALLOWED) == []


@pytest.mark.parametrize("url", [
    "https://fatsecret.com.evil.io/rice",      # look-alike: really a subdomain of evil.io
    "https://notfatsecret.com/rice",           # no dot before the domain
    "https://evil.io/?u=https://fatsecret.com",
    "https://fatsecret.com@evil.io/rice",      # user-info trick: host is evil.io
    "ftp://fatsecret.com/rice",                # not a web page
    "javascript:alert(1)",
    "fatsecret.com/rice",                      # no scheme
    "",
])
def test_rejected_urls(url):
    assert check_source(url, ALLOWED)


def test_longest_matching_domain_wins():
    assert matching_domain("https://fdc.nal.usda.gov/food-details/1", ALLOWED) == "fdc.nal.usda.gov"
    assert matching_domain("https://www.ars.usda.gov/x", ALLOWED) == "usda.gov"


def test_url_was_seen_ignores_trailing_slash_and_fragment():
    seen = ["https://www.fatsecret.com/a/", "https://nutritionix.com/b"]
    assert check_url_was_seen("https://www.fatsecret.com/a#table", seen) == []
    assert check_url_was_seen("https://nutritionix.com/invented", seen)


def test_url_without_query_matches_seen_url_with_tracking_query():
    seen = ["https://foods.fatsecret.com/generic/masala-dosa?frc=True",
            "https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=51595398"]
    assert check_url_was_seen("https://foods.fatsecret.com/generic/masala-dosa", seen) == []
    # a cited URL WITH a query must match exactly (the query picks the food here)
    assert check_url_was_seen("https://foods.fatsecret.com/Diary.aspx?pa=fjrd&rid=999", seen)


# --- grounding --------------------------------------------------------------

def test_numbers_in_text_handles_thousands_and_decimal_commas():
    assert numbers_in_text("Energy 1,050 kcal, fat 2,5 g, protein 3.9g") == [1050, 2.5, 3.9]


def test_number_appears_allows_rounding_only():
    assert number_appears(2.7, "Protein 2.69 g")
    assert number_appears(188, "100 g - 188kcal")
    assert not number_appears(188, "Calories 198")


def test_grounding_passes_when_numbers_are_on_the_page():
    page = "Nutrition Facts. Serving size 1 cup (158 g). Calories 205. Protein 4.3g. Carbs 44.5g"
    assert check_grounding({"kcal": 205, "protein_g": 4.3, "carbs_g": 99}, page) == []  # only kcal+protein checked


def test_grounding_fails_for_invented_numbers():
    reasons = check_grounding({"kcal": 250, "protein_g": 4.3}, "Calories 205. Protein 4.3g")
    assert len(reasons) == 1 and "kcal=250" in reasons[0]


# --- basis conversion -------------------------------------------------------

def test_per_serving_converted_to_per_100g():
    values, reasons = convert_to_per_100g({"kcal": 205, "protein_g": 4.3}, "per_serving", 158)
    assert reasons == []
    assert values["kcal"] == pytest.approx(129.747, abs=0.001)
    assert values["protein_g"] == pytest.approx(2.722, abs=0.001)


def test_per_100g_unchanged():
    values, reasons = convert_to_per_100g(RICE, "per_100g", None)
    assert values == RICE and reasons == []


@pytest.mark.parametrize("grams", [None, 0, 0.5, 5000])
def test_per_serving_without_usable_weight_is_dropped(grams):
    values, reasons = convert_to_per_100g({"kcal": 205}, "per_serving", grams)
    assert values is None and reasons


# --- energy consistency ------------------------------------------------------

def test_energy_consistent():
    assert check_energy(RICE) == []          # 126 vs 130


def test_energy_inconsistent():
    assert check_energy({**RICE, "kcal": 500})


def test_energy_low_kcal_food_uses_absolute_tolerance():
    # cucumber-like: macros give 12 kcal vs 16 stated -> 25% off, but only 4 kcal: fine
    assert check_energy({"kcal": 16, "protein_g": 0.7, "carbs_g": 2.0, "fat_g": 0.1}) == []
    # but 5 kcal stated vs 60 from macros is wrong even for a small food
    assert check_energy({"kcal": 5, "protein_g": 5, "carbs_g": 10, "fat_g": 0})


def test_energy_at_20_percent_boundary():
    # macros give exactly 100 kcal
    base = {"protein_g": 10, "carbs_g": 10, "fat_g": 20 / 9}
    assert check_energy({**base, "kcal": 125}) == []   # 25 kcal off, tolerance 25
    assert check_energy({**base, "kcal": 130})         # 30 kcal off, tolerance 26


# --- plausibility -------------------------------------------------------------

def test_plausible_food_passes():
    assert check_plausibility({**RICE, "fiber_g": 0.4, "sodium_mg": 1}) == []


@pytest.mark.parametrize("values,fragment", [
    ({**RICE, "kcal": 950}, "physical maximum"),
    ({**RICE, "protein_g": -1}, "negative"),
    ({"kcal": 400, "protein_g": 40, "carbs_g": 50, "fat_g": 20}, "more than 100 g"),
    ({"kcal": 130, "protein_g": 2.7, "carbs_g": 28.2}, "missing required"),
    ({**RICE, "sugar_g": 40}, "sugar"),
    ({**RICE, "sat_fat_g": 5}, "saturated fat"),
    ({**RICE, "sodium_mg": 50_000}, "sodium"),
    ({**RICE, "vitamin_d_ug": 1}, "unknown nutrient"),
])
def test_implausible_values_rejected(values, fragment):
    reasons = check_plausibility(values)
    assert any(fragment in r for r in reasons), reasons


def test_pure_fat_is_plausible():
    assert check_plausibility({"kcal": 884, "protein_g": 0, "carbs_g": 0, "fat_g": 100}) == []


def test_zero_calorie_food_is_plausible():
    assert check_plausibility({"kcal": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0}) == []
    assert check_energy({"kcal": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0}) == []


# --- all checks together ---------------------------------------------------------

def tavily_result(**kw):
    data = dict(source="tavily", url="https://www.nutritionix.com/food/white-rice", basis="per_serving",
                serving_g=158, serving_label="1 cup",
                stated={"kcal": 205, "protein_g": 4.3, "carbs_g": 44.5, "fat_g": 0.4},
                page_text="Serving 1 cup (158 g) Calories 205 Total Fat 0.4g Carbohydrates 44.5g Protein 4.3g")
    data.update(kw)
    return WebResult(**data)


def test_valid_tavily_result_gets_per_100g_and_detail():
    r = validate_result(tavily_result(), ALLOWED)
    assert r.is_valid, r.rejected
    assert r.per_100g["kcal"] == pytest.approx(129.75, abs=0.01)
    assert r.basis_detail() == "per 1 cup (158 g), converted to 100 g"


def test_tavily_result_with_number_not_on_page_rejected():
    r = validate_result(tavily_result(stated={"kcal": 300, "protein_g": 4.3, "carbs_g": 70, "fat_g": 0.4}), ALLOWED)
    assert not r.is_valid and any("does not appear" in x for x in r.rejected)


def test_untrusted_domain_rejected_even_if_numbers_fine():
    r = validate_result(tavily_result(url="https://nutritionix.com.evil.io/rice"), ALLOWED)
    assert not r.is_valid and any("allowlist" in x for x in r.rejected)


def test_openai_result_needs_seen_url_and_quote_with_kcal():
    base = dict(source="openai", url="https://foods.fatsecret.com/masala-dosa", basis="per_100g",
                stated={"kcal": 188, "protein_g": 3.9, "carbs_g": 27, "fat_g": 7}, quote="100 g - 188kcal",
                page_text=None)
    ok = validate_result(WebResult(**base), ALLOWED, seen_urls=["https://foods.fatsecret.com/masala-dosa"])
    assert ok.is_valid, ok.rejected
    unseen = validate_result(WebResult(**base), ALLOWED, seen_urls=["https://foods.fatsecret.com/other"])
    assert any("not among the pages" in x for x in unseen.rejected)
    bad_quote = validate_result(WebResult(**{**base, "quote": "Masala dosa nutrition"}), ALLOWED,
                                seen_urls=[base["url"]])
    assert any("quoted evidence" in x for x in bad_quote.rejected)


def test_missing_serving_weight_rejects_result():
    r = validate_result(tavily_result(serving_g=None), ALLOWED)
    assert not r.is_valid and r.per_100g is None
