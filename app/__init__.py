"""Masala Macros (Nutrition Guide project): Flask application factory.

`create_app()` builds every service ONCE at startup and stores it in `app.extensions["ng"]`:

    settings, domain (YAML config), prompts, llm, call_log,
    db (SQLAlchemy sessions), nutrition (lookup chain), feedback, diet_rules, limiter

Routes then use `current_app.extensions["ng"]["nutrition"]` etc. Tests pass fakes (e.g. `llm_client=FakeLLM(...)`).
"""

from __future__ import annotations

import logging
import uuid

from flask import Flask, g
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import BASE_DIR, Settings, load_domain_config
from app.db import init_db
from app.errors import register_error_handlers
from app.llm.client import CallLog, LLMClient, OpenAILLMClient
from app.llm.prompts import PromptRegistry
from app.llm.traced import TracedLLM
from app.observability.tracing import Tracer
from app.security import apply_security_headers
from app.services.allergens import load_diet_rules
from app.models import FeedbackEvent, FoodItem, LookupMiss
from app.services.feedback import FeedbackRepo, copy_old_feedback
from app.services.nutrition.estimate import estimate_with_llm
from app.services.nutrition.food_table import FoodTable
from app.services.nutrition.lookup import NutritionLookup
from app.services.nutrition.matcher import UsdaMatcher
from app.services.nutrition.reconcile import domain_names
from app.services.nutrition.usda_client import UsdaClient
from app.services.nutrition.web_search import WebNutritionFinder


# Brand shown in the header, page titles and About page. Change it here only.
APP_NAME = "Masala Macros"
APP_TAGLINE = "Desi food, real numbers."


