from tests.test_review_dashboard import _base_user, _login, _write_progress

import web_app


DEFAULT_DASHBOARD_URL = "https://collegeconnect.biz/"


def _client():
    web_app.app.config["TESTING"] = True
    return web_app.app.test_client()


def _home_html(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    client = _client()
    _login(client)
    response = client.get("/home")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_dashboard_nav_link_renders(tmp_path, monkeypatch):
    monkeypatch.delenv("AP_DASHBOARD_URL", raising=False)
    html = _home_html(tmp_path, monkeypatch)
    assert ">Dashboard</a>" in html
    assert f'href="{DEFAULT_DASHBOARD_URL}">Dashboard</a>' in html
    assert 'class="nav-group nav-group--primary"' in html
    dashboard_tag = html.split(">Dashboard</a>", 1)[0].rsplit("<a ", 1)[-1]
    assert "target=" not in dashboard_tag


def test_dashboard_nav_bad_value_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("AP_DASHBOARD_URL", "https://evil.example/phish")
    html = _home_html(tmp_path, monkeypatch)
    assert ">Dashboard</a>" in html
    assert f'href="{DEFAULT_DASHBOARD_URL}"' in html
    assert "https://evil.example/phish" not in html
    assert web_app.resolve_ap_dashboard_url("javascript:alert(1)") == DEFAULT_DASHBOARD_URL
    assert web_app.resolve_ap_dashboard_url("http://collegeconnect.biz/") == DEFAULT_DASHBOARD_URL
    assert web_app.resolve_ap_dashboard_url("/") == "/"
    assert web_app.resolve_ap_dashboard_url("https://collegeconnect.biz/") == "https://collegeconnect.biz/"
