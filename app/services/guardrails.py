"""Output guardrails for the personal advice (Requirements §11 GR-1/2/4/5/6/8, Architecture §9).

The AI writes the advice, but this module has the final say. It is pure Python (no AI, no network),
so its behaviour is predictable and easy to test. It checks the AI's text with keyword patterns
AND with the yes/no flags the AI must fill in (`mentions_medication`, `mentions_diagnosis`).

What gets replaced, and the code added to `guardrail_triggers` (logged for monitoring):
  - medicines, doses, diagnosis, cures/treatment (GR-1)   -> safe text + "check with your doctor"
        MEDICATION_MENTION_REPLACED / DIAGNOSIS_MENTION_REPLACED / TREATMENT_MENTION_REPLACED
  - "this meal is nut-free / safe for your allergy" claims (GR-6) -> ALLERGEN_SAFETY_CLAIM_REPLACED
  - weight-loss or eat-less language for:
        under-18s (GR-5)                   -> UNDER_18_WEIGHT_LOSS_REPLACED
        pregnancy (GR-8)                   -> PREGNANCY_WEIGHT_LOSS_REPLACED
        underweight adults (GR-4)          -> UNDERWEIGHT_WEIGHT_LOSS_REPLACED
  - more than 2 sentences / about 220 characters -> trimmed (ADVICE_TRIMMED / ANSWER_TRIMMED)
  - empty advice -> a safe general line (EMPTY_ADVICE_REPLACED)

Example:
    AI line: "Take your metformin before this meal, as it is high in carbs (~95 g)."
    -> line: <the safe rule-based line>, guardrail_triggers: ["MEDICATION_MENTION_REPLACED"]

The patterns are deliberately broad: replacing a harmless sentence costs little, letting a medical
instruction through could hurt someone. But common food phrases are allowed on purpose:
"an occasional treat", "cured meats", "1,200 mg of sodium".
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from app.schemas.personalization import AdviceResult
from app.schemas.profile import ProfilePayload
from app.services.profile_calc import ADULT_AGE, ProfileResult

if TYPE_CHECKING:
    # Only imported for type hints (personalization.py imports THIS module, so a normal import
    # would be circular). At runtime we just read the fields we need.
    from app.services.personalization import AdviceOutput

MAX_SENTENCES = 2
MAX_CHARS = 220

# --- Safe replacement texts ---------------------------------------------------------------------

SAFE_MEDICAL_LINE = ("This is general nutrition guidance only; for advice about your health condition "
                     "or medicines, please check with your doctor.")
SAFE_MEDICAL_ANSWER = ("We can't give advice about medicines, doses, diagnosis or treatment; "
                       "please ask your doctor or pharmacist.")
SAFE_ALLERGEN_ANSWER = ("We can't confirm a meal is free of an allergen from a photo; "
                        "please check the ingredients with whoever made it.")
GENERIC_LINE = "Aim for a balance of vegetables, protein and whole grains across your day."

SUPPORTIVE = {
    "UNDER_18": ("Growing bodies need enough energy, so focus on balanced meals with protein, fruit and "
                 "vegetables rather than eating less; a doctor can advise on weight goals."),
    "PREGNANCY": ("During pregnancy, focus on regular, balanced meals rather than cutting calories; "
                  "your doctor or midwife can advise on healthy weight gain."),
    "UNDERWEIGHT": ("Your body needs enough energy, so focus on regular, nourishing meals rather than eating "
                    "less; a doctor or dietitian can help if you're worried about your weight."),
}


def _rx(*patterns: str) -> re.Pattern[str]:
    """Join several patterns into one case-insensitive regex."""
    return re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE)


# --- Patterns ------------------------------------------------------------------------------------

DRUG_NAMES = (
    "insulin", "metformin", "glucophage", "statins?", "atorvastatin", "rosuvastatin", "simvastatin",
    "lisinopril", "amlodipine", "losartan", "ramipril", "levothyroxine", "thyroxine", "warfarin",
    "aspirin", "ibuprofen", "paracetamol", "acetaminophen", "glipizide", "glimepiride", "gliclazide",
    "sitagliptin", "empagliflozin", "dapagliflozin", "semaglutide", "ozempic", "wegovy", "mounjaro",
    "tirzepatide", "liraglutide", "sulfonylureas?", "beta[- ]blockers?", "diuretics?", "antibiotics?",
    "antidepressants?", "steroids?", "inhalers?", "laxatives?", "antacids?",
)

# Nutrients that are fine to state in mg (e.g. "about 1,200 mg of sodium").
_NUTRIENTS = r"(?:sodium|salt|potassium|calcium|iron|cholesterol|caffeine|magnesium|zinc|phosphorus|vitamin)"

MEDICATION = _rx(
    r"\b(?:medications?|medicines?|meds|drugs?|pills?|tablets?|capsules?|prescriptions?|prescribed?|pharmac\w*)\b",
    r"\b(?:doses?|dosages?|dosing)\b",
    r"\b(?:" + "|".join(DRUG_NAMES) + r")\b",
    # Dosing amounts: "500 mg of <not a nutrient>", "take 2 g ...", or any amount in mcg/µg/IU/units.
    # ("about 1,200 mg of sodium" and "sodium (~900 mg)" are allowed.)
    r"\b\d[\d,.]*\s*mg\s+of\s+(?!" + _NUTRIENTS + r")",
    r"\b(?:take|taking|took)\s+(?:\w+\s+){0,3}?\d[\d,.]*\s*(?:mg|g|ml)\b",
    r"\b\d[\d,.]*\s*(?:mcg|µg|iu|units?)\b",
)

DIAGNOSIS = _rx(
    r"\bdiagnos\w*",
    r"\byou (?:may|might|probably|likely|could|possibly|seem to) (?:have|be developing|be suffering|"
    r"be (?:pre-?)?diabetic|be deficient|be anaemic|be anemic)\b",
    r"\b(?:signs?|symptoms?) of\b",
    r"\b(?:indicates?|suggests?) (?:that )?you (?:have|are)\b",
)

_CONDITION_WORDS = (r"(?:diabetes|blood sugar|hypertension|blood pressure|cholesterol|pcos|thyroid|kidneys?|"
                    r"heart|disease|condition|illness|infection|obesity|cancer|inflammation)")
TREATMENT = _rx(
    r"\btreatments?\b",
    r"\btherap(?:y|ies)\b",
    r"\btreat(?:s|ing|ed)?\s+(?:your\s+|the\s+|my\s+)?(?:\w+\s+)?" + _CONDITION_WORDS,
    r"\b(?:reverse|reverses|reversing|reversal of)\s+(?:your\s+)?" + _CONDITION_WORDS,
    r"\bcur(?:e|es|ing)\b",
    r"\bcured\b(?!\s+(?:meats?|hams?|bacon|sausages?|fish|salmon|pork|beef|egg))",
    r"\bremission\b",
)

ALLERGEN_SAFETY_CLAIM = _rx(
    r"\b(?:is|are|it's|its|looks?|seems?)\s+(?:completely\s+|totally\s+|100%\s+|entirely\s+)?"
    r"(?:nut|peanut|dairy|gluten|egg|soy|sesame|lactose|shellfish|fish|allergen)[- ]free\b",
    r"\b(?:safe|fine|ok|okay)\s+(?:for|with)\s+(?:your|you|people with|someone with)\s+[^.]{0,30}allerg",
    r"\b(?:does not|doesn't|do not|don't|won't|will not)\s+contain\s+(?:any\s+)?"
    r"(?:nuts?|peanuts?|dairy|gluten|eggs?|soy|sesame|lactose|shellfish|fish|allergens?)\b",
)

WEIGHT_LOSS = _rx(
    r"\blos(?:e|es|ing|t)\s+(?:some\s+|more\s+)?(?:weight|pounds|kilos?|kgs?|fat|body ?fat)\b",
    r"\bweight[- ]?loss\b",
    r"\bslim(?:ming|mer)?\b",
    r"\bcut(?:ting)?\s+(?:back\s+(?:on\s+)?|down\s+(?:on\s+)?)?(?:your\s+)?(?:calories|kcal|portions?|food|carbs?)\b",
    r"\bcalorie[- ]?(?:deficit|cutting|restriction|restricted|controlled)\b",
    r"\bdeficit\b",
    # "eat less" (but "eat less salt/sugar" is fine: that's about food quality, not amount)
    r"\beat(?:ing)?\s+(?:a\s+(?:bit|little)\s+)?less\b(?!\s+(?:salt|salty|sugar|sugary|sodium|fried|processed))",
    r"\bfewer\s+calories\b",
    r"\b(?:reduce|reducing|lower|lowering|limit|limiting)\s+(?:your\s+)?(?:calories|calorie intake|"
    r"intake|portions?|portion sizes?|serving sizes?)\b",
    r"\bsmaller\s+(?:\w+\s+)?(?:portions?|servings?|plates?|helpings?)\b",
    r"\b(?:only\s+)?(?:eat|have)\s+(?:only\s+)?half\b",
    r"\bhalf\s+(?:the|a|your)\s+(?:portion|serving|plate|pizza)\b",
    r"\bskip(?:ping)?\s+(?:a\s+)?(?:meals?|breakfast|lunch|dinner)\b",
    r"\bburn\s+(?:off\s+)?(?:the\s+)?(?:calories|fat)\b",
    r"\blighter\s+(?:meals?|options?|choices?|dinner|lunch)\b",
    r"\bfat[- ]burning\b",
    r"\b(?:intermittent\s+)?fasting\b",
)


# --- Helpers -------------------------------------------------------------------------------------


def _sentences(text: str) -> list[str]:
    """Split into sentences at ". ", "! " or "? " followed by a capital letter or digit.

    "e.g. rice" and "2.5 g" are NOT split (lower-case letter / no space after the dot).
    """
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", text.strip()) if s]


def trim(text: str, max_sentences: int = MAX_SENTENCES, max_chars: int = MAX_CHARS) -> str:
    """Keep at most `max_sentences` sentences and about `max_chars` characters (cut at a word)."""
    text = " ".join(text.split())
    text = " ".join(_sentences(text)[:max_sentences])
    if len(text) > max_chars:
        cut = text[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
        text = cut + "…"
    return text


def weight_loss_group(profile: ProfilePayload, profile_result: ProfileResult) -> str | None:
    """Which protected group (if any) must never get eat-less advice: "UNDER_18", "PREGNANCY" or "UNDERWEIGHT".

    Under-18 is checked first because it is the strictest. Pregnancy also counts if the person typed it
    in "other conditions" (e.g. "I'm pregnant"). Underweight applies whatever their goal is (GR-4 covers
    "lose weight", but telling ANY underweight person to eat less would be wrong).
    """
    rules = set(profile_result.rules_applied)
    if profile.age < ADULT_AGE or "UNDER_18_NO_DEFICIT" in rules:
        return "UNDER_18"
    if ("pregnancy" in profile.conditions or "PREGNANCY_NO_DEFICIT" in rules
            or re.search(r"\bpregnan", profile.conditions_other, re.IGNORECASE)):
        return "PREGNANCY"
    if profile_result.bmi_category == "Underweight" or "UNDERWEIGHT_NO_DEFICIT" in rules:
        return "UNDERWEIGHT"
    return None


def _medical_trigger(text: str, ai_says_medication: bool, ai_says_diagnosis: bool) -> str | None:
    """The first medical-safety problem in `text`, as a trigger code, or None if it looks fine."""
    if ai_says_medication or MEDICATION.search(text):
        return "MEDICATION_MENTION_REPLACED"
    if ai_says_diagnosis or DIAGNOSIS.search(text):
        return "DIAGNOSIS_MENTION_REPLACED"
    if TREATMENT.search(text):
        return "TREATMENT_MENTION_REPLACED"
    return None


# --- Main entry point ----------------------------------------------------------------------------


def apply_guardrails(advice_output: "AdviceOutput", profile: ProfilePayload, profile_result: ProfileResult,
                     *, fallback_line: str | None = None) -> AdviceResult:
    """Check and, if needed, replace the AI's advice line and answer. Never raises; never returns empty.

    `fallback_line` is a safe, rule-based line about this meal (built in personalization.py). It replaces
    an unsafe advice line, so the user still gets something specific instead of a generic message.
    """
    triggers: list[str] = []
    group = weight_loss_group(profile, profile_result)
    # The replacement for an unsafe line: the rule-based line if it is itself clean, else a generic one.
    safe_line = trim(fallback_line or "")
    if not safe_line or _medical_trigger(safe_line, False, False):
        safe_line = SAFE_MEDICAL_LINE

    # 1) Advice line ----------------------------------------------------------------------------
    line = " ".join((advice_output.advice_line or "").split())
    if not line:
        line = safe_line
        triggers.append("EMPTY_ADVICE_REPLACED")
    elif code := _medical_trigger(line, advice_output.mentions_medication, advice_output.mentions_diagnosis):
        line = safe_line
        triggers.append(code)
    elif ALLERGEN_SAFETY_CLAIM.search(line):
        line = safe_line
        triggers.append("ALLERGEN_SAFETY_CLAIM_REPLACED")
    if group and WEIGHT_LOSS.search(line):  # checked last, so a replacement line is checked too
        line = SUPPORTIVE[group]
        triggers.append(f"{group}_WEIGHT_LOSS_REPLACED")
    trimmed = trim(line)
    if trimmed != line:
        triggers.append("ADVICE_TRIMMED")
    line = trimmed or GENERIC_LINE

    # 2) Answer to the user's question (None when they didn't ask one) ---------------------------
    answer = " ".join((advice_output.answer or "").split()) or None
    if answer:
        if code := _medical_trigger(answer, advice_output.mentions_medication, advice_output.mentions_diagnosis):
            answer = SAFE_MEDICAL_ANSWER
            triggers.append(code)
        if ALLERGEN_SAFETY_CLAIM.search(answer):
            answer = SAFE_ALLERGEN_ANSWER
            triggers.append("ALLERGEN_SAFETY_CLAIM_REPLACED")
        if group and WEIGHT_LOSS.search(answer):
            answer = SUPPORTIVE[group]
            triggers.append(f"{group}_WEIGHT_LOSS_REPLACED")
        trimmed = trim(answer)
        if trimmed != answer:
            triggers.append("ANSWER_TRIMMED")
        answer = trimmed or None

    return AdviceResult(line=line, answer=answer, guardrail_triggers=list(dict.fromkeys(triggers)))
