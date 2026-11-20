"""WSGI entry point (used by `flask --app wsgi` and Gunicorn)."""

from app import create_app

app = create_app()
