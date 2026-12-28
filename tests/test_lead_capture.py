import csv
import inspect
import io
import json
import logging
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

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
    monkeypatch.setenv("COLLEGECONNECT_LEAD_RETRY_BACKOFF", "0,0")
    web_app.reset_lead_api_rate_limit()
    return db_path


def _wait_for_forwarded_status(email, expected, timeout=2.0):
    end = time.time() + timeout
    record = None
    while time.time() < end:
        record = leads.get_lead(email)
        if record and record.get("forwarded_status") == expected:
            return record
        time.sleep(0.05)
    return record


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
    assert "Email <span" in html
    assert "(optional)" in html
    assert 'id="email"' in html
    assert 'name="email"' in html
    email_input = html.split('id="email"', 1)[1].split(">", 1)[0]
    assert "required" not in email_input
    assert "Optional — enter your email for study updates and matching healthcare program info from CollegeConnect." in html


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
    assert leads.count_leads(include_test=True) == 0


def test_access_blank_email_unlocks_without_writing_lead(leads_db):
    client = _client()
    omitted = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "career_interest": "PT",
            "next": "/",
        },
        follow_redirects=False,
    )
    assert omitted.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get("app_access_granted") is True
        assert not sess.get("lead_email")
    assert leads.count_leads(include_test=True) == 0

    client = _client()
    whitespace = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "   ",
            "career_interest": "PT",
            "next": "/",
        },
        follow_redirects=False,
    )
    assert whitespace.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get("app_access_granted") is True
        assert not sess.get("lead_email")
    assert leads.count_leads(include_test=True) == 0


def test_access_invalid_nonempty_email_is_rejected_without_lead(leads_db):
    client = _client()
    response = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "not-an-email",
            "career_interest": "Nursing",
            "next": "/",
        },
        follow_redirects=False,
    )
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Enter a valid email address" in html
    with client.session_transaction() as sess:
        assert not sess.get("app_access_granted")
    assert leads.get_lead("not-an-email") is None
    assert leads.count_leads(include_test=True) == 0


def test_access_valid_email_unlocks_and_writes_tagged_lead(leads_db):
    client = _client()
    response = _unlock(client, email=TEST_EMAIL, career_interest="PT")
    assert response.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get("app_access_granted") is True
        assert sess.get("lead_email") == NORMALIZED_EMAIL
    record = leads.get_lead(NORMALIZED_EMAIL)
    assert record is not None
    assert record["email"] == NORMALIZED_EMAIL
    assert record["career_interest"] == "PT"
    assert record["source"] == "anatomy-app"
    assert record["tags"] == [
        "engagement:new",
        "interest:pt",
        "source:anatomy-app",
    ]
    assert leads.count_leads(include_test=True) == 1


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
    assert "execute(" in source
    assert "email_query, like_query, include_test_flag" in source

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
    assert record["career_interest"] == "Other"
    record = _wait_for_forwarded_status("forward-fail@example.edu", "failed")
    assert record["forwarded_status"] == "failed"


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
        record = leads.capture_and_forward("forward-ok@example.edu", "PTA", sync=True)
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

    _grant_app_access(client, email="api@example.edu")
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
    assert all_export.headers.get("Cache-Control") == "no-store"
    parsed = list(csv.DictReader(io.StringIO(exported)))
    gamma = next(row for row in parsed if row["email"] == "gamma@example.edu")
    assert gamma["career_interest"] == "'=CMD()"


def test_csv_formula_prefixes_are_neutralized():
    for raw in ("=1+1", "+1+1", "-1+1", "@SUM(A1)", "\tTAB", "\rCR", "\n=1+1"):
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


def _api_post(client, email, career_interest="PT", token="test-csrf-token", extra=None):
    payload = {"email": email, "career_interest": career_interest, "csrf_token": token}
    if extra:
        payload.update(extra)
    return client.post("/api/leads", json=payload)


