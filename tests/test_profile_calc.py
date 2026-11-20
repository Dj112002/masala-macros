"""Profile calculator tests. Expected values are worked out by hand (see docstrings)."""

import pytest
from pydantic import ValidationError

from app.config import BASE_DIR, load_domain_config
from app.services.profile_calc import ProfileInput, compute_profile

CFG = load_domain_config(BASE_DIR / "config")
DEFAULTS = CFG.nutrition_defaults


def calc(**overrides):
    data = {
        "age": 30, "sex": "male", "height_cm": 175, "weight_kg": 70,
        "activity_level": "moderate", "weight_goal": "maintain_weight",
    }
    data.update(overrides)
    profile = ProfileInput.model_validate(data, context={"options": CFG.profile_options})
    return compute_profile(profile, DEFAULTS)


def test_worked_example_male_maintain():
    """BMR = 10*70 + 6.25*175 - 5*30 + 5 = 1648.75; TDEE = 1648.75*1.55 = 2555.6."""
    r = calc()
    assert r.bmi == 22.9
    assert r.bmi_category == "Healthy weight"
    assert r.bmr == 1649
    assert r.tdee == 2556
    t = r.targets
    assert t.calories == 2560          # rounded to nearest 10
    assert t.protein_g == 56           # 0.8 g/kg * 70
    assert t.fat_g == 85               # 30% of 2560 / 9
    assert t.carbs_g == 392            # (2560 - 224 - 768) / 4
    assert t.fiber_g == 36             # 14 per 1000 kcal
    assert t.sodium_mg == 2300
    assert r.rules_applied == [] and r.notes == []


def test_female_and_unspecified_bmr():
    # Female constant is -161: 1648.75 - 5 - 161 = 1482.75
    assert calc(sex="female").bmr == 1483
    # Unspecified uses the average constant (-78): 1648.75 - 5 - 78 = 1565.75
    assert calc(sex="unspecified").bmr == 1566


def test_lose_weight_cuts_15_percent_and_raises_protein():
    r = calc(weight_goal="lose_weight")
    assert r.targets.calories == 2170   # 2555.6 * 0.85 = 2172.3 -> 2170
    assert r.targets.protein_g == 84    # 1.2 g/kg * 70


def test_gain_weight_adds_10_percent():
    assert calc(weight_goal="gain_weight").targets.calories == 2810  # 2555.6 * 1.10 = 2811.2


def test_build_muscle_raises_protein_only():
    r = calc(extra_goals=["build_muscle"])
    assert r.targets.protein_g == 112   # 1.6 g/kg * 70
    assert r.targets.calories == 2560   # calories unchanged (set by weight goal only)


def test_hypertension_lowers_sodium():
    r = calc(conditions=["hypertension"])
    assert r.targets.sodium_mg == 1500
    assert "HYPERTENSION_SODIUM" in r.rules_applied


# ---- Safety rules (GR-4, GR-5, pregnancy) ---------------------------------------

def test_under_18_no_deficit_and_no_adult_bmi_category():
    r = calc(age=15, weight_goal="lose_weight")
    assert "UNDER_18_NO_DEFICIT" in r.rules_applied
    assert r.targets.calories == round(r.tdee, -1)  # maintenance
    assert r.bmi_category is None
    assert any("rough estimates" in n for n in r.notes)


def test_underweight_adult_cannot_get_a_deficit():
    r = calc(weight_kg=50, height_cm=175, weight_goal="lose_weight")  # BMI 16.3
    assert r.bmi_category == "Underweight"
    assert "UNDERWEIGHT_NO_DEFICIT" in r.rules_applied
    assert r.targets.calories == round(r.tdee, -1)


def test_pregnancy_no_deficit():
    r = calc(sex="female", conditions=["pregnancy"], weight_goal="lose_weight")
    assert "PREGNANCY_NO_DEFICIT" in r.rules_applied
    assert r.targets.calories == round(r.tdee, -1)
    assert any("Pregnancy increases" in n for n in r.notes)


def test_calories_never_below_bmr():
    harsh = DEFAULTS.model_copy(update={"weight_goal_calorie_pct": {**DEFAULTS.weight_goal_calorie_pct, "lose_weight": -40}})
    profile = ProfileInput.model_validate(
        {"age": 30, "sex": "male", "height_cm": 175, "weight_kg": 70,
         "activity_level": "sedentary", "weight_goal": "lose_weight"},
        context={"options": CFG.profile_options},
    )
    r = compute_profile(profile, harsh)
    assert "FLOOR_AT_BMR" in r.rules_applied
    assert r.targets.calories == round(r.bmr, -1)


def test_bmi_categories():
    assert calc(weight_kg=80).bmi_category == "Overweight"   # 26.1
    assert calc(weight_kg=95).bmi_category == "Obesity"      # 31.0


# ---- Input validation ----------------------------------------------------------

@pytest.mark.parametrize("field,value", [
    ("age", 0), ("age", 121), ("height_cm", 40), ("weight_kg", 500),
    ("sex", "robot"), ("activity_level", "couch"), ("weight_goal", "fly"),
    ("conditions", ["flu"]), ("extra_goals", ["juggling"]),
])
def test_invalid_inputs_rejected(field, value):
    with pytest.raises(ValidationError):
        calc(**{field: value})


def test_duplicate_list_entries_removed():
    p = ProfileInput.model_validate(
        {"age": 30, "sex": "male", "height_cm": 175, "weight_kg": 70, "activity_level": "moderate",
         "conditions": ["diabetes", "diabetes"]},
        context={"options": CFG.profile_options},
    )
    assert p.conditions == ["diabetes"]
