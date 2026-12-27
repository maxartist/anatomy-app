import csv
import inspect
import io
import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import leads
import web_app


ACCESS_USER = os.environ["APP_ACCESS_USERNAME"]
ACCESS_PASS = os.environ["APP_ACCESS_PASSWORD"]
TEST_EMAIL = "Student.One@Example.EDU"
NORMALIZED_EMAIL = "student.one@example.edu"


@pytest.fixture
def leads_db(tmp_path, monkeypatch):
    db_path = tmp_path / "anatomy_leads.db"
    monkeypatch.setenv("LEADS_DB_PATH", str(db_path))
    monkeypatch.delenv("COLLEGECONNECT_LEAD_ENDPOINT", raising=False)
    monkeypatch.delenv("COLLEGECONNECT_LEAD_TOKEN", raising=False)
    return db_path


def _client():
    web_app.app.config["TESTING"] = True
    return web_app.app.test_client()


def _unlock(client, email=TEST_EMAIL, career_interest="PT", password=ACCESS_PASS, username=ACCESS_USER):
    return client.post(
        "/access",
        data={
            "username": username,
            "password": password,
            "email": email,
            "career_interest": career_interest,
            "next": "/",
        },
        follow_redirects=False,
    )


def _grant_app_access(client, email=NORMALIZED_EMAIL):
    with client.session_transaction() as sess:
        sess["app_access_granted"] = True
        sess["lead_email"] = email
        sess["csrf_token"] = "test-csrf-token"


def _grant_admin(client):
    with client.session_transaction() as sess:
        sess["admin_access_granted"] = True
        sess["username"] = "maxp"
        sess["csrf_token"] = "test-csrf-token"


def test_access_form_includes_email_interest_and_privacy_note(leads_db):
    client = _client()
    response = client.get("/access")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'name="username"' in html
    assert 'name="password"' in html
    assert 'name="email"' in html
    assert 'name="career_interest"' in html
    for choice in ("PT", "PTA", "Nursing", "Radiology", "Medical Assistant", "Other"):
        assert f'value="{choice}"' in html
    assert "We'll use your email for study updates and matching healthcare program info from CollegeConnect." in html


def test_access_requires_valid_email_and_preserves_fields(leads_db):
    client = _client()
    response = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "not-an-email",
            "career_interest": "Nursing",
        },
    )
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Enter a valid email address" in html
    assert 'value="not-an-email"' in html
    assert 'value="Nursing"' in html and "selected" in html
    assert ACCESS_PASS not in html
    with client.session_transaction() as sess:
        assert not sess.get("app_access_granted")
    assert leads.get_lead("not-an-email") is None


def test_access_optional_career_interest_allowlist(leads_db):
    client = _client()
    denied = _unlock(client, career_interest="Astrology")
    assert denied.status_code == 302
    record = leads.get_lead(NORMALIZED_EMAIL)
    assert record["career_interest"] == ""
    assert "interest:other" not in record["tags"]
    assert all(not tag.startswith("interest:") for tag in record["tags"])


def test_successful_unlock_captures_normalized_lead(leads_db):
    client = _client()
    response = _unlock(client, email="  Student.One@Example.EDU  ", career_interest="Medical Assistant")
    assert response.status_code == 302
    record = leads.get_lead(NORMALIZED_EMAIL)
    assert record is not None
    assert record["email"] == NORMALIZED_EMAIL
    assert record["career_interest"] == "Medical Assistant"
    assert record["source"] == "anatomy-app"
    assert record["tags"] == [
        "engagement:new",
        "interest:medical-assistant",
        "source:anatomy-app",
    ]
    assert record["engagement_level"] == "new"
    assert record["visit_count"] == 1
    assert record["created_at"].endswith("Z")
    assert record["last_seen_at"].endswith("Z")
    assert leads_db.exists()
    assert "ynp-runtime" not in str(leads.get_leads_db_path())


def test_wrong_password_preserves_email_and_interest_not_password(leads_db):
    client = _client()
    response = _unlock(client, password="wrong-pass", career_interest="PTA")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Incorrect username or password" in html
    assert f'value="{NORMALIZED_EMAIL}"' in html
    assert 'value="PTA"' in html and "selected" in html
    assert "wrong-pass" not in html
    assert leads.count_leads() == 0


