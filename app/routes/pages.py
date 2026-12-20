"""Server-rendered pages."""

from __future__ import annotations

from flask import Blueprint, current_app, render_template, send_from_directory

from app.schemas.nutrition import NUTRIENT_LABELS

bp = Blueprint("pages", __name__)


@bp.get("/")
def welcome():
    return render_template("pages/welcome.html")


@bp.get("/profile")
def profile():
    options = current_app.extensions["ng"]["domain"].profile_options
    return render_template("pages/profile.html", options=options, options_json=options.model_dump())


@bp.get("/analyze")
def analyze():
    # Nutrient names for the results screen, e.g. {"sat_fat_g": "Saturated fat"} (one source of truth).
    return render_template("pages/analyze.html", nutrient_labels=NUTRIENT_LABELS)


@bp.get("/about")
def about():
    return render_template("pages/about.html")


@bp.get("/favicon.ico")
def favicon():
    # Browsers ask for /favicon.ico by themselves; without this route they get a 404.
    return send_from_directory(current_app.static_folder, "img/favicon.ico", mimetype="image/x-icon",
                               max_age=86400)
