"""Error handlers: JSON for /api/* routes, friendly HTML pages for everything else."""

from __future__ import annotations

import logging

from flask import Flask, g, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

log = logging.getLogger(__name__)

FRIENDLY_MESSAGES = {
    400: "Something about that request didn't look right.",
    404: "We couldn't find that page.",
    405: "That action isn't allowed here.",
    413: "That file is too large.",
    429: "Too many requests. Please wait a moment and try again.",
    500: "Something went wrong on our side. Please try again.",
}


def _wants_json() -> bool:
    return request.path.startswith("/api/") or request.path == "/health"


def _render(status: int, message: str):
    if _wants_json():
        body = {"error": {"status": status, "message": message, "request_id": g.get("request_id")}}
        return jsonify(body), status
    return render_template("error.html", status=status, message=message), status


def register_error_handlers(app: Flask) -> None:
    max_mb = app.extensions["ng"]["settings"].max_upload_mb

    @app.errorhandler(HTTPException)
    def _http_error(exc: HTTPException):
        status = exc.code or 500
        message = FRIENDLY_MESSAGES.get(status, exc.description or "Request failed.")
        if status == 413:
            message = f"That file is too large. Please upload an image under {max_mb} MB."
        return _render(status, message)

    @app.errorhandler(Exception)
    def _unhandled(exc: Exception):
        log.exception("Unhandled error (request_id=%s)", g.get("request_id"))
        return _render(500, FRIENDLY_MESSAGES[500])
