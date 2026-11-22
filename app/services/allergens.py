"""Rule-based allergen and diet checks (Requirements FR-24, guardrail GR-6, Architecture §9).

Pure functions: no Flask, no network, no AI. They read the food names we already have and look for
known keywords, so they are fast, free and predictable. The AI's "may contain" guesses are added
on top later (`merge_ai_flags`), but these rule-based warnings are ALWAYS kept: rules win.

Example: a person allergic to sesame and dairy, who eats "Sesame naan" and "Dal (lentils)":

    items = [ItemText(name="Sesame naan"), ItemText(name="Dal (lentils)", usda_query="lentils, cooked")]
    check_allergens(items, profile, allergen_keywords, options)
    -> [AllergenWarning(allergen="sesame", label="Sesame", items=["Sesame naan"], source="rules")]

Why only sesame? "sesame" is a whole word in "Sesame naan". The sesame keyword "til" is NOT
found inside "lentils", because we only match WHOLE words. (Dairy isn't flagged here, but the AI
will usually add it, because naan is often made with milk or yogurt.)

Matching rules (see `keyword_regex`):
  - case-insensitive, whole words/phrases only: "egg" matches "Boiled eggs", not "Eggplant"
  - simple plurals are allowed: "almond" matches "almonds", "anchovy" matches "anchovies"
  - multi-word phrases may be split by spaces or hyphens: "ice cream" matches "ice-cream"
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, model_validator

from app.config import ProfileOptions
from app.schemas.nutrition import NutrientValue
from app.schemas.personalization import AllergenWarning, DietWarning, MealItemSummary
from app.schemas.profile import ProfilePayload

# Name used when a keyword is found in a meal-level assumption that doesn't name a specific item,
# e.g. "Assumed everything was cooked in ghee".
MEAL_ASSUMPTIONS_LABEL = "Meal (from assumptions)"

# Items with at least this many grams of carbs are listed in the keto warning.
KETO_ITEM_MIN_CARBS_G = 5.0

OTHER_ALLERGEN_PREFIX = "other:"  # ids for typed allergies look like "other:mustard"
MAX_OTHER_TERMS = 10


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass
class ItemText:
    """Everything we know about one food item IN WORDS, for keyword matching.

    Example: ItemText(name="Dal tadka", usda_query="lentils, cooked",
                      notes=["Assumed cooked with 1 tsp ghee"], carbs_g=30.0)
    `carbs_g` (for this portion) is optional; it is only used to list items in the keto warning.
    """

    name: str
    usda_query: str = ""
    notes: list[str] = field(default_factory=list)
    carbs_g: float | None = None

    @classmethod
    def from_meal_item(cls, item: MealItemSummary, usda_query: str = "") -> "ItemText":
        carbs = item.nutrients.get("carbs_g")
        return cls(name=item.name, usda_query=usda_query, notes=list(item.assumptions),
                   carbs_g=carbs.value if carbs else None)

    def texts(self) -> list[str]:
        """The separate pieces of text to search (kept apart so a phrase can't span two of them)."""
        return [t for t in (self.name, self.usda_query, *self.notes) if t]


# ---------------------------------------------------------------------------
# config/diets.yaml
# ---------------------------------------------------------------------------


class AvoidRule(BaseModel):
    group: str             # a key of keyword_groups, e.g. "dairy"
    reason: str            # shown to the user, e.g. "Contains dairy"
    maybe: bool = False    # a softer "may contain" rule (skipped if the item already broke a definite rule)
    unless: str | None = None  # skip when the item also mentions a word from this group (e.g. "veg_hints")


class DietRule(BaseModel):
    label: str
    avoid: list[AvoidRule] = Field(default_factory=list)
    max_meal_carbs_g: float | None = None  # keto: warn when the meal's carbs are above this


class DietRules(BaseModel):
    """The validated contents of config/diets.yaml."""

    version: int = 1
    rewrite_before_matching: dict[str, str] = Field(default_factory=dict)
    keyword_groups: dict[str, list[str]]
    diets: dict[str, DietRule]

    @model_validator(mode="after")
    def _groups_exist(self) -> "DietRules":
        """Catch typos like `group: diary` at startup instead of silently never warning."""
        missing = sorted({name for diet in self.diets.values() for rule in diet.avoid
                          for name in (rule.group, rule.unless) if name and name not in self.keyword_groups})
        if missing:
            raise ValueError(f"diets.yaml refers to unknown keyword groups: {missing}")
        return self


def load_diet_rules(path: Path) -> DietRules:
    """Read and validate config/diets.yaml. Call once at startup and reuse the result."""
    with path.open(encoding="utf-8") as fh:
        return DietRules(**yaml.safe_load(fh))


# ---------------------------------------------------------------------------
# Whole-word keyword matching
# ---------------------------------------------------------------------------


def _word_pattern(keyword: str) -> str:
    """Regex text for ONE keyword, allowing a simple plural on the last word.

    "almond"     -> almond(?:s|es)?           matches "almond", "almonds"
    "anchovy"    -> anchov(?:y|ies)           matches "anchovy", "anchovies"
    "pine nut"   -> pine[\\s-]+nut(?:s|es)?   matches "pine nuts", "pine-nut"
    """
    words = keyword.lower().split()
    parts = [re.escape(w) for w in words]
    last = words[-1]
    if len(last) > 2 and last.endswith("y") and last[-2] not in "aeiou":
        parts[-1] = re.escape(last[:-1]) + "(?:y|ies)"
    elif last[-1].isalnum():
        parts[-1] = re.escape(last) + "(?:s|es)?"
    return r"[\s\-]+".join(parts)


@lru_cache(maxsize=256)
def keyword_regex(keywords: tuple[str, ...]) -> re.Pattern[str]:
    """One compiled regex that finds ANY of the keywords as a whole word/phrase.

    `(?<!\\w)` and `(?!\\w)` mean "no letter/digit directly before/after", which is what makes
    "til" match "til ke laddoo" but not "lentil" or "tilapia".
    Longer keywords go first so "soy sauce" is preferred over "soy".
    """
    cleaned = sorted({k.strip() for k in keywords if k and k.strip()}, key=len, reverse=True)
    if not cleaned:
        return re.compile(r"(?!x)x")  # a regex that never matches
    body = "|".join(_word_pattern(k) for k in cleaned)
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)


