import json
import time
from pathlib import Path

import leads
import logic
import shares
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


def _client_with_user(tmp_path, monkeypatch, username="reviewer"):
    progress_file = tmp_path / "progress.json"
    _write_progress(progress_file, username, _base_user())
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setenv("EXAM_STORE_DIR", str(tmp_path / "exam_sessions"))
    client = web_app.app.test_client()
    _login(client, username=username)
    with client.session_transaction() as sess:
        sess["csrf_token"] = "test-csrf-token"
        sess["lead_email"] = "secret.student@example.edu"
    return client, progress_file


def _create_share(client, kind="progress", chapter=None):
    payload = {"kind": kind, "csrf_token": "test-csrf-token"}
    if chapter is not None:
        payload["chapter"] = chapter
    return client.post("/api/share", json=payload)


def test_share_schema_is_zero_pii(tmp_path, monkeypatch):
    db_path = tmp_path / "share_cards.db"
    monkeypatch.setenv("SHARE_DB_PATH", str(db_path))
    record = shares.create_share({
        "kind": "quiz",
        "label": "Chapter 1: Levels of Organization",
        "score": 8,
        "total": 10,
        "pct": 80,
        "mastered": 3,
        "questions": 10,
    }, db_path=str(db_path))
    columns = shares.list_share_columns(str(db_path))
    assert columns == [
        "token", "kind", "label", "score", "total", "pct",
        "mastered", "questions", "created_at", "expires_at",
    ]
    blob = json.dumps(record)
    for forbidden in ("@", "email", "username", "secret.student", "reviewer"):
        assert forbidden not in blob.lower()


def test_share_payload_keeps_full_question_bank_counts():
    payload = shares.build_share_payload(
        "progress",
        "Chapter mastery",
        score=12,
        total=714,
        mastered=12,
        questions=714,
    )
    assert payload["total"] == 714
    assert payload["questions"] == 714
    assert payload["mastered"] == 12


def test_sanitize_label_rejects_pii_and_html():
    assert shares.sanitize_label("alice@example.edu") == "A&P study result"
    assert shares.sanitize_label("<script>alert(1)</script>") == "A&P study result"
    assert shares.sanitize_label("Chapter 5: Tissues") == "Chapter 5: Tissues"


def test_create_and_open_public_share_card(tmp_path, monkeypatch):
    client, _progress = _client_with_user(tmp_path, monkeypatch)
    created = _create_share(client, kind="progress")
    assert created.status_code == 200
    payload = created.get_json()
    assert payload["ok"] is True
    token = payload["token"]
    assert shares.is_valid_token(token)
    raw = json.dumps(payload)
    assert "secret.student@example.edu" not in raw
    assert "reviewer" not in raw
    assert "@" not in raw

    public = web_app.app.test_client()
    page = public.get(f"/share/{token}")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert page.headers.get("Cache-Control") == "public, max-age=300"
    assert "secret.student@example.edu" not in html
    assert "reviewer" not in html
    assert "Start studying on ap.collegeconnect.biz" in html
    assert "utm_source=share" in html
    assert f"ref={token}" in html
    assert "<script>alert(1)</script>" not in html


def test_forged_and_tampered_share_tokens_are_rejected(tmp_path, monkeypatch):
    client, _progress = _client_with_user(tmp_path, monkeypatch)
    created = _create_share(client, kind="progress")
    token = created.get_json()["token"]
    public = web_app.app.test_client()
    for bad in (
        "short",
        token[:-1] + ("A" if token[-1] != "A" else "B"),
        "not_a_real_share_token",
        "abc@example.comxxxx",
        "javascript:alert(1)xx",
    ):
        response = public.get("/share/" + bad)
        html = response.get_data(as_text=True)
        assert response.status_code == 404
        assert "secret.student" not in html
        if shares.is_valid_token(bad) is False:
            assert "Chapter mastery" not in html


def test_share_create_ignores_client_supplied_score_and_label(tmp_path, monkeypatch):
    client, _progress = _client_with_user(tmp_path, monkeypatch)
    forged = client.post(
        "/api/share",
        json={
            "kind": "progress",
            "label": "Hacked <b>alice@example.edu</b>",
            "score": 999,
            "pct": 100,
            "csrf_token": "test-csrf-token",
        },
    )
    assert forged.status_code == 200
    card = forged.get_json()["card"]
    assert "alice@example.edu" not in json.dumps(card)
    assert card["label"] == "Chapter mastery"
    assert card["pct"] != 100 or card["score"] != 999


