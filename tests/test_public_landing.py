import os

import collegeconnect
import funnel
import leads
import logic
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


HEADLINE = "Free Anatomy & Physiology Practice Quizzes"
SUBHEAD = (
    "Test yourself with interactive A&P practice questions, spaced review, "
    "and timed exams built for future healthcare students."
)
SAMPLE_PROMPT = "Try 4 sample questions right now — no sign-up needed."
GATE_CTA = (
    "Want all 28 chapters, spaced review, and timed practice exams? "
    "Enter your email for free access."
)


def _client():
    web_app.app.config["TESTING"] = True
    return web_app.app.test_client()


def test_logged_out_root_is_indexable_public_landing(tmp_path, monkeypatch):
    leads_db = tmp_path / "anatomy_leads.db"
    funnel_db = tmp_path / "funnel_events.db"
    progress_file = tmp_path / "progress.json"
    monkeypatch.setenv("LEADS_DB_PATH", str(leads_db))
    monkeypatch.setenv("FUNNEL_DB_PATH", str(funnel_db))
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))

    client = _client()
    response = client.get("/")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Free Anatomy &amp; Physiology Practice Quizzes" in html
    assert "<h1>Free Anatomy &amp; Physiology Practice Quizzes</h1>" in html
    assert "Test yourself with interactive A&amp;P practice questions, spaced review, and timed exams built for future healthcare students." in html
    assert SAMPLE_PROMPT in html
    assert "Want all 28 chapters, spaced review, and timed practice exams? Enter your email for free access." in html
    assert 'href="/access"' in html
    assert '<link rel="canonical" href="https://ap.collegeconnect.biz/">' in html
    assert 'content="Test yourself with interactive A&amp;P practice questions, spaced review, and timed exams built for future healthcare students."' in html
    assert 'property="og:title"' in html
    assert 'property="og:url" content="https://ap.collegeconnect.biz/"' in html
    assert "application/ld+json" in html
    assert '"@type": "WebApplication"' in html or '"@type":"WebApplication"' in html
    assert '"@type": "Quiz"' in html or '"@type":"Quiz"' in html
    assert html.count('class="card sample-question"') == 4
    assert html.count('class="sample-option"') == 16
    assert "/static/js/sample-quiz.js" in html
    assert "Welcome back" not in html

    samples = collegeconnect.load_sample_questions()
    assert len(samples) == 4
    chapters = {item["chapter"] for item in samples}
    assert len(chapters) == 4
    for item in samples:
        assert item["question"] in html
        bank = next(q for q in logic.load_chapter_questions(item["chapter"]) if q["id"] == item["id"])
        assert item["question"] == bank["question"]
        assert item["answer"] == str(bank["answer"]).upper()

    assert not leads_db.exists()
    assert not progress_file.exists()
    assert funnel.list_events() == []


def test_practice_alias_matches_logged_out_landing():
    client = _client()
    root = client.get("/")
    practice = client.get("/practice")
    assert practice.status_code == 200
    assert "Free Anatomy &amp; Physiology Practice Quizzes" in practice.get_data(as_text=True)
    assert root.get_data(as_text=True) == practice.get_data(as_text=True)


def test_logged_in_root_goes_to_home_dashboard(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    _write_progress(progress_file, "reviewer", _base_user())
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    client = _client()
    _login(client)
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/home")
    home = client.get("/home")
    assert home.status_code == 200
    assert "Welcome back" in home.get_data(as_text=True)


def test_access_gate_still_works_directly():
    client = _client()
    response = client.get("/access")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Unlock App" in html
    assert 'name="email"' in html


def test_protected_routes_remain_auth_gated():
    client = _client()
    for path in (
        "/home",
        "/chapters",
        "/exam",
        "/exam/results",
        "/progress",
        "/stats",
        "/review/due",
        "/admin/leads",
        "/api/leads",
        "/api/funnel-event",
    ):
        response = client.get(path, follow_redirects=False)
        if path.startswith("/api/"):
            assert response.status_code in {302, 401, 405}
            if response.status_code == 302:
                assert "/access" in response.headers["Location"]
        elif path.startswith("/admin/"):
            assert response.status_code in {302, 403}
        else:
            assert response.status_code == 302
            assert "/access" in response.headers["Location"]


def test_robots_and_sitemap_hygiene():
    client = _client()
    robots = client.get("/robots.txt")
    body = robots.get_data(as_text=True)
    assert robots.status_code == 200
    assert "Allow: /" in body
    for needle in ("Disallow: /admin/", "Disallow: /api/", "Disallow: /exam/", "Disallow: /progress"):
        assert needle in body
    assert "Sitemap: https://ap.collegeconnect.biz/sitemap.xml" in body

    sitemap = client.get("/sitemap.xml")
    xml = sitemap.get_data(as_text=True)
    assert sitemap.status_code == 200
    assert "https://ap.collegeconnect.biz/" in xml
    assert "/admin/" not in xml
    assert "/api/" not in xml
    assert "/exam/" not in xml
    assert "/progress" not in xml


def test_service_worker_still_excludes_admin_and_api():
    sw = (web_app.APP_DIR if hasattr(web_app, "APP_DIR") else os.path.dirname(web_app.__file__))
    text = open(os.path.join(os.path.dirname(__file__), "..", "static", "sw.js"), encoding="utf-8").read()
    assert '"/admin"' in text
    assert '"/api"' in text
    assert "NEVER_CACHE_PREFIXES" in text
    assert "/progress" in text
    client = _client()
    response = client.get("/sw.js")
    served = response.get_data(as_text=True)
    assert '"/admin"' in served
    assert '"/api"' in served


def test_root_qa_query_still_redirects_to_access_gate():
    client = _client()
    landing = client.get("/?qa=1", follow_redirects=False)
    assert landing.status_code == 302
    assert "/access" in landing.headers["Location"]
