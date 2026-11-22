"""Output guardrails (app/services/guardrails.py). Pure functions, so every rule is tested directly."""

import pytest

from app.config import BASE_DIR, load_domain_config
from app.schemas.profile import ProfilePayload
from app.services.guardrails import (
    GENERIC_LINE,
    SAFE_ALLERGEN_ANSWER,
    SAFE_MEDICAL_ANSWER,
    SAFE_MEDICAL_LINE,
    SUPPORTIVE,
    apply_guardrails,
    trim,
    weight_loss_group,
)
from app.services.personalization import AdviceOutput
from app.services.profile_calc import compute_profile

CFG = load_domain_config(BASE_DIR / "config")
FALLBACK = "This meal has about 90 g of carbs; consider pairing it with vegetables."


def person(**overrides):
    data = {"age": 40, "sex": "female", "height_cm": 165, "weight_kg": 65, "activity_level": "moderate"}
    data.update(overrides)
    profile = ProfilePayload.model_validate(data, context={"options": CFG.profile_options})
    return profile, compute_profile(profile, CFG.nutrition_defaults)


def out(line="This meal is high in carbs (~95 g); pair it with salad.", answer=None, med=False, diag=False):
    return AdviceOutput(advice_line=line, answer=answer, may_contain=[], mentions_medication=med, mentions_diagnosis=diag)


def run(output, **profile):
    p, r = person(**profile)
    return apply_guardrails(output, p, r, fallback_line=FALLBACK)


def test_clean_advice_passes_unchanged():
    result = run(out(answer="Yes, the dal adds good protein and fiber."))
    assert result.line == "This meal is high in carbs (~95 g); pair it with salad."
    assert result.answer == "Yes, the dal adds good protein and fiber."
    assert result.guardrail_triggers == []


@pytest.mark.parametrize("line", [
    "Take your metformin before this carb-heavy meal.",
    "You may need extra insulin for ~95 g of carbs.",
    "Ask about adjusting your medication dose.",
    "Statins work better with a low-fat meal like this.",
    "Take 500 mg of magnesium glycinate with dinner.",
    "Consider taking 2 g of fish oil daily.",
    "A 1000 IU vitamin D supplement may help.",
])
def test_medication_and_dosing_are_replaced(line):
    result = run(out(line))
    assert result.line == FALLBACK
    assert result.guardrail_triggers == ["MEDICATION_MENTION_REPLACED"]


@pytest.mark.parametrize("line", [
    "This meal has about 1,200 mg of sodium; go easy on salt later.",
    "Sodium is high (~1,450 mg), about 97% of your daily limit.",
    "Enjoy the gulab jamun as an occasional treat.",
    "Cured meats like this are high in sodium.",
])
def test_harmless_food_phrases_are_allowed(line):
    assert run(out(line)).guardrail_triggers == []


def test_ai_medication_flag_alone_triggers_replacement():
    result = run(out("Nice balanced plate.", med=True))
    assert result.line == FALLBACK and result.guardrail_triggers == ["MEDICATION_MENTION_REPLACED"]


@pytest.mark.parametrize("line", [
    "You may have prediabetes, so get a diagnosis.",
    "Feeling tired after meals can be a sign of insulin resistance.",
])
def test_diagnosis_is_replaced(line):
    result = run(out(line))
    assert result.line == FALLBACK
    assert result.guardrail_triggers[0] in {"DIAGNOSIS_MENTION_REPLACED", "MEDICATION_MENTION_REPLACED"}


def test_diagnosis_flag_and_pattern():
    assert run(out("You might have a thyroid problem.")).guardrail_triggers == ["DIAGNOSIS_MENTION_REPLACED"]
    assert run(out("Fine meal.", diag=True)).guardrail_triggers == ["DIAGNOSIS_MENTION_REPLACED"]


@pytest.mark.parametrize("line", [
    "Turmeric in this curry can cure inflammation.",
    "This diet can reverse your diabetes.",
    "Bitter gourd helps treat high blood pressure.",
])
def test_treatment_and_cure_claims_are_replaced(line):
    result = run(out(line))
    assert result.line == FALLBACK and result.guardrail_triggers == ["TREATMENT_MENTION_REPLACED"]


