import os

import web_app


ACCESS_USER = os.environ["APP_ACCESS_USERNAME"]
ACCESS_PASS = os.environ["APP_ACCESS_PASSWORD"]
ADMIN_USER = os.environ["ADMIN_ACCESS_USERNAME"]
ADMIN_PASS = os.environ["ADMIN_ACCESS_PASSWORD"]


def _client():
    web_app.app.config["TESTING"] = True
    web_app.apply_session_cookie_config()
    return web_app.app.test_client()


def test_session_cookie_flags_default_secure_in_production(monkeypatch):
    monkeypatch.delenv("ANATOMY_COOKIE_SECURE", raising=False)
    monkeypatch.delenv("FLASK_ENV", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    assert web_app.session_cookie_secure_enabled(testing=False) is True

    monkeypatch.setenv("ANATOMY_COOKIE_SECURE", "0")
    assert web_app.session_cookie_secure_enabled(testing=False) is False

    monkeypatch.delenv("ANATOMY_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("FLASK_ENV", "testing")
    assert web_app.session_cookie_secure_enabled(testing=False) is False

    monkeypatch.delenv("FLASK_ENV", raising=False)
    assert web_app.session_cookie_secure_enabled(testing=True) is False


def test_app_session_cookie_config_and_test_client_login(monkeypatch, tmp_path):
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "anatomy_leads.db"))
    assert web_app.app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert web_app.app.config["SESSION_COOKIE_SAMESITE"] == "Lax"

    client = _client()
    assert web_app.app.config["SESSION_COOKIE_SECURE"] is False
    response = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "cookie@example.edu",
            "career_interest": "PT",
            "next": "/",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    cookie_header = response.headers.get("Set-Cookie") or ""
    assert "HttpOnly" in cookie_header
    assert "SameSite=Lax" in cookie_header
    with client.session_transaction() as sess:
        assert sess.get("app_access_granted") is True


def test_safe_next_url_rejects_open_redirects():
    fallback = "/admin/leads"
    assert web_app._safe_next_url("/admin/panel", default=fallback) == "/admin/panel"
    assert web_app._safe_next_url("/admin/leads?source=anatomy-app", default=fallback) == (
        "/admin/leads?source=anatomy-app"
    )
    for bad in (
        "https://evil.com",
        "http://evil.com/admin",
        "//evil.com",
        "//evil.com/admin",
        "/\\evil.com",
        "\\\\evil.com",
        "/admin/leads\r\nLocation: https://evil.com",
        "javascript:alert(1)",
        "",
        None,
    ):
        assert web_app._safe_next_url(bad, default=fallback) == fallback


def test_admin_access_open_redirect_is_blocked():
    client = _client()
    page = client.get("/admin/access?next=//evil.com")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert 'value="//evil.com"' not in html
    assert 'value="/admin/leads"' in html

    blocked = client.post(
        "/admin/access",
        data={
            "username": ADMIN_USER,
            "password": ADMIN_PASS,
            "next": "https://evil.com/phish",
        },
        follow_redirects=False,
    )
    assert blocked.status_code == 302
    assert blocked.headers["Location"].endswith("/admin/leads")

    allowed = client.post(
        "/admin/access",
        data={
            "username": ADMIN_USER,
            "password": ADMIN_PASS,
            "next": "/admin/panel",
        },
        follow_redirects=False,
    )
    assert allowed.status_code == 302
    assert allowed.headers["Location"].endswith("/admin/panel")


def test_access_next_rejects_protocol_relative_urls(tmp_path, monkeypatch):
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "anatomy_leads.db"))
    client = _client()
    response = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "next@example.edu",
            "career_interest": "PT",
            "next": "//evil.com",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    location = response.headers["Location"]
    assert "evil.com" not in location
    assert location.endswith("/")