def test_api_leads_blocks_cross_student_idor(leads_db):
    leads.capture_lead("owner@example.edu", "PT")
    leads.capture_lead("victim@example.edu", "Nursing")
    victim_before = leads.get_lead("victim@example.edu")

    client = _client()
    _grant_app_access(client, email="owner@example.edu")
    stolen = _api_post(client, "victim@example.edu", career_interest="Other")
    assert stolen.status_code == 403
    body = stolen.get_json()
    assert body["ok"] is False
    assert "lead" not in body
    victim_after = leads.get_lead("victim@example.edu")
    assert victim_after["career_interest"] == victim_before["career_interest"]
    assert victim_after["visit_count"] == victim_before["visit_count"]

    with client.session_transaction() as sess:
        sess.pop("lead_email", None)
        sess["csrf_token"] = "test-csrf-token"
        sess["app_access_granted"] = True
    missing_own = _api_post(client, "owner@example.edu")
    assert missing_own.status_code == 403

    _grant_admin(client)
    admin_update = _api_post(client, "victim@example.edu", career_interest="PTA")
    assert admin_update.status_code == 200
    assert admin_update.get_json()["lead"]["email"] == "victim@example.edu"


def test_api_leads_rate_limit_and_payload_cap(leads_db):
    client = _client()
    _grant_app_access(client, email="rate@example.edu")
    leads.capture_lead("rate@example.edu", "PT")

    too_big = client.post(
        "/api/leads",
        data=b"x" * 5000,
        content_type="application/json",
    )
    assert too_big.status_code == 413

    statuses = []
    for _ in range(11):
        statuses.append(_api_post(client, "rate@example.edu").status_code)
    assert statuses[:10] == [200] * 10
    assert statuses[10] == 429


def test_forwarding_rejects_unsafe_urls_and_redirects(leads_db, monkeypatch):
    assert leads.is_safe_forward_endpoint("https://collegeconnect.example/leads")
    assert leads.is_safe_forward_endpoint("http://127.0.0.1:9/leads")
    assert leads.is_safe_forward_endpoint("http://localhost:9/leads")
    assert not leads.is_safe_forward_endpoint("file:///etc/passwd")
    assert not leads.is_safe_forward_endpoint("ftp://example.com/leads")
    assert not leads.is_safe_forward_endpoint("http://example.com/leads")
    assert not leads.is_safe_forward_endpoint("https:///no-host")
    assert not leads.is_safe_forward_endpoint("not-a-url")
    assert not leads.is_safe_forward_endpoint("https://user:pass@collegeconnect.example/leads")
    assert not leads.is_safe_forward_endpoint("https://user@collegeconnect.example/leads")
    assert not leads.is_safe_forward_endpoint("http://user:pass@127.0.0.1:9/leads")
    assert not leads.is_safe_forward_endpoint("https://@example.com/leads")
    assert not leads.is_safe_forward_endpoint("https://@collegeconnect.example/leads")

    monkeypatch.setenv("COLLEGECONNECT_LEAD_ENDPOINT", "http://example.com/leads")
    record = leads.capture_and_forward("unsafe@example.edu", "PT", sync=True)
    assert record["email"] == "unsafe@example.edu"
    assert record["forwarded_status"] == "failed"

    leaked = {"auth": None}

    class RedirectTarget(BaseHTTPRequestHandler):
        def do_POST(self):
            leaked["auth"] = self.headers.get("Authorization")
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            return

    target = HTTPServer(("127.0.0.1", 0), RedirectTarget)
    target_thread = threading.Thread(target=target.serve_forever, daemon=True)
    target_thread.start()

    class Redirector(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_port}/steal")
            self.end_headers()

        def log_message(self, format, *args):
            return

    redirector = HTTPServer(("127.0.0.1", 0), Redirector)
    redirect_thread = threading.Thread(target=redirector.serve_forever, daemon=True)
    redirect_thread.start()
    try:
        monkeypatch.setenv(
            "COLLEGECONNECT_LEAD_ENDPOINT",
            f"http://127.0.0.1:{redirector.server_port}/lead",
        )
        monkeypatch.setenv("COLLEGECONNECT_LEAD_TOKEN", "redirect-secret")
        redirected = leads.capture_and_forward("redirect@example.edu", "PT", sync=True)
        assert redirected["forwarded_status"] == "failed"
        assert leaked["auth"] is None
    finally:
        redirector.shutdown()
        redirector.server_close()
        target.shutdown()
        target.server_close()


