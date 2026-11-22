"""Run the REAL nutrition lookup chain (food table -> USDA -> LLM matcher) on a few foods.

Usage (from nutrition_guide/):
    .venv/bin/python scripts/try_lookup.py              # fresh temporary database: every food goes to USDA
    .venv/bin/python scripts/try_lookup.py --twice      # run again afterwards to see the cache hits
    .venv/bin/python scripts/try_lookup.py --db instance/nutrition_guide.db   # use (and fill) the real table

USDA calls are free (key: USDA_API_KEY in .env). Each USDA match costs one small LLM call
(~$0.0002, logged to instance/llm_calls.jsonl). The web finder and AI estimate are not wired in
here, so foods USDA can't match (e.g. composite dishes like biryani) show "no result".
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings, load_domain_config  # noqa: E402
from app.db import init_db  # noqa: E402
from app.llm.client import CallLog, OpenAILLMClient  # noqa: E402
from app.llm.prompts import PromptRegistry  # noqa: E402
from app.schemas.nutrition import LookupQuery  # noqa: E402
from app.services.nutrition.food_table import FoodTable  # noqa: E402
from app.services.nutrition.lookup import NutritionLookup  # noqa: E402
from app.services.nutrition.matcher import UsdaMatcher  # noqa: E402
from app.services.nutrition.usda_client import UsdaClient  # noqa: E402

# (name, usda_query, is_composite_dish, cooking_method), like the vision step would produce them.
FOODS = [
    ("Plain rice", "rice, white, cooked", False, "boiled"),
    ("Dal (yellow lentils)", "lentils, cooked", False, "boiled"),
    ("Cucumber slices", "cucumber, raw", False, None),
    ("Potato curry (aloo sabzi)", "potato curry", None, None),
    ("Chicken biryani", "chicken biryani", True, None),
    ("Chana (chickpeas)", "chickpeas, cooked", False, "boiled"),
]


class RecordingMatcher(UsdaMatcher):
    """The normal matcher, but it remembers each decision so we can print the reason."""

    decisions: dict[str, object] = {}

    def pick(self, query, candidates, trace_id):
        result = super().pick(query, candidates, trace_id)
        chosen = next((c.description for c in candidates if c.fdc_id == result.fdc_id), None)
        self.decisions[query.name] = (result, chosen, len(candidates))
        return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None, help="SQLite file (default: a fresh temporary one)")
    ap.add_argument("--twice", action="store_true", help="run a second time to show cache hits")
    args = ap.parse_args()

    settings = Settings()
    if settings.usda_api_key is None or settings.openai_api_key is None:
        sys.exit("USDA_API_KEY and OPENAI_API_KEY must be set in .env")
    domain = load_domain_config(settings.config_dir)
    prompts = PromptRegistry(settings.prompts_dir, settings.config_dir / "prompts.yaml")
    llm = OpenAILLMClient(api_key=settings.openai_api_key.get_secret_value(), model=settings.openai_model,
                          timeout_s=settings.timeout_llm_s, price=domain.pricing.models.get(settings.openai_model),
                          call_log=CallLog(settings.instance_dir / "llm_calls.jsonl"))
    db_path = args.db or str(Path(tempfile.mkdtemp()) / "try_lookup.db")
    lookup = NutritionLookup(
        FoodTable(init_db(f"sqlite:///{db_path}")),
        usda=UsdaClient(settings.usda_api_key.get_secret_value(), settings.usda_api_base, settings.timeout_usda_s),
        matcher=RecordingMatcher(llm, prompts.get("usda_match")),
        max_workers=settings.max_parallel_lookups,
    )
    queries = [LookupQuery(name=n, usda_query=q, is_composite_dish=c, cooking_method=m) for n, q, c, m in FOODS]

    for round_no in range(2 if args.twice else 1):
        trace_id = uuid.uuid4().hex
        RecordingMatcher.decisions.clear()

        def timed(query):
            start = time.perf_counter()
            result = lookup.lookup(query, trace_id)
            return result, time.perf_counter() - start

        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=settings.max_parallel_lookups) as pool:  # same as lookup_many, plus timing
            outcomes = list(pool.map(timed, queries))
        print(f"\n=== round {round_no + 1}: {len(queries)} foods in parallel, {time.perf_counter() - start:.1f} s total ===")
        for query, (food, seconds) in zip(queries, outcomes):
            print(f"\n{query.name}  [query: {query.usda_query!r}, composite={query.is_composite_dish}]  {seconds:.1f} s")
            if food is None:
                print("   -> no result")
            else:
                n = food.per_100g
                print(f"   -> {food.canonical_name}  ({food.sources[0].detail if food.sources else ''})"
                      f"  source={food.source_type} cache={food.from_cache} confidence={food.confidence}")
                sodium = f", sodium {n['sodium_mg'].value:g} mg" if "sodium_mg" in n else ""
                print(f"      per 100 g: {n['kcal'].value:g} kcal, P {n['protein_g'].value:g} g, "
                      f"C {n['carbs_g'].value:g} g, F {n['fat_g'].value:g} g{sodium}")
            decision = RecordingMatcher.decisions.get(query.name)
            if decision:
                result, chosen, count = decision
                via = "LLM" if result.call else "exact-name shortcut"
                cost = f", {result.call.latency_ms} ms, ${result.call.cost_usd}" if result.call else ""
                print(f"      matcher ({via}{cost}) over {count} candidates: {result.reason}")


if __name__ == "__main__":
    main()
