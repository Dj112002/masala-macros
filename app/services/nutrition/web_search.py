"""Find a food's nutrition on TRUSTED websites (Architecture §5.1 step C, milestone 6).

Used for dishes the USDA database doesn't cover well, e.g. "chicken biryani" or "sambar".
Two search engines run at the same time (in parallel threads), each limited to the
allowlist in config/trusted_sources.yaml:

  1. OpenAI web search  The model searches with OpenAI's hosted "web_search" tool
                        (domain filter = allowlist) and reports the numbers it found,
                        the page URL and a short quote. Prompt: web_nutrition.
  2. Tavily             A search API returns the text of a few trusted pages; the LLM then
                        copies the numbers from that text. Prompt: nutrition_extraction.

Every candidate is checked by validate.py (allowlist, numbers really on the page, energy
consistency, plausibility, per-serving -> per-100 g conversion), and the survivors are merged
by reconcile.py (agree -> one value, disagree -> a range).

Example:
    finder = WebNutritionFinder(llm, prompts, tavily_api_key="tvly-...",
                                trusted_domains={"fatsecret.com": "FatSecret", ...},
                                threshold_pct=15, timeout_s=25)
    food = finder.find(LookupQuery(name="Masala dosa", usda_query="masala dosa",
                                   is_composite_dish=True), trace_id="abc123")
    # -> FoodNutrition(canonical_name="Masala dosa", source_type="web",
    #                  per_100g={"kcal": NutrientValue(value=171.5, min=168, max=175), ...},
    #                  sources=[SourceRef(name="FatSecret", url="https://foods.fatsecret.com/...",
    #                                     detail="per 100 g"), ...], confidence="high")
    # or None if no trusted page gave usable numbers within the time limit.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from app.observability.tracing import Tracer
from app.llm.client import LLMError
from app.llm.prompts import PromptRegistry
from app.schemas.nutrition import REQUIRED_NUTRIENTS, FoodNutrition, LookupQuery
from app.services.nutrition.reconcile import reconcile
from app.services.nutrition.validate import WebResult, check_source, matching_domain, validate_result

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# What the LLM must return (structured output). Both prompts share this shape.
# ---------------------------------------------------------------------------

class StatedNutrients(BaseModel):
    """Numbers exactly as printed on the page (per 100 g OR per serving). null = not shown."""

    kcal: float | None
    protein_g: float | None
    carbs_g: float | None
    fat_g: float | None
    fiber_g: float | None
    sugar_g: float | None
    sat_fat_g: float | None
    sodium_mg: float | None
    calcium_mg: float | None
    iron_mg: float | None
    potassium_mg: float | None
    vitamin_c_mg: float | None


class PageNutrition(BaseModel):
    """Nutrition facts that one web page gives for the requested food."""

    url: str
    food_name_on_page: str
    matches_food: bool                       # False if the page is about a different dish
    basis: Literal["per_100g", "per_serving"]
    serving_label: str | None                # e.g. "1 cup"
    serving_grams: float | None              # only if the page states it
    nutrients: StatedNutrients
    evidence_quote: str


class PageNutritionList(BaseModel):
    results: list[PageNutrition]


# ---------------------------------------------------------------------------
# A record of what happened, for logs, tests and the live check
# ---------------------------------------------------------------------------

@dataclass
class SourceRun:
    """What one search engine did for one food."""

    source: Literal["openai", "tavily"]
    candidates: list[WebResult] = field(default_factory=list)  # validated (see .rejected)
    latency_ms: int = 0
    cost_usd: float | None = 0.0   # None = some price unknown
    error: str | None = None       # e.g. "timeout", "rate_limited", "TavilyError: ..."


class WebSearchUnavailable(Exception):
    """No result because a search source failed (timeout/outage), not because the food wasn't found."""


@dataclass
class WebSearchReport:
    result: FoodNutrition | None
    runs: list[SourceRun]
    timed_out: list[str]           # sources that didn't answer within timeout_s
    latency_ms: int

    @property
    def cost_usd(self) -> float | None:
        costs = [r.cost_usd for r in self.runs]
        return None if any(c is None for c in costs) else round(sum(costs), 6)


def _add_costs(*costs: float | None) -> float | None:
    """Sum of costs, or None if any is unknown (never under-report silently)."""
    return None if any(c is None for c in costs) else round(sum(costs), 8)


# ---------------------------------------------------------------------------
# The finder
# ---------------------------------------------------------------------------