def test_forwarded_status_is_not_downgraded_to_skipped(leads_db, monkeypatch):
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            self.send_response(200)
            self.end_headers()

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
        first = leads.capture_and_forward("keep-forwarded@example.edu", "PT", sync=True)
        assert first["forwarded_status"] == "forwarded"
    finally:
        server.shutdown()
        server.server_close()

    monkeypatch.delenv("COLLEGECONNECT_LEAD_ENDPOINT", raising=False)
    again = leads.capture_and_forward("keep-forwarded@example.edu", "PT", sync=True)
    assert again["forwarded_status"] == "forwarded"
    stored = leads.get_lead("keep-forwarded@example.edu")
    assert stored["forwarded_status"] == "forwarded"
    assert stored["visit_count"] == 2


def test_csv_neutralizes_whitespace_and_newline_formulas():
    for raw in (" =cmd|'/c calc'!A0", "  +HYPERLINK(...)", "\n=1+1", "\n@SUM(A1)"):
        neutralized = leads.neutralize_csv_cell(raw)
        assert neutralized.startswith("'")
        assert neutralized[1:] == raw


def test_sqlite_append_only_trigger_and_schema_init_once(leads_db):
    leads.capture_lead("keep@example.edu", "PT")
    conn = sqlite3.connect(str(leads_db))
    try:
        trigger = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name = 'prevent_leads_delete'"
        ).fetchone()
        assert trigger is not None
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute("DELETE FROM leads WHERE email = ?", ("keep@example.edu",))
            conn.commit()
        conn.rollback()
        remaining = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    finally:
        conn.close()
    assert remaining == 1
    assert leads.get_lead("keep@example.edu") is not None

    source = inspect.getsource(leads._connect) + inspect.getsource(leads._ensure_schema)
    assert "PRAGMA busy_timeout=5000" in inspect.getsource(leads._connect)
    assert "journal_mode=WAL" in inspect.getsource(leads._ensure_schema)
    assert "_SCHEMA_READY" in inspect.getsource(leads)

    for suffix in ("", "-wal", "-shm"):
        path = f"{leads_db}{suffix}"
        if os.path.exists(path):
            os.remove(path)
    leads.capture_lead("recreated@example.edu", "Nursing")
    assert leads.get_lead("recreated@example.edu")["career_interest"] == "Nursing"


def test_email_search_escapes_like_wildcards(leads_db):
    leads.capture_lead("john_doe@school.edu", "PT")
    leads.capture_lead("johnxdoe@school.edu", "Nursing")
    leads.capture_lead("other@school.edu", "Other")

    underscore = leads.list_leads(email_query="john_doe")
    assert [row["email"] for row in underscore] == ["john_doe@school.edu"]

    percent = leads.list_leads(email_query="%")
    assert percent == []

    source = inspect.getsource(leads.list_leads)
    assert "ESCAPE" in source


def test_email_validation_rejects_review_cases():
    assert leads.is_valid_email("ok.user+tag@example.edu")
    assert not leads.is_valid_email("a@-example.com")
    assert not leads.is_valid_email("a@example-.com")
    assert not leads.is_valid_email("a@.example.com")
    assert not leads.is_valid_email("a.@example.com")
    assert not leads.is_valid_email(("a" * 65) + "@example.com")
    assert not leads.is_valid_email(".leading@example.com")
    assert not leads.is_valid_email("two..dots@example.com")


