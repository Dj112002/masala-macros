"""USDA FoodData Central (FDC) client: search foods and read their nutrients per 100 g.

FDC is the US government's free nutrition database (https://fdc.nal.usda.gov). We search three
of its datasets and skip "Branded" (packaged products with label data of mixed quality):
  - Foundation      newest lab-analysed data, few foods       e.g. "Cucumber, with peel, raw"
  - SR Legacy       the classic reference table, ~7,800 foods  e.g. "Lentils, mature seeds, cooked, boiled, without salt"
  - Survey (FNDDS)  foods "as eaten" in US surveys, incl. dishes  e.g. "Biryani with chicken"

Example:
    usda = UsdaClient(api_key="...", base_url="https://api.nal.usda.gov/fdc/v1", timeout_s=8)
    candidates = usda.search("lentils cooked")
    candidates[0]  # UsdaCandidate(fdc_id=175254, description="Lentils, mature seeds, cooked, boiled, with salt",
                   #               data_type="SR Legacy", per_100g={"kcal": 114.0, "protein_g": 9.02, ...})
    food = to_food_nutrition(candidates[0])   # -> FoodNutrition (the shared app-wide format)

Verified against the live API (2026-11-22): search results report every nutrient per 100 g for all
three datasets (they match the /food/<id> detail pages), energy is in kcal, minerals/vitamin C in mg.
The top search hit is often NOT the right food (e.g. "rice white cooked" -> glutinous rice), so the
lookup asks UsdaMatcher (matcher.py) to choose among the candidates.
"""

from __future__ import annotations

import logging

import httpx2
from pydantic import BaseModel

from app.schemas.nutrition import FoodNutrition, NutrientValue, SourceRef

log = logging.getLogger(__name__)

DATA_TYPES = ["Foundation", "SR Legacy", "Survey (FNDDS)"]

# Our nutrient key -> FDC nutrient ids to try, in order (the first one present wins).
NUTRIENT_IDS: dict[str, tuple[int, ...]] = {
    # 1008 = "Energy". Foundation foods often only have 2047/2048 (energy computed with
    # "Atwater" factors). If none is present we compute it from the macros (see below).
    "kcal": (1008, 2047, 2048),
    "protein_g": (1003,),
    "fat_g": (1004,),
    "carbs_g": (1005,),       # "Carbohydrate, by difference"
    "fiber_g": (1079,),
    "sugar_g": (2000, 1063),  # "Total Sugars" (newer) / "Sugars, Total" (older)
    "sat_fat_g": (1258,),
    "sodium_mg": (1093,),
    "calcium_mg": (1087,),
    "iron_mg": (1089,),
    "potassium_mg": (1092,),
    "vitamin_c_mg": (1162,),
}

# How to convert FDC units to the unit in our key name, e.g. value in "UG" (micrograms) -> mg: × 0.001.
_TO_GRAMS = {"G": 1.0, "MG": 0.001, "UG": 0.000001}
_KCAL_PER = {"KCAL": 1.0, "KJ": 1 / 4.184}


class UsdaError(Exception):
    """The USDA API could not be reached or answered with an error.

    kind is one of: timeout, network, http_error, bad_response. The message never contains the
    API key or the user's search text, so it is safe to log.
    """

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


class UsdaCandidate(BaseModel):
    """One search result, already converted to our nutrient keys and units (per 100 g)."""

    fdc_id: int
    description: str
    data_type: str
    per_100g: dict[str, float]