def create_app(settings: Settings | None = None, *, llm_client: LLMClient | None = None,
               usda_client: UsdaClient | None = None, web_finder=None, tracer: Tracer | None = None) -> Flask:
    """Build the app. Tests pass fakes (`llm_client`, `usda_client`, `web_finder`, `tracer`) so no real calls are made."""
    settings = settings or Settings()

    app = Flask(__name__, instance_relative_config=True)
    app.config.update(
        SECRET_KEY=settings.secret_key.get_secret_value(),
        MAX_CONTENT_LENGTH=settings.max_content_length,
        TESTING=settings.app_env == "testing",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=settings.is_production,
    )

    _configure_logging(settings)
    domain = load_domain_config(settings.config_dir)
    prompts = PromptRegistry(settings.prompts_dir, settings.config_dir / "prompts.yaml")
    testing = settings.app_env == "testing"
    tracer = tracer or Tracer.from_settings(settings)  # Langfuse; a no-op without keys (and in tests)

    # --- LLM (OpenAI) -----------------------------------------------------------------------
    call_log = CallLog(None if testing else settings.instance_dir / "llm_calls.jsonl")
    if llm_client is None and settings.openai_api_key is not None:
        llm_client = OpenAILLMClient(
            api_key=settings.openai_api_key.get_secret_value(),
            model=settings.openai_model,
            timeout_s=settings.timeout_llm_s,
            price=domain.pricing.models.get(settings.openai_model),
            call_log=call_log,
        )
    if llm_client is not None and tracer.enabled:
        llm_client = TracedLLM(llm_client, tracer)  # every LLM call becomes a Langfuse "generation"

    # --- Nutrition lookup chain: food table -> USDA -> trusted web -> AI estimate ----------
    sessions = init_db(settings.database_url, tables=[FoodItem.__table__, LookupMiss.__table__])  # cache
    feedback_sessions = _init_feedback_db(settings, sessions)  # kept: user corrections
    if usda_client is None and settings.usda_api_key is not None and not testing:
        usda_client = UsdaClient(settings.usda_api_key.get_secret_value(), settings.usda_api_base,
                                 settings.timeout_usda_s)
    matcher = UsdaMatcher(llm_client, prompts.get("usda_match")) if llm_client else None

    if web_finder is None and llm_client is not None and settings.web_search_enabled and not testing:
        web_finder = WebNutritionFinder(
            llm_client, prompts,
            tavily_api_key=settings.tavily_api_key.get_secret_value() if settings.tavily_api_key else None,
            use_tavily=settings.web_search_use_tavily,
            trusted_domains=domain_names(domain.trusted_sources),
            threshold_pct=domain.nutrition_defaults.source_agreement_threshold_pct,
            timeout_s=settings.timeout_search_s,
            tavily_search_depth="advanced",
            tavily_price_usd=domain.pricing.tavily_advanced_search_usd,
        ).find

    estimator = None
    if llm_client is not None:
        estimate_prompt = prompts.get("nutrition_estimate")

        def estimator(query, trace_id):  # last resort, clearly labelled "AI estimate"
            return estimate_with_llm(query, llm=llm_client, prompt=estimate_prompt, trace_id=trace_id)

    nutrition = NutritionLookup(FoodTable(sessions), usda_client, matcher, web_finder=web_finder,
                                estimator=estimator, max_workers=settings.max_parallel_lookups, tracer=tracer)

    # Typed config + services, reachable via current_app.extensions["ng"].
    app.extensions["ng"] = {
        "settings": settings,
        "domain": domain,
        "prompts": prompts,
        "llm": llm_client,  # None = no API key configured; /api/analyze explains this
        "call_log": call_log,
        "tracer": tracer,
        "db": sessions,
        "nutrition": nutrition,
        "feedback_db": feedback_sessions,
        "feedback": FeedbackRepo(feedback_sessions),
        "diet_rules": load_diet_rules(settings.config_dir / "diets.yaml"),
    }

    if settings.is_production:
        # Render / Railway terminate TLS at a proxy; trust its X-Forwarded-* headers.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    @app.before_request
    def _assign_request_id() -> None:
        g.request_id = uuid.uuid4().hex

    @app.after_request
    def _after(response):
        response.headers["X-Request-ID"] = g.get("request_id", "")
        return apply_security_headers(response, hsts=settings.is_production)

    @app.context_processor
    def _template_globals() -> dict:
        return {
            "app_name": APP_NAME,
            "app_tagline": APP_TAGLINE,
            "app_version": settings.app_version,
            "max_upload_mb": settings.max_upload_mb,
            "max_comment_chars": settings.max_comment_chars,
        }

    from app.routes.api import bp as api_bp
    from app.routes.pages import bp as pages_bp

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)

    # Rate limits per IP on the endpoints that cost money. In-memory counters are per process:
    # fine for one server; several workers or servers should share a Redis store.
    limiter = Limiter(get_remote_address, app=app, storage_uri="memory://", default_limits=[])
    for endpoint, limit in (("api.analyze", settings.analyze_rate_limit),
                            ("api.lookup", settings.lookup_rate_limit),
                            ("api.advice", settings.advice_rate_limit)):
        app.view_functions[endpoint] = limiter.limit(limit)(app.view_functions[endpoint])
    app.extensions["ng"]["limiter"] = limiter

    register_error_handlers(app)
    return app


def _init_feedback_db(settings: Settings, cache_sessions):
    """The feedback database, separate from the cache so corrections survive a cache reset."""
    log = logging.getLogger("app")
    url = settings.feedback_db_url
    if url == settings.database_url:  # e.g. one Postgres database for everything
        return init_db(url, tables=[FeedbackEvent.__table__])
    feedback_sessions = init_db(url, tables=[FeedbackEvent.__table__])
    copied = copy_old_feedback(cache_sessions, feedback_sessions)
    if copied:
        log.info("Moved %d feedback rows from the cache database into the feedback database", copied)
    if settings.is_production and url.startswith("sqlite") and str(BASE_DIR) in url:
        log.warning("Feedback is stored inside the app folder (%s), which a redeploy may replace. "
                    "Set FEEDBACK_DATABASE_URL to a persistent location.", url)
    return feedback_sessions


def _configure_logging(settings: Settings) -> None:
    if settings.app_env == "testing":
        return  # pytest manages log output itself (a handler set up here would point at a closed stream)
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