def test_upsert_preserves_custom_tags_and_existing_source(leads_db):
    leads.capture_lead("tagged@example.edu", "PT")
    conn = sqlite3.connect(str(leads_db))
    try:
        conn.execute(
            "UPDATE leads SET source = ?, tags = ? WHERE email = ?",
            (
                "partner-portal",
                json.dumps([
                    "campaign:spring26",
                    "engagement:new",
                    "interest:pt",
                    "source:partner-portal",
                ]),
                "tagged@example.edu",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    updated = leads.capture_lead("tagged@example.edu", "Nursing")
    assert updated["source"] == "partner-portal"
    assert "campaign:spring26" in updated["tags"]
    assert "source:partner-portal" in updated["tags"]
    assert "interest:nursing" in updated["tags"]
    assert "interest:pt" not in updated["tags"]
    assert "engagement:returning" in updated["tags"]
    assert "source:anatomy-app" not in updated["tags"]


def test_logout_clears_lead_email(leads_db):
    client = _client()
    unlocked = _unlock(client, email="logout@example.edu", career_interest="PT")
    assert unlocked.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get("lead_email") == "logout@example.edu"
        sess["username"] = "logout student"
        sess["subject"] = "anatomy"

    response = client.get("/logout", follow_redirects=False)
    assert response.status_code == 302
    with client.session_transaction() as sess:
        assert not sess.get("lead_email")
        assert sess.get("app_access_granted") is True


def test_consent_audit_fields_recorded_on_access_unlock(leads_db):
    client = _client()
    response = _unlock(client, email="consent@example.edu", career_interest="PT")
    assert response.status_code == 302
    record = leads.get_lead("consent@example.edu")
    assert record["consent_text_version"] == leads.CONSENT_TEXT_VERSION
    assert record["consent_text_sha256"] == leads.CONSENT_TEXT_SHA256
    assert record["consent_at"].endswith("Z")
    assert record["is_test"] == 0
    access_html = (Path(__file__).resolve().parents[1] / "templates" / "access_login.html").read_text(encoding="utf-8")
    assert leads.CONSENT_TEXT in access_html


def test_schema_migration_adds_consent_columns_without_dropping_rows(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy_leads.db"
    monkeypatch.setenv("LEADS_DB_PATH", str(db_path))
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE leads (
                email TEXT PRIMARY KEY,
                career_interest TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL,
                tags TEXT NOT NULL,
                engagement_level TEXT NOT NULL,
                visit_count INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                forwarded_status TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TRIGGER prevent_leads_delete
            BEFORE DELETE ON leads
            BEGIN
                SELECT RAISE(ABORT, 'leads table is append-only');
            END;
            """
        )
        conn.execute(
            """
            INSERT INTO leads (
                email, career_interest, source, tags, engagement_level,
                visit_count, created_at, last_seen_at, forwarded_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy@example.edu",
                "PT",
                "anatomy-app",
                json.dumps(["engagement:new", "interest:pt", "source:anatomy-app"]),
                "new",
                1,
                "2026-12-01T00:00:00Z",
                "2026-12-01T00:00:00Z",
                "skipped",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    leads._SCHEMA_READY.discard(os.path.abspath(str(db_path)))
    record = leads.get_lead("legacy@example.edu")
    assert record["email"] == "legacy@example.edu"
    assert record["career_interest"] == "PT"
    assert record["consent_text_version"] == ""
    assert record["is_test"] == 0

    conn = sqlite3.connect(str(db_path))
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(leads)")}
        trigger = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name = 'prevent_leads_delete'"
        ).fetchone()
        remaining = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
    finally:
        conn.close()
    assert {"consent_text_version", "consent_text_sha256", "consent_at", "is_test"} <= columns
    assert trigger is not None
    assert remaining == 1
    source = inspect.getsource(leads)
    assert "DROP TABLE" not in source.upper()


def test_qa_flag_marks_test_leads_and_admin_hides_them_by_default(leads_db):
    client = _client()
    landing = client.get("/access?qa=1")
    html = landing.get_data(as_text=True)
    assert landing.status_code == 200
    assert 'name="qa"' in html
    assert 'value="1"' in html

    unlocked = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "qa-student@example.edu",
            "career_interest": "Nursing",
            "next": "/",
            "qa": "1",
        },
        follow_redirects=False,
    )
    assert unlocked.status_code == 302
    qa_record = leads.get_lead("qa-student@example.edu")
    assert qa_record["is_test"] == 1
    assert qa_record["consent_text_version"] == leads.CONSENT_TEXT_VERSION

    leads.capture_lead("real-student@example.edu", "PT")
    _grant_admin(client)
    default_page = client.get("/admin/leads")
    default_html = default_page.get_data(as_text=True)
    assert default_page.status_code == 200
    assert "real-student@example.edu" in default_html
    assert "qa-student@example.edu" not in default_html
    assert "Include test leads" in default_html

    included = client.get("/admin/leads?include_test=1")
    included_html = included.get_data(as_text=True)
    assert "qa-student@example.edu" in included_html
    assert "real-student@example.edu" in included_html
    assert "Test" in included_html

    default_export = client.get("/admin/leads/export")
    default_rows = list(csv.DictReader(io.StringIO(default_export.get_data(as_text=True))))
    assert [row["email"] for row in default_rows] == ["real-student@example.edu"]
    assert "consent_text_version" in default_rows[0]
    assert "consent_at" in default_rows[0]
    assert "is_test" in default_rows[0]
    assert default_export.headers.get("Cache-Control") == "no-store"

    test_export = client.get("/admin/leads/export?include_test=1")
    exported = list(csv.DictReader(io.StringIO(test_export.get_data(as_text=True))))
    emails = {row["email"] for row in exported}
    assert emails == {"real-student@example.edu", "qa-student@example.edu"}
    qa_row = next(row for row in exported if row["email"] == "qa-student@example.edu")
    assert qa_row["is_test"] == "1"
    assert qa_row["consent_text_version"] == leads.CONSENT_TEXT_VERSION


def test_api_leads_optional_consent_and_test_defaults(leads_db):
    client = _client()
    _grant_app_access(client, email="api-consent@example.edu")
    saved = _api_post(client, "api-consent@example.edu")
    assert saved.status_code == 200
    record = leads.get_lead("api-consent@example.edu")
    assert record["consent_text_version"] == leads.CONSENT_TEXT_VERSION
    assert record["consent_text_sha256"] == leads.CONSENT_TEXT_SHA256
    assert record["is_test"] == 0

    ignored = _api_post(
        client,
        "api-consent@example.edu",
        extra={"is_test": 1, "consent_text_version": "v1-custom"},
    )
    assert ignored.status_code == 200
    unchanged = leads.get_lead("api-consent@example.edu")
    assert unchanged["is_test"] == 0
    assert unchanged["consent_text_version"] == leads.CONSENT_TEXT_VERSION

    _grant_admin(client)
    flagged = _api_post(
        client,
        "api-consent@example.edu",
        extra={"is_test": 1, "consent_text_version": "v1-custom"},
    )
    assert flagged.status_code == 200
    updated = leads.get_lead("api-consent@example.edu")
    assert updated["is_test"] == 1
    assert updated["consent_text_version"] == "v1-custom"


def test_non_admin_cannot_spoof_is_test_or_wipe_consent(leads_db):
    client = _client()
    unlocked = _unlock(client, email="student-audit@example.edu", career_interest="PT")
    assert unlocked.status_code == 302
    before = leads.get_lead("student-audit@example.edu")
    assert before["is_test"] == 0
    assert before["consent_text_version"] == leads.CONSENT_TEXT_VERSION
    assert before["consent_text_sha256"] == leads.CONSENT_TEXT_SHA256
    assert before["consent_at"]

    with client.session_transaction() as sess:
        sess["csrf_token"] = "test-csrf-token"
    wiped = _api_post(
        client,
        "student-audit@example.edu",
        extra={
            "is_test": True,
            "consent_text_version": "",
            "consent_text_sha256": "   ",
            "consent_at": "",
        },
    )
    assert wiped.status_code == 200
    after = leads.get_lead("student-audit@example.edu")
    assert after["is_test"] == 0
    assert after["consent_text_version"] == before["consent_text_version"]
    assert after["consent_text_sha256"] == before["consent_text_sha256"]
    assert after["consent_at"] == before["consent_at"]

    leads.capture_lead(
        "student-audit@example.edu",
        "PT",
        consent_text_version="",
        consent_text_sha256="",
        consent_at="",
        is_test=1,
    )
    preserved = leads.get_lead("student-audit@example.edu")
    assert preserved["is_test"] == 0
    assert preserved["consent_text_version"] == before["consent_text_version"]
    assert preserved["consent_text_sha256"] == before["consent_text_sha256"]
    assert preserved["consent_at"] == before["consent_at"]


def test_root_qa_query_marks_lead_as_test(leads_db):
    client = _client()
    landing = client.get("/?qa=1", follow_redirects=False)
    assert landing.status_code == 302
    location = landing.headers["Location"]
    assert "/access" in location
    followed = client.get("/?qa=1", follow_redirects=True)
    html = followed.get_data(as_text=True)
    assert followed.status_code == 200
    assert 'name="qa"' in html

    unlocked = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "root-qa@example.edu",
            "career_interest": "PT",
            "next": "/?qa=1",
        },
        follow_redirects=False,
    )
    assert unlocked.status_code == 302
    record = leads.get_lead("root-qa@example.edu")
    assert record is not None
    assert record["is_test"] == 1


