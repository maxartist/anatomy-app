import json
from datetime import timedelta

import engagement
import leads
import logic
import spaced_repetition
import web_app
from tests.test_review_dashboard import _base_user, _write_progress


def _grant(client, **session_values):
    with client.session_transaction() as sess:
        sess.update(session_values)


def test_active_learners_ignore_future_and_corrupt_dates():
    today = spaced_repetition.app_today()
    users = {
        "recent": {
            "study_dates": [
                today.isoformat(),
                (today - timedelta(days=2)).isoformat(),
                (today + timedelta(days=4)).isoformat(),
                "not-a-date",
                None,
            ]
        },
        "month": {"study_dates": [(today - timedelta(days=20)).isoformat()]},
        "old": {"study_dates": [(today - timedelta(days=40)).isoformat()]},
        "broken": {"study_dates": "yesterday"},
        "future_only": {"study_dates": [(today + timedelta(days=1)).isoformat()]},
    }
    counts = engagement.active_learner_counts(users, today=today)
    assert counts["active_7d"] == 1
    assert counts["active_30d"] == 2
    assert counts["learner_count"] == 5


def test_sm2_completion_handles_zero_due_and_corrupt_counts():
    today = spaced_repetition.app_today()
    empty = engagement.sm2_review_completion({}, today=today)
    assert empty["completion_pct"] == 0
    assert empty["total_today"] == 0

    users = {
        "one": {
            "sm2_reviewed_date": today.isoformat(),
            "sm2_reviewed_today": float("inf"),
            "chapters": {},
        }
    }
    summary = engagement.sm2_review_completion(users, today=today)
    assert summary["reviewed_today"] == 0
    assert summary["completion_pct"] == 0


def test_interest_and_tier_percentages_with_empty_and_mixed_leads():
    empty_interest = engagement.lead_interest_breakdown([])
    assert empty_interest["total"] == 0
    assert all(row["pct"] == 0 for row in empty_interest["rows"])
    empty_tiers = engagement.engagement_tier_counts([])
    assert empty_tiers["total"] == 0
    assert empty_tiers["pct"]["active"] == 0

    records = [
        {"career_interest": "PT", "engagement_level": "new"},
        {"career_interest": "Nursing", "engagement_level": "active"},
        {"career_interest": "PT", "engagement_level": "returning"},
        {"career_interest": "", "engagement_level": "weird"},
    ]
    interests = {row["interest"]: row for row in engagement.lead_interest_breakdown(records)["rows"]}
    assert interests["PT"]["count"] == 2
    assert interests["PT"]["pct"] == 50.0
    tiers = engagement.engagement_tier_counts(records)
    assert tiers["new"] == 2
    assert tiers["active"] == 1
    assert tiers["returning"] == 1


def test_admin_leads_kpis_render_and_missing_files_do_not_500(tmp_path, monkeypatch):
    leads_db = tmp_path / "missing" / "anatomy_leads.db"
    progress_file = tmp_path / "progress.json"
    monkeypatch.setenv("LEADS_DB_PATH", str(leads_db))
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    client = web_app.app.test_client()
    _grant(client, admin_access_granted=True, username="maxp", app_access_granted=True)
    page = client.get("/admin/leads")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert page.headers.get("Cache-Control") == "no-store"
    assert "Active learners (7d)" in html
    assert "SM-2 review completion" in html
    assert "Leads by career interest" in html

    progress_file.write_text("{not-json", encoding="utf-8")
    again = client.get("/admin/leads")
    assert again.status_code == 200
    summary = client.get("/admin/engagement/summary")
    assert summary.status_code == 200
    assert summary.headers.get("Cache-Control") == "no-store"
    payload = summary.get_json()
    assert payload["ok"] is True
    assert payload["summary"]["active_learners"]["active_7d"] == 0


