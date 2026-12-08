"""JSON API endpoints (contracts: Architecture.md §17).

    GET  /health               is the app alive? (no external calls)
    POST /api/profile/compute  BMI, BMR, daily targets (stateless)
    POST /api/analyze          photo -> foods -> nutrition -> personal advice   (paid, rate-limited)
    POST /api/lookup           nutrition for one food the user typed (rename/add item)
    POST /api/advice           fresh advice + warnings after the user edits portions/items
    POST /api/feedback         the user's corrections, stored anonymously (OPS-6)
"""

from __future__ import annotations

import functools
import json
import time

from flask import Blueprint, current_app, g, jsonify, request
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.llm.client import LLMError
from app.schemas.nutrition import NUTRIENT_KEYS, NutrientValue
from app.schemas.profile import ProfilePayload
from app.services.image_processing import ImageError, prepare_image
from app.services.nutrition.lookup import NutritionLookup
from app.services.nutrition.math import add_up, scale
from app.services.personalization import build_meal_summary, meal_item, personalize
from app.services.profile_calc import ProfileInput, compute_profile
from app.services.recognition import NotFoodError, clean_comment, recognize_food

bp = Blueprint("api", __name__)

DISCLAIMER = "Estimates only, not medical advice."


def traced(name: str):
    """Make the whole request one Langfuse trace (a no-op when Langfuse isn't configured).

    The trace id is our request id, which is also the `analysis_id` the browser gets back, so
    /api/feedback can later attach the user's corrections to the right trace.
    """
    def decorator(view):
        @functools.wraps(view)
        def wrapper(*args, **kwargs):
            ng = current_app.extensions["ng"]
            prompts = ng["prompts"]
            tags = [f"recognition:{prompts.active_version('food_recognition')}",
                    f"advice:{prompts.active_version('advice')}"]
            with ng["tracer"].request(name, trace_id=g.request_id, tags=tags) as root:
                g.trace_root = root
                response = current_app.make_response(view(*args, **kwargs))
                if response.status_code >= 400:
                    root.update(level="WARNING" if response.status_code < 500 else "ERROR",
                                status_message=f"HTTP {response.status_code}")
                return response
        return wrapper
    return decorator


@bp.get("/health")
def health():
    """Liveness/readiness check for Docker and the hosting platform.

    Deliberately does NOT call external APIs (cost and latency); it only reports
    whether they are configured. Details are hidden in production.
    """
    ng = current_app.extensions["ng"]
    settings = ng["settings"]

    body: dict = {"status": "ok", "version": settings.app_version}
    if not settings.is_production:
        body["env"] = settings.app_env
        body["model"] = settings.openai_model
        body["checks"] = {
            "config_files": "ok",  # validated at startup; app would not boot otherwise
            "trusted_domains": len(ng["domain"].trusted_sources.all_domains),
            "api_keys": {
                name: ("configured" if ok else "missing")
                for name, ok in settings.api_key_status().items()
            },
        }
    return jsonify(body)


