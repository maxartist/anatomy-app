import json
import os
from pathlib import Path

import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


ROOT = Path(__file__).resolve().parents[1]
BASE_HTML = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
SW_JS = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")


def _client():
    web_app.app.config["TESTING"] = True
    return web_app.app.test_client()


def _unlock(client):
    with client.session_transaction() as sess:
        sess["app_access_granted"] = True


def test_manifest_is_public_valid_json_with_working_icons():
    client = _client()
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    content_type = response.headers.get("Content-Type", "")
    assert "application/manifest+json" in content_type
    payload = json.loads(response.get_data(as_text=True))
    assert payload["name"] == "CollegeConnect A&P Study"
    assert payload["short_name"] == "A&P Study"
    assert payload["start_url"] == "/"
    assert payload["display"] == "standalone"
    assert payload["theme_color"]
    assert payload["background_color"]
    sizes = {icon["sizes"] for icon in payload["icons"]}
    assert "192x192" in sizes
    assert "512x512" in sizes
    for icon in payload["icons"]:
        icon_response = client.get(icon["src"])
        assert icon_response.status_code == 200, icon["src"]
        assert icon_response.data


def test_service_worker_headers_and_cache_exclusions():
    client = _client()
    response = client.get("/sw.js")
    assert response.status_code == 200
    content_type = response.headers.get("Content-Type", "")
    assert "javascript" in content_type
    assert response.headers.get("Cache-Control") == "no-cache"
    assert response.headers.get("Service-Worker-Allowed") == "/"
    body = response.get_data(as_text=True)
    assert body == SW_JS
    for needle in ("/admin", "/api", "/access", "/stats", "/progress", "/review", "/quiz", "/exam", "/share"):
        assert needle in body
    assert "request.method !== \"GET\"" in body or "request.method !== 'GET'" in body
    assert "NEVER_CACHE_PREFIXES" in body
    assert "caches.delete" in body
    assert "/offline" in body
    assert "response.status === 200" in body
    assert "!response.redirected" in body
    assert 'response.headers.has("Set-Cookie")' in body
    assert "/no-store/i.test" in body
    assert "/logout" in body
    # Dynamic HTML must not be added to the static precache list.
    precache_block = body.split("PRECACHE_URLS", 1)[1].split("];", 1)[0]
    for blocked in ("/admin", "/api", "/access", "/stats", "/review", "/quiz", "/home"):
        assert blocked not in precache_block


def test_offline_fallback_is_public_and_has_no_session_state():
    client = _client()
    response = client.get("/offline")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "You are offline" in html
    assert "csrf" not in html.lower()
    assert "Welcome back" not in html


def test_base_template_includes_pwa_and_viewport_tags():
    assert 'rel="manifest"' in BASE_HTML
    assert "/manifest.webmanifest" in BASE_HTML
    assert 'name="theme-color"' in BASE_HTML
    assert 'name="viewport"' in BASE_HTML
    assert "width=device-width" in BASE_HTML
    assert "apple-mobile-web-app-capable" in BASE_HTML
    assert "serviceWorker" in BASE_HTML
    assert "/sw.js" in BASE_HTML
    assert "css/app.css" in BASE_HTML
    assert "<style>" not in BASE_HTML
    assert "nav-more" in BASE_HTML
    assert "nav-more-toggle" in BASE_HTML
    assert 'aria-label="More navigation options"' in BASE_HTML
    assert 'aria-expanded="false"' in BASE_HTML
    assert 'aria-controls="nav-more-links"' in BASE_HTML
    assert 'id="nav-more-links"' in BASE_HTML
    assert "<button type=\"button\" id=\"nav-more-toggle\"" in BASE_HTML


def test_key_pages_render_with_shared_layout(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))

    client = _client()
    access = client.get("/access")
    access_html = access.get_data(as_text=True)
    assert access.status_code == 200
    assert "Unlock App" in access_html
    assert 'name="email"' in access_html
    assert "CollegeConnect" in access_html
    assert 'name="viewport"' in access_html
    assert "manifest.webmanifest" in access_html

    _unlock(client)
    _login(client)

    home = client.get("/home")
    home_html = home.get_data(as_text=True)
    assert home.status_code == 200
    assert "Review Due Today" in home_html
    assert "Home" in home_html
    assert "Progress" in home_html
    assert "Chapters" in home_html
    assert 'aria-current="page"' in home_html

    chapters = client.get("/chapters")
    chapters_html = chapters.get_data(as_text=True)
    assert chapters.status_code == 200
    assert "Chapter Knowledge" in chapters_html

    stats = client.get("/stats")
    stats_html = stats.get_data(as_text=True)
    assert stats.status_code == 200
    assert "Weak Topics" in stats_html
    assert "Practice this topic" in stats_html or "Answer a few quiz questions" in stats_html

    quiz_start = client.get("/chapter/1?q_count=1", follow_redirects=True)
    quiz_html = quiz_start.get_data(as_text=True)
    assert quiz_start.status_code == 200
    assert "option-label" in quiz_html or "Start" in quiz_html or "question" in quiz_html.lower()


def test_admin_leads_page_renders_for_admin(tmp_path, monkeypatch):
    db_path = tmp_path / "anatomy_leads.db"
    monkeypatch.setenv("LEADS_DB_PATH", str(db_path))
    client = _client()
    with client.session_transaction() as sess:
        sess["admin_access_granted"] = True
        sess["username"] = "maxp"
        sess["app_access_granted"] = True
        sess["subject"] = "anatomy"
    response = client.get("/admin/leads")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Leads" in html
    assert "Export CSV" in html
    assert "viewport" in html


def test_algebra_nav_keeps_review_isolated(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))

    client = _client()
    _unlock(client)
    with client.session_transaction() as sess:
        sess["app_access_granted"] = True
        sess["username"] = "reviewer"
        sess["subject"] = "algebra"
    response = client.get("/home")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Review Due Today" not in html
    assert "Algebra" in html


def test_static_css_is_served():
    client = _client()
    response = client.get("/static/css/app.css")
    assert response.status_code == 200
    css = response.get_data(as_text=True)
    assert ":focus-visible" in css
    assert "min-height: 44px" in css
    assert "nav-group--primary" in css
    assert "nav-more.is-open" in css


def test_unused_register_sw_file_is_removed():
    assert not (ROOT / "static" / "js" / "register-sw.js").exists()
    assert "register-sw.js" not in BASE_HTML
    assert "/sw.js" in BASE_HTML
