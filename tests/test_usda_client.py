"""USDA client: request format, nutrient mapping, error handling. No network: a fake transport
answers with canned USDA responses saved from the live API (tests/data/usda_search_*.json)."""

import json
from pathlib import Path

import httpx2
import pytest

from app.services.nutrition.usda_client import (
    UsdaClient, UsdaError, fdc_url, parse_food, to_food_nutrition,
)

DATA = Path(__file__).parent / "data"
FAKE_KEY = "test-key-123"


def fixture(name: str) -> dict:
    return json.loads((DATA / f"usda_search_{name}.json").read_text())


def make_client(handler) -> UsdaClient:
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return UsdaClient(FAKE_KEY, "https://api.example/fdc/v1/", timeout_s=3, http_client=http)


def canned(body: dict, seen: list | None = None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx2.Response(200, json=body)
    return handler


def nutrient(nid, value, unit="G"):
    return {"nutrientId": nid, "unitName": unit, "value": value}


def food(*nutrients, fdc_id=1, description="Test food", data_type="SR Legacy"):
    return {"fdcId": fdc_id, "description": description, "dataType": data_type, "foodNutrients": list(nutrients)}


MACROS = [nutrient(1003, 10), nutrient(1005, 20), nutrient(1004, 5)]


def test_search_request_format():
    seen = []
    make_client(canned(fixture("rice"), seen)).search("rice white cooked", page_size=25)
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.example/fdc/v1/foods/search"
    assert request.headers["X-Api-Key"] == FAKE_KEY
    assert FAKE_KEY not in str(request.url)  # key never in the URL (URLs end up in logs)
    body = json.loads(request.content)
    assert body == {"query": "rice white cooked", "pageSize": 25,
                    "dataType": ["Foundation", "SR Legacy", "Survey (FNDDS)"]}  # no Branded


def test_search_parses_real_response():
    candidates = make_client(canned(fixture("rice"))).search("rice white cooked")
    assert len(candidates) == 10
    glutinous = next(c for c in candidates if c.fdc_id == 169711)
    assert glutinous.description == "Rice, white, glutinous, unenriched, cooked"
    assert glutinous.data_type == "SR Legacy"
    assert glutinous.per_100g["kcal"] == 97
    assert glutinous.per_100g["sodium_mg"] == 5
    assert set(glutinous.per_100g) >= {"kcal", "protein_g", "carbs_g", "fat_g", "fiber_g", "potassium_mg"}


def test_foundation_food_uses_atwater_energy():
    # Foundation foods have no nutrient 1008; "Cucumber, with peel, raw" reports 2047 = 15.9 kcal.
    candidates = make_client(canned(fixture("cucumber"))).search("cucumber with peel raw")
    foundation = next(c for c in candidates if c.data_type == "Foundation")
    assert foundation.fdc_id == 2346406
    assert foundation.per_100g["kcal"] == 15.9


def test_energy_fallback_order():
    only_2048 = parse_food(food(*MACROS, nutrient(2048, 170, "KCAL")))
    assert only_2048.per_100g["kcal"] == 170
    both = parse_food(food(*MACROS, nutrient(2048, 170, "KCAL"), nutrient(1008, 160, "KCAL")))
    assert both.per_100g["kcal"] == 160  # 1008 wins


def test_energy_computed_from_macros_when_missing():
    c = parse_food(food(*MACROS))
    assert c.per_100g["kcal"] == 4 * 10 + 4 * 20 + 9 * 5  # 165


def test_energy_in_kj_is_converted():
    c = parse_food(food(*MACROS, nutrient(1008, 418.4, "kJ")))
    assert c.per_100g["kcal"] == pytest.approx(100)


def test_unit_conversion_and_sugar_fallback():
    c = parse_food(food(*MACROS, nutrient(1093, 2500, "UG"), nutrient(1063, 3.5), nutrient(1162, 0.01, "G")))
    assert c.per_100g["sodium_mg"] == 2.5       # 2500 µg = 2.5 mg
    assert c.per_100g["vitamin_c_mg"] == 10     # 0.01 g = 10 mg
    assert c.per_100g["sugar_g"] == 3.5         # 1063 used when 2000 is missing


def test_incomplete_candidates_are_skipped():
    no_fat = food(nutrient(1003, 10), nutrient(1005, 20), nutrient(1008, 120, "KCAL"), fdc_id=1)
    negative = food(nutrient(1003, 10), nutrient(1005, 20), nutrient(1004, -1), fdc_id=2)
    ok = food(*MACROS, fdc_id=3)
    candidates = make_client(canned({"foods": [no_fat, negative, ok, {"description": "no id"}]})).search("x")
    assert [c.fdc_id for c in candidates] == [3]


def test_unknown_units_and_missing_values_are_ignored():
    c = parse_food(food(*MACROS, nutrient(1087, 50, "IU"), {"nutrientId": 1089, "unitName": "MG"}))
    assert "calcium_mg" not in c.per_100g and "iron_mg" not in c.per_100g


@pytest.mark.parametrize("handler, kind", [
    (lambda r: httpx2.Response(500, text="oops"), "http_error"),
    (lambda r: httpx2.Response(429, text="slow down"), "http_error"),
    (lambda r: httpx2.Response(200, text="<html>not json"), "bad_response"),
])
def test_http_errors(handler, kind):
    with pytest.raises(UsdaError) as info:
        make_client(handler).search("rice")
    assert info.value.kind == kind
    assert FAKE_KEY not in str(info.value)


@pytest.mark.parametrize("exc, kind", [
    (httpx2.ReadTimeout("timed out"), "timeout"),
    (httpx2.ConnectError("no route"), "network"),
])
def test_network_errors(exc, kind):
    def handler(request):
        raise exc
    with pytest.raises(UsdaError) as info:
        make_client(handler).search("rice")
    assert info.value.kind == kind


def test_to_food_nutrition():
    candidate = make_client(canned(fixture("lentils"))).search("lentils cooked")[2]
    assert candidate.fdc_id == 172421  # "..., boiled, without salt"
    f = to_food_nutrition(candidate, confidence="medium")
    assert f.source_type == "usda"
    assert f.fdc_id == 172421
    assert f.confidence == "medium"
    assert f.from_cache is False
    assert f.canonical_name == "Lentils, mature seeds, cooked, boiled, without salt"
    assert f.per_100g["kcal"].value == f.per_100g["kcal"].min == f.per_100g["kcal"].max == 116
    assert f.per_100g["sodium_mg"].value == 2
    src = f.sources[0]
    assert src.name == "USDA FoodData Central"
    assert src.url == fdc_url(172421) == "https://fdc.nal.usda.gov/food-details/172421/nutrients"
    assert src.detail == "SR Legacy #172421"
