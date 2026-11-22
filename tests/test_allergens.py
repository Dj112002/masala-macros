"""Rule-based allergen and diet checks (app/services/allergens.py). No AI, no network."""

import pytest

from app.config import BASE_DIR, load_domain_config
from app.schemas.nutrition import NutrientValue
from app.schemas.personalization import AllergenWarning
from app.schemas.profile import ProfilePayload
from app.services.allergens import (
    MEAL_ASSUMPTIONS_LABEL,
    AIAllergenFlag,
    ItemText,
    check_allergens,
    check_diets,
    load_diet_rules,
    mentions_any,
    merge_ai_flags,
    parse_other_allergies,
)

CFG = load_domain_config(BASE_DIR / "config")
OPTIONS = CFG.profile_options
KEYWORDS = CFG.allergens.allergens
DIETS = load_diet_rules(BASE_DIR / "config" / "diets.yaml")


def person(**overrides) -> ProfilePayload:
    data = {"age": 30, "sex": "female", "height_cm": 165, "weight_kg": 60, "activity_level": "moderate"}
    data.update(overrides)
    return ProfilePayload.model_validate(data, context={"options": OPTIONS})


def allergens_for(names, **profile):
    items = [ItemText(name=n) if isinstance(n, str) else n for n in names]
    return check_allergens(items, person(**profile), KEYWORDS, OPTIONS)


# --- Whole-word matching ------------------------------------------------------------------------


@pytest.mark.parametrize("text, keyword, expected", [
    ("Lentil soup", "til", False),          # "til" (sesame) hides inside "lentil"
    ("Grilled tilapia", "til", False),
    ("Til ke laddoo", "til", True),
    ("Sesame naan", "sesame", True),
    ("Roasted almonds", "almond", True),    # plural
    ("Marinated anchovies", "anchovy", True),  # y -> ies plural
    ("Vanilla ice-cream", "ice cream", True),  # phrase with a hyphen
    ("Pine nuts", "pine nut", True),
    ("Baingan (eggplant) bharta", "egg", False),
    ("Two boiled EGGS", "egg", True),       # case-insensitive
    ("Butternut squash soup", "butter", False),
    ("Za’atar flatbread", "za'atar", True),  # curly apostrophe
])
def test_whole_word_matching(text, keyword, expected):
    assert mentions_any(text, [keyword]) is expected


def test_til_does_not_flag_lentils_but_sesame_naan_does():
    warnings = allergens_for(["Dal (lentils)", "Sesame naan"], allergies=["sesame"])
    assert warnings == [AllergenWarning(allergen="sesame", label="Sesame", items=["Sesame naan"], source="rules")]


def test_only_selected_allergens_are_reported():
    # Raita is dairy, naan is gluten; the person only selected gluten.
    warnings = allergens_for(["Raita", "Butter naan"], allergies=["gluten"])
    assert [w.allergen for w in warnings] == ["gluten"]
    assert warnings[0].items == ["Butter naan"]


def test_no_allergies_no_warnings():
    assert allergens_for(["Chicken korma", "Peanut chutney"]) == []


def test_korma_flags_tree_nuts():
    warnings = allergens_for(["Chicken korma"], allergies=["nuts"])
    assert warnings[0].allergen == "nuts" and warnings[0].label == "Tree nuts"


def test_usda_query_and_item_notes_are_searched():
    item = ItemText(name="Dal tadka", usda_query="lentils, cooked", notes=["Assumed tempered with ghee"])
    warnings = check_allergens([item], person(allergies=["dairy"]), KEYWORDS, OPTIONS)
    assert warnings[0].items == ["Dal tadka"]
    item = ItemText(name="Mystery curry", usda_query="shrimp curry")
    assert check_allergens([item], person(allergies=["shellfish"]), KEYWORDS, OPTIONS)[0].items == ["Mystery curry"]


def test_meal_assumptions_attach_to_the_named_item_or_the_meal():
    items = [ItemText(name="Rice"), ItemText(name="Dal tadka (tempered lentils)")]
    w = check_allergens(items, person(allergies=["dairy"]), KEYWORDS, OPTIONS,
                        meal_assumptions=["Assumed dal cooked with 1 tsp ghee"])
    assert w[0].items == ["Dal tadka (tempered lentils)"]
    w = check_allergens(items, person(allergies=["dairy"]), KEYWORDS, OPTIONS,
                        meal_assumptions=["Everything appears cooked in butter"])
    assert w[0].items == [MEAL_ASSUMPTIONS_LABEL]


# --- "Other" allergies typed by the user -------------------------------------------------------------


def test_parse_other_allergies():
    assert parse_other_allergies("mustard, kiwi") == ["mustard", "kiwi"]
    assert parse_other_allergies("Allergic to mustard and celery.") == ["mustard", "celery"]
    assert parse_other_allergies("") == []


def test_allergies_other_become_extra_keywords_with_typed_label():
    warnings = allergens_for(["Fruit salad with kiwis", "Mustard greens (sarson ka saag)", "Rice"],
                             allergies_other="mustard, kiwi")
    assert [(w.allergen, w.label, w.items) for w in warnings] == [
        ("other:mustard", "mustard", ["Mustard greens (sarson ka saag)"]),
        ("other:kiwi", "kiwi", ["Fruit salad with kiwis"]),
    ]


def test_typed_name_of_a_builtin_allergen_uses_its_keyword_list():
    # "lactose" is part of the built-in label "Dairy / lactose", so all dairy keywords apply.
    warnings = allergens_for(["Cucumber raita"], allergies_other="lactose")
    assert warnings[0].allergen == "dairy" and warnings[0].label == "Dairy / lactose"