def test_nested_next_qa_flag_is_detected(leads_db):
    client = _client()
    page = client.get("/access?next=/?qa%3D1")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert 'name="qa"' in html
    unlocked = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "nested-qa@example.edu",
            "career_interest": "Nursing",
            "next": "/?qa=1",
        },
        follow_redirects=False,
    )
    assert unlocked.status_code == 302
    assert leads.get_lead("nested-qa@example.edu")["is_test"] == 1


def test_real_lead_is_not_flipped_to_test_by_later_qa(leads_db):
    first = leads.capture_lead("keep-real@example.edu", "PT", is_test=0)
    assert first["is_test"] == 0

    client = _client()
    client.get("/access?qa=1")
    unlocked = client.post(
        "/access",
        data={
            "username": ACCESS_USER,
            "password": ACCESS_PASS,
            "email": "keep-real@example.edu",
            "career_interest": "PT",
            "next": "/",
            "qa": "1",
        },
        follow_redirects=False,
    )
    assert unlocked.status_code == 302
    record = leads.get_lead("keep-real@example.edu")
    assert record["is_test"] == 0
    assert record["visit_count"] == 2


def test_logout_and_qa_zero_clear_qa_session(leads_db):
    client = _client()
    client.get("/access?qa=1")
    with client.session_transaction() as sess:
        assert sess.get("qa_lead") is True

    cleared = client.get("/access?qa=0")
    assert cleared.status_code == 200
    with client.session_transaction() as sess:
        assert not sess.get("qa_lead")

    client.get("/access?qa=1")
    unlocked = _unlock(client, email="qa-logout@example.edu", career_interest="PT")
    assert unlocked.status_code == 302
    with client.session_transaction() as sess:
        sess["username"] = "qa logout"
        sess["subject"] = "anatomy"
        assert sess.get("qa_lead") is True
    response = client.get("/logout", follow_redirects=False)
    assert response.status_code == 302
    with client.session_transaction() as sess:
        assert not sess.get("qa_lead")
        assert sess.get("app_access_granted") is True


