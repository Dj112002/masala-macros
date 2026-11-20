"""Profile calculations: BMI, BMR, TDEE and daily targets (Architecture §7).

Pure functions: no I/O, no Flask. Easy to unit-test with hand-checked numbers.

Worked example (30-year-old male, 175 cm, 70 kg, moderately active, maintain weight):
    BMI  = 70 / 1.75²                          = 22.9  ("Healthy weight")
    BMR  = 10×70 + 6.25×175 − 5×30 + 5          = 1,649 kcal  (burned at complete rest)
    TDEE = 1,649 × 1.55 (moderate)              = 2,556 kcal  (burned on a normal day)
    Target (maintain, ±0%)                      ≈ 2,560 kcal  (rounded to nearest 10)
    Protein 0.8 g/kg × 70                       = 56 g
    Fat     30% of 2,560 kcal ÷ 9 kcal/g         = 85 g
    Carbs   (2,560 − 56×4 − 85.3×9) ÷ 4 kcal/g   = 392 g
    Fiber   14 g per 1,000 kcal                  = 36 g
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator

from app.config import NutritionDefaults, ProfileOptions

# Mifflin-St Jeor sex constants. "unspecified" uses the average of male (+5) and female (−161).
BMR_SEX_CONSTANT = {"male": 5.0, "female": -161.0, "unspecified": -78.0}

ADULT_AGE = 18
UNDERWEIGHT_BMI = 18.5


class ProfileInput(BaseModel):
    """Fields needed for the calculation. Other profile fields (name, allergies…) are ignored.

    Option ids are validated against config/profile_options.yaml, passed in via
    `ProfileInput.model_validate(data, context={"options": ProfileOptions})`.
    """

    model_config = {"extra": "ignore"}

    age: int = Field(ge=1, le=120)
    sex: Literal["male", "female", "unspecified"]
    height_cm: float = Field(ge=50, le=250)
    weight_kg: float = Field(ge=2, le=400)
    activity_level: str
    weight_goal: str = "maintain_weight"
    extra_goals: list[str] = Field(default_factory=list, max_length=10)
    conditions: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("activity_level", "weight_goal", "extra_goals", "conditions")
    @classmethod
    def _known_option_ids(cls, value, info: ValidationInfo):
        options: ProfileOptions | None = (info.context or {}).get("options")
        if options is None:
            return value
        group = {
            "activity_level": "activity_levels",
            "weight_goal": "weight_goals",
            "extra_goals": "extra_goals",
            "conditions": "conditions",
        }[info.field_name]
        allowed = options.ids(group)
        values = value if isinstance(value, list) else [value]
        unknown = [v for v in values if v not in allowed]
        if unknown:
            raise ValueError(f"unknown option(s): {', '.join(unknown)}")
        return list(dict.fromkeys(value)) if isinstance(value, list) else value  # de-duplicate lists


class DailyTargets(BaseModel):
    calories: int
    protein_g: int
    carbs_g: int
    fat_g: int
    fiber_g: int
    sodium_mg: int


class ProfileResult(BaseModel):
    calc_version: int
    bmi: float
    bmi_category: str | None  # None for under-18s (adult categories don't apply)
    bmr: int
    tdee: int
    targets: DailyTargets
    rules_applied: list[str]  # machine-readable codes, e.g. "UNDER_18_NO_DEFICIT"
    notes: list[str]  # human-readable explanations shown in the UI


def bmi_value(weight_kg: float, height_cm: float) -> float:
    meters = height_cm / 100
    return weight_kg / (meters * meters)


def bmi_category(bmi: float, age: int) -> str | None:
    """WHO adult categories. Not valid for children/teens (they use growth percentiles)."""
    if age < ADULT_AGE:
        return None
    if bmi < UNDERWEIGHT_BMI:
        return "Underweight"
    if bmi < 25:
        return "Healthy weight"
    if bmi < 30:
        return "Overweight"
    return "Obesity"


def bmr_mifflin_st_jeor(weight_kg: float, height_cm: float, age: int, sex: str) -> float:
    return 10 * weight_kg + 6.25 * height_cm - 5 * age + BMR_SEX_CONSTANT[sex]


def _round_to(value: float, step: int) -> int:
    return int(round(value / step) * step)


def compute_profile(p: ProfileInput, d: NutritionDefaults) -> ProfileResult:
    rules: list[str] = []
    notes: list[str] = []

    bmi = bmi_value(p.weight_kg, p.height_cm)
    bmr = bmr_mifflin_st_jeor(p.weight_kg, p.height_cm, p.age, p.sex)
    tdee = bmr * d.activity_factors[p.activity_level]

    # --- Calorie target, with safety rules (GR-4, GR-5) -------------------------
    calorie_pct = d.weight_goal_calorie_pct[p.weight_goal]
    if calorie_pct < 0:
        if p.age < ADULT_AGE:
            calorie_pct = 0
            rules.append("UNDER_18_NO_DEFICIT")
            notes.append("Because you're under 18, we show calories to maintain your weight. "
                         "Growing bodies need enough energy. A doctor can advise on weight goals.")
        elif bmi < UNDERWEIGHT_BMI:
            calorie_pct = 0
            rules.append("UNDERWEIGHT_NO_DEFICIT")
            notes.append("Your BMI is already in the underweight range, so we won't suggest eating less. "
                         "We've set your calories to maintain your weight. "
                         "If you're worried about your weight, a doctor or dietitian can help.")
        elif "pregnancy" in p.conditions:
            calorie_pct = 0
            rules.append("PREGNANCY_NO_DEFICIT")
            notes.append("During pregnancy we don't suggest cutting calories. "
                         "Your doctor or midwife can advise on healthy weight gain.")

    target = tdee * (1 + calorie_pct / 100)
    if target < bmr:
        target = bmr
        rules.append("FLOOR_AT_BMR")
        notes.append("Your calorie target was raised to your BMR, the minimum your body needs at rest.")
    target_kcal = _round_to(target, 10)

    # --- Macros ------------------------------------------------------------------
    applicable = ["default", p.weight_goal, *p.extra_goals]
    protein_per_kg = max(d.protein_g_per_kg.get(goal, 0) for goal in applicable)
    protein_g = protein_per_kg * p.weight_kg
    fat_g = target_kcal * d.fat_pct_of_calories / 100 / 9
    carbs_g = max(0.0, (target_kcal - protein_g * 4 - fat_g * 9) / 4)
    fiber_g = target_kcal / 1000 * d.fiber_g_per_1000_kcal

    if "hypertension" in p.conditions:
        sodium = d.sodium_mg["hypertension"]
        rules.append("HYPERTENSION_SODIUM")
    else:
        sodium = d.sodium_mg["general"]

    if p.age < ADULT_AGE:
        notes.append("For children and teens, calorie needs change a lot with growth, "
                     "so treat these numbers as rough estimates.")
    if "pregnancy" in p.conditions:
        notes.append("Pregnancy increases energy and nutrient needs. These targets don't include "
                     "that extra, so please follow your doctor's or midwife's guidance.")

    return ProfileResult(
        calc_version=d.version,
        bmi=round(bmi, 1),
        bmi_category=bmi_category(bmi, p.age),
        bmr=round(bmr),
        tdee=round(tdee),
        targets=DailyTargets(
            calories=target_kcal,
            protein_g=round(protein_g),
            carbs_g=round(carbs_g),
            fat_g=round(fat_g),
            fiber_g=round(fiber_g),
            sodium_mg=sodium,
        ),
        rules_applied=rules,
        notes=notes,
    )
