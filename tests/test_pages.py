import pytest


@pytest.mark.parametrize("path", ["/", "/profile", "/analyze", "/about"])
def test_pages_render(client, path):
    resp = client.get(path)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Masala Macros" in html
    assert "Estimates only, not medical advice." in html  # GR-7: disclaimer on every page
    assert 'name="viewport"' in html  # responsive


def test_active_nav_link_marked(client):
    html = client.get("/about").get_data(as_text=True)
    assert 'aria-current="page"' in html


def test_html_404_page(client):
    resp = client.get("/does-not-exist")
    assert resp.status_code == 404
    assert "We couldn&#39;t find that page." in resp.get_data(as_text=True)


def test_api_404_is_json(client):
    resp = client.get("/api/does-not-exist")
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["error"]["status"] == 404
    assert body["error"]["request_id"]


def test_security_headers(client):
    resp = client.get("/")
    h = resp.headers
    assert "default-src 'self'" in h["Content-Security-Policy"]
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["X-Frame-Options"] == "DENY"
    assert "camera=(self)" in h["Permissions-Policy"]
    assert len(h["X-Request-ID"]) == 32
    assert "Strict-Transport-Security" not in h  # only in production


@pytest.mark.parametrize("path", ["/", "/profile", "/analyze", "/about"])
def test_no_inline_scripts_in_pages(client, path):
    """CSP forbids inline scripts, so every <script> tag must load a file via src."""
    import re
    html = client.get(path).get_data(as_text=True)
    tags = re.findall(r"<script\b[^>]*>", html)
    assert tags, "expected some scripts"
    assert all(" src=" in t for t in tags), tags


def test_footer_credit_links_have_icons(client):
    """The developer credit shows LinkedIn and GitHub links, each with its inline SVG icon."""
    html = client.get("/").get_data(as_text=True)
    assert "Built by" in html
    assert "https://www.linkedin.com/in/junaidaftab11/" in html
    assert "https://github.com/Dj112002" in html
    assert 'd="M20.447 20.452' in html  # LinkedIn icon
    assert 'd="M12 .297' in html  # GitHub icon
    assert html.count('aria-hidden="true" focusable="false"') >= 2  # icons are decorative


def test_favicons_served_and_linked(client):
    r = client.get("/favicon.ico")
    assert r.status_code == 200 and r.mimetype == "image/x-icon"
    for path in ("/static/img/favicon-32.png", "/static/img/apple-touch-icon.png"):
        assert client.get(path).status_code == 200
    html = client.get("/about").get_data(as_text=True)
    assert 'href="/static/img/favicon-32.png"' in html
    assert 'rel="apple-touch-icon"' in html