class UsdaClient:
    def __init__(self, api_key: str, base_url: str, timeout_s: float, *, http_client: httpx2.Client | None = None):
        """`http_client` lets tests plug in a fake transport (no network)."""
        self._base_url = base_url.rstrip("/")
        # The key goes in a header (not the URL), so it can't leak into error messages or logs.
        # One shared Client reuses connections (faster) and is safe to use from several threads.
        self._http = http_client or httpx2.Client(timeout=timeout_s)
        self._headers = {"X-Api-Key": api_key}

    def search(self, query: str, page_size: int = 10) -> list[UsdaCandidate]:
        """Search FDC; return the usable candidates in USDA's ranking order.

        Results missing protein, fat or carbs are skipped (we can't show them).
        """
        body = {"query": query, "dataType": DATA_TYPES, "pageSize": page_size}
        try:
            response = self._http.post(f"{self._base_url}/foods/search", json=body, headers=self._headers)
        except httpx2.TimeoutException as exc:
            raise UsdaError("timeout", type(exc).__name__) from exc
        except httpx2.HTTPError as exc:
            raise UsdaError("network", type(exc).__name__) from exc
        if response.status_code != 200:
            # e.g. 403 = bad/missing key, 429 = hourly limit reached, 5xx = USDA is down
            raise UsdaError("http_error", f"HTTP {response.status_code}")
        try:
            foods = response.json().get("foods") or []
        except (ValueError, AttributeError) as exc:
            raise UsdaError("bad_response", "response is not the expected JSON") from exc

        candidates = []
        for food in foods:
            candidate = parse_food(food)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def close(self) -> None:
        self._http.close()


def parse_food(food: dict) -> UsdaCandidate | None:
    """One FDC search result (raw JSON dict) -> UsdaCandidate, or None if it lacks a required nutrient.

    Example input (shortened):
        {"fdcId": 2346406, "description": "Cucumber, with peel, raw", "dataType": "Foundation",
         "foodNutrients": [{"nutrientId": 2047, "unitName": "KCAL", "value": 15.9},
                           {"nutrientId": 1003, "unitName": "G", "value": 0.625}, ...]}
    """
    try:
        fdc_id = int(food["fdcId"])
        description = str(food["description"]).strip()
    except (KeyError, TypeError, ValueError):
        return None

    # nutrient id -> (value, unit). Entries without a usable number are ignored.
    raw: dict[int, tuple[float, str]] = {}
    for n in food.get("foodNutrients") or []:
        value = n.get("value")
        if isinstance(value, (int, float)) and value >= 0 and n.get("nutrientId") is not None:
            raw[int(n["nutrientId"])] = (float(value), str(n.get("unitName", "")).upper())

    per_100g: dict[str, float] = {}
    for key, ids in NUTRIENT_IDS.items():
        for nutrient_id in ids:
            if nutrient_id in raw:
                converted = _convert(key, *raw[nutrient_id])
                if converted is not None:
                    per_100g[key] = round(converted, 3)
                    break

    if any(k not in per_100g for k in ("protein_g", "fat_g", "carbs_g")):
        return None
    if "kcal" not in per_100g:
        # Last resort: the classic Atwater estimate, 4 kcal per g protein/carbs, 9 per g fat.
        p, c, f = per_100g["protein_g"], per_100g["carbs_g"], per_100g["fat_g"]
        per_100g["kcal"] = round(4 * p + 4 * c + 9 * f, 1)

    return UsdaCandidate(fdc_id=fdc_id, description=description,
                         data_type=str(food.get("dataType", "")), per_100g=per_100g)


def _convert(key: str, value: float, unit: str) -> float | None:
    """Convert to the unit in our key name ("kcal", "_g" or "_mg"). Unknown units -> None (ignored)."""
    if key == "kcal":
        factor = _KCAL_PER.get(unit)
        return None if factor is None else value * factor
    grams = _TO_GRAMS.get(unit)
    if grams is None:
        return None
    if key.endswith("_mg"):
        return value * grams * 1000
    return value * grams  # keys ending in "_g"


def fdc_url(fdc_id: int) -> str:
    return f"https://fdc.nal.usda.gov/food-details/{fdc_id}/nutrients"


def to_food_nutrition(candidate: UsdaCandidate, confidence: str = "high") -> FoodNutrition:
    """Convert a USDA candidate to the app-wide FoodNutrition format (exact values, no ranges).

    parse_food() already guarantees kcal/protein/carbs/fat are present.
    """
    return FoodNutrition(
        canonical_name=candidate.description,
        per_100g={k: NutrientValue.exact(v) for k, v in candidate.per_100g.items()},
        source_type="usda",
        sources=[SourceRef(name="USDA FoodData Central", url=fdc_url(candidate.fdc_id),
                           detail=f"{candidate.data_type} #{candidate.fdc_id}")],
        confidence=confidence,
        fdc_id=candidate.fdc_id,
    )
