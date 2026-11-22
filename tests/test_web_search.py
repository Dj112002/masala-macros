"""Tests for the trusted-website nutrition finder. No network: fake Tavily client + fake LLM."""

import time

import pytest

from app.llm.client import LLMError
from app.llm.prompts import Prompt
from app.schemas.nutrition import LookupQuery
from app.services.nutrition.web_search import (
    PageNutrition, PageNutritionList, StatedNutrients, WebNutritionFinder, nutrition_excerpt,
)
from tests.fakes import FakeLLM

DOMAINS = {"nutritionix.com": "Nutritionix", "fatsecret.com": "FatSecret"}
QUERY = LookupQuery(name="Masala dosa", usda_query="masala dosa", is_composite_dish=True)

PROMPTS = {
    "web_nutrition": Prompt(name="web_nutrition", version="v1", instructions="Search.",
                            user_template="Requested food: $food_name"),
    "nutrition_extraction": Prompt(name="nutrition_extraction", version="v1", instructions="Extract.",
                                   user_template="Requested food: $food_name\n$pages"),
}


class FakePrompts:
    def get(self, name, version=None):
        return PROMPTS[name]


FATSECRET_URL = "https://foods.fatsecret.com/calories-nutrition/generic/masala-dosa"
NUTRITIONIX_URL = "https://www.nutritionix.com/food/masala-dosa"
NUTRITIONIX_TEXT = ("Menu Login ... Nutrition Facts Masala Dosa Serving Size: 1 dosa (200 g) "
                    "Calories 336 Total Fat 14.4g Total Carbohydrates 50g Protein 7.8g Sodium 600mg")


def page(url=NUTRITIONIX_URL, basis="per_serving", grams=200.0, label="1 dosa", matches=True,
         quote="Serving Size: 1 dosa (200 g) Calories 336", **values):
    nutrients = dict(kcal=336, protein_g=7.8, carbs_g=50, fat_g=14.4, fiber_g=None, sugar_g=None,
                     sat_fat_g=None, sodium_mg=600, calcium_mg=None, iron_mg=None, potassium_mg=None,
                     vitamin_c_mg=None)
    nutrients.update(values)
    return PageNutrition(url=url, food_name_on_page="Masala Dosa", matches_food=matches, basis=basis,
                         serving_label=label, serving_grams=grams, nutrients=StatedNutrients(**nutrients),
                         evidence_quote=quote)


# What the OpenAI web-search call "finds": 172 kcal per 100 g on FatSecret (agrees with 168 from Nutritionix).
OPENAI_PAGE = page(url=FATSECRET_URL, basis="per_100g", grams=None, label=None, kcal=172, protein_g=4.0,
                   carbs_g=25.5, fat_g=7.0, sodium_mg=None, quote="per 100 g - Calories: 172kcal")


class WebFakeLLM(FakeLLM):
    """FakeLLM that also pretends the web-search tool returned `seen` URLs (like the real client does)."""

    def __init__(self, answers, seen=(FATSECRET_URL,), delay_s=None):
        super().__init__(self._answer)
        self.answers, self.seen, self.delay_s = answers, list(seen), delay_s or {}

    def _answer(self, prompt, schema, user_text):
        time.sleep(self.delay_s.get(prompt.name, 0))
        return self.answers[prompt.name]

    def parse(self, prompt, schema, **kwargs):
        parsed, record = super().parse(prompt, schema, **kwargs)
        if kwargs.get("tools"):
            record.web_search_calls, record.web_sources = 1, list(self.seen)
            record.cost_usd += 0.01
        return parsed, record


class FakeTavily:
    def __init__(self, results=None, error=None):
        self.results = results if results is not None else [
            {"url": NUTRITIONIX_URL, "title": "Masala Dosa", "content": "snippet", "raw_content": NUTRITIONIX_TEXT}]
        self.error = error
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return {"query": kwargs["query"], "results": self.results}


def make_finder(llm, tavily=None, **kw):
    return WebNutritionFinder(llm, FakePrompts(), tavily_api_key=None, trusted_domains=DOMAINS,
                              threshold_pct=15, timeout_s=kw.pop("timeout_s", 5),
                              tavily_client=tavily if tavily is not None else FakeTavily(),
                              tavily_price_usd=0.008, **kw)


