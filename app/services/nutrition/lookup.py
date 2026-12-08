"""The nutrition lookup chain: find per-100 g nutrition for each food (Architecture §5.1).

For every food we try these steps in order and stop at the first one that gives an answer:

    A. local food table   our own cache (instant)                      food_table.py
    B. USDA               search + LLM picks the right entry (~1-3 s)   usda_client.py + matcher.py
                          (skipped for mixed dishes like biryani: USDA rarely has them right)
    C. web finder         trusted nutrition websites (milestone 6)      passed in as a function
    D. estimator          last-resort AI estimate, labelled as such    passed in as a function

USDA and web results are saved in the food table, so the next lookup of the same food is step A.
If a step fails (network error, timeout, bad AI answer...) it is logged and the next step is tried,
so one broken service never breaks the whole meal analysis.

Example:
    lookup = NutritionLookup(FoodTable(Session), usda=UsdaClient(...), matcher=UsdaMatcher(llm, prompt))
    q = LookupQuery(name="Plain rice", usda_query="rice, white, cooked", is_composite_dish=False)
    food = lookup.lookup(q, trace_id="a1b2")
    food.canonical_name   # "Rice, white, long-grain, regular, enriched, cooked"
    food.source_type      # "usda"
    # All foods of a meal at once, in parallel threads (results come back in the same order):
    foods = lookup.lookup_many([q1, q2, q3], trace_id="a1b2")
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from app.llm.client import LLMError
from app.observability.tracing import DISABLED, Tracer
from app.schemas.nutrition import FoodNutrition, LookupQuery
from app.schemas.recognition import DetectedItem
from app.services.nutrition.food_table import FoodTable
from app.services.nutrition.matcher import UsdaMatcher, exact_match
from app.services.nutrition.usda_client import UsdaClient, UsdaError, to_food_nutrition

log = logging.getLogger(__name__)

# A step that is passed in from outside, e.g. the web finder: (query, trace_id) -> FoodNutrition or None.
LookupStep = Callable[[LookupQuery, str], FoodNutrition | None]

# How many USDA results the matcher gets to choose from. USDA's ranking puts many "Survey" variants
# first; with 10 results the plain "Rice, white, long-grain, regular, enriched, cooked" was missing
# (it was #19), so we ask for 25. Costs ~0.2 s more download and a few hundred more LLM input tokens.
USDA_PAGE_SIZE = 25
MAX_NAME_CHARS = 80


class NutritionLookup:
    def __init__(self, food_table: FoodTable, usda: UsdaClient | None, matcher: UsdaMatcher | None,
                 web_finder: LookupStep | None = None, estimator: LookupStep | None = None,
                 max_workers: int = 6, tracer: Tracer = DISABLED):
        """Any of usda / matcher / web_finder / estimator may be None (not configured): that step is skipped.

        Without a matcher, USDA results are only used when the free exact-name shortcut applies,
        because USDA's top hit alone is too often the wrong food.
        """
        self.food_table = food_table
        self.usda = usda
        self.matcher = matcher
        self.web_finder = web_finder
        self.estimator = estimator
        self.max_workers = max(1, max_workers)
        self.tracer = tracer

    # ------------------------------------------------------------------ public API

    def lookup(self, query: LookupQuery, trace_id: str) -> FoodNutrition | None:
        """Nutrition for one food, or None if every step failed. Never raises.
        Shows up in Langfuse as a "lookup" span, e.g. input "dal tadka" -> output {source: web, step: web}."""
        with self.tracer.span("lookup", input={"food": query.dish_key or query.name,
                                               "composite": query.is_composite_dish}) as span:
            food, step = self._lookup(query, trace_id)
            span.update(output={"source": food.source_type if food else None, "step": step,
                                "from_cache": food.from_cache if food else False,
                                "matched": food.canonical_name if food else None},
                        level=None if food else "WARNING")
            return food

    def _lookup(self, query: LookupQuery, trace_id: str) -> tuple[FoodNutrition | None, str]:
        start = time.perf_counter()
        keys = cache_keys(query)
        food, step = None, "none"
        # The web search gets the standard dish name ("Dal tadka") rather than the photo's description
        # ("Dal (seasoned lentil stew)"): better search results, and the same name every time.
        web_query = (query.model_copy(update={"name": query.dish_key.capitalize()}) if query.dish_key else query)

        for step, run in (("food_table", lambda: self._from_table(keys)),
                          ("usda", lambda: None if self.usda is None or query.is_composite_dish is True
                           else self._remembering_misses("usda", keys, lambda: self._from_usda(query, trace_id))),
                          ("web", lambda: self._remembering_misses(
                              "web", keys, lambda: self.web_finder(web_query, trace_id)) if self.web_finder else None),
                          ("estimate", lambda: self.estimator(query, trace_id) if self.estimator else None)):
            food = self._try(step, run, trace_id)
            if food is not None:
                break

        if food is not None and step in ("usda", "web"):
            self._save(keys, food, trace_id)

        # Log the outcome for monitoring. Deliberately no food names (they may be user-typed text).
        log.info("nutrition_lookup step=%s source=%s ms=%d trace=%s", step if food else "none",
                 food.source_type if food else None, round((time.perf_counter() - start) * 1000), trace_id)
        return food, (step if food else "none")

    def lookup_many(self, queries: list[LookupQuery], trace_id: str) -> list[FoodNutrition | None]:
        """Look up several foods in parallel threads. result[i] belongs to queries[i]."""
        if len(queries) <= 1:
            return [self.lookup(q, trace_id) for q in queries]
        workers = min(self.max_workers, len(queries))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="lookup") as pool:
            # One future per food, collected in the order of `queries` however the threads finish.
            # Tracer.submit keeps each thread's spans inside the current Langfuse trace.
            futures = [Tracer.submit(pool, self.lookup, q, trace_id) for q in queries]
            return [f.result() for f in futures]

    @staticmethod
    def query_from_item(item: DetectedItem) -> LookupQuery:
        """What the chain needs from a food the vision step recognised."""
        return LookupQuery(name=item.name, usda_query=item.usda_query or item.name,
                           is_composite_dish=item.is_composite_dish, cooking_method=item.cooking_method,
                           dish_key=item.dish_key or None)

    def lookup_by_name(self, name: str, usda_query: str | None = None, is_composite_dish: bool | None = None,
                       *, trace_id: str) -> FoodNutrition | None:
        """For POST /api/lookup (the user renamed or added an item). The route validates the length first.

        is_composite_dish=None means "unknown": USDA is tried first, then the web.
        """
        name = " ".join(name.split())[:MAX_NAME_CHARS]
        usda_query = " ".join((usda_query or "").split())[:MAX_NAME_CHARS] or name
        # What the user typed IS the standard name, e.g. "paneer tikka".
        query = LookupQuery(name=name, usda_query=usda_query, is_composite_dish=is_composite_dish,
                            dish_key=" ".join(name.lower().split()))
        return self.lookup(query, trace_id)

    # ------------------------------------------------------------------ steps

    def _from_table(self, keys: list[str]) -> FoodNutrition | None:
        for key in keys:
            food = self.food_table.get(key)
            if food is not None:
                return food
        return None

    def _from_usda(self, query: LookupQuery, trace_id: str) -> FoodNutrition | None:
        if self.usda is None or query.is_composite_dish is True:
            return None
        candidates = self.usda.search(query.usda_query, page_size=USDA_PAGE_SIZE)
        if not candidates:
            return None
        if self.matcher is not None:
            match = self.matcher.pick(query, candidates, trace_id)
        else:
            match = exact_match(query, candidates)
        if match is None or match.fdc_id is None:
            return None  # no good USDA entry: the web finder gets its turn
        chosen = next(c for c in candidates if c.fdc_id == match.fdc_id)  # pick() guarantees it's in the list
        return to_food_nutrition(chosen, confidence=match.confidence)

    # ------------------------------------------------------------------ helpers

    def _remembering_misses(self, step: str, keys: list[str],
                            run: Callable[[], FoodNutrition | None]) -> FoodNutrition | None:
        """Skip `step` if it found nothing for this food in the last 24 h; otherwise run it and,
        if it finds nothing, remember that. Errors (timeouts, network) are NOT remembered:
        they raise past this function, so the next photo tries again."""
        try:
            if self.food_table.recent_miss(keys, step):
                log.info("nutrition_lookup step=%s skipped (recent miss)", step)
                return None
        except Exception as exc:  # noqa: BLE001 - a broken miss-memory must never block a lookup
            log.warning("nutrition_lookup miss check failed: %s", type(exc).__name__)
        food = run()
        if food is None:
            try:
                self.food_table.remember_miss(keys, step)
            except Exception as exc:  # noqa: BLE001
                log.warning("nutrition_lookup could not remember miss: %s", type(exc).__name__)
        return food

    def _try(self, step: str, run: Callable[[], FoodNutrition | None], trace_id: str) -> FoodNutrition | None:
        """Run one step; on any error log it and return None so the chain moves on to the next step."""
        try:
            return run()
        except (UsdaError, LLMError) as exc:
            # Our own error types carry a short "kind" (e.g. "timeout") and never contain user text.
            log.warning("nutrition_lookup step=%s failed: %s trace=%s", step, exc, trace_id)
        except Exception as exc:  # noqa: BLE001 - one broken step must not break the meal analysis
            # Unknown errors: log only the type; the message could contain the food name.
            log.warning("nutrition_lookup step=%s failed: %s trace=%s", step, type(exc).__name__, trace_id,
                        exc_info=log.isEnabledFor(logging.DEBUG))
        return None

    def _save(self, keys: list[str], food: FoodNutrition, trace_id: str) -> None:
        try:
            self.food_table.put(keys, food)
        except Exception as exc:  # noqa: BLE001 - failing to cache is not worth failing the request
            log.warning("food_table save failed: %s trace=%s", type(exc).__name__, trace_id)


def cache_keys(query: LookupQuery) -> list[str]:
    """Food-table keys for this query, in the order they are checked (duplicates removed).

    The vision AI names the same dish slightly differently between photos, e.g. "Dal (lentil stew)"
    one time and "Dal (seasoned lentil stew)" the next. So we also try the name WITHOUT the part in
    brackets ("Dal"), which is far more stable.

    Single foods: USDA-style query ("lentils, cooked"), the name, the name without brackets.
    Best of all is the vision AI's standard `dish_key` ("dal tadka"), checked first for mixed dishes as
    "dish: dal tadka".
    Mixed dishes: dish key, the name, the name without brackets, and "dish: <usda_query>". The "dish:" prefix keeps
    mixed dishes apart from plain foods. Example why: "Dal tadka" comes with usda_query "lentils, cooked";
    caching dal tadka (with ghee) under plain "lentils cooked" would later give plain lentils the wrong
    values, and plain lentils from USDA would be wrong for dal tadka.
    """
    short_name = _without_brackets(query.name)
    dish = f"dish: {query.dish_key}" if query.dish_key else ""
    if query.is_composite_dish is True:
        keys = [dish, query.name, short_name, f"dish: {query.usda_query}"]
    else:
        keys = [query.usda_query, query.name, short_name, dish]
    return list(dict.fromkeys(k for k in keys if k and k.strip() and k.strip() != "dish:"))


def _without_brackets(name: str) -> str:
    """'Dal (seasoned lentil stew)' -> 'Dal'; 'Masala dosa' stays 'Masala dosa'."""
    return re.sub(r"\s*\([^)]*\)", "", name).strip()