def test_admin_engagement_kpis_count_real_progress_and_leads(tmp_path, monkeypatch):
    leads_db = tmp_path / "anatomy_leads.db"
    progress_file = tmp_path / "progress.json"
    monkeypatch.setenv("LEADS_DB_PATH", str(leads_db))
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    today = spaced_repetition.app_today()
    user = _base_user()
    user["study_dates"] = [today.isoformat()]
    _write_progress(progress_file, "reviewer", user)
    leads.capture_lead("pt@example.edu", "PT")
    leads.capture_lead("nurse@example.edu", "Nursing")
    leads.mark_engagement_active("nurse@example.edu")

    client = web_app.app.test_client()
    _grant(client, admin_access_granted=True, username="maxp", app_access_granted=True)
    page = client.get("/admin/leads")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Active learners (7d)" in html
    payload = client.get("/admin/engagement/summary").get_json()["summary"]
    assert payload["active_learners"]["active_7d"] == 1
    assert payload["active_learners"]["active_30d"] == 1
    interests = {row["interest"]: row["count"] for row in payload["leads_by_interest"]["rows"]}
    assert interests["PT"] == 1
    assert interests["Nursing"] == 1
    assert payload["engagement_tiers"]["active"] == 1


def test_admin_auth_matrix_for_leads_and_engagement_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "anatomy_leads.db"))
    client = web_app.app.test_client()

    anonymous_html = client.get("/admin/leads", follow_redirects=False)
    assert anonymous_html.status_code in (302, 401)
    assert anonymous_html.status_code != 200
    assert anonymous_html.headers.get("Cache-Control") == "no-store"

    anonymous_json = client.get("/admin/engagement/summary", follow_redirects=False)
    assert anonymous_json.status_code in (302, 401)
    assert anonymous_json.headers.get("Cache-Control") == "no-store"

    _grant(client, app_access_granted=True)
    app_only = client.get("/admin/leads", follow_redirects=False)
    assert app_only.status_code in (302, 401)
    assert client.get("/admin/engagement/summary").status_code in (302, 401)

    _grant(client, app_access_granted=True, username="student")
    student = client.get("/admin/leads", follow_redirects=False)
    assert student.status_code in (302, 401)
    assert client.get("/admin/engagement/summary").status_code == 401

    _grant(client, username="maxp", app_access_granted=True)
    maxp_only = client.get("/admin/leads", follow_redirects=False)
    assert maxp_only.status_code in (302, 401)

    _grant(client, admin_access_granted=True, username="admin-user")
    wrong_user = client.get("/admin/leads", follow_redirects=False)
    assert wrong_user.status_code in (302, 401)
    assert client.get("/admin/engagement/summary").status_code == 401

    _grant(client, admin_access_granted=True, username="maxp", app_access_granted=True)
    allowed = client.get("/admin/leads")
    assert allowed.status_code == 200
    assert allowed.headers.get("Cache-Control") == "no-store"
    allowed_json = client.get("/admin/engagement/summary")
    assert allowed_json.status_code == 200
    blob = json.dumps(allowed_json.get_json())
    assert "pt@example.edu" not in blob


def test_admin_endpoints_return_503_when_admin_auth_unconfigured(monkeypatch):
    monkeypatch.setattr(web_app, "ADMIN_ACCESS_PASSWORD", "")
    client = web_app.app.test_client()
    html = client.get("/admin/leads")
    assert html.status_code == 503
    assert html.headers.get("Cache-Control") == "no-store"
    summary = client.get("/admin/engagement/summary")
    assert summary.status_code == 503
    assert summary.headers.get("Cache-Control") == "no-store"


def test_empty_progress_file_argument_does_not_fall_back(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    today = spaced_repetition.app_today()
    user = _base_user()
    user["study_dates"] = [today.isoformat()]
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    snapshot = engagement.read_progress_snapshot("")
    assert snapshot == {"users": {}}
    live = engagement.read_progress_snapshot(None)
    assert "reviewer" in live["users"]


def test_admin_no_store_responses_also_set_pragma(tmp_path, monkeypatch):
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "anatomy_leads.db"))
    client = web_app.app.test_client()
    _grant(client, admin_access_granted=True, username="maxp", app_access_granted=True)
    page = client.get("/admin/leads")
    export = client.get("/admin/leads/export")
    summary = client.get("/admin/engagement/summary")
    for response in (page, export, summary):
        assert response.headers.get("Cache-Control") == "no-store"
        assert response.headers.get("Pragma") == "no-cache"


def test_service_worker_still_excludes_admin_prefix():
    sw = (web_app.APP_DIR + "/static/sw.js")
    text = open(sw, encoding="utf-8").read()
    assert '"/admin"' in text
    assert "NEVER_CACHE_PREFIXES" in text
