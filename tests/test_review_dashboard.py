import json
from datetime import timedelta

import logic
import spaced_repetition as sr
import web_app


def _write_progress(path, user_key, user):
    path.write_text(json.dumps({"users": {user_key: user}}), encoding="utf-8")


def _login(client, username="reviewer"):
    with client.session_transaction() as sess:
        sess["app_access_granted"] = True
        sess["username"] = username
        sess["subject"] = "anatomy"


def _base_user(display_name="Reviewer"):
    return {
        "display_name": display_name,
        "sets": {
            "set1": logic._empty_set_data(),
            "set2": logic._empty_set_data(),
            "set3": logic._empty_set_data(),
        },
        "current_rank": "Pre-Physical Therapist Assistant",
        "ranks_earned": ["Pre-Physical Therapist Assistant"],
        "belt_earned": False,
        "seen_quotes": [],
        "final_exam": logic._empty_final_exam(),
        "chapters": {},
        "algebra": logic._empty_algebra_data(),
    }


def test_home_renders_empty_review_queue(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    response = client.get("/home")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Review Due Today" in html
    assert "No questions have been reviewed yet" in html
    assert "Start Review" not in html


def test_home_renders_due_queue_and_review_updates_sm2(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    today = sr.utc_today()
    yesterday = (today - timedelta(days=1)).isoformat()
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

    client = web_app.app.test_client()
    _login(client)

    home = client.get("/home")
    html = home.get_data(as_text=True)
    assert home.status_code == 200
    assert "Review Due Today" in html
    assert "Start Review" in html
    assert "Levels of Organization" in html

    start = client.get("/review/due", follow_redirects=False)
    assert start.status_code == 302
    assert "/quiz/ready" in start.headers["Location"]

    ready = client.get("/quiz/ready")
    assert ready.status_code == 200
    assert "Review Due Today" in ready.get_data(as_text=True)

    quiz = client.get("/quiz")
    quiz_html = quiz.get_data(as_text=True)
    assert quiz.status_code == 200
    assert "ch01_q001" in quiz_html or "ankle and foot" in quiz_html

    submit = client.post("/quiz/submit", data={"answer": "C"}, follow_redirects=True)
    assert submit.status_code == 200

    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    state = saved["users"]["reviewer"]["chapters"]["ch01"]["questions"]["ch01_q001"]
    assert state["repetitions"] == 2
    assert state["interval"] == 6
    assert state["next_review_date"] == (today + timedelta(days=6)).isoformat()
    assert state["last_reviewed_at"]
    assert state["times_seen"] == 2

    due = logic.get_due_reviews(saved["users"]["reviewer"], today=today)
    assert due["due_count"] == 0

    home_after = client.get("/home")
    after_html = home_after.get_data(as_text=True)
    assert "You are caught up" in after_html
    assert "Start Review" not in after_html


def test_review_route_redirects_home_when_nothing_due(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    _write_progress(progress_file, "reviewer", _base_user())
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    response = client.get("/review/due", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/home")