@bp.post("/api/profile/compute")
def profile_compute():
    """Calculate BMI, BMR, TDEE and daily targets from profile basics.

    Stateless: nothing is stored. The browser keeps the profile (localStorage).
    The name is never needed here, and is ignored if sent.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error(400, "Please send the profile as a JSON object.")

    domain = current_app.extensions["ng"]["domain"]
    try:
        profile = ProfileInput.model_validate(data, context={"options": domain.profile_options})
    except ValidationError as exc:
        return _error(422, "Some profile details need fixing.", fields=_friendly_field_errors(exc))

    result = compute_profile(profile, domain.nutrition_defaults)
    return jsonify(result.model_dump())


# What users see when the AI step fails (kind -> HTTP status, message).
LLM_ERROR_RESPONSES = {
    "timeout": (504, "The analysis took too long. Please try again."),
    "rate_limited": (503, "Our AI service is busy right now. Please try again in a minute."),
    "auth": (503, "Photo analysis isn't configured correctly. Please contact the site owner."),
    "refused": (422, "This photo couldn't be analyzed. Please try a different photo of your meal."),
    "bad_output": (502, "We couldn't read the analysis. Please try again."),
    "unavailable": (502, "Our AI service is unavailable right now. Please try again shortly."),
}


@bp.post("/api/analyze")
@traced("analyze")
def analyze():
    """Meal photo (+ optional note, + optional profile) -> foods, nutrition and personal advice.

    Steps: validate -> recognize foods (vision AI) -> look up nutrition for every food in parallel
    -> add up the eaten portions -> (with a profile) targets, allergen/diet warnings and advice.
    The photo is processed in memory and never stored. Rate-limited per IP (see create_app).
    """
    started = time.perf_counter()
    ng = current_app.extensions["ng"]
    settings, domain = ng["settings"], ng["domain"]

    upload = request.files.get("image")
    if upload is None or not upload.filename:
        return _error(400, "Please choose a photo to analyze.", code="no_image")

    comment_raw = request.form.get("comment", "")
    if len(comment_raw) > settings.max_comment_chars:
        return _error(400, f"Please keep the note under {settings.max_comment_chars} characters.", code="comment_too_long")

    # Validate the profile BEFORE spending money on AI calls.
    profile = None
    if request.form.get("profile"):
        try:
            profile = _parse_profile(json.loads(request.form["profile"]))
        except (json.JSONDecodeError, TypeError):
            return _error(422, "The profile couldn't be read. Please re-save it on the Profiles page.", code="profile_invalid")
        except ValidationError as exc:
            return _error(422, "Some profile details need fixing. Please check the Profiles page.",
                          code="profile_invalid", fields=_friendly_field_errors(exc))

    llm = ng["llm"]
    if llm is None:
        return _error(503, "Photo analysis isn't set up yet (the OpenAI API key is missing).", code="llm_not_configured")

    tracer = ng["tracer"]
    with tracer.span("prepare_image") as span:
        try:
            image = prepare_image(upload.read(), max_side=settings.image_max_side_px)
        except ImageError as exc:
            return _error(exc.status, str(exc), code="bad_image")
        span.update(output={"format": image.original_format, "px": f"{image.width}x{image.height}",
                            "kb_sent": round(len(image.jpeg) / 1024)})

    comment = clean_comment(comment_raw, settings.max_comment_chars)
    try:
        outcome = recognize_food(image, comment, llm=llm, prompt=ng["prompts"].get("food_recognition"),
                                 trace_id=g.request_id)
    except NotFoodError:
        return _error(422, "We couldn't spot any food in this photo. Try a clearer photo of your meal.", code="not_food")
    except LLMError as exc:
        current_app.logger.warning("LLM error during analysis (request_id=%s): %s", g.request_id, exc)
        status, message = LLM_ERROR_RESPONSES.get(exc.kind, (502, "Something went wrong analyzing the photo."))
        return _error(status, message, code=f"llm_{exc.kind}")
    result = outcome.result

    # Nutrition for every detected food, in parallel. foods[i] belongs to result.items[i] (None = not found).
    lookup_started = time.perf_counter()
    with tracer.span("nutrition_lookup", input={"foods": [i.dish_key or i.name for i in result.items]}) as span:
        foods = ng["nutrition"].lookup_many([NutritionLookup.query_from_item(i) for i in result.items],
                                            trace_id=g.request_id)
        span.update(output={"sources": [f.source_type if f else None for f in foods]})
    lookup_ms = round((time.perf_counter() - lookup_started) * 1000)

    eaten = [(item, food) for item, food in zip(result.items, foods) if item.likely_eaten]
    totals = add_up(scale(food.per_100g, item.est_grams) for item, food in eaten if food is not None)

    body = {
        "analysis_id": g.request_id,
        "dish_title": result.dish_title,
        "image_quality": result.image_quality,
        "assumptions": result.assumptions,
        "items": [{"id": f"item{n}", **item.model_dump(), "nutrition": food.model_dump() if food else None}
                  for n, (item, food) in enumerate(zip(result.items, foods), start=1)],
        "totals": _dump(totals),
        "targets": None,
        "pct_of_daily": None,
        "personalization": None,
        "disclaimer": DISCLAIMER,
    }

    if profile is not None:
        # Items without nutrition stay in the list (empty nutrients) so allergen checks still see them.
        meal_items = [meal_item(item.name, item.est_grams, food.per_100g if food else {}, _item_notes(item))
                      for item, food in eaten]
        body.update(_personalize(profile, result.dish_title, meal_items, totals, comment,
                                 meal_assumptions=result.assumptions,
                                 usda_queries={item.name: item.usda_query for item, _ in eaten}))

    # What the trace shows as the result of this analysis (no personal data: see observability/tracing.py)
    g.trace_root.update(output={
        "dish": result.dish_title,
        "items": [{"food": i.dish_key, "grams": i.est_grams, "eaten": i.likely_eaten,
                   "source": f.source_type if f else None} for i, f in zip(result.items, foods)],
        "kcal": round(totals["kcal"].value) if "kcal" in totals else None,
        "personalized": profile is not None,
    })

    if not settings.is_production:
        call = outcome.call  # handy while developing; hidden from real users
        sources = [f"{f.source_type}{' (saved)' if f.from_cache else ''}" if f else "not found" for f in foods]
        body["debug"] = {
            "model": call.model, "recognition_prompt": f"{call.prompt_name}/{call.prompt_version}",
            "recognition_ms": call.latency_ms, "lookup_ms": lookup_ms,
            "total_ms": round((time.perf_counter() - started) * 1000),
            "nutrition_sources": ", ".join(sources),
            **_cost_summary(ng, g.request_id),
            "langfuse_trace": tracer.trace_url(g.request_id),
            "image_px": f"{image.width}x{image.height}", "sent_kb": round(len(image.jpeg) / 1024),
        }
    return jsonify(body)


@bp.post("/api/lookup")
@traced("lookup")
def lookup():
    """Nutrition for one food the user typed (renamed or added item). Request/response: Architecture §17."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error(400, "Please send a JSON object.")
    name = data.get("name")
    usda_query = data.get("usda_query")
    composite = data.get("is_composite_dish")
    if not isinstance(name, str) or not (1 <= len(name.strip()) <= 80):
        return _error(422, "Please enter a food name (up to 80 characters).", code="invalid_name")
    if usda_query is not None and (not isinstance(usda_query, str) or len(usda_query) > 80):
        return _error(422, "usda_query must be text up to 80 characters.", code="invalid_query")
    if composite not in (None, True, False):
        return _error(422, "is_composite_dish must be true, false or null.", code="invalid_flag")

    food = current_app.extensions["ng"]["nutrition"].lookup_by_name(
        name.strip(), usda_query=usda_query, is_composite_dish=composite, trace_id=g.request_id)
    return jsonify({"nutrition": food.model_dump() if food else None})


class AdviceItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    grams: float = Field(ge=0, le=3000)
    per_100g: dict[str, NutrientValue] | None = None   # None = no nutrition found (still checked for allergens)
    assumptions: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("per_100g")
    @classmethod
    def _known_keys(cls, value):
        if value is not None and set(value) - set(NUTRIENT_KEYS):
            raise ValueError(f"unknown nutrient keys: {sorted(set(value) - set(NUTRIENT_KEYS))}")
        return value


class AdviceRequest(BaseModel):
    dish_title: str = Field(default="", max_length=120)
    question: str | None = Field(default=None, max_length=1000)
    items: list[AdviceItemIn] = Field(min_length=1, max_length=20)
    profile: dict


@bp.post("/api/advice")
@traced("advice_refresh")
def advice():
    """Fresh advice + allergen/diet warnings after the user edited the meal (called ~1.5 s after edits stop)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error(400, "Please send a JSON object.")
    try:
        req = AdviceRequest.model_validate(data)
        profile = _parse_profile(req.profile)
    except ValidationError as exc:
        return _error(422, "The advice request couldn't be read.", code="invalid_request",
                      fields=_friendly_field_errors(exc))

    settings = current_app.extensions["ng"]["settings"]
    question = clean_comment(req.question, settings.max_comment_chars)
    meal_items = [meal_item(i.name, i.grams, i.per_100g or {}, i.assumptions) for i in req.items]
    totals = add_up(scale(i.per_100g, i.grams) for i in req.items if i.per_100g)
    return jsonify(_personalize(profile, req.dish_title or "Your meal", meal_items, totals, question))


@bp.post("/api/feedback")
def feedback():
    """Store the user's corrections (e.g. rice 160 g -> 220 g). Anonymous: no profile, photo or note."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return _error(400, "Please send a JSON object.")
    ng = current_app.extensions["ng"]
    try:
        stored = ng["feedback"].add_events(data.get("analysis_id"), data.get("events"))
    except ValidationError as exc:
        return _error(422, "The feedback couldn't be read.", code="invalid_feedback", fields=_friendly_field_errors(exc))
    # Attach the corrections to the analysis trace in Langfuse (OPS-6), e.g.
    # score "user_corrections" = 3, comment "portion_change: Rice 160 -> 220; remove: Jalebi".
    if stored:
        events = data["events"]
        comment = "; ".join(
            f"{e['type']}: {e['item']}" + (f" {e.get('before')} -> {e.get('after')}" if e.get("before") or e.get("after") else "")
            for e in events)[:500]
        ng["tracer"].score(trace_id=data["analysis_id"], name="user_corrections", value=stored, comment=comment)
    return "", 204


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_profile(data) -> ProfilePayload:
    """Validate the profile the browser sent (ids checked against config/profile_options.yaml)."""
    domain = current_app.extensions["ng"]["domain"]
    return ProfilePayload.model_validate(data, context={"options": domain.profile_options})