# --- Merging AI flags -----------------------------------------------------------------------------------


def test_merge_rules_win_and_ai_adds_items():
    rules = [AllergenWarning(allergen="dairy", label="Dairy / lactose", items=["Raita"], source="rules")]
    flags = [AIAllergenFlag(item="Naan", allergen_id="dairy"), AIAllergenFlag(item="raita", allergen_id="dairy")]
    merged = merge_ai_flags(rules, flags, person(allergies=["dairy"]), OPTIONS)
    assert merged == [AllergenWarning(allergen="dairy", label="Dairy / lactose", items=["Raita", "Naan"], source="both")]
    assert rules[0].source == "rules"  # the input list isn't modified


def test_merge_keeps_rule_warnings_the_ai_missed():
    rules = [AllergenWarning(allergen="nuts", label="Tree nuts", items=["Chicken korma"], source="rules")]
    assert merge_ai_flags(rules, [], person(allergies=["nuts"]), OPTIONS) == rules


def test_merge_ignores_unselected_and_unknown_ids_but_adds_ai_only():
    flags = [
        AIAllergenFlag(item="Chicken korma", allergen_id="nuts"),       # selected -> kept, source "ai"
        AIAllergenFlag(item="Naan", allergen_id="gluten"),              # not selected -> ignored
        AIAllergenFlag(item="Naan", allergen_id="unicorn"),             # unknown id -> ignored
        AIAllergenFlag(item="Salad dressing", allergen_id="other:mustard"),  # typed allergen -> kept
    ]
    merged = merge_ai_flags([], flags, person(allergies=["nuts"], allergies_other="mustard"), OPTIONS)
    assert [(w.allergen, w.items, w.source) for w in merged] == [
        ("nuts", ["Chicken korma"], "ai"), ("other:mustard", ["Salad dressing"], "ai")]


# --- Diets ----------------------------------------------------------------------------------------------------


def diets_for(names, diets, totals=None):
    items = [ItemText(name=n) if isinstance(n, str) else n for n in names]
    return check_diets(items, person(diets=diets), DIETS, totals or {})


def test_vegetarian_flags_meat_and_notes_eggs():
    w = diets_for(["Chicken biryani", "Egg curry", "Cucumber raita"], ["vegetarian"])
    reasons = {x.reason: x.items for x in w}
    assert reasons["Contains meat"] == ["Chicken biryani"]
    assert reasons["Contains eggs (may not suit all vegetarians)"] == ["Egg curry"]
    # Biryani already broke a definite rule, so no extra "may contain meat" line for it
    assert not any(x.reason.startswith("May contain meat") for x in w)


def test_vegetarian_maybe_meat_skips_veg_versions():
    w = diets_for(["Biryani", "Veg biryani", "Paneer karahi"], ["vegetarian"])
    assert [(x.reason, x.items) for x in w] == [("May contain meat (often made with meat)", ["Biryani"])]


def test_vegan_flags_dairy_eggs_honey():
    w = diets_for(["Cucumber raita", "Vegetable korma", "Honey lemon tea", "Omelette"], ["vegan"])
    reasons = {x.reason: x.items for x in w}
    assert reasons["Contains dairy"] == ["Cucumber raita"]
    assert reasons["Contains eggs"] == ["Omelette"]
    assert reasons["Contains honey"] == ["Honey lemon tea"]
    assert reasons["Often made with dairy (ghee, cream or yogurt)"] == ["Vegetable korma"]
    assert not any(x.reason.startswith("May contain meat") for x in w)  # "Vegetable" korma is exempt
    assert all(x.diet == "vegan" and x.label == "Vegan" for x in w)


def test_vegan_coconut_milk_is_not_dairy():
    assert diets_for(["Thai curry with coconut milk and tofu"], ["vegan"]) == []


def test_halal_flags_pork_alcohol_and_gelatin():
    w = diets_for(["Bacon sandwich", "Beef in red wine sauce", "Gummy bears", "Chicken karahi"], ["halal"])
    reasons = {x.reason: x.items for x in w}
    assert reasons == {
        "Contains pork": ["Bacon sandwich"],
        "May contain alcohol": ["Beef in red wine sauce"],
        "May contain gelatin (check that it is halal)": ["Gummy bears"],
    }


def test_keto_flags_meals_over_20g_carbs():
    items = [ItemText(name="Rice", carbs_g=56.0), ItemText(name="Cucumber", carbs_g=2.0), ItemText(name="Dal", carbs_g=20.0)]
    over = {"carbs_g": NutrientValue.exact(78)}
    w = check_diets(items, person(diets=["keto"]), DIETS, over)
    assert len(w) == 1 and w[0].diet == "keto" and w[0].label == "Keto / low-carb"
    assert w[0].items == ["Rice", "Dal"]  # biggest carb sources, cucumber (2 g) left out
    assert "78 g" in w[0].reason


@pytest.mark.parametrize("carbs, expected", [(20, 0), (20.5, 1), (8, 0)])
def test_keto_threshold(carbs, expected):
    w = check_diets([ItemText(name="Salad")], person(diets=["keto"]), DIETS, {"carbs_g": NutrientValue.exact(carbs)})
    assert len(w) == expected


def test_keto_without_carb_data_does_not_warn():
    assert check_diets([ItemText(name="Rice")], person(diets=["keto"]), DIETS, {}) == []


def test_diet_ids_match_profile_options():
    assert set(DIETS.diets) == set(OPTIONS.ids("diets"))
