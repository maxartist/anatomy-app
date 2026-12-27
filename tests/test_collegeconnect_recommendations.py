import json
from urllib.parse import parse_qs, urlparse

import collegeconnect
import funnel
import leads
import logic
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


COPY_BY_INTEREST = {
    "PT": "Studying for a PT program? Compare local Physical Therapy programs in NY, NJ, and CT on CollegeConnect.",
    "PTA": "Looking at PTA school? Browse accredited Physical Therapist Assistant programs near you on CollegeConnect.",
    "Nursing": "Getting ready for nursing school? Compare local Nursing programs in NY, NJ, and CT on CollegeConnect.",
    "Radiology": "Interested in medical imaging? Explore local Radiology and Radiologic Tech programs on CollegeConnect.",
    "Medical Assistant": "Planning a Medical Assistant path? Compare local Medical Assistant programs near you on CollegeConnect.",
    "": "Exploring healthcare careers? Compare local NY, NJ, and CT health programs on CollegeConnect.",
    "Other": "Exploring healthcare careers? Compare local NY, NJ, and CT health programs on CollegeConnect.",
}


def _isolate(tmp_path, monkeypatch, username="reviewer", algebra=False):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    user["algebra_access"] = True
    _write_progress(progress_file, username, user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "anatomy_leads.db"))
    monkeypatch.setenv("EXAM_STORE_DIR", str(tmp_path / "exam_sessions"))
    monkeypatch.delenv("COLLEGECONNECT_LEAD_ENDPOINT", raising=False)
    client = web_app.app.test_client()
    _login(client, username=username)
    if algebra:
        with client.session_transaction() as sess:
            sess["subject"] = "algebra"
    return client


def _set_interest(client, email, career_interest):
    leads.capture_lead(email, career_interest)
    with client.session_transaction() as sess:
        sess["lead_email"] = email
        sess["csrf_token"] = "test-csrf-token"


def _complete_one_question_quiz(client, chapter=1):
    start = client.get(f"/chapter/{chapter}?q_count=1", follow_redirects=True)
    assert start.status_code == 200
    with client.session_transaction() as sess:
        qid = sess["quiz_q_ids"][0]
        subject = sess.get("quiz_subject") or sess.get("subject") or "anatomy"
    if subject == "algebra":
        question = next(q for q in logic.load_algebra_chapter_questions(chapter) if q["id"] == qid)
    else:
        question = next(q for q in logic.load_chapter_questions(chapter) if q["id"] == qid)
    client.post("/quiz/submit", data={"answer": question["answer"]}, follow_redirects=True)
    client.post("/quiz/next", follow_redirects=True)
    return client.get("/results")


def _complete_short_exam(client):
    start = client.post(
        "/exam",
        data={"question_count": "10", "time_limit": "10", "scope": "selected", "chapters": ["1"]},
        follow_redirects=False,
    )
    assert start.status_code == 302
    with client.session_transaction() as sess:
        exam_id = sess.get("exam_id")
    state = json.loads(open(web_app._exam_store_path(exam_id), encoding="utf-8").read())
    q_map = {q["id"]: q for q in logic.load_chapter_questions(1)}
    for qid in state["q_ids"]:
        take = client.get("/exam/take")
        assert take.status_code == 200
        client.post("/exam/take", data={"answer": q_map[qid]["answer"]}, follow_redirects=False)
    return client.get("/exam/results")


def _assert_safe_program_link(html, email, username):
    assert "https://collegeconnect.biz/health-programs/" in html
    assert 'rel="noopener noreferrer"' in html
    assert 'target="_blank"' in html
    hrefs = []
    for chunk in html.split('href="')[1:]:
        hrefs.append(chunk.split('"', 1)[0])
    program_hrefs = [href for href in hrefs if "collegeconnect.biz/health-programs" in href]
    assert program_hrefs
    for href in program_hrefs:
        parsed = urlparse(href.replace("&amp;", "&"))
        query = parse_qs(parsed.query)
        assert query.get("utm_source") == ["ap_app"]
        assert query.get("utm_medium") == ["contextual_cta"]
        assert query.get("utm_campaign") == ["apa31"]
        lowered = href.lower()
        assert "@" not in href
        assert email.lower() not in lowered
        assert username.lower() not in lowered
        assert "email=" not in lowered
        assert "username=" not in lowered