def test_as_bool_flag_rejects_non_finite_floats():
    assert leads._as_bool_flag(float("nan")) is False
    assert leads._as_bool_flag(float("inf")) is False
    assert leads._as_bool_flag(float("-inf")) is False
    assert leads._as_bool_flag(float("nan"), default=True) is True
    assert leads._as_bool_flag(1) is True
    assert leads._as_bool_flag(0) is False


def test_lead_api_hits_are_pruned_when_over_cap(leads_db):
    web_app.reset_lead_api_rate_limit()
    now = time.time()
    with web_app._LEAD_API_HITS_LOCK:
        for index in range(web_app.LEAD_API_HITS_PRUNE_CAP + 20):
            web_app._LEAD_API_HITS[f"stale-{index}|anon"] = [now - 120]
        web_app._LEAD_API_HITS["fresh|anon"] = [now]
    removed = web_app.prune_lead_api_hits(now=now, force=True)
    assert removed >= web_app.LEAD_API_HITS_PRUNE_CAP
    assert "fresh|anon" in web_app._LEAD_API_HITS
    assert all(not key.startswith("stale-") for key in web_app._LEAD_API_HITS)
    assert len(web_app._LEAD_API_HITS) == 1


def _start_status_server(statuses):
    received = {"count": 0, "auth": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            received["count"] += 1
            received["auth"].append(self.headers.get("Authorization"))
            index = min(received["count"] - 1, len(statuses) - 1)
            self.send_response(int(statuses[index]))
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, format, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, received


def test_forwarding_retries_transient_5xx_then_succeeds(leads_db, monkeypatch):
    server, received = _start_status_server([500, 503, 200])
    try:
        monkeypatch.setenv(
            "COLLEGECONNECT_LEAD_ENDPOINT",
            f"http://127.0.0.1:{server.server_port}/lead",
        )
        monkeypatch.setenv("COLLEGECONNECT_LEAD_TOKEN", "retry-secret-token")
        record = leads.capture_and_forward("retry-ok@example.edu", "PT", sync=True)
        assert record["forwarded_status"] == "forwarded"
        assert received["count"] == 3
        assert received["auth"] == ["Bearer retry-secret-token"] * 3
    finally:
        server.shutdown()
        server.server_close()


def test_forwarding_retries_429_then_succeeds(leads_db, monkeypatch):
    server, received = _start_status_server([429, 200])
    try:
        monkeypatch.setenv(
            "COLLEGECONNECT_LEAD_ENDPOINT",
            f"http://127.0.0.1:{server.server_port}/lead",
        )
        record = leads.capture_and_forward("retry-429@example.edu", "Nursing", sync=True)
        assert record["forwarded_status"] == "forwarded"
        assert received["count"] == 2
    finally:
        server.shutdown()
        server.server_close()


def test_forwarding_does_not_retry_4xx_client_errors(leads_db, monkeypatch):
    server, received = _start_status_server([400, 200])
    try:
        monkeypatch.setenv(
            "COLLEGECONNECT_LEAD_ENDPOINT",
            f"http://127.0.0.1:{server.server_port}/lead",
        )
        record = leads.capture_and_forward("no-retry-400@example.edu", "PTA", sync=True)
        assert record["forwarded_status"] == "failed"
        assert received["count"] == 1
    finally:
        server.shutdown()
        server.server_close()


def test_forwarding_retries_network_errors_up_to_three_attempts(leads_db, monkeypatch):
    attempts = {"count": 0}

    def boom(*args, **kwargs):
        attempts["count"] += 1
        raise leads.URLError("temporary failure")

    monkeypatch.setenv("COLLEGECONNECT_LEAD_ENDPOINT", "https://collegeconnect.example/leads")
    monkeypatch.setattr(leads._FORWARD_OPENER, "open", boom)
    record = leads.capture_and_forward("retry-net@example.edu", "Other", sync=True)
    assert record["forwarded_status"] == "failed"
    assert attempts["count"] == 3


def test_forwarding_health_logs_are_secret_safe(leads_db, monkeypatch, caplog):
    secret = "super-secret-lead-token"
    email = "secret.student@example.edu"
    server, received = _start_status_server([500, 200])
    caplog.set_level(logging.INFO, logger="anatomy.leads")
    try:
        monkeypatch.setenv(
            "COLLEGECONNECT_LEAD_ENDPOINT",
            f"http://127.0.0.1:{server.server_port}/lead",
        )
        monkeypatch.setenv("COLLEGECONNECT_LEAD_TOKEN", secret)
        record = leads.capture_and_forward(email, "PT", sync=True)
        assert record["forwarded_status"] == "forwarded"
        assert received["count"] == 2
    finally:
        server.shutdown()
        server.server_close()

    text = caplog.text
    assert "lead_forward event=retry" in text
    assert "lead_forward event=success" in text
    assert "email=s***@example.edu" in text
    assert "status=500" in text
    assert "status=200" in text
    assert "attempt=1/3" in text
    assert "attempt=2/3" in text
    assert secret not in text
    assert "Authorization" not in text
    assert "Bearer" not in text
    assert email not in text
    assert "COLLEGECONNECT_LEAD_TOKEN" not in text


def test_forwarding_final_failure_is_logged_without_raw_email(leads_db, monkeypatch, caplog):
    email = "fail.log@example.edu"
    caplog.set_level(logging.INFO, logger="anatomy.leads")
    monkeypatch.setenv("COLLEGECONNECT_LEAD_ENDPOINT", "http://example.com/leads")
    monkeypatch.setenv("COLLEGECONNECT_LEAD_TOKEN", "unsafe-secret-token")
    record = leads.capture_and_forward(email, "PT", sync=True)
    assert record["forwarded_status"] == "failed"
    text = caplog.text
    assert "lead_forward event=failure" in text
    assert "email=f***@example.edu" in text
    assert email not in text
    assert "unsafe-secret-token" not in text
    assert "Authorization" not in text


def test_capture_and_forward_never_raises_when_forwarding_breaks(leads_db, monkeypatch):
    monkeypatch.setenv("COLLEGECONNECT_LEAD_ENDPOINT", "https://collegeconnect.example/leads")

    def explode(*args, **kwargs):
        raise RuntimeError("forwarder exploded")

    monkeypatch.setattr(leads, "forward_lead", explode)
    record = leads.capture_and_forward("safe-path@example.edu", "PT", sync=True)
    assert record["email"] == "safe-path@example.edu"
    stored = leads.get_lead("safe-path@example.edu")
    assert stored is not None
    assert stored["career_interest"] == "PT"


def test_retry_backoff_is_configurable_and_bounded(monkeypatch):
    monkeypatch.delenv("COLLEGECONNECT_LEAD_RETRY_BACKOFF", raising=False)
    assert leads.resolve_forward_retry_backoff() == (0.25, 0.75)
    monkeypatch.setenv("COLLEGECONNECT_LEAD_RETRY_BACKOFF", "0,0")
    assert leads.resolve_forward_retry_backoff() == (0.0, 0.0)
    monkeypatch.setenv("COLLEGECONNECT_LEAD_RETRY_BACKOFF", "9,9")
    assert leads.resolve_forward_retry_backoff() == (5.0, 5.0)
    monkeypatch.setenv("COLLEGECONNECT_LEAD_RETRY_BACKOFF", "nope")
    assert leads.resolve_forward_retry_backoff() == (0.25, 0.75)


def test_admin_lead_overrides_require_admin_user_helper(leads_db):
    leads.capture_lead("override@example.edu", "PT")
    client = _client()
    with client.session_transaction() as sess:
        sess["app_access_granted"] = True
        sess["admin_access_granted"] = True
        sess["username"] = "student"
        sess["lead_email"] = "override@example.edu"
        sess["csrf_token"] = "test-csrf-token"

    denied_other = _api_post(client, "other@example.edu", career_interest="Nursing")
    assert denied_other.status_code == 403

    spoofed = _api_post(
        client,
        "override@example.edu",
        extra={"is_test": 1, "consent_text_version": "v1-spoofed"},
    )
    assert spoofed.status_code == 200
    record = leads.get_lead("override@example.edu")
    assert record["is_test"] == 0
    assert record["consent_text_version"] == leads.CONSENT_TEXT_VERSION

    _grant_admin(client)
    allowed = _api_post(
        client,
        "override@example.edu",
        extra={"is_test": 1, "consent_text_version": "v1-admin"},
    )
    assert allowed.status_code == 200
    updated = leads.get_lead("override@example.edu")
    assert updated["is_test"] == 1
    assert updated["consent_text_version"] == "v1-admin"

