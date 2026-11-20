"""JSON API endpoints."""

from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request
from pydantic import ValidationError

from app.services.profile_calc import ProfileInput, compute_profile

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