def test_recommendation_copy_covers_all_interests_and_fallback():
    for interest, copy in COPY_BY_INTEREST.items():
        assert collegeconnect.recommendation_copy(interest) == copy
    assert collegeconnect.recommendation_copy("undecided") == COPY_BY_INTEREST[""]
    url = collegeconnect.programs_url()
    assert url.startswith("https://collegeconnect.biz/health-programs/?")
    assert "utm_source=ap_app" in url
    assert "utm_medium=contextual_cta" in url
    assert "utm_campaign=apa31" in url
    assert "@" not in url


def test_quiz_exam_and_progress_render_all_career_copy_variants(tmp_path, monkeypatch):
    for interest, copy in COPY_BY_INTEREST.items():
        client = _isolate(tmp_path, monkeypatch)
        email = f"{(interest or 'none').replace(' ', '-').lower()}@example.edu"
        _set_interest(client, email, interest)

        results = _complete_one_question_quiz(client)
        results_html = results.get_data(as_text=True)
        assert results.status_code == 200
        assert copy in results_html
        assert 'data-funnel-cta="cta_quiz_results"' in results_html
        _assert_safe_program_link(results_html, email, "reviewer")

        progress = client.get("/progress")
        progress_html = progress.get_data(as_text=True)
        assert progress.status_code == 200
        assert copy in progress_html
        assert 'data-funnel-cta="cta_progress"' in progress_html
        _assert_safe_program_link(progress_html, email, "reviewer")

        stats = client.get("/stats")
        stats_html = stats.get_data(as_text=True)
        assert stats.status_code == 200
        assert copy in stats_html

        exam = _complete_short_exam(client)
        exam_html = exam.get_data(as_text=True)
        assert exam.status_code == 200
        assert copy in exam_html
        assert 'data-funnel-cta="cta_exam_results"' in exam_html
        _assert_safe_program_link(exam_html, email, "reviewer")


def test_missing_lead_uses_undecided_fallback_copy(tmp_path, monkeypatch):
    client = _isolate(tmp_path, monkeypatch)
    with client.session_transaction() as sess:
        sess["csrf_token"] = "test-csrf-token"
        sess.pop("lead_email", None)
    html = client.get("/progress").get_data(as_text=True)
    assert COPY_BY_INTEREST[""] in html


def test_algebra_mode_hides_healthcare_program_recommendations(tmp_path, monkeypatch):
    client = _isolate(tmp_path, monkeypatch, algebra=True)
    _set_interest(client, "algebra-student@example.edu", "PT")
    progress_html = client.get("/progress").get_data(as_text=True)
    stats_html = client.get("/stats").get_data(as_text=True)
    for html in (progress_html, stats_html):
        assert COPY_BY_INTEREST["PT"] not in html
        assert "collegeconnect.biz/health-programs" not in html
        assert "cta_progress" not in html

    results = _complete_one_question_quiz(client, chapter=1)
    results_html = results.get_data(as_text=True)
    assert results.status_code == 200
    assert COPY_BY_INTEREST["PT"] not in results_html
    assert "collegeconnect.biz/health-programs" not in results_html
    exam = client.get("/exam", follow_redirects=False)
    assert exam.status_code == 302


def test_new_cta_contexts_are_allowlisted_and_unknown_values_are_rejected(tmp_path, monkeypatch):
    client = _isolate(tmp_path, monkeypatch)
    _set_interest(client, "cta-student@example.edu", "Nursing")
    for context in ("cta_quiz_results", "cta_exam_results", "cta_progress"):
        assert context in funnel.ALLOWED_CLIENT_CONTEXTS
        assert context in funnel.ALLOWED_SERVER_CONTEXTS
        ok = client.post(
            "/api/funnel-event",
            json={
                "event_name": "collegeconnect_cta_clicked",
                "chapter_or_context": context,
                "csrf_token": "test-csrf-token",
            },
        )
        assert ok.status_code == 200
        assert ok.headers.get("Cache-Control") == "no-store"

    for bad in ("cta_header", "alice@example.com", "cta_quiz_results_extra", "Nursing"):
        denied = client.post(
            "/api/funnel-event",
            json={
                "event_name": "collegeconnect_cta_clicked",
                "chapter_or_context": bad,
                "csrf_token": "test-csrf-token",
            },
        )
        assert denied.status_code == 400
        assert denied.headers.get("Cache-Control") == "no-store"
        assert denied.get_json()["error"] == "invalid_context"

    stored = funnel.list_events()
    contexts = {row["chapter_or_context"] for row in stored}
    assert {"cta_quiz_results", "cta_exam_results", "cta_progress"} <= contexts
    assert "alice@example.com" not in contexts
