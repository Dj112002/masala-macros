"""Lookup chain: food table -> USDA (+ matcher) -> web finder -> estimator. No network, fake LLM."""

import threading
import time

import pytest

from app.config import BASE_DIR
from app.db import init_db
from app.llm.client import LLMError
from app.llm.prompts import PromptRegistry
from app.schemas.nutrition import FoodNutrition, LookupQuery, NutrientValue
from app.services.nutrition.food_table import FoodTable
from app.services.nutrition.lookup import NutritionLookup, cache_keys
from app.services.nutrition.matcher import UsdaMatcher, UsdaMatchOutput
from app.services.nutrition.usda_client import UsdaCandidate, UsdaError
from tests.fakes import FakeLLM, item

PROMPT = PromptRegistry(BASE_DIR / "prompts", BASE_DIR / "config" / "prompts.yaml").get("usda_match")

RICE = UsdaCandidate(fdc_id=168878, description="Rice, white, long-grain, regular, enriched, cooked",
                     data_type="SR Legacy", per_100g={"kcal": 130, "protein_g": 2.69, "carbs_g": 28.2, "fat_g": 0.28})
GLUTINOUS = UsdaCandidate(fdc_id=169711, description="Rice, white, glutinous, unenriched, cooked",
                          data_type="SR Legacy", per_100g={"kcal": 97, "protein_g": 2.02, "carbs_g": 21.1, "fat_g": 0.19})


def food(source_type, kcal=100.0, name="Food") -> FoodNutrition:
    per = {k: NutrientValue.exact(v) for k, v in {"kcal": kcal, "protein_g": 5, "carbs_g": 10, "fat_g": 3}.items()}
    return FoodNutrition(canonical_name=name, per_100g=per, source_type=source_type,
                         confidence="low" if source_type == "llm_estimate" else "medium")


class FakeUsda:
    def __init__(self, result):
        self.result = result
        self.queries: list[str] = []

    def search(self, query, page_size=10):
        self.queries.append(query)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class Step:
    """A fake web finder / estimator that records calls and returns (or raises) `result`."""

    def __init__(self, result):
        self.result = result
        self.calls: list[LookupQuery] = []

    def __call__(self, query, trace_id):
        self.calls.append(query)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def match(fdc_id, confidence="high"):
    return FakeLLM(UsdaMatchOutput(fdc_id=fdc_id, confidence=confidence, reason="test"))


@pytest.fixture
def table(tmp_path):
    return FoodTable(init_db(f"sqlite:///{tmp_path / 'test.db'}"))


RICE_Q = LookupQuery(name="Plain rice", usda_query="rice, white, cooked", is_composite_dish=False)
BIRYANI_Q = LookupQuery(name="Chicken biryani", usda_query="chicken biryani", is_composite_dish=True)


def test_usda_path_saves_under_both_keys_then_hits_cache(table):
    usda, llm = FakeUsda([GLUTINOUS, RICE]), match(168878)
    lookup = NutritionLookup(table, usda, UsdaMatcher(llm, PROMPT), web_finder=Step(None))
    first = lookup.lookup(RICE_Q, "t")
    assert first.fdc_id == 168878 and first.source_type == "usda" and first.from_cache is False
    assert usda.queries == ["rice, white, cooked"]

    second = lookup.lookup(RICE_Q, "t")
    assert second.from_cache is True and second.fdc_id == 168878
    assert len(usda.queries) == 1 and len(llm.calls) == 1  # no second USDA search or LLM call
    # Saved under the display name too:
    assert table.get("plain rice").fdc_id == 168878


def test_food_table_is_checked_first(table):
    table.put(["Plain rice"], food("web", 111))
    usda = FakeUsda(AssertionError("must not search"))
    result = NutritionLookup(table, usda, None).lookup(RICE_Q, "t")
    assert result.from_cache is True and result.per_100g["kcal"].value == 111
    assert usda.queries == []


def test_matcher_saying_no_match_falls_through_to_web(table):
    web = Step(food("web", 150, "Web rice"))
    result = NutritionLookup(table, FakeUsda([GLUTINOUS]), UsdaMatcher(match(None), PROMPT), web_finder=web).lookup(RICE_Q, "t")
    assert result.source_type == "web" and len(web.calls) == 1
    assert table.get("rice white cooked").canonical_name == "Web rice"  # web results are cached too


def test_matcher_choosing_unknown_id_falls_through(table):
    web = Step(food("web"))
    result = NutritionLookup(table, FakeUsda([RICE]), UsdaMatcher(match(1), PROMPT), web_finder=web).lookup(RICE_Q, "t")
    assert result.source_type == "web"


