"""Nutrition Guide: Flask application factory."""

from __future__ import annotations

import logging
import uuid

from flask import Flask, g
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import Settings, load_domain_config
from app.errors import register_error_handlers
from app.llm.client import CallLog, LLMClient, OpenAILLMClient
from app.llm.prompts import PromptRegistry
from app.security import apply_security_headers


def create_app(settings: Settings | None = None, *, llm_client: LLMClient | None = None) -> Flask:
    """Build the app. Tests pass `llm_client` (a fake) so no real API calls are made."""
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

    if llm_client is None and settings.openai_api_key is not None:
        call_log = CallLog(None if settings.app_env == "testing" else settings.instance_dir / "llm_calls.jsonl")
        llm_client = OpenAILLMClient(
            api_key=settings.openai_api_key.get_secret_value(),
            model=settings.openai_model,
            timeout_s=settings.timeout_llm_s,
            price=domain.pricing.models.get(settings.openai_model),
            call_log=call_log,
        )

    # Typed config + services, reachable via current_app.extensions["ng"].
    app.extensions["ng"] = {
        "settings": settings,
        "domain": domain,
        "prompts": prompts,
        "llm": llm_client,  # None = no API key configured; /api/analyze explains this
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
            "app_version": settings.app_version,
            "max_upload_mb": settings.max_upload_mb,
            "max_comment_chars": settings.max_comment_chars,
        }

    from app.routes.api import bp as api_bp
    from app.routes.pages import bp as pages_bp

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)

    # Rate limit the paid endpoint per IP address. In-memory counters are per process:
    # fine for one server; production with several workers should use Redis (milestone 9).
    limiter = Limiter(get_remote_address, app=app, storage_uri="memory://", default_limits=[])
    app.view_functions["api.analyze"] = limiter.limit(settings.analyze_rate_limit)(app.view_functions["api.analyze"])
    app.extensions["ng"]["limiter"] = limiter

    register_error_handlers(app)
    return app


def _configure_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
