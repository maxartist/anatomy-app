import json
import os
import sqlite3
import time

import funnel
import logic
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


def _login_ready(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    _write_progress(progress_file, "reviewer", _base_user())
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    client = web_app.app.test_client()
    _login(client)
    with client.session_transaction() as sess:
        sess["csrf_token"] = "test-csrf-token"
    return client


def test_funnel_schema_is_zero_pii(tmp_path, monkeypatch):
    db_path = tmp_path / "funnel_events.db"
    monkeypatch.setenv("FUNNEL_DB_PATH", str(db_path))
    funnel.record_event("quiz_started", "ch01", db_path=str(db_path))
    columns = funnel.list_event_columns(str(db_path))
    assert columns == ["id", "event_name", "chapter_or_context", "created_at"]
    rows = funnel.list_events(str(db_path))
    blob = json.dumps(rows)
    for forbidden in ("@", "email", "username", "user-agent", "127.0.0.1"):
        assert forbidden not in blob.lower()


def test_record_event_rejects_unknown_names(tmp_path, monkeypatch):
    db_path = tmp_path / "funnel_events.db"
    monkeypatch.setenv("FUNNEL_DB_PATH", str(db_path))
    assert funnel.record_event("page_view", "ch01", db_path=str(db_path)) is False
    assert funnel.list_events(str(db_path)) == []


def test_quiz_start_and_complete_are_recorded_server_side(tmp_path, monkeypatch):
    client = _login_ready(tmp_path, monkeypatch)
    start = client.get("/chapter/1?q_count=1", follow_redirects=True)
    assert start.status_code == 200
    events = funnel.list_events()
    assert any(row["event_name"] == "quiz_started" and row["chapter_or_context"] == "ch01" for row in events)

    with client.session_transaction() as sess:
        qid = sess["quiz_q_ids"][0]
    question = next(q for q in logic.load_chapter_questions(1) if q["id"] == qid)
    client.post("/quiz/submit", data={"answer": question["answer"]}, follow_redirects=True)
    client.post("/quiz/next", follow_redirects=True)
    results = client.get("/results")
    assert results.status_code == 200
    events = funnel.list_events()
    assert any(row["event_name"] == "quiz_completed" for row in events)


def test_review_session_completed_is_recorded(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    today = __import__("spaced_repetition").app_today()
    yesterday = (today - __import__("datetime").timedelta(days=1)).isoformat()
    user = _base_user()
    user["chapters"] = {
        "ch01": {
            "questions": {
                "ch01_q001": {
                    "times_seen": 1,
                    "times_correct": 1,
                    "correct_count": 1,
                    "mastered": False,
                    "ease_factor": 2.5,
                    "interval": 1,
                    "repetitions": 1,
                    "next_review_date": yesterday,
                    "last_reviewed_at": f"{yesterday}T12:00:00Z",
                }
            },
            "badges_earned": [],
            "trophy_earned": False,
            "streak": 0,
            "last_session_date": None,
            "session_history": [],
        }
    }
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    client = web_app.app.test_client()
    _login(client)
    client.get("/review/due", follow_redirects=True)
    question = next(q for q in logic.load_chapter_questions(1) if q["id"] == "ch01_q001")
    client.post("/quiz/submit", data={"answer": question["answer"]}, follow_redirects=True)
    client.post("/quiz/next", follow_redirects=True)
    client.get("/results")
    events = funnel.list_events()
    names = [row["event_name"] for row in events]
    assert "quiz_started" in names
    assert "review_session_completed" in names
    assert "quiz_completed" not in names


def test_cta_endpoint_allowlist_pii_csrf_and_cache(tmp_path, monkeypatch):
    client = _login_ready(tmp_path, monkeypatch)
    missing_csrf = client.post(
        "/api/funnel-event",
        json={"event_name": "collegeconnect_cta_clicked", "chapter_or_context": "cta_footer"},
    )
    assert missing_csrf.status_code == 403
    assert missing_csrf.headers.get("Cache-Control") == "no-store"

    pii = client.post(
        "/api/funnel-event",
        json={
            "event_name": "collegeconnect_cta_clicked",
            "chapter_or_context": "cta_footer",
            "csrf_token": "test-csrf-token",
            "email": "student@example.edu",
        },
    )
    assert pii.status_code == 400
    assert pii.get_json()["error"] == "pii_rejected"

    bad_event = client.post(
        "/api/funnel-event",
        json={
            "event_name": "quiz_started",
            "chapter_or_context": "ch01",
            "csrf_token": "test-csrf-token",
        },
    )
    assert bad_event.status_code == 400

    ok = client.post(
        "/api/funnel-event",
        json={
            "event_name": "collegeconnect_cta_clicked",
            "chapter_or_context": "cta_footer",
            "csrf_token": "test-csrf-token",
        },
    )
    assert ok.status_code == 200
    assert ok.headers.get("Cache-Control") == "no-store"
    rows = funnel.list_events()
    assert rows[-1]["event_name"] == "collegeconnect_cta_clicked"
    assert rows[-1]["chapter_or_context"] == "cta_footer"

    too_big = client.post(
        "/api/funnel-event",
        data="x" * 2000,
        content_type="application/json",
        headers={"X-CSRF-Token": "test-csrf-token"},
    )
    assert too_big.status_code == 413


def test_funnel_endpoint_rate_limit(tmp_path, monkeypatch):
    client = _login_ready(tmp_path, monkeypatch)
    web_app.reset_funnel_api_rate_limit()
    statuses = []
    for _ in range(21):
        response = client.post(
            "/api/funnel-event",
            json={
                "event_name": "collegeconnect_cta_clicked",
                "chapter_or_context": "cta_footer",
                "csrf_token": "test-csrf-token",
            },
        )
        statuses.append(response.status_code)
    assert statuses[:20] == [200] * 20
    assert statuses[20] == 429


def test_admin_funnel_summary_is_admin_only_and_aggregated(tmp_path, monkeypatch):
    db_path = tmp_path / "funnel_events.db"
    monkeypatch.setenv("FUNNEL_DB_PATH", str(db_path))
    funnel.record_event("quiz_started", "ch01", db_path=str(db_path))
    funnel.record_event("quiz_completed", "ch01", db_path=str(db_path))
    funnel.record_event("collegeconnect_cta_clicked", "cta_footer", db_path=str(db_path))

    client = web_app.app.test_client()
    denied = client.get("/admin/funnel/summary")
    assert denied.status_code == 403
    assert denied.headers.get("Cache-Control") == "no-store"

    with client.session_transaction() as sess:
        sess["admin_access_granted"] = True
        sess["username"] = "maxp"
        sess["app_access_granted"] = True
    allowed = client.get("/admin/funnel/summary")
    assert allowed.status_code == 200
    assert allowed.headers.get("Cache-Control") == "no-store"
    payload = allowed.get_json()
    assert payload["ok"] is True
    assert payload["counts"]["all_time"]["quiz_started"] == 1
    assert payload["counts"]["last_7_days"]["quiz_completed"] == 1
    assert payload["counts"]["last_30_days"]["collegeconnect_cta_clicked"] == 1
    raw = json.dumps(payload)
    assert "email" not in raw
    conn = sqlite3.connect(str(db_path))
    stored = conn.execute("SELECT * FROM funnel_events").fetchall()
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert stored
    assert str(mode).lower() == "wal"


def test_client_funnel_rejects_non_allowlisted_contexts(tmp_path, monkeypatch):
    client = _login_ready(tmp_path, monkeypatch)
    for bad in ("alice@example.com", "drop table students", "cta_header", "ch01"):
        response = client.post(
            "/api/funnel-event",
            json={
                "event_name": "collegeconnect_cta_clicked",
                "chapter_or_context": bad,
                "csrf_token": "test-csrf-token",
            },
        )
        assert response.status_code == 400
        assert response.headers.get("Cache-Control") == "no-store"
        assert response.get_json()["error"] == "invalid_context"
    assert funnel.list_events() == []
    assert funnel.record_event("collegeconnect_cta_clicked", "alice@example.com") is False


def test_funnel_rate_limit_ignores_rotating_forwarded_for(tmp_path, monkeypatch):
    client = _login_ready(tmp_path, monkeypatch)
    web_app.reset_funnel_api_rate_limit()
    statuses = []
    for index in range(21):
        response = client.post(
            "/api/funnel-event",
            json={
                "event_name": "collegeconnect_cta_clicked",
                "chapter_or_context": "cta_footer",
                "csrf_token": "test-csrf-token",
            },
            headers={"X-Forwarded-For": f"203.0.113.{index}"},
        )
        statuses.append(response.status_code)
    assert statuses[:20] == [200] * 20
    assert statuses[20] == 429
    assert statuses[20] != 200


def test_funnel_rate_limit_dict_is_capped(tmp_path, monkeypatch):
    client = _login_ready(tmp_path, monkeypatch)
    web_app.reset_funnel_api_rate_limit()
    now = time.time()
    with web_app._FUNNEL_API_HITS_LOCK:
        for index in range(web_app.FUNNEL_API_HITS_CAP + 40):
            web_app._FUNNEL_API_HITS[f"user{index}|127.0.0.1"] = [now - index]
    response = client.post(
        "/api/funnel-event",
        json={
            "event_name": "collegeconnect_cta_clicked",
            "chapter_or_context": "cta_footer",
            "csrf_token": "test-csrf-token",
        },
    )
    assert response.status_code == 200
    assert len(web_app._FUNNEL_API_HITS) <= web_app.FUNNEL_API_HITS_CAP


def test_funnel_read_only_db_returns_json_500(tmp_path, monkeypatch):
    client = _login_ready(tmp_path, monkeypatch)
    db_path = funnel.get_funnel_db_path()
    funnel.ensure_schema(db_path)
    parent = os.path.dirname(db_path)
    os.chmod(db_path, 0o444)
    os.chmod(parent, 0o555)
    try:
        response = client.post(
            "/api/funnel-event",
            json={
                "event_name": "collegeconnect_cta_clicked",
                "chapter_or_context": "cta_footer",
                "csrf_token": "test-csrf-token",
            },
        )
    finally:
        os.chmod(parent, 0o755)
        if os.path.exists(db_path):
            os.chmod(db_path, 0o644)
    assert response.status_code == 500
    assert response.headers.get("Cache-Control") == "no-store"
    assert response.is_json
    assert response.get_json()["error"] == "save_failed"


def test_funnel_chunked_oversized_payload_is_rejected(tmp_path, monkeypatch):
    client = _login_ready(tmp_path, monkeypatch)
    from io import BytesIO
    from werkzeug.test import EnvironBuilder

    builder = EnvironBuilder(
        path="/api/funnel-event",
        method="POST",
        data=b"x" * 2000,
        content_type="application/json",
        headers={"X-CSRF-Token": "test-csrf-token"},
    )
    environ = builder.get_environ()
    environ.pop("CONTENT_LENGTH", None)
    environ["wsgi.input"] = BytesIO(b"x" * 2000)
    response = client.open(environ)
    assert response.status_code == 413
    assert response.headers.get("Cache-Control") == "no-store"
    assert response.get_json()["error"] == "too_large"
