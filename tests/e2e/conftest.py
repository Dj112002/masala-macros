"""Shared fixtures for the end-to-end tests: a live Flask server and a real Chrome browser.

Uses the locally installed Google Chrome via Playwright (no browser download).
Tests are skipped automatically if Playwright or Chrome is not available.
"""

import threading

import pytest

from app import create_app
from tests.conftest import make_settings


@pytest.fixture(scope="session")
def playwright_sync():
    """The playwright.sync_api module (skips the test if Playwright isn't installed)."""
    return pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def live_server():
    """The real app on a free local port, e.g. "http://127.0.0.1:53412"."""
    from werkzeug.serving import make_server

    app = create_app(make_settings())
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def browser(playwright_sync):
    with playwright_sync.sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # Chrome not installed (e.g. CI / Docker)
            pytest.skip(f"Chrome not available: {exc}")
        yield b
        b.close()


@pytest.fixture
def page(browser):
    """A fresh browser tab (desktop size). `page.console_errors` collects JavaScript errors."""
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    pg = context.new_page()
    pg.console_errors = []
    pg.on("console", lambda m: m.type == "error" and pg.console_errors.append(m.text))
    pg.on("pageerror", lambda e: pg.console_errors.append(str(e)))
    yield pg
    context.close()