def test_quiz_and_exam_pages_offer_share_and_algebra_stays_isolated(tmp_path, monkeypatch):
    client, progress_file = _client_with_user(tmp_path, monkeypatch)
    start = client.get("/chapter/1?q_count=1", follow_redirects=True)
    assert start.status_code == 200
    with client.session_transaction() as sess:
        qid = sess["quiz_q_ids"][0]
    question = next(q for q in logic.load_chapter_questions(1) if q["id"] == qid)
    client.post("/quiz/submit", data={"answer": question["answer"]}, follow_redirects=True)
    client.post("/quiz/next", follow_redirects=True)
    results = client.get("/results")
    html = results.get_data(as_text=True)
    assert results.status_code == 200
    assert "Copy share link" in html
    quiz_share = _create_share(client, kind="quiz")
    assert quiz_share.status_code == 200
    assert quiz_share.get_json()["card"]["kind"] == "quiz"

    exam = client.post(
        "/exam",
        data={"question_count": "10", "time_limit": "10", "scope": "all"},
        follow_redirects=True,
    )
    assert exam.status_code == 200
    finish = client.post("/exam/finish", data={"timed_out": "1"}, follow_redirects=True)
    exam_html = finish.get_data(as_text=True)
    assert "Copy share link" in exam_html
    exam_share = _create_share(client, kind="exam")
    assert exam_share.status_code == 200

    chapters = client.get("/chapters")
    assert "Create share link" in chapters.get_data(as_text=True)
    chapter_share = _create_share(client, kind="chapter", chapter=1)
    assert chapter_share.status_code == 200

    with client.session_transaction() as sess:
        sess["subject"] = "algebra"
    algebra_chapters = client.get("/chapters")
    algebra_html = algebra_chapters.get_data(as_text=True)
    assert "Create share link" not in algebra_html
    blocked = _create_share(client, kind="progress")
    assert blocked.status_code == 403
    assert blocked.get_json()["error"] == "algebra_isolated"


def test_share_requires_login_and_csrf(tmp_path, monkeypatch):
    client, _progress = _client_with_user(tmp_path, monkeypatch)
    missing = client.post("/api/share", json={"kind": "progress"})
    assert missing.status_code == 403
    anonymous = web_app.app.test_client()
    denied = anonymous.post("/api/share", json={"kind": "progress", "csrf_token": "x"})
    assert denied.status_code in (302, 401)


def test_referral_and_utm_survive_access_signup(tmp_path, monkeypatch):
    db_path = tmp_path / "anatomy_leads.db"
    monkeypatch.setenv("LEADS_DB_PATH", str(db_path))
    client = web_app.app.test_client()
    landing = client.get(
        "/access?ref=shareToken_01&utm_source=share&utm_medium=referral&utm_campaign=study_group"
    )
    html = landing.get_data(as_text=True)
    assert landing.status_code == 200
    assert 'name="utm_source"' in html
    assert "shareToken_01" in html

    unlock = client.post(
        "/access",
        data={
            "username": "access-user",
            "password": "access-pass",
            "email": "referred@example.edu",
            "career_interest": "PT",
            "next": "/",
            "ref": "shareToken_01",
            "utm_source": "share",
            "utm_medium": "referral",
            "utm_campaign": "study_group",
        },
        follow_redirects=False,
    )
    assert unlock.status_code == 302
    record = leads.get_lead("referred@example.edu")
    assert record["referral_source"] == "shareToken_01"
    assert record["utm_source"] == "share"
    assert record["utm_medium"] == "referral"
    assert record["utm_campaign"] == "study_group"


def test_attribution_sanitizer_rejects_emails_html_and_control_chars():
    assert leads.sanitize_attribution_value("share") == "share"
    assert leads.sanitize_attribution_value("alice@example.edu") == ""
    assert leads.sanitize_attribution_value("<script>") == ""
    assert leads.sanitize_attribution_value("ok\ninject") == ""
    assert leads.sanitize_attribution_value("x" * 80) == ""
    dirty = leads.sanitize_attribution({
        "utm_source": "share",
        "utm_medium": "alice@example.edu",
        "utm_campaign": "<b>x</b>",
        "ref": "token-1",
    })
    assert dirty["utm_source"] == "share"
    assert dirty["utm_medium"] == ""
    assert dirty["utm_campaign"] == ""
    assert dirty["referral_source"] == "token-1"


def test_unauthenticated_redirect_preserves_referral_query():
    client = web_app.app.test_client()
    response = client.get(
        "/home?ref=abc12345&utm_source=share&utm_medium=referral&utm_campaign=study_group",
        follow_redirects=False,
    )
    assert response.status_code == 302
    location = response.headers["Location"]
    assert "/access" in location
    assert "utm_source=share" in location
    assert "ref=abc12345" in location