def answers(openai=(OPENAI_PAGE,), tavily=(page(),)):
    return {"web_nutrition": PageNutritionList(results=list(openai)),
            "nutrition_extraction": PageNutritionList(results=list(tavily))}


def test_both_sources_agree_gives_one_value_high_confidence():
    llm, tavily = WebFakeLLM(answers()), FakeTavily()
    report = make_finder(llm, tavily).find_detailed(QUERY, "t1")
    food = report.result
    assert food.source_type == "web" and food.confidence == "high" and not food.is_range
    assert food.per_100g["kcal"].value == pytest.approx(170)  # mean of 168 (336/200 g) and 172
    assert {s.name for s in food.sources} == {"Nutritionix", "FatSecret"}
    nutritionix = next(s for s in food.sources if s.name == "Nutritionix")
    assert nutritionix.detail == "per 1 dosa (200 g), converted to 100 g"
    # cost: tavily $0.008 + extraction $0.00025 + web search ($0.00025 tokens + $0.01 fee)
    assert report.cost_usd == pytest.approx(0.0185)


def test_openai_call_uses_domain_filtered_web_search_tool():
    llm = WebFakeLLM(answers())
    make_finder(llm).find(QUERY, "t1")
    web_call = next(c for c in llm.calls if c["prompt"].name == "web_nutrition")
    [tool] = web_call["tools"]
    assert tool["type"] == "web_search"
    assert tool["filters"]["allowed_domains"] == ["fatsecret.com", "nutritionix.com"]
    assert web_call["include"] == ["web_search_call.action.sources"]
    assert web_call["user_text"] == "Requested food: Masala dosa"


def test_tavily_search_is_restricted_to_allowlist():
    tavily = FakeTavily()
    make_finder(WebFakeLLM(answers()), tavily).find(QUERY, "t1")
    [call] = tavily.calls
    assert call["include_domains"] == ["fatsecret.com", "nutritionix.com"]
    assert call["query"] == "Masala dosa calories nutrition facts"
    assert call["search_depth"] == "advanced" and call["max_results"] == 3
    assert call["include_raw_content"] == "text"


def test_tavily_snippet_counts_as_page_text_when_raw_content_is_empty():
    # Tavily often returns the nutrition line only in `content` (its most relevant snippet).
    tavily = FakeTavily(results=[{"url": NUTRITIONIX_URL, "content": NUTRITIONIX_TEXT, "raw_content": None}])
    food = make_finder(WebFakeLLM(answers()), tavily, use_openai_search=False).find(QUERY, "t1")
    assert food is not None and food.per_100g["kcal"].value == 168


def test_tavily_pages_off_the_allowlist_never_reach_the_llm():
    tavily = FakeTavily(results=[
        {"url": "https://nutritionix.com.evil.io/dosa", "raw_content": "Calories 1 Protein 1"},
        {"url": NUTRITIONIX_URL, "raw_content": NUTRITIONIX_TEXT},
    ])
    llm = WebFakeLLM(answers())
    make_finder(llm, tavily, use_openai_search=False).find(QUERY, "t1")
    [extraction] = llm.calls
    assert "evil.io" not in extraction["user_text"] and NUTRITIONIX_URL in extraction["user_text"]


def test_single_source_when_openai_cites_an_unseen_url():
    invented = page(url="https://www.fatsecret.com/invented", basis="per_100g", grams=None, label=None,
                    kcal=172, protein_g=4, carbs_g=25.5, fat_g=7, quote="Calories: 172kcal")
    report = make_finder(WebFakeLLM(answers(openai=[invented]))).find_detailed(QUERY, "t1")
    openai_run = next(r for r in report.runs if r.source == "openai")
    assert any("not among the pages" in reason for reason in openai_run.candidates[0].rejected)
    food = report.result
    assert len(food.sources) == 1 and food.confidence == "medium"
    assert food.per_100g["kcal"].value == 168


def test_sources_disagree_gives_range():
    high = page(url=FATSECRET_URL, basis="per_100g", grams=None, label=None, kcal=230, protein_g=5,
                carbs_g=30, fat_g=10, quote="Calories: 230 kcal")
    food = make_finder(WebFakeLLM(answers(openai=[high]))).find(QUERY, "t1")
    kcal = food.per_100g["kcal"]
    assert kcal.is_range and (kcal.min, kcal.max) == (168, 230) and food.confidence == "medium"


