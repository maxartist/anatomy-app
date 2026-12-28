import base64
import hashlib
import hmac
import json
import time
from urllib.parse import quote

import pytest

import logic
import web_app


SSO_SECRET = "test-ap-sso-shared-secret"
GOOGLE_SSO_BASE = "https://collegeconnect.biz/profile/ap-sso?provider=google"


def _client():
    web_app.app.config["TESTING"] = True
    web_app.apply_session_cookie_config()
    return web_app.app.test_client()


def _b64url(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _sso_token(secret=SSO_SECRET, **overrides):
    now = int(time.time())
    payload = {
        "name": overrides.get("name", "Ada Lovelace"),
        "user_key": overrides.get("user_key", "googleuser01"),
        "picture": overrides.get("picture", ""),
        "iat": overrides.get("iat", now),
        "exp": overrides.get("exp", now + 120),
    }
    if "nonce" in overrides:
        payload["nonce"] = overrides["nonce"]
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()
    return f"{_b64url(raw)}.{_b64url(sig)}"


def _write_progress(path, users):
    path.write_text(json.dumps({"users": users}), encoding="utf-8")


def _load_users(path):
    return json.loads(path.read_text(encoding="utf-8")).get("users", {})


@pytest.fixture
def sso_env(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    _write_progress(progress_file, {})
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app, "AP_SSO_SHARED_SECRET", SSO_SECRET)
    monkeypatch.setattr(web_app, "COLLEGECONNECT_SSO_URL", GOOGLE_SSO_BASE)
    web_app.reset_sso_nonce_cache()
    return progress_file


def test_access_shows_google_button_when_sso_secret_set(sso_env):
    client = _client()
    response = client.get("/access")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Continue with Google" in html
    assert f'href="{GOOGLE_SSO_BASE}"' in html
    assert 'name="username"' in html
    assert 'name="password"' in html
    assert 'name="email"' in html
    assert "Unlock App" in html


def test_access_hides_google_button_when_sso_secret_unset(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    _write_progress(progress_file, {})
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app, "AP_SSO_SHARED_SECRET", "")
    client = _client()
    html = client.get("/access").get_data(as_text=True)
    assert "Continue with Google" not in html
    assert GOOGLE_SSO_BASE not in html
    assert "Unlock App" in html
    assert 'name="username"' in html
    assert 'name="password"' in html


def test_access_google_button_forwards_safe_next_and_drops_unsafe_next(sso_env):
    client = _client()
    safe_html = client.get("/access?next=/stats").get_data(as_text=True)
    expected = f"{GOOGLE_SSO_BASE}&amp;next={quote('/stats', safe='')}"
    assert f'href="{expected}"' in safe_html

    unsafe_html = client.get("/access?next=https://evil.com").get_data(as_text=True)
    assert f'href="{GOOGLE_SSO_BASE}"' in unsafe_html
    assert "evil.com" not in unsafe_html
    google_href = unsafe_html.split('Continue with Google', 1)[0].rsplit('href="', 1)[-1]
    assert "next=" not in google_href


def test_valid_sso_token_unlocks_session_and_honors_safe_next(sso_env):
    client = _client()
    token = _sso_token(nonce="nonce-valid-1")
    response = client.get(f"/sso?token={token}&next=/stats", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/stats")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    with client.session_transaction() as sess:
        assert sess.get("app_access_granted") is True
        assert sess.get("username") == "googleuser01"

    users = _load_users(sso_env)
    assert users["googleuser01"]["sso_user_key"] == "googleuser01"
    assert users["googleuser01"]["display_name"] == "Ada Lovelace"


def test_sso_drops_external_next_and_defaults_to_home(sso_env):
    client = _client()
    token = _sso_token(user_key="googleuser02", nonce="nonce-valid-2")
    response = client.get(
        f"/sso?token={token}&next=https://evil.com/phish",
        follow_redirects=False,
    )
    assert response.status_code == 302
    location = response.headers["Location"]
    assert "evil.com" not in location
    assert location.endswith("/home")
    with client.session_transaction() as sess:
        assert sess.get("app_access_granted") is True


def test_replayed_sso_nonce_is_rejected(sso_env):
    token = _sso_token(user_key="googleuser03", nonce="nonce-replay-1")
    first = _client()
    ok = first.get(f"/sso?token={token}", follow_redirects=False)
    assert ok.status_code == 302
    assert ok.headers["Location"].endswith("/home")
    with first.session_transaction() as sess:
        assert sess.get("app_access_granted") is True

    replay = _client()
    denied = replay.get(f"/sso?token={token}", follow_redirects=False)
    assert denied.status_code == 302
    assert "/access" in denied.headers["Location"]
    assert denied.headers["Cache-Control"] == "no-store"
    assert denied.headers["Referrer-Policy"] == "no-referrer"
    with replay.session_transaction() as sess:
        assert not sess.get("app_access_granted")
        assert not sess.get("username")


def test_blocked_profile_is_rejected_by_sso(sso_env):
    _write_progress(
        sso_env,
        {
            "googleuser04": {
                "display_name": "Blocked Student",
                "sso_user_key": "googleuser04",
                "blocked": True,
            }
        },
    )
    client = _client()
    token = _sso_token(name="Blocked Student", user_key="googleuser04", nonce="nonce-blocked-1")
    response = client.get(f"/sso?token={token}", follow_redirects=False)
    assert response.status_code == 302
    assert "/access" in response.headers["Location"]
    with client.session_transaction() as sess:
        assert not sess.get("app_access_granted")
        assert not sess.get("username")
    users = _load_users(sso_env)
    assert users["googleuser04"]["blocked"] is True
    assert users["googleuser04"]["display_name"] == "Blocked Student"


def test_google_sso_named_ghost_does_not_attach_to_local_ghost_profile(sso_env):
    _write_progress(
        sso_env,
        {
            "ghost": {
                "display_name": "Ghost",
                "current_rank": "Pre-Physical Therapist Assistant",
            }
        },
    )
    client = _client()
    token = _sso_token(name="Ghost", user_key="googleuser05", nonce="nonce-ghost-1")
    response = client.get(f"/sso?token={token}", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/home")
    with client.session_transaction() as sess:
        assert sess.get("app_access_granted") is True
        assert sess.get("username") == "googleuser05"
        assert sess.get("username") != "ghost"

    users = _load_users(sso_env)
    assert "ghost" in users
    assert users["ghost"]["display_name"] == "Ghost"
    assert not users["ghost"].get("sso_user_key")
    assert "googleuser05" in users
    assert users["googleuser05"]["sso_user_key"] == "googleuser05"
    assert users["googleuser05"]["display_name"] == "Ghost"