def _personalize(profile: ProfilePayload, dish_title: str, meal_items, totals, question: str, *,
                 meal_assumptions=(), usda_queries=None) -> dict:
    """Targets, % of daily needs, allergen/diet warnings and the advice line, as response fields.

    The server always recomputes targets from the profile; it never trusts numbers from the browser.
    """
    ng = current_app.extensions["ng"]
    domain = ng["domain"]
    targets = compute_profile(profile, domain.nutrition_defaults)
    meal = build_meal_summary(dish_title, meal_items, totals, targets.targets, meal_assumptions)
    with ng["tracer"].span("personalization") as span:
        result = personalize(meal, profile, targets, question, llm=ng["llm"], prompt=ng["prompts"].get("advice"),
                             allergen_keywords=domain.allergens.allergens, diet_rules=ng["diet_rules"],
                             options=domain.profile_options, trace_id=g.request_id, usda_queries=usda_queries)
        # Counts and rule codes only: which allergen/condition is personal data.
        span.update(output={"allergen_warnings": len(result.allergen_warnings),
                            "diet_warnings": len(result.diet_warnings),
                            "answered_question": result.advice.answer is not None,
                            "guardrail_triggers": result.advice.guardrail_triggers})
    return {"targets": targets.targets.model_dump(), "totals": _dump(totals),
            "pct_of_daily": meal.pct_of_daily, "personalization": result.model_dump()}


def _item_notes(item) -> list[str]:
    # Same format the browser sends to /api/advice, so both paths give the advice step the same input.
    return [f"Cooking method: {item.cooking_method}"] if item.cooking_method else []


def _dump(nutrients: dict[str, NutrientValue]) -> dict:
    return {key: value.model_dump() for key, value in nutrients.items()}


def _cost_summary(ng, trace_id: str) -> dict:
    """LLM calls and their cost for this request (Tavily searches are logged separately)."""
    s = ng["call_log"].trace_summary(trace_id)
    return {"llm_calls": s["llm_calls"], "llm_cost_usd": s["cost_usd"],
            "llm_calls_by_prompt": ", ".join(f"{k}×{v}" for k, v in s["by_prompt"].items())}


def _error(status: int, message: str, **extra):
    body = {"status": status, "message": message, "request_id": g.get("request_id"), **extra}
    return jsonify({"error": body}), status


def _friendly_field_errors(exc: ValidationError) -> dict[str, str]:
    """Turn Pydantic's technical errors into short messages the form can show per field.

    Example: {"type": "less_than_equal", "loc": ("age",), "ctx": {"le": 120}}
             -> {"age": "Must be at most 120."}
    """
    messages: dict[str, str] = {}
    for err in exc.errors():
        field = ".".join(str(p) for p in err["loc"]) if err["loc"] else "_"
        ctx = err.get("ctx") or {}
        kind = err["type"]
        if kind == "missing":
            msg = "This field is required."
        elif kind in ("greater_than_equal", "greater_than"):
            msg = f"Must be at least {ctx.get('ge', ctx.get('gt'))}."
        elif kind in ("less_than_equal", "less_than"):
            msg = f"Must be at most {ctx.get('le', ctx.get('lt'))}."
        elif kind.startswith("int_"):
            msg = "Please enter a whole number."
        elif kind.startswith("float_"):
            msg = "Please enter a number."
        elif kind == "literal_error":
            msg = "Please choose one of the options."
        elif kind == "value_error":
            msg = str(ctx.get("error", err["msg"]))
        else:
            msg = err["msg"]
        messages.setdefault(field, msg)
    return messages
