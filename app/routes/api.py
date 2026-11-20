"""JSON API endpoints."""

from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request
from pydantic import ValidationError

from app.llm.client import LLMError
from app.services.image_processing import ImageError, prepare_image
from app.services.profile_calc import ProfileInput, compute_profile
from app.services.recognition import NotFoodError, clean_comment, recognize_food

bp = Blueprint("api", __name__)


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
def analyze():
    """Meal photo (+ optional note) -> detected foods with portion estimates.

    Expects multipart/form-data: `image` (file) and optional `comment` (text).
    The photo is processed in memory and never stored. Rate-limited per IP (see create_app).
    """
    ng = current_app.extensions["ng"]
    settings = ng["settings"]

    upload = request.files.get("image")
    if upload is None or not upload.filename:
        return _error(400, "Please choose a photo to analyze.", code="no_image")

    comment_raw = request.form.get("comment", "")
    if len(comment_raw) > settings.max_comment_chars:
        return _error(400, f"Please keep the note under {settings.max_comment_chars} characters.", code="comment_too_long")

    llm = ng["llm"]
    if llm is None:
        return _error(503, "Photo analysis isn't set up yet (the OpenAI API key is missing).", code="llm_not_configured")

    try:
        image = prepare_image(upload.read(), max_side=settings.image_max_side_px)
    except ImageError as exc:
        return _error(exc.status, str(exc), code="bad_image")

    prompt = ng["prompts"].get("food_recognition")
    try:
        outcome = recognize_food(image, clean_comment(comment_raw, settings.max_comment_chars),
                                 llm=llm, prompt=prompt, trace_id=g.request_id)
    except NotFoodError:
        return _error(422, "We couldn't spot any food in this photo. Try a clearer photo of your meal.", code="not_food")
    except LLMError as exc:
        current_app.logger.warning("LLM error during analysis (request_id=%s): %s", g.request_id, exc)
        status, message = LLM_ERROR_RESPONSES.get(exc.kind, (502, "Something went wrong analyzing the photo."))
        return _error(status, message, code=f"llm_{exc.kind}")

    result = outcome.result
    body = {
        "analysis_id": g.request_id,
        "dish_title": result.dish_title,
        "image_quality": result.image_quality,
        "items": [{"id": f"item{n}", **item.model_dump()} for n, item in enumerate(result.items, start=1)],
        "assumptions": result.assumptions,
    }
    if not settings.is_production:
        call = outcome.call  # handy while developing; hidden from real users
        body["debug"] = {
            "model": call.model, "prompt": f"{call.prompt_name}/{call.prompt_version}", "prompt_hash": call.prompt_hash,
            "latency_ms": call.latency_ms, "input_tokens": call.input_tokens, "output_tokens": call.output_tokens,
            "reasoning_tokens": call.reasoning_tokens, "cost_usd": call.cost_usd, "dropped_items": outcome.dropped_items,
            "image_px": f"{image.width}x{image.height}", "original_kb": round(image.original_bytes / 1024),
            "sent_kb": round(len(image.jpeg) / 1024),
        }
    return jsonify(body)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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
        field = str(err["loc"][0]) if err["loc"] else "_"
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