class WebNutritionFinder:
    """Searches trusted websites for a food's nutrition. Use `find` (or `find_detailed` for a report)."""

    MAX_RESULTS_PER_SOURCE = 2   # at most this many valid pages from each engine go into reconcile
    TAVILY_MAX_PAGES = 3         # pages requested from Tavily per food (cost is per search, not per page)
    PAGE_CHARS = 6000            # page text sent to the LLM per page (keeps tokens and cost small)

    def __init__(self, llm, prompts: PromptRegistry, tavily_api_key: str | None,
                 trusted_domains: Mapping[str, str] | Iterable[str], threshold_pct: float,
                 timeout_s: float, use_openai_search: bool = True, use_tavily: bool = True,
                 *, tavily_client: Any = None, tavily_search_depth: Literal["basic", "advanced"] = "advanced",
                 tavily_price_usd: float | None = None):
        """
        llm:              OpenAILLMClient (or a fake in tests); None disables everything
        prompts:          prompt registry (needs "web_nutrition" and "nutrition_extraction")
        tavily_api_key:   None disables Tavily (unless a `tavily_client` is passed, as tests do)
        trusted_domains:  {domain: display name}, e.g. reconcile.domain_names(domain.trusted_sources);
                          a plain list of domains also works (names then fall back to host names)
        threshold_pct:    agreement threshold for reconcile, e.g. 15
        timeout_s:        overall time limit for both searches together
        tavily_search_depth: "advanced" (2 credits) returns the page chunks most relevant to the
                          query, which for nutrition pages is usually the facts table; "basic"
                          (1 credit) returned mostly off-topic snippets in our live test (2026-11-22)
        tavily_price_usd: price of ONE search at that depth, for cost logging (None = unknown)
        """
        self.llm = llm
        self.prompts = prompts
        self.names = dict(trusted_domains) if isinstance(trusted_domains, Mapping) else {}
        self.domains = sorted({d.lower() for d in trusted_domains})
        self.threshold_pct = threshold_pct
        self.timeout_s = timeout_s
        self.tavily_search_depth = tavily_search_depth
        self.tavily_price_usd = tavily_price_usd
        if tavily_client is None and tavily_api_key and use_tavily:
            from tavily import TavilyClient  # imported here so tests never need the real client
            tavily_client = TavilyClient(api_key=tavily_api_key)
        self.tavily = tavily_client if use_tavily else None
        self.use_openai_search = use_openai_search and llm is not None
        self.use_tavily = self.tavily is not None and llm is not None  # Tavily pages need the LLM to read them

    def find(self, query: LookupQuery, trace_id: str) -> FoodNutrition | None:
        """Nutrition per 100 g from trusted websites, or None. Matches NutritionLookup's web_finder.

        None means "the sources answered but had nothing usable" (the lookup chain remembers that for
        24 h). If nothing was found BECAUSE a source timed out or errored, we raise
        WebSearchUnavailable instead, so the miss is not remembered and the next photo retries.
        """
        report = self.find_detailed(query, trace_id)
        if report.result is None and (report.timed_out or any(r.error for r in report.runs)):
            raise WebSearchUnavailable("timeout" if report.timed_out else "source_error")
        return report.result

    def find_detailed(self, query: LookupQuery, trace_id: str) -> WebSearchReport:
        start = time.perf_counter()
        jobs = {}
        if self.use_openai_search:
            jobs["openai"] = self._run_openai
        if self.use_tavily:
            jobs["tavily"] = self._run_tavily

        runs: list[SourceRun] = []
        timed_out: list[str] = []
        if jobs:
            # Both searches run at the same time; we wait at most timeout_s for them together.
            # shutdown(wait=False): don't block on a slow search, just stop waiting for it.
            # (Python can't kill a running thread; a late answer is simply ignored.)
            pool = ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="web-nutrition")
            try:
                # Tracer.submit keeps both searches inside the current Langfuse trace.
                futures = {name: Tracer.submit(pool, fn, query, trace_id) for name, fn in jobs.items()}
                done, _ = wait(futures.values(), timeout=self.timeout_s)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
            for name, future in futures.items():
                if future not in done:
                    timed_out.append(name)
                    log.warning("web_search source=%s timed out after %.0fs trace=%s", name, self.timeout_s, trace_id)
                    continue
                try:
                    runs.append(future.result())
                except Exception as exc:  # a bug in one source must not break the other
                    log.exception("web_search source=%s crashed trace=%s", name, trace_id)
                    runs.append(SourceRun(source=name, error=f"{type(exc).__name__}: {exc}"))

        chosen = self._choose(runs)
        result = reconcile(query.name, chosen, self.threshold_pct, self.names)
        report = WebSearchReport(result=result, runs=runs, timed_out=timed_out,
                                 latency_ms=round((time.perf_counter() - start) * 1000))
        log.info("web_search done found=%s used=%d range=%s latency_ms=%s cost_usd=%s trace=%s",
                 result is not None, len(chosen), bool(result and result.is_range),
                 report.latency_ms, report.cost_usd, trace_id)
        return report

    def _choose(self, runs: list[SourceRun]) -> list[WebResult]:
        """Valid results, at most MAX_RESULTS_PER_SOURCE per engine, and no duplicates.

        A duplicate is the same URL, OR the same site giving exactly the same calories, protein,
        carbs and fat. Example: FatSecret's "Aloo Sabzi" entry also appears on its search-result
        pages for "aloo sabzi" and "tinda sabzi". Counting those copies as 3 agreeing sources
        would wrongly turn one entry into "high" confidence.
        """
        chosen: list[WebResult] = []
        seen: set[tuple] = set()
        for run in runs:
            taken = 0
            for result in run.candidates:
                if not result.is_valid or taken >= self.MAX_RESULTS_PER_SOURCE:
                    continue
                url_key = ("url", _norm_url(result.url))
                data_key = ("data", matching_domain(result.url, self.domains),
                            tuple(round(result.per_100g[k], 1) for k in REQUIRED_NUTRIENTS))
                if url_key in seen or data_key in seen:
                    continue
                chosen.append(result)
                seen.update((url_key, data_key))
                taken += 1
        return chosen

    # -- source 1: OpenAI hosted web search ---------------------------------

    def _run_openai(self, query: LookupQuery, trace_id: str) -> SourceRun:
        run = SourceRun(source="openai")
        start = time.perf_counter()
        prompt = self.prompts.get("web_nutrition")
        tool = {
            "type": "web_search",
            "filters": {"allowed_domains": self.domains},  # OpenAI also allows subdomains of these
            "search_context_size": "low",  # nutrition facts are short; less page text = cheaper + faster
        }
        try:
            parsed, record = self.llm.parse(
                prompt, PageNutritionList, user_text=prompt.render_user(food_name=query.name),
                image_jpeg=None, trace_id=trace_id, tools=[tool],
                include=["web_search_call.action.sources"],  # list every URL the search returned
            )
        except LLMError as exc:
            run.error = exc.kind
            run.latency_ms = round((time.perf_counter() - start) * 1000)
            log.warning("web_search source=openai failed kind=%s trace=%s", exc.kind, trace_id)
            return run

        run.cost_usd = record.cost_usd
        seen = getattr(record, "web_sources", None) or []
        for page in parsed.results:
            # The model reports numbers from pages it searched; we can't re-read those pages, so
            # instead the URL must be one the search tool really returned and the quote must
            # contain the calorie number.
            result = _to_web_result(page, "openai", page_text=None)
            validate_result(result, self.domains, seen_urls=seen)
            _flag_wrong_food(result, page)
            run.candidates.append(result)
        run.latency_ms = round((time.perf_counter() - start) * 1000)
        _log_run(run, trace_id)
        return run

    # -- source 2: Tavily search + LLM extraction ----------------------------

    def tavily_query(self, query: LookupQuery) -> str:
        # Short queries matched nutrition pages better than long keyword lists in our live test.
        return f"{query.name} calories nutrition facts"

    def _run_tavily(self, query: LookupQuery, trace_id: str) -> SourceRun:
        run = SourceRun(source="tavily", cost_usd=self.tavily_price_usd)
        start = time.perf_counter()
        try:
            response = self.tavily.search(
                query=self.tavily_query(query),
                search_depth=self.tavily_search_depth,
                max_results=self.TAVILY_MAX_PAGES,
                include_domains=self.domains,
                include_raw_content="text",     # the full page text, so numbers can be checked against it
                timeout=self.timeout_s,
            )
        except Exception as exc:  # network error, bad key, quota... the other source may still work
            run.error = f"{type(exc).__name__}: {exc}"
            run.latency_ms = round((time.perf_counter() - start) * 1000)
            log.warning("web_search source=tavily failed error=%s trace=%s", type(exc).__name__, trace_id)
            return run

        # Keep only allowlisted pages that have some text (Tavily's filter should already ensure this).
        # Each page gives us two texts: `content` = the snippet Tavily found most relevant to our
        # query (often the nutrition line itself) and `raw_content` = the whole page (can be empty
        # or 300,000 characters for a PDF). We send the snippet plus a nutrition-focused excerpt.
        pages: dict[str, str] = {}
        for item in (response or {}).get("results", []):
            url = item.get("url") or ""
            snippet = _clean_text(item.get("content") or "")
            excerpt = nutrition_excerpt(_clean_text(item.get("raw_content") or ""), self.PAGE_CHARS)
            text = snippet if excerpt in snippet else f"{snippet}\n{excerpt}".strip()
            if text and not check_source(url, self.domains):
                pages[url] = text
        if not pages:
            run.latency_ms = round((time.perf_counter() - start) * 1000)
            _log_run(run, trace_id)
            return run

        prompt = self.prompts.get("nutrition_extraction")
        blocks = [f"--- PAGE {i} ---\nURL: {url}\nTEXT:\n{text}" for i, (url, text) in enumerate(pages.items(), 1)]
        try:
            parsed, record = self.llm.parse(
                prompt, PageNutritionList,
                user_text=prompt.render_user(food_name=query.name, pages="\n\n".join(blocks)),
                image_jpeg=None, trace_id=trace_id,
            )
        except LLMError as exc:
            run.error = exc.kind
            run.latency_ms = round((time.perf_counter() - start) * 1000)
            log.warning("web_search source=tavily extraction failed kind=%s trace=%s", exc.kind, trace_id)
            return run

        run.cost_usd = _add_costs(self.tavily_price_usd, record.cost_usd)
        by_norm_url = {_norm_url(u): t for u, t in pages.items()}
        for page in parsed.results:
            # Grounding: compare against the text of the page the LLM says it read.
            # An unknown URL gets empty text, so it fails both the "seen" and grounding checks.
            result = _to_web_result(page, "tavily", page_text=by_norm_url.get(_norm_url(page.url), ""))
            validate_result(result, self.domains, seen_urls=pages.keys())
            _flag_wrong_food(result, page)
            run.candidates.append(result)
        run.latency_ms = round((time.perf_counter() - start) * 1000)
        _log_run(run, trace_id)
        return run


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _to_web_result(page: PageNutrition, source: str, page_text: str | None) -> WebResult:
    stated = {k: v for k, v in page.nutrients.model_dump().items() if v is not None}
    return WebResult(source=source, url=page.url.strip(), basis=page.basis, stated=stated,
                     serving_g=page.serving_grams, serving_label=page.serving_label,
                     quote=page.evidence_quote, page_text=page_text)


