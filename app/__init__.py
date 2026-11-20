"""Nutrition Guide: Flask application factory."""

from __future__ import annotations

import logging
import uuid

from flask import Flask, g
from werkzeug.middleware.proxy_fix import ProxyFix

from app.config import Settings, load_domain_config
from app.errors import register_error_handlers
from app.security import apply_security_headers


def create_app(settings: Settings | None = None) -> Flask:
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

    # Typed config objects, reachable via current_app.extensions["ng"].
    app.extensions["ng"] = {
        "settings": settings,
        "domain": load_domain_config(settings.config_dir),
    }

    _configure_logging(settings)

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
        return {"app_version": settings.app_version, "max_upload_mb": settings.max_upload_mb}

    from app.routes.api import bp as api_bp
    from app.routes.pages import bp as pages_bp

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)
    register_error_handlers(app)

    return app


def _configure_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
