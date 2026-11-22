"""Checks that a nutrition result found on a website is trustworthy (Architecture §5.3).

The web fallback asks an LLM to read nutrition facts from web pages. LLMs sometimes
invent numbers or URLs, so every result must pass these checks before we use it:

  1. Source check     the URL is on our trusted-site allowlist (config/trusted_sources.yaml)
  2. Grounding check  the calories and protein numbers really appear in the page text
  3. Basis check      per-serving values are converted to per 100 g (needs the serving weight)
  4. Energy check     protein x 4 + carbs x 4 + fat x 9 is close to the stated calories
  5. Plausibility     no negative numbers, at most 900 kcal and 100 g of macros per 100 g

Every function here is "pure": it only looks at its inputs and returns an answer, with no
network calls. Check functions return a LIST OF REASONS the result is bad; an empty list
means "passed". Reasons make logs and tests easy to read.

Example:
    >>> check_energy({"kcal": 130, "protein_g": 2.7, "carbs_g": 28.2, "fat_g": 0.3})
    []                       # 2.7*4 + 28.2*4 + 0.3*9 = 126.3 kcal, close to 130
    >>> check_energy({"kcal": 500, "protein_g": 2.7, "carbs_g": 28.2, "fat_g": 0.3})
    ['energy mismatch: macros give 126 kcal but the source says 500 kcal (more than 20% apart)']
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlparse

from app.schemas.nutrition import NUTRIENT_KEYS, REQUIRED_NUTRIENTS

# Tuning knobs, in one place so they are easy to find and explain.
ENERGY_TOLERANCE_PCT = 20.0     # macros-vs-kcal may differ by this much (fibre, alcohol, rounding)
ENERGY_TOLERANCE_KCAL = 20.0    # ...or by this many kcal, whichever is larger (matters for low-kcal foods)
MAX_KCAL_PER_100G = 900.0       # pure fat is ~900 kcal per 100 g; nothing can be higher
MACRO_SUM_SLACK_G = 1.0         # labels round each macro, so allow e.g. 100.6 g total
MAX_SODIUM_MG_PER_100G = 40_000  # table salt is ~38,800 mg sodium per 100 g
MIN_SERVING_G, MAX_SERVING_G = 1.0, 2000.0  # a serving weight outside this range is a reading error


@dataclass
class WebResult:
    """One candidate result: the nutrition facts that ONE web page gives for the food.

    `stated` holds the numbers exactly as the page prints them (per serving or per 100 g);
    `per_100g` holds them converted to per 100 g (None until converted, or if not convertible).

    Example (a page listing "1 cup (158 g): 205 kcal, 4.3 g protein, ..."):
        WebResult(source="tavily", url="https://www.nutritionix.com/food/rice",
                  basis="per_serving", serving_g=158, serving_label="1 cup",
                  stated={"kcal": 205, "protein_g": 4.3, ...},
                  per_100g={"kcal": 129.7, "protein_g": 2.72, ...})
    """

    source: Literal["openai", "tavily"]   # which search engine found the page
    url: str
    basis: Literal["per_100g", "per_serving"]
    stated: dict[str, float]
    serving_g: float | None = None
    serving_label: str | None = None      # e.g. "1 cup"
    quote: str | None = None              # short text copied from the page, as evidence
    page_text: str | None = None          # the page text we fetched (Tavily only), for grounding
    per_100g: dict[str, float] | None = None
    rejected: list[str] = field(default_factory=list)  # reasons it failed validation (empty = valid)

    @property
    def is_valid(self) -> bool:
        return self.per_100g is not None and not self.rejected

    def basis_detail(self) -> str:
        """Human-readable note for the UI, e.g. 'per 1 cup (158 g), converted to 100 g'."""
        if self.basis == "per_100g":
            return "per 100 g"
        label = self.serving_label or "serving"
        if not label.lower().startswith("per "):
            label = f"per {label}"
        return f"{label} ({self.serving_g:g} g), converted to 100 g"


# ---------------------------------------------------------------------------
# 1. Source check
# ---------------------------------------------------------------------------

def hostname_of(url: str) -> str | None:
    """Lower-case host name of an http(s) URL, or None if it is not a usable web URL.

    Example: hostname_of("https://Foods.FatSecret.com/x?y=1") -> "foods.fatsecret.com"
    """
    try:
        parts = urlparse(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    # .hostname drops any "user:password@" part and the port, so
    # "https://fatsecret.com@evil.io/" correctly gives "evil.io".
    host = parts.hostname
    return host.rstrip(".") if host else None


def matching_domain(url: str, allowed_domains: Iterable[str]) -> str | None:
    """The allowlist entry that `url` belongs to, or None.

    A host matches a domain if it IS the domain or a SUBDOMAIN of it:
      foods.fatsecret.com      matches fatsecret.com   (ends with ".fatsecret.com")
      fatsecret.com.evil.io    does NOT match          (it is a subdomain of evil.io)
      notfatsecret.com         does NOT match          (no dot before "fatsecret.com")
    When several entries match (fdc.nal.usda.gov and usda.gov), the longest one wins.
    """
    host = hostname_of(url)
    if host is None:
        return None
    matches = [d.lower() for d in allowed_domains if host == d.lower() or host.endswith("." + d.lower())]
    return max(matches, key=len) if matches else None


def check_source(url: str, allowed_domains: Iterable[str]) -> list[str]:
    if matching_domain(url, allowed_domains) is None:
        return [f"url not on the trusted allowlist: {url!r}"]
    return []


def check_url_was_seen(url: str, seen_urls: Iterable[str]) -> list[str]:
    """The URL the LLM reports must be one the search actually returned (stops invented URLs).

    Compared without the "#fragment" and trailing "/" so tiny formatting differences don't matter.
    If the cited URL has no "?query" part, it may also match a seen URL that only adds one:
    the model often drops tracking parameters, e.g. it cites ".../generic/masala-dosa" when
    the search returned ".../generic/masala-dosa?frc=True". (A cited URL WITH a query must
    match exactly, because there the query can pick the food, e.g. "Diary.aspx?rid=5680946".)
    """
    def norm(u: str) -> str:
        return u.strip().split("#", 1)[0].rstrip("/").lower()

    def without_query(u: str) -> str:
        return norm(u).split("?", 1)[0].rstrip("/")

    seen = list(seen_urls)
    if norm(url) in {norm(u) for u in seen}:
        return []
    if "?" not in url and without_query(url) in {without_query(u) for u in seen}:
        return []
    return [f"url was not among the pages the search returned: {url!r}"]


# ---------------------------------------------------------------------------
# 2. Grounding check
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def numbers_in_text(text: str) -> list[float]:
    """Every number written in `text`.

    A comma followed by exactly 3 digits is a thousands separator ("1,050" -> 1050);
    any other comma is a decimal point ("2,5" -> 2.5, as written in many European countries).
    """
    found = []
    for token in _NUMBER.findall(text):
        token = re.sub(r",(?=\d{3}(?!\d))", "", token).replace(",", ".")
        if token.count(".") > 1:  # e.g. a date "12.03.2024": not a nutrient value
            continue
        found.append(float(token))
    return found


def number_appears(value: float, text: str) -> bool:
    """True if `value` (allowing for rounding) is written somewhere in `text`.

    Tolerance = 0.05 + 1% of the value, so 2.7 matches "2.69" and 188 matches "188",
    but 188 does not match "198".
    """
    tolerance = 0.05 + 0.01 * abs(value)
    return any(abs(n - value) <= tolerance for n in numbers_in_text(text))


def check_grounding(stated: dict[str, float], text: str,
                    keys: tuple[str, ...] = ("kcal", "protein_g")) -> list[str]:
    """The extracted numbers (as printed on the page) must appear in the page text.

    Example: page says "Calories 188 ... Protein 3.9g"; extracted kcal 188 passes, kcal 250 fails.
    """
    reasons = []
    for key in keys:
        value = stated.get(key)
        if value is not None and not number_appears(value, text):
            reasons.append(f"{key}={value:g} does not appear in the page text (possible hallucination)")
    return reasons


# ---------------------------------------------------------------------------
# 3. Basis check (per serving -> per 100 g)
# ---------------------------------------------------------------------------

def convert_to_per_100g(stated: dict[str, float], basis: str,
                        serving_g: float | None) -> tuple[dict[str, float] | None, list[str]]:
    """Return (values per 100 g, reasons). Values are None when conversion is impossible.

    Example: 1 cup (158 g) with 205 kcal -> 205 x 100 / 158 = 129.7 kcal per 100 g.
    """
    if basis == "per_100g":
        return dict(stated), []
    if serving_g is None:
        return None, ["per-serving values but the page gives no serving weight in grams"]
    if not (MIN_SERVING_G <= serving_g <= MAX_SERVING_G):
        return None, [f"implausible serving weight: {serving_g:g} g"]
    factor = 100.0 / serving_g
    return {k: round(v * factor, 3) for k, v in stated.items()}, []


# ---------------------------------------------------------------------------
# 4. Energy consistency
# ---------------------------------------------------------------------------

def check_energy(per_100g: dict[str, float]) -> list[str]:
    """protein x 4 + carbs x 4 + fat x 9 should be within ±20% (or ±20 kcal) of the stated kcal.

    The absolute ±20 kcal floor matters for low-calorie foods: a cucumber with 15 kcal and
    macros giving 12 kcal is 20% off but obviously fine.
    """
    try:
        kcal = per_100g["kcal"]
        computed = per_100g["protein_g"] * 4 + per_100g["carbs_g"] * 4 + per_100g["fat_g"] * 9
    except KeyError:
        return []  # missing nutrients are reported by check_plausibility
    tolerance = max(kcal * ENERGY_TOLERANCE_PCT / 100, ENERGY_TOLERANCE_KCAL)
    if abs(computed - kcal) > tolerance:
        return [f"energy mismatch: macros give {computed:.0f} kcal but the source says {kcal:.0f} kcal "
                f"(more than {ENERGY_TOLERANCE_PCT:.0f}% apart)"]
    return []


# ---------------------------------------------------------------------------
# 5. Plausibility
# ---------------------------------------------------------------------------

def check_plausibility(per_100g: dict[str, float]) -> list[str]:
    """Physical limits for values per 100 g of food."""
    reasons = []
    missing = [k for k in REQUIRED_NUTRIENTS if per_100g.get(k) is None]
    if missing:
        reasons.append(f"missing required nutrients: {missing}")
    unknown = sorted(set(per_100g) - set(NUTRIENT_KEYS))
    if unknown:
        reasons.append(f"unknown nutrient keys: {unknown}")
    negatives = sorted(k for k, v in per_100g.items() if v is not None and v < 0)
    if negatives:
        reasons.append(f"negative values: {negatives}")

    kcal = per_100g.get("kcal")
    if kcal is not None and kcal > MAX_KCAL_PER_100G:
        reasons.append(f"kcal {kcal:g} per 100 g is above the physical maximum of {MAX_KCAL_PER_100G:g}")

    macro_sum = sum(per_100g.get(k) or 0 for k in ("protein_g", "carbs_g", "fat_g"))
    if macro_sum > 100 + MACRO_SUM_SLACK_G:
        reasons.append(f"protein + carbs + fat = {macro_sum:g} g, more than 100 g per 100 g")

    # Single gram-based nutrients can't exceed 100 g per 100 g either; parts can't exceed the whole.
    for key, value in per_100g.items():
        if key.endswith("_g") and value is not None and value > 100 + MACRO_SUM_SLACK_G:
            reasons.append(f"{key} {value:g} g is more than 100 g per 100 g")
    pairs = (("sugar_g", "carbs_g", "sugar"), ("sat_fat_g", "fat_g", "saturated fat"))
    for part, whole, label in pairs:
        if per_100g.get(part) is not None and per_100g.get(whole) is not None \
                and per_100g[part] > per_100g[whole] + MACRO_SUM_SLACK_G:
            reasons.append(f"{label} ({per_100g[part]:g} g) is more than {whole} ({per_100g[whole]:g} g)")
    sodium = per_100g.get("sodium_mg")
    if sodium is not None and sodium > MAX_SODIUM_MG_PER_100G:
        reasons.append(f"sodium {sodium:g} mg per 100 g is impossible (more than pure salt)")
    return reasons


def check_values(per_100g: dict[str, float]) -> list[str]:
    """Plausibility + energy consistency: the checks that need only the numbers.

    Used for web results AND for the AI estimate fallback.
    """
    return check_plausibility(per_100g) + check_energy(per_100g)


# ---------------------------------------------------------------------------
# All checks for one web result
# ---------------------------------------------------------------------------

def validate_result(result: WebResult, allowed_domains: Iterable[str],
                    seen_urls: Iterable[str] | None = None) -> WebResult:
    """Run every check, fill in `result.per_100g` and `result.rejected`, and return the result.

    - Tavily results carry `page_text`: their kcal/protein must appear in that text.
    - OpenAI results have no page text: their URL must be one the search tool returned
      (`seen_urls`) and the stated calories must appear in the quoted evidence.
    """
    allowed_domains = list(allowed_domains)
    reasons = check_source(result.url, allowed_domains)
    if seen_urls is not None:
        reasons += check_url_was_seen(result.url, seen_urls)

    if result.page_text is not None:
        reasons += check_grounding(result.stated, result.page_text)
    elif result.quote is not None:
        reasons += [r.replace("page text", "quoted evidence")
                    for r in check_grounding(result.stated, result.quote, keys=("kcal",))]
    else:
        reasons.append("no page text or quote to check the numbers against")

    per_100g, basis_reasons = convert_to_per_100g(result.stated, result.basis, result.serving_g)
    reasons += basis_reasons
    if per_100g is not None:
        reasons += check_values(per_100g)

    result.per_100g = per_100g
    result.rejected = reasons
    return result
