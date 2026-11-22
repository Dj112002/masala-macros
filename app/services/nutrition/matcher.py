"""Pick the right USDA entry from the search results (Architecture §5.1 step B, "good match" check).

Why this exists: USDA's top search hit is often a DIFFERENT food. Live examples:
    "rice white cooked"  -> top hit "Rice, white, glutinous, ..."          (97 vs 130 kcal)
    "lentils cooked"     -> top hit "Lentils, ..., boiled, with salt"      (238 mg sodium vs 2 mg)
    "cucumber with peel" -> top hit "Cucumber, peeled, raw"
So we show the candidates to the LLM (prompt: prompts/usda_match/v1.yaml) and let it choose the
one that matches the food as typically eaten, or none at all (then the web search takes over).

Example:
    matcher = UsdaMatcher(llm, prompts.get("usda_match"))
    result = matcher.pick(LookupQuery(name="Dal", usda_query="lentils cooked", is_composite_dish=False),
                          candidates, trace_id="a1b2")
    result.fdc_id      # 172421  ("Lentils, mature seeds, cooked, boiled, without salt")
    result.confidence  # "high"
    result.reason      # "Plain boiled lentils without salt; matches typical home-cooked lentils."

Shortcut (no LLM call, no cost): if exactly one candidate's name is identical to the query after
normalizing ("cucumber raw" == "Cucumber, raw"), that one is taken directly.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from app.llm.client import LLMCallRecord, LLMClient
from app.llm.prompts import Prompt
from app.schemas.nutrition import LookupQuery
from app.services.nutrition.food_table import normalize_key
from app.services.nutrition.usda_client import UsdaCandidate

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 80
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class UsdaMatchOutput(BaseModel):
    """The structured answer the LLM must give (OPS-2)."""

    fdc_id: int | None
    confidence: Literal["high", "medium", "low"]
    reason: str


@dataclass
class MatchResult:
    fdc_id: int | None              # None = no candidate fits
    confidence: Literal["high", "medium", "low"]
    reason: str
    call: LLMCallRecord | None = None  # the LLM call's log record (None when the shortcut was used)


def exact_match(query: LookupQuery, candidates: list[UsdaCandidate]) -> MatchResult | None:
    """The free shortcut: exactly one candidate whose normalized name equals the normalized query."""
    wanted = normalize_key(query.usda_query)
    hits = [c for c in candidates if normalize_key(c.description) == wanted]
    if wanted and len(hits) == 1:
        return MatchResult(hits[0].fdc_id, "high", "USDA name is identical to the query.")
    return None


def _clean(text: str | None) -> str:
    """Make food text safe to put inside the prompt's \"\"\"quotes\"\"\": one line, no triple quotes, max 80 chars."""
    text = _CONTROL_CHARS.sub(" ", text or "").replace('"""', '"')
    return " ".join(text.split())[:MAX_TEXT_CHARS]


def format_candidates(candidates: list[UsdaCandidate]) -> str:
    """One line per candidate, e.g.
    - fdc_id 172421 | SR Legacy | Lentils, mature seeds, cooked, boiled, without salt | 116 kcal, protein 9.02 g, ...
    """
    lines = []
    for c in candidates:
        n = c.per_100g
        sodium = f", sodium {n['sodium_mg']:g} mg" if "sodium_mg" in n else ""
        lines.append(
            f"- fdc_id {c.fdc_id} | {c.data_type} | {_clean(c.description)} | "
            f"{n['kcal']:g} kcal, protein {n['protein_g']:g} g, carbs {n['carbs_g']:g} g, fat {n['fat_g']:g} g{sodium}"
        )
    return "\n".join(lines)


def build_user_text(prompt: Prompt, query: LookupQuery, candidates: list[UsdaCandidate]) -> str:
    if query.is_composite_dish is True:
        kind = "mixed/prepared dish"
    elif query.is_composite_dish is False:
        kind = "single food"
    else:
        kind = "unknown (typed by a user)"
    return prompt.render_user(
        food_name=_clean(query.name),
        usda_query=_clean(query.usda_query),
        cooking_method=_clean(query.cooking_method) or "not stated",
        dish_kind=kind,
        candidates=format_candidates(candidates),
    )


class UsdaMatcher:
    def __init__(self, llm: LLMClient, prompt: Prompt):
        self._llm = llm
        self._prompt = prompt

    def pick(self, query: LookupQuery, candidates: list[UsdaCandidate], trace_id: str) -> MatchResult:
        """Choose the best candidate (or none). LLM errors (LLMError) are raised to the caller."""
        if not candidates:
            return MatchResult(None, "low", "No USDA candidates.")
        shortcut = exact_match(query, candidates)
        if shortcut is not None:
            return shortcut

        output, call = self._llm.parse(
            self._prompt, UsdaMatchOutput,
            user_text=build_user_text(self._prompt, query, candidates),
            image_jpeg=None, trace_id=trace_id,
        )
        reason = " ".join(output.reason.split())[:200]
        if output.fdc_id is None:
            return MatchResult(None, output.confidence, reason, call)

        # Never trust an id blindly: it must be one of the candidates we showed.
        if output.fdc_id not in {c.fdc_id for c in candidates}:
            log.warning("usda_match returned an fdc_id that was not a candidate trace=%s", trace_id)
            return MatchResult(None, "low", "Model chose an id that was not in the list.", call)
        return MatchResult(output.fdc_id, output.confidence, reason, call)