def test_repeat_unlock_upserts_returning_engagement(leads_db):
    first = leads.capture_lead(NORMALIZED_EMAIL, "PT")
    assert first["engagement_level"] == "new"
    assert "engagement:new" in first["tags"]

    client = _client()
    response = _unlock(client, career_interest="PT")
    assert response.status_code == 302
    record = leads.get_lead(NORMALIZED_EMAIL)
    assert record["visit_count"] == 2
    assert record["created_at"] == first["created_at"]
    assert record["engagement_level"] == "returning"
    assert "engagement:returning" in record["tags"]
    assert "engagement:new" not in record["tags"]
    assert leads.count_leads() == 1


def test_tag_generation_allowlist_and_active_upgrade(leads_db):
    record = leads.capture_lead("nurse@example.edu", "Nursing")
    assert record["tags"] == ["engagement:new", "interest:nursing", "source:anatomy-app"]

    ignored = leads.capture_lead("other@example.edu", "not-a-career")
    assert ignored["career_interest"] == ""
    assert ignored["tags"] == ["engagement:new", "source:anatomy-app"]

    active = leads.mark_engagement_active("nurse@example.edu")
    assert active["engagement_level"] == "active"
    assert "engagement:active" in active["tags"]
    assert "engagement:new" not in active["tags"]

    again = leads.capture_lead("nurse@example.edu", "Nursing")
    assert again["engagement_level"] == "active"
    assert "engagement:active" in again["tags"]


def test_sqlite_persistence_survives_reconnect_and_uses_bound_parameters(leads_db):
    leads.capture_lead("persist@example.edu", "Radiology")
    conn = sqlite3.connect(str(leads_db))
    try:
        row = conn.execute(
            "SELECT email, career_interest FROM leads WHERE email = ?",
            ("persist@example.edu",),
        ).fetchone()
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
    finally:
        conn.close()
    assert row[0] == "persist@example.edu"
    assert row[1] == "Radiology"
    assert str(journal).lower() == "wal"

    source = inspect.getsource(leads)
    assert "DROP TABLE" not in source.upper()
    assert "TRUNCATE" not in source.upper()
    assert "CREATE TABLE IF NOT EXISTS" in source
    assert 'f"SELECT' not in source
    assert "execute(sql, (source, source, email_query, like_query))" in source

    injected = leads.list_leads(email_query="persist@example.edu' OR '1'='1")
    assert injected == []
    assert leads.get_lead("persist@example.edu")["career_interest"] == "Radiology"


def test_forwarding_failure_does_not_block_unlock_or_lose_lead(leads_db, monkeypatch):
    monkeypatch.setenv("COLLEGECONNECT_LEAD_ENDPOINT", "http://127.0.0.1:1/leads")
    monkeypatch.setenv("COLLEGECONNECT_LEAD_TOKEN", "secret-token")
    client = _client()
    response = _unlock(client, email="forward-fail@example.edu", career_interest="Other")
    assert response.status_code == 302
    record = leads.get_lead("forward-fail@example.edu")
    assert record is not None
    assert record["forwarded_status"] == "failed"
    assert record["career_interest"] == "Other"


def test_forwarding_success_updates_status(leads_db, monkeypatch):
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            received["auth"] = self.headers.get("Authorization")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, format, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv(
            "COLLEGECONNECT_LEAD_ENDPOINT",
            f"http://127.0.0.1:{server.server_port}/lead",
        )
        monkeypatch.setenv("COLLEGECONNECT_LEAD_TOKEN", "abc123")
        record = leads.capture_and_forward("forward-ok@example.edu", "PTA")
        assert record["forwarded_status"] == "forwarded"
        assert received["body"]["email"] == "forward-ok@example.edu"
        assert received["auth"] == "Bearer abc123"
    finally:
        server.shutdown()
        server.server_close()


def test_api_leads_requires_auth_and_csrf(leads_db):
    client = _client()
    unauth = client.post("/api/leads", json={"email": "api@example.edu", "career_interest": "PT"})
    assert unauth.status_code == 401

    _grant_app_access(client)
    missing_csrf = client.post(
        "/api/leads",
        json={"email": "api@example.edu", "career_interest": "PT"},
    )
    assert missing_csrf.status_code == 403

    token_response = client.get("/api/leads")
    token = token_response.get_json()["csrf_token"]
    saved = client.post(
        "/api/leads",
        json={"email": "api@example.edu", "career_interest": "PT", "csrf_token": token},
    )
    assert saved.status_code == 200
    payload = saved.get_json()
    assert payload["ok"] is True
    assert payload["lead"]["email"] == "api@example.edu"
    assert "interest:pt" in payload["lead"]["tags"]