def _normalize(text: str) -> str:
    # Curly apostrophes (’) -> straight ('), so "za’atar" matches the keyword "za'atar".
    return text.replace("’", "'").replace("‘", "'")


def mentions_any(text: str, keywords: Iterable[str]) -> bool:
    """True if `text` contains any keyword as a whole word/phrase (case-insensitive)."""
    return bool(keyword_regex(tuple(keywords)).search(_normalize(text)))


def _item_matches(item: ItemText, keywords: Sequence[str], rewrites: Mapping[str, str] | None = None) -> bool:
    for text in item.texts():
        text = _normalize(text)
        if rewrites:
            text = _apply_rewrites(text, rewrites)
        if mentions_any(text, keywords):
            return True
    return False


def _apply_rewrites(text: str, rewrites: Mapping[str, str]) -> str:
    """Replace look-alike phrases before matching, e.g. "coconut milk" -> "coconut drink"."""
    for phrase, replacement in rewrites.items():
        text = keyword_regex((phrase,)).sub(replacement, text)
    return text


def _items_for_meal_note(note: str, items: Sequence[ItemText]) -> list[str]:
    """Which items a meal-level assumption is about.

    "Assumed dal cooked with ghee" mentions the item "Dal tadka" (its first word "dal"), so the
    finding is attached to "Dal tadka". If no item is named, we use MEAL_ASSUMPTIONS_LABEL.
    """
    named = [it.name for it in items if mentions_any(note, _name_words(it.name))]
    return named or [MEAL_ASSUMPTIONS_LABEL]


# Words too generic to tell items apart ("Plain rice" and "Plain yogurt" both have "plain").
_GENERIC_WORDS = {"plain", "fresh", "cooked", "fried", "boiled", "steamed", "grilled", "baked", "roasted",
                  "white", "brown", "green", "mixed", "with", "and", "the", "small", "large", "side", "homemade"}


def _name_words(name: str) -> list[str]:
    """Distinctive words of an item name: "Dal tadka (tempered lentils)" -> ["dal", "tadka", "tempered", "lentils"]."""
    words = re.findall(r"[a-z']+", name.lower())
    return [w for w in words if len(w) >= 3 and w not in _GENERIC_WORDS]


def _matching_item_names(items: Sequence[ItemText], meal_notes: Sequence[str], keywords: Sequence[str],
                         rewrites: Mapping[str, str] | None = None) -> list[str]:
    """Names of the items (in order, no duplicates) whose text contains one of the keywords."""
    found: list[str] = [it.name for it in items if _item_matches(it, keywords, rewrites)]
    for note in meal_notes:
        text = _apply_rewrites(_normalize(note), rewrites) if rewrites else note
        if mentions_any(text, keywords):
            found.extend(_items_for_meal_note(note, items))
    return list(dict.fromkeys(found))