def test_exceptions_fall_through_the_whole_chain(table):
    estimate = Step(food("llm_estimate", 222))
    lookup = NutritionLookup(table, FakeUsda(UsdaError("timeout")), UsdaMatcher(match(1), PROMPT),
                             web_finder=Step(RuntimeError("boom")), estimator=estimate)
    result = lookup.lookup(RICE_Q, "t")
    assert result.source_type == "llm_estimate" and result.per_100g["kcal"].value == 222
    # The estimate is NOT cached: the next lookup tries the real sources again.
    assert table.get("rice white cooked") is None and table.get("plain rice") is None
    lookup.lookup(RICE_Q, "t")
    assert len(estimate.calls) == 2


def test_llm_error_in_matcher_falls_through(table):
    web = Step(food("web"))
    lookup = NutritionLookup(table, FakeUsda([RICE]), UsdaMatcher(FakeLLM(LLMError("rate_limited")), PROMPT),
                             web_finder=web)
    assert lookup.lookup(RICE_Q, "t").source_type == "web"


def test_broken_food_table_falls_through(table):
    class BrokenTable(FoodTable):
        def get(self, key):
            raise RuntimeError("db down")

        def put(self, keys, food):
            raise RuntimeError("db down")

    lookup = NutritionLookup(BrokenTable(None), FakeUsda([RICE]), UsdaMatcher(match(168878), PROMPT))
    assert lookup.lookup(RICE_Q, "t").fdc_id == 168878  # still answered; saving failed quietly


def test_everything_fails_returns_none(table):
    lookup = NutritionLookup(table, FakeUsda(UsdaError("network")), None,
                             web_finder=Step(None), estimator=Step(ValueError("bad")))
    assert lookup.lookup(RICE_Q, "t") is None
    assert NutritionLookup(table, None, None).lookup(RICE_Q, "t") is None


def test_composite_dish_skips_usda_and_caches_by_name_only(table):
    usda = FakeUsda(AssertionError("must not search"))
    web = Step(food("web", 180, "Chicken biryani"))
    dal = LookupQuery(name="Dal tadka", usda_query="lentils, cooked", is_composite_dish=True)
    lookup = NutritionLookup(table, usda, UsdaMatcher(match(1), PROMPT), web_finder=web)
    assert lookup.lookup(BIRYANI_Q, "t").source_type == "web"
    lookup.lookup(dal, "t")
    assert usda.queries == []
    assert table.get("dal tadka") is not None
    assert table.get("lentils cooked") is None  # dal tadka values must not be served as plain lentils


def test_composite_dish_ignores_cached_usda_query(table):
    table.put(["lentils cooked"], food("usda", 116, "Lentils, boiled, without salt"))
    web = Step(food("web", 140, "Dal tadka"))
    dal = LookupQuery(name="Dal tadka", usda_query="lentils, cooked", is_composite_dish=True)
    assert NutritionLookup(table, None, None, web_finder=web).lookup(dal, "t").canonical_name == "Dal tadka"


def test_cache_keys():
    assert cache_keys(RICE_Q) == ["rice, white, cooked", "Plain rice"]
    assert cache_keys(BIRYANI_Q) == ["Chicken biryani", f"dish: {BIRYANI_Q.usda_query}"]


def test_dish_found_again_despite_different_wording():
    """Live finding (2026-11-22): the vision AI called the same dal "Dal (lentil stew)" and then
    "Dal (seasoned lentil stew)". Both must hit the same saved entry, without touching plain lentils."""
    first = LookupQuery(name="Dal (lentil stew)", usda_query="lentil curry, cooked", is_composite_dish=True)
    second = LookupQuery(name="Dal (seasoned lentil stew)", usda_query="lentil curry, cooked", is_composite_dish=True)
    plain = LookupQuery(name="Lentils", usda_query="lentils, cooked", is_composite_dish=False)
    assert set(cache_keys(first)) & set(cache_keys(second)) == {"Dal", "dish: lentil curry, cooked"}
    assert not set(cache_keys(first)) & set(cache_keys(plain))


def test_unknown_composite_tries_usda(table):
    usda = FakeUsda([RICE])
    lookup = NutritionLookup(table, usda, UsdaMatcher(match(168878), PROMPT))
    result = lookup.lookup_by_name("  basmati   rice ", trace_id="t")
    assert result.fdc_id == 168878
    assert usda.queries == ["basmati rice"]  # tidied name used as the USDA query


def test_lookup_by_name_with_usda_query_and_composite(table):
    usda, web = FakeUsda([RICE]), Step(food("web", name="Paneer tikka"))
    lookup = NutritionLookup(table, usda, UsdaMatcher(match(168878), PROMPT), web_finder=web)
    assert lookup.lookup_by_name("Paneer tikka", usda_query="paneer", is_composite_dish=True, trace_id="t").source_type == "web"
    assert usda.queries == []
    # The web search gets the standard name (here: what the user typed)
    assert web.calls[0] == LookupQuery(name="Paneer tikka", usda_query="paneer", is_composite_dish=True,
                                       dish_key="paneer tikka")