def test_admin_leads_auth_filtering_and_csv_escaping(leads_db):
    leads.capture_lead("alpha@example.edu", "PT")
    leads.capture_lead("beta@example.edu", "Nursing")
    leads.capture_lead("gamma@example.edu", "")
    # Formula-like local part is rejected by email validation, so seed a stored
    # value the exporter still has to neutralize if it ever appears in a cell.
    conn = sqlite3.connect(str(leads_db))
    try:
        conn.execute(
            "UPDATE leads SET career_interest = ? WHERE email = ?",
            ("=CMD()", "gamma@example.edu"),
        )
        conn.commit()
    finally:
        conn.close()

    client = _client()
    anonymous = client.get("/admin/leads", follow_redirects=False)
    assert anonymous.status_code in (302, 401, 403)

    with client.session_transaction() as sess:
        sess["app_access_granted"] = True
        sess["username"] = "student"
    non_admin = client.get("/admin/leads", follow_redirects=False)
    assert non_admin.status_code in (302, 401, 403)
    export_denied = client.get("/admin/leads/export", follow_redirects=False)
    assert export_denied.status_code in (302, 401, 403)

    _grant_admin(client)
    page = client.get("/admin/leads")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "alpha@example.edu" in html
    assert "beta@example.edu" in html
    assert "Total leads" in html
    assert "source:anatomy-app" in html

    filtered = client.get("/admin/leads?source=anatomy-app&tag=interest:pt")
    filtered_html = filtered.get_data(as_text=True)
    assert filtered.status_code == 200
    assert "alpha@example.edu" in filtered_html
    assert "beta@example.edu" not in filtered_html
    assert "Filtered leads" in filtered_html

    search = client.get("/admin/leads?email=beta@")
    search_html = search.get_data(as_text=True)
    assert "beta@example.edu" in search_html
    assert "alpha@example.edu" not in search_html

    export = client.get("/admin/leads/export?tag=interest:pt")
    assert export.status_code == 200
    assert "text/csv" in export.headers["Content-Type"]
    rows = list(csv.DictReader(io.StringIO(export.get_data(as_text=True))))
    assert len(rows) == 1
    assert rows[0]["email"] == "alpha@example.edu"

    all_export = client.get("/admin/leads/export")
    exported = all_export.get_data(as_text=True)
    assert "'=CMD()" in exported
    parsed = list(csv.DictReader(io.StringIO(exported)))
    gamma = next(row for row in parsed if row["email"] == "gamma@example.edu")
    assert gamma["career_interest"] == "'=CMD()"


def test_csv_formula_prefixes_are_neutralized():
    for raw in ("=1+1", "+1+1", "-1+1", "@SUM(A1)", "\tTAB", "\rCR"):
        assert leads.neutralize_csv_cell(raw).startswith("'")
    assert leads.neutralize_csv_cell("plain") == "plain"


def test_quiz_activity_marks_engagement_active(leads_db, tmp_path, monkeypatch):
    import logic
    from tests.test_review_dashboard import _base_user, _write_progress

    progress_file = tmp_path / "progress.json"
    user = _base_user("Lead Student")
    user["chapters"] = {
        "ch01": {
            "questions": {},
            "badges_earned": [],
            "trophy_earned": False,
            "streak": 0,
            "last_session_date": None,
            "session_history": [],
        }
    }
    _write_progress(progress_file, "lead student", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    leads.capture_lead("quiz@example.edu", "PT")
    client = _client()
    with client.session_transaction() as sess:
        sess["app_access_granted"] = True
        sess["username"] = "lead student"
        sess["subject"] = "anatomy"
        sess["lead_email"] = "quiz@example.edu"

    start = client.get("/chapter/1", follow_redirects=True)
    assert start.status_code == 200
    quiz = client.get("/quiz")
    assert quiz.status_code == 200
    submit = client.post("/quiz/submit", data={"answer": "A"}, follow_redirects=True)
    assert submit.status_code == 200
    record = leads.get_lead("quiz@example.edu")
    if record["engagement_level"] != "active":
        client.post("/quiz/submit", data={"answer": "B"}, follow_redirects=True)
        record = leads.get_lead("quiz@example.edu")
    assert record["engagement_level"] == "active"
    assert "engagement:active" in record["tags"]