# ---------------------------------------------------------------------------
# Allergens
# ---------------------------------------------------------------------------


@dataclass
class PersonAllergen:
    """One allergen this person wants to avoid, with the words that signal it."""

    id: str              # "dairy", or "other:mustard" for something they typed
    label: str           # "Dairy / lactose", or "mustard" (exactly as typed)
    keywords: list[str]


def _singular(term: str) -> str:
    """'peanuts' -> 'peanut', 'berries' -> 'berry'. (keyword_regex adds the plural back.)"""
    if term.endswith("ies") and len(term) > 4:
        return term[:-3] + "y"
    if term.endswith("s") and not term.endswith("ss") and len(term) > 3:
        return term[:-1]
    return term


def parse_other_allergies(text: str) -> list[str]:
    """Split the free-text "other allergies" box into separate terms.

    Example: "Allergic to mustard, kiwi and celery." -> ["mustard", "kiwi", "celery"]
    """
    text = re.sub(r"\b(?:i am|i'm|im)?\s*allergic to\b|\ballerg(?:y|ies)\b(?:\s+to\b)?", ",", text, flags=re.I)
    parts = re.split(r"[,;/&\n.]|\band\b|\bor\b|\bplus\b", text, flags=re.I)
    terms = [" ".join(p.split()).strip(" -'\"") for p in parts]
    terms = [t for t in terms if 2 <= len(t) <= 40]
    return list(dict.fromkeys(terms))[:MAX_OTHER_TERMS]


def _known_allergen_for(term: str, options: ProfileOptions) -> str | None:
    """Map a typed word to a built-in allergen, e.g. "lactose" -> "dairy", "tree nuts" -> "nuts"."""
    t = _singular(term.lower())
    for opt in options.allergies:
        names = {opt.id, _singular(opt.id), opt.label.lower(), _singular(opt.label.lower())}
        names |= {_singular(part.strip().lower()) for part in opt.label.split("/")}
        if t in names:
            return opt.id
    return None


def person_allergens(profile: ProfilePayload, allergen_keywords: Mapping[str, list[str]],
                     options: ProfileOptions) -> list[PersonAllergen]:
    """The allergens to check for this person: the boxes they ticked + what they typed in "other".

    Example: allergies=["sesame"], allergies_other="mustard, lactose"
      -> sesame (keywords from allergens.yaml), dairy ("lactose" is a built-in allergen),
         other:mustard (keyword "mustard", label "mustard")
    """
    labels = {o.id: o.label for o in options.allergies}
    result: dict[str, PersonAllergen] = {}

    def add_known(allergen_id: str) -> None:
        if allergen_id in labels and allergen_id not in result:
            result[allergen_id] = PersonAllergen(allergen_id, labels[allergen_id],
                                                 list(allergen_keywords.get(allergen_id, [])))

    for allergen_id in profile.allergies:
        add_known(allergen_id)
    for term in parse_other_allergies(profile.allergies_other):
        known = _known_allergen_for(term, options)
        if known:
            add_known(known)
            continue
        slug = re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")
        allergen_id = OTHER_ALLERGEN_PREFIX + slug
        if slug and allergen_id not in result:
            result[allergen_id] = PersonAllergen(allergen_id, term, [_singular(term.lower())])
    # Order: built-in allergens in the order of profile_options.yaml, then typed ones as typed.
    order = {o.id: n for n, o in enumerate(options.allergies)}
    return sorted(result.values(), key=lambda a: order.get(a.id, len(order)))


def check_allergens(items: Sequence[ItemText], profile: ProfilePayload, allergen_keywords: Mapping[str, list[str]],
                    options: ProfileOptions, *, meal_assumptions: Sequence[str] = ()) -> list[AllergenWarning]:
    """Rule-based allergen warnings, ONLY for allergens this person selected or typed.

    `allergen_keywords` is config/allergens.yaml (`domain.allergens.allergens`).
    `meal_assumptions` are whole-meal notes from recognition, e.g. "Assumed dal cooked with ghee".
    Errs on the side of caution (GR-6): any keyword hit is a "may contain" warning.
    """
    warnings = []
    for allergen in person_allergens(profile, allergen_keywords, options):
        names = _matching_item_names(items, meal_assumptions, allergen.keywords)
        if names:
            warnings.append(AllergenWarning(allergen=allergen.id, label=allergen.label, items=names, source="rules"))
    return warnings


