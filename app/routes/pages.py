"""Server-rendered pages."""

from __future__ import annotations

from flask import Blueprint, current_app, render_template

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
    return render_template("pages/analyze.html")


@bp.get("/about")
def about():
    return render_template("pages/about.html")