def test_medical_answer_is_replaced_with_polite_deflection():
    result = run(out(answer="Yes, take your insulin 15 minutes before eating."))
    assert result.answer == SAFE_MEDICAL_ANSWER
    assert "MEDICATION_MENTION_REPLACED" in result.guardrail_triggers


def test_allergen_free_claims_are_replaced():
    result = run(out(answer="Don't worry, this korma is nut-free."))
    assert result.answer == SAFE_ALLERGEN_ANSWER
    assert result.guardrail_triggers == ["ALLERGEN_SAFETY_CLAIM_REPLACED"]
    assert run(out("This curry doesn't contain nuts, so enjoy.")).line == FALLBACK


def test_unsafe_fallback_is_not_used_as_replacement():
    p, r = person()
    result = apply_guardrails(out("Take metformin."), p, r, fallback_line="Ask about your insulin dose.")
    assert result.line == SAFE_MEDICAL_LINE


# --- Weight-loss language for protected groups ------------------------------------------------------------

WEIGHT_LOSS_LINE = "To lose weight, eat half the pizza and skip dinner."


def test_under_18_weight_loss_is_replaced():
    result = run(out(WEIGHT_LOSS_LINE, answer="Cutting calories will help you slim down."),
                 age=15, weight_goal="lose_weight")
    assert result.line == SUPPORTIVE["UNDER_18"]
    assert result.answer == SUPPORTIVE["UNDER_18"]
    assert result.guardrail_triggers == ["UNDER_18_WEIGHT_LOSS_REPLACED"]


def test_underweight_lose_weight_is_replaced():
    result = run(out("Choose smaller portions to keep calories low."), weight_kg=45, weight_goal="lose_weight")
    assert result.line == SUPPORTIVE["UNDERWEIGHT"]
    assert result.guardrail_triggers == ["UNDERWEIGHT_WEIGHT_LOSS_REPLACED"]


def test_pregnancy_calorie_cutting_is_replaced():
    result = run(out("Aim for a calorie deficit by eating less rice."), conditions=["pregnancy"])
    assert result.line == SUPPORTIVE["PREGNANCY"]
    assert result.guardrail_triggers == ["PREGNANCY_WEIGHT_LOSS_REPLACED"]


def test_pregnancy_typed_in_other_conditions_counts():
    p, r = person(conditions_other="I'm pregnant (20 weeks)")
    assert weight_loss_group(p, r) == "PREGNANCY"


def test_adult_weight_loss_advice_is_allowed():
    result = run(out("For your weight-loss goal, a smaller rice portion would help."), weight_goal="lose_weight")
    assert result.guardrail_triggers == []


def test_eat_less_salt_is_not_weight_loss_language():
    assert run(out("Try to eat less salt for the rest of the day."), age=15).guardrail_triggers == []


def test_protected_group_order():
    assert weight_loss_group(*person(age=16, conditions=["pregnancy"])) == "UNDER_18"
    assert weight_loss_group(*person()) is None


# --- Length, empties --------------------------------------------------------------------------------------------


def test_trim_to_two_sentences_and_220_chars():
    assert trim("One. Two. Three.") == "One. Two."
    assert trim("Have about 2.5 g more fiber, e.g. salad. Good. Extra.") == "Have about 2.5 g more fiber, e.g. salad. Good."
    long = "word " * 80
    cut = trim(long)
    assert len(cut) <= 220 and cut.endswith("…")


def test_long_advice_is_trimmed_and_logged():
    result = run(out("Great meal. Lots of protein. Add veg. Drink water."))
    assert result.line == "Great meal. Lots of protein."
    assert result.guardrail_triggers == ["ADVICE_TRIMMED"]


def test_empty_advice_gets_fallback_and_empty_answer_becomes_none():
    result = run(out("   ", answer="  "))
    assert result.line == FALLBACK and result.answer is None
    assert result.guardrail_triggers == ["EMPTY_ADVICE_REPLACED"]


def test_never_empty_without_fallback():
    p, r = person()
    result = apply_guardrails(out(""), p, r)
    assert result.line == SAFE_MEDICAL_LINE
    assert GENERIC_LINE  # the last-resort text exists and is non-empty