def test_without_matcher_only_exact_names_are_accepted(table):
    exact = UsdaCandidate(fdc_id=5, description="Rice, white, cooked", data_type="Survey (FNDDS)",
                          per_100g=RICE.per_100g)
    assert NutritionLookup(table, FakeUsda([GLUTINOUS, exact]), None).lookup(RICE_Q, "t").fdc_id == 5
    other_q = LookupQuery(name="Rice", usda_query="rice cooked", is_composite_dish=False)
    assert NutritionLookup(table, FakeUsda([GLUTINOUS]), None).lookup(other_q, "t") is None


def test_matcher_confidence_is_passed_on(table):
    lookup = NutritionLookup(table, FakeUsda([RICE]), UsdaMatcher(match(168878, "medium"), PROMPT))
    assert lookup.lookup(RICE_Q, "t").confidence == "medium"


def test_query_from_item():
    q = NutritionLookup.query_from_item(item("Dal tadka", usda_query="lentils, cooked", is_composite_dish=True,
                                             cooking_method="tempered"))
    assert q == LookupQuery(name="Dal tadka", usda_query="lentils, cooked", is_composite_dish=True,
                            cooking_method="tempered", dish_key="dal tadka")


def test_lookup_many_runs_in_parallel_and_keeps_order(table):
    threads = set()

    def slow_web(query, trace_id):
        threads.add(threading.get_ident())
        i = int(query.name.split()[1])
        time.sleep(0.05 * (5 - i))  # the first query finishes LAST
        return food("web", 100 + i, query.name)

    queries = [LookupQuery(name=f"food {i}", usda_query=f"food {i}", is_composite_dish=True) for i in range(5)]
    lookup = NutritionLookup(table, None, None, web_finder=slow_web, max_workers=5)
    start = time.perf_counter()
    results = lookup.lookup_many(queries, "t")
    elapsed = time.perf_counter() - start
    assert [r.canonical_name for r in results] == [f"food {i}" for i in range(5)]
    assert len(threads) > 1
    assert elapsed < 0.4  # sequential would take 0.05 * (5+4+3+2+1) = 0.75 s


def test_lookup_many_keeps_none_in_place(table):
    web = lambda q, t: None if q.name == "unknown" else food("web", name=q.name)  # noqa: E731
    queries = [LookupQuery(name=n, usda_query=n, is_composite_dish=True) for n in ("a", "unknown", "b")]
    results = NutritionLookup(table, None, None, web_finder=web).lookup_many(queries, "t")
    assert [r and r.canonical_name for r in results] == ["a", None, "b"]
    assert NutritionLookup(table, None, None).lookup_many([], "t") == []



# ---- Remembering failed searches (24 h) -------------------------------------------

def test_failed_web_search_is_not_repeated(table):
    """Live finding (2026-11-22): the pizza's web search failed ($0.037) and was paid again on the next photo."""
    web, estimate = Step(None), Step(food("llm_estimate", name="Veg pizza"))
    lookup = NutritionLookup(table, None, None, web_finder=web, estimator=estimate)
    pizza = LookupQuery(name="Vegetable pizza", usda_query="vegetable pizza", is_composite_dish=True, dish_key="veg pizza")
    assert lookup.lookup(pizza, "t1").source_type == "llm_estimate"
    assert lookup.lookup(pizza.model_copy(update={"name": "Paneer veg pizza"}), "t2").source_type == "llm_estimate"
    assert len(web.calls) == 1          # second photo: web skipped (same dish key), straight to the estimate
    assert len(estimate.calls) == 2


def test_web_outage_is_not_remembered_as_a_miss(table):
    from app.services.nutrition.web_search import WebSearchUnavailable
    web = Step(WebSearchUnavailable("timeout"))
    lookup = NutritionLookup(table, None, None, web_finder=web)
    biryani = LookupQuery(name="Chicken biryani", usda_query="chicken biryani", is_composite_dish=True, dish_key="chicken biryani")
    lookup.lookup(biryani, "t1")
    lookup.lookup(biryani, "t2")
    assert len(web.calls) == 2          # a timeout is temporary: try again next time


def test_dish_key_finds_saved_dish_despite_new_wording(table):
    web = Step(food("web", name="Dal tadka"))
    lookup = NutritionLookup(table, None, None, web_finder=web)
    first = LookupQuery(name="Dal (lentil stew)", usda_query="lentil curry", is_composite_dish=True, dish_key="dal tadka")
    second = LookupQuery(name="Tempered yellow lentils", usda_query="dal", is_composite_dish=True, dish_key="dal tadka")
    lookup.lookup(first, "t1")
    assert lookup.lookup(second, "t2").from_cache is True
    assert len(web.calls) == 1
    assert web.calls[0].name == "Dal tadka"   # the web search used the standard name