def _finish_one_question_quiz(client):
    start = client.get("/chapter/1?q_count=1", follow_redirects=True)
    assert start.status_code == 200
    with client.session_transaction() as sess:
        qid = sess["quiz_q_ids"][0]
    question = next(q for q in logic.load_chapter_questions(1) if q["id"] == qid)
    client.post("/quiz/submit", data={"answer": question["answer"]}, follow_redirects=True)
    client.post("/quiz/next", follow_redirects=True)
    results = client.get("/results")
    assert results.status_code == 200
    return results


def test_quiz_share_does_not_leak_across_user_login(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    progress_file.write_text(
        json.dumps({"users": {"student1": _base_user("Student One"), "student2": _base_user("Student Two")}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    client = web_app.app.test_client()
    _login(client, username="student1")
    with client.session_transaction() as sess:
        sess["csrf_token"] = "test-csrf-token"
    _finish_one_question_quiz(client)
    first = _create_share(client, kind="quiz")
    assert first.status_code == 200
    student1_card = first.get_json()["card"]

    switched = client.post("/login", data={"name": "student2"}, follow_redirects=False)
    assert switched.status_code == 302
    with client.session_transaction() as sess:
        sess["csrf_token"] = "test-csrf-token"
        assert "last_quiz_share" not in sess
        sess["username"] = "student2"
    leaked = _create_share(client, kind="quiz")
    assert leaked.status_code == 400
    assert leaked.get_json()["error"] == "unavailable"

    picked = client.get("/pick/student2", follow_redirects=False)
    assert picked.status_code == 302
    with client.session_transaction() as sess:
        sess["csrf_token"] = "test-csrf-token"
        sess["last_quiz_share"] = {
            "kind": "quiz",
            "username": "student1",
            "label": "Chapter 1: Levels of Organization",
            "score": student1_card["score"],
            "total": student1_card["total"],
            "pct": student1_card["pct"],
            "mastered": student1_card["mastered"],
            "questions": student1_card["questions"],
        }
        sess["username"] = "student2"
    ownership = _create_share(client, kind="quiz")
    assert ownership.status_code == 400
    public = web_app.app.test_client().get(first.get_json()["url"])
    html = public.get_data(as_text=True)
    assert "student1" not in html
    assert "student2" not in html


def test_share_chunked_oversized_payload_is_rejected(tmp_path, monkeypatch):
    client, _progress = _client_with_user(tmp_path, monkeypatch)
    from io import BytesIO
    from werkzeug.test import EnvironBuilder

    builder = EnvironBuilder(
        path="/api/share",
        method="POST",
        data=b"x" * 50000,
        content_type="application/json",
        headers={"X-CSRF-Token": "test-csrf-token"},
    )
    environ = builder.get_environ()
    environ.pop("CONTENT_LENGTH", None)
    environ["wsgi.input"] = BytesIO(b"x" * 50000)
    environ["wsgi.input_terminated"] = True
    response = client.open(environ)
    assert response.status_code == 413
    assert response.headers.get("Cache-Control") == "no-store"
    assert response.get_json()["error"] == "too_large"


def test_share_create_hit_map_is_capped(tmp_path, monkeypatch):
    client, _progress = _client_with_user(tmp_path, monkeypatch)
    web_app.reset_share_create_rate_limit()
    now = time.time()
    with web_app._SHARE_CREATE_HITS_LOCK:
        for index in range(560):
            web_app._SHARE_CREATE_HITS[f"user{index}|127.0.0.1"] = [now - index]
    response = _create_share(client, kind="progress")
    assert response.status_code == 200
    assert len(web_app._SHARE_CREATE_HITS) <= web_app.SHARE_CREATE_HITS_CAP


def test_public_share_page_ignores_untrusted_query_overrides(tmp_path, monkeypatch):
    client, _progress = _client_with_user(tmp_path, monkeypatch)
    created = _create_share(client, kind="progress")
    token = created.get_json()["token"]
    public = web_app.app.test_client()
    page = public.get(f"/share/{token}?utm_source=attacker_src&ref=attacker_ref")
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert page.headers.get("Cache-Control") == "public, max-age=300"
    assert "attacker_src" not in html
    assert "attacker_ref" not in html
    assert f"ref={token}" in html
    assert "utm_source=share" in html


def test_share_pages_do_not_use_safe_filter_on_user_input():
    root = Path(__file__).resolve().parents[1]
    for name in ("share_card.html", "share_missing.html", "_share_widget.html"):
        text = (root / "templates" / name).read_text(encoding="utf-8")
        assert "|safe" not in text