def test_tavily_number_not_on_page_is_rejected():
    hallucinated = page(kcal=400, protein_g=9, carbs_g=60, fat_g=14.4)  # 400 isn't in NUTRITIONIX_TEXT
    report = make_finder(WebFakeLLM(answers(openai=[], tavily=[hallucinated]))).find_detailed(QUERY, "t1")
    assert report.result is None
    tavily_run = next(r for r in report.runs if r.source == "tavily")
    assert any("does not appear" in reason for reason in tavily_run.candidates[0].rejected)


def test_per_serving_without_grams_is_dropped():
    no_grams = page(grams=None)
    assert make_finder(WebFakeLLM(answers(openai=[], tavily=[no_grams]))).find(QUERY, "t1") is None


def test_page_about_a_different_food_is_rejected():
    other = page(matches=False)
    assert make_finder(WebFakeLLM(answers(openai=[], tavily=[other]))).find(QUERY, "t1") is None


def test_slow_source_is_abandoned_after_timeout():
    llm = WebFakeLLM(answers(), delay_s={"web_nutrition": 2.0})
    start = time.perf_counter()
    report = make_finder(llm, timeout_s=0.5).find_detailed(QUERY, "t1")
    assert time.perf_counter() - start < 1.5      # did not wait for the slow search
    assert report.timed_out == ["openai"]
    assert report.result is not None and len(report.result.sources) == 1  # Tavily result still used


def test_everything_times_out_gives_none():
    llm = WebFakeLLM(answers(), delay_s={"web_nutrition": 2.0, "nutrition_extraction": 2.0})
    report = make_finder(llm, timeout_s=0.3).find_detailed(QUERY, "t1")
    assert report.result is None and sorted(report.timed_out) == ["openai", "tavily"]


def test_errors_in_one_source_dont_break_the_other():
    tavily = FakeTavily(error=ConnectionError("down"))
    report = make_finder(WebFakeLLM(answers()), tavily).find_detailed(QUERY, "t1")
    assert next(r for r in report.runs if r.source == "tavily").error.startswith("ConnectionError")
    assert report.result.sources[0].name == "FatSecret"


def test_llm_error_is_recorded_not_raised():
    report = make_finder(FakeLLM(LLMError("rate_limited"))).find_detailed(QUERY, "t1")
    assert report.result is None
    assert {r.source: r.error for r in report.runs} == {"openai": "rate_limited", "tavily": "rate_limited"}


def test_disabled_sources():
    llm = WebFakeLLM(answers())
    # no Tavily key and no client -> Tavily off
    finder = WebNutritionFinder(llm, FakePrompts(), tavily_api_key=None, trusted_domains=DOMAINS,
                                threshold_pct=15, timeout_s=5)
    assert finder.use_tavily is False and finder.use_openai_search is True
    # no LLM -> nothing can run, find() quietly returns None
    finder = make_finder(None)
    assert finder.find(QUERY, "t1") is None


def test_nutrition_excerpt_starts_near_the_nutrition_table():
    text = "menu " * 3000 + "Nutrition Facts Calories 336 " + "footer " * 3000
    excerpt = nutrition_excerpt(text, 1000)
    assert len(excerpt) == 1000 and "Calories 336" in excerpt
    assert nutrition_excerpt("short page", 1000) == "short page"


def test_same_entry_copied_on_several_pages_counts_once():
    # FatSecret shows the same "Aloo Sabzi" entry on several search pages: one source, not three.
    copy = page(url="https://foods.fatsecret.com/calories-nutrition/search?q=Aloo+Sabzi", basis="per_100g",
                grams=None, label=None, kcal=172, protein_g=4.0, carbs_g=25.5, fat_g=7.0,
                quote="Per 100 g - Calories: 172kcal")
    tavily = FakeTavily(results=[{"url": copy.url, "content": "Per 100 g - Calories: 172kcal | Protein: 4.00g"}])
    report = make_finder(WebFakeLLM(answers(tavily=[copy])), tavily).find_detailed(QUERY, "t1")
    assert all(c.is_valid for r in report.runs for c in r.candidates)
    assert len(report.result.sources) == 1 and report.result.confidence == "medium"