def _flag_wrong_food(result: WebResult, page: PageNutrition) -> None:
    if not page.matches_food:
        result.rejected.append(f"page is about a different food: {page.food_name_on_page!r}")


def _norm_url(url: str) -> str:
    return url.strip().split("#", 1)[0].rstrip("/").lower()


def _clean_text(text: str) -> str:
    """Collapse runs of spaces/blank lines so more real content fits in PAGE_CHARS."""
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


_NUTRITION_WORDS = re.compile(r"nutrition facts|calories|kcal|energy", re.IGNORECASE)


def nutrition_excerpt(text: str, max_chars: int) -> str:
    """The part of a long page most likely to hold the nutrition table.

    Pages start with menus and ads, so instead of the first `max_chars` characters we start a
    little before the first mention of "calories"/"kcal"/"energy"/"nutrition facts".
    Example: a 40,000-character page whose table starts at character 12,000
             -> characters 10,500 to 16,500.
    """
    if len(text) <= max_chars:
        return text
    match = _NUTRITION_WORDS.search(text)
    start = max(0, match.start() - max_chars // 4) if match else 0
    return text[start:start + max_chars]


def _log_run(run: SourceRun, trace_id: str) -> None:
    valid = sum(1 for c in run.candidates if c.is_valid)
    log.info("web_search source=%s candidates=%d valid=%d latency_ms=%s cost_usd=%s trace=%s",
             run.source, len(run.candidates), valid, run.latency_ms, run.cost_usd, trace_id)
    for c in run.candidates:
        if c.rejected:
            log.debug("web_search source=%s rejected reasons=%s trace=%s", run.source, c.rejected, trace_id)
