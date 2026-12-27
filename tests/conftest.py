import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("APP_SECRET_KEY", "test-secret-key")
os.environ.setdefault("APP_ACCESS_USERNAME", "access-user")
os.environ.setdefault("APP_ACCESS_PASSWORD", "access-pass")
os.environ.setdefault("ADMIN_ACCESS_USERNAME", "admin-user")
os.environ.setdefault("ADMIN_ACCESS_PASSWORD", "admin-pass")
# Keep the Flask test client on HTTP while production defaults stay Secure.
os.environ.setdefault("ANATOMY_COOKIE_SECURE", "0")


@pytest.fixture(autouse=True)
def isolate_funnel_db(tmp_path, monkeypatch):
    monkeypatch.setenv("FUNNEL_DB_PATH", str(tmp_path / "funnel_events.db"))
    monkeypatch.setenv("SHARE_DB_PATH", str(tmp_path / "share_cards.db"))
    try:
        import web_app
        web_app.reset_funnel_api_rate_limit()
        web_app.reset_share_create_rate_limit()
    except Exception:
        pass