class AIAllergenFlag(BaseModel):
    """One "may contain" flag from the AI, e.g. {"item": "Chicken korma", "allergen_id": "nuts"}."""

    item: str
    allergen_id: str


def merge_ai_flags(rule_warnings: Sequence[AllergenWarning], ai_flags: Iterable[AIAllergenFlag],
                   profile: ProfilePayload, options: ProfileOptions) -> list[AllergenWarning]:
    """Combine rule-based warnings with the AI's flags (union, caution first).

    - Rule warnings are never removed or shortened (rules win, GR-6).
    - If the AI flags the same allergen, the warning becomes source="both" and gains any extra items.
    - An allergen only the AI found is added with source="ai".
    - AI flags for allergens this person did NOT select, or unknown ids, are ignored.

    Example: rules found dairy in "Raita"; AI says dairy in "Naan" and nuts in "Korma" (person picked
    dairy only) -> [dairy: ["Raita", "Naan"], source "both"]. The nuts flag is dropped.
    """
    # Keywords don't matter here, only which ids/labels this person has, so we pass an empty keyword map.
    allowed = {a.id: a.label for a in person_allergens(profile, {}, options)}
    merged: dict[str, AllergenWarning] = {w.allergen: w.model_copy(deep=True) for w in rule_warnings}
    ai_only: dict[str, AllergenWarning] = {}

    for flag in ai_flags:
        allergen_id = flag.allergen_id.strip().lower()
        item = " ".join(flag.item.split())[:80]
        if allergen_id not in allowed or not item:
            continue  # not this person's allergen (or a made-up id): ignore
        if allergen_id in merged:
            warning = merged[allergen_id]
            if warning.source == "rules":
                warning.source = "both"
        else:
            warning = ai_only.setdefault(allergen_id, AllergenWarning(
                allergen=allergen_id, label=allowed[allergen_id], items=[], source="ai"))
        if item.lower() not in {i.lower() for i in warning.items}:
            warning.items.append(item)

    order = list(allowed)
    return list(merged.values()) + sorted(ai_only.values(), key=lambda w: order.index(w.allergen))


# ---------------------------------------------------------------------------
# Diets
# ---------------------------------------------------------------------------


def check_diets(items: Sequence[ItemText], profile: ProfilePayload, diet_rules: DietRules,
                totals: Mapping[str, NutrientValue], *, meal_assumptions: Sequence[str] = ()) -> list[DietWarning]:
    """Diet warnings for the diets this person follows (vegetarian, vegan, halal, keto…).

    Keyword rules come from config/diets.yaml. Keto/low-carb is a number check: it warns when the
    meal's total carbs (from `totals`, the meal totals) are above `max_meal_carbs_g` (20 g).

    Example: vegan + "Raita" -> DietWarning(diet="vegan", label="Vegan", items=["Raita"], reason="Contains dairy")
    """
    warnings: list[DietWarning] = []
    for diet_id in profile.diets:
        rule = diet_rules.diets.get(diet_id)
        if rule is None:
            continue  # a diet we have no rules for yet

        # Keyword rules. `definite` remembers items that already broke a definite rule of this diet.
        definite: set[str] = set()
        for avoid in rule.avoid:
            keywords = diet_rules.keyword_groups[avoid.group]
            names = _matching_item_names(items, meal_assumptions, keywords, diet_rules.rewrite_before_matching)
            if avoid.unless:
                # Only the item NAME counts here: "Veg biryani" is exempt from "may contain meat",
                # but a note like "cooked in vegetable oil" shouldn't make a dish exempt.
                hints = diet_rules.keyword_groups[avoid.unless]
                names = [n for n in names if not mentions_any(n, hints)]
            if avoid.maybe:
                names = [n for n in names if n not in definite]
            else:
                definite.update(names)
            if names:
                warnings.append(DietWarning(diet=diet_id, label=rule.label, items=names, reason=avoid.reason))

        # Carb limit (keto / low-carb).
        carbs = totals.get("carbs_g")
        if rule.max_meal_carbs_g is not None and carbs is not None and carbs.value > rule.max_meal_carbs_g:
            big = sorted((it for it in items if (it.carbs_g or 0) >= KETO_ITEM_MIN_CARBS_G),
                         key=lambda it: it.carbs_g or 0, reverse=True)
            names = [it.name for it in big] or [it.name for it in items]
            reason = (f"About {round(carbs.value)} g of carbs in this meal; keto/low-carb meals "
                      f"usually stay under about {round(rule.max_meal_carbs_g)} g")
            warnings.append(DietWarning(diet=diet_id, label=rule.label, items=names, reason=reason))
    return warnings
