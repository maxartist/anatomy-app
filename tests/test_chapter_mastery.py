import json
from datetime import timedelta

import logic
import spaced_repetition as sr
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


def _chapter_bucket(states):
    return {
        "questions": states,
        "badges_earned": [],
        "trophy_earned": False,
        "streak": 0,
        "last_session_date": None,
        "session_history": [],
    }


def test_weakest_chapter_falls_back_to_chapter_one_without_progress():
    assert logic.pick_weakest_chapter(_base_user()) == 1
    rows = logic.chapter_mastery_rows(_base_user())
    assert len(rows) == 28
    assert all(row["mastery_pct"] == 0 for row in rows)


def test_weakest_chapter_prefers_low_mastery_then_overdue():
    today = sr.app_today()
    yesterday = (today - timedelta(days=1)).isoformat()
    user = _base_user()
    ch1_questions = logic.load_chapter_questions(1)
    mastered_states = {}
    for question in ch1_questions:
        mastered_states[question["id"]] = {
            "times_seen": 3,
            "times_correct": 3,
            "correct_count": 3,
            "mastered": True,
            "ease_factor": 2.5,
            "interval": 6,
            "repetitions": 2,
            "next_review_date": (today + timedelta(days=6)).isoformat(),
            "last_reviewed_at": f"{today.isoformat()}T12:00:00Z",
        }
    ch2_q = logic.load_chapter_questions(2)[0]
    # Give every chapter some progress so the weakest pick is not just the next untouched chapter.
    chapters = {}
    for ch_num in range(1, 29):
        questions = logic.load_chapter_questions(ch_num)
        states = {}
        for question in questions:
            states[question["id"]] = {
                "times_seen": 3,
                "times_correct": 3,
                "correct_count": 3,
                "mastered": True,
                "ease_factor": 2.5,
                "interval": 6,
                "repetitions": 2,
                "next_review_date": (today + timedelta(days=6)).isoformat(),
                "last_reviewed_at": f"{today.isoformat()}T12:00:00Z",
            }
        chapters[f"ch{ch_num:02d}"] = _chapter_bucket(states)
    weak_q = logic.load_chapter_questions(2)[0]
    chapters["ch02"]["questions"][weak_q["id"]] = {
        "times_seen": 2,
        "times_correct": 0,
        "correct_count": 0,
        "mastered": False,
        "ease_factor": 1.3,
        "interval": 1,
        "repetitions": 0,
        "next_review_date": yesterday,
        "last_reviewed_at": f"{yesterday}T12:00:00Z",
    }
    user["chapters"] = chapters
    rows = {row["chapter"]: row for row in logic.chapter_mastery_rows(user, today=today)}
    assert rows[1]["mastery_pct"] > rows[2]["mastery_pct"]
    assert rows[2]["overdue_count"] >= 1
    assert logic.pick_weakest_chapter(user, today=today) == 2


def test_chapters_view_shows_mastery_and_weakest_launcher(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    response = client.get("/chapters")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Practice Weakest Chapter" in html
    assert "Mastery" in html
    assert "Weakest now: Ch 1" in html

    launch = client.get("/practice/weakest", follow_redirects=False)
    assert launch.status_code == 302
    assert "/chapter/1" in launch.headers["Location"]


def test_weakest_chapter_prefers_attempted_weak_over_untouched():
    today = sr.app_today()
    yesterday = (today - timedelta(days=1)).isoformat()
    user = _base_user()
    ch1_states = {}
    for question in logic.load_chapter_questions(1):
        ch1_states[question["id"]] = {
            "times_seen": 3,
            "times_correct": 3,
            "correct_count": 3,
            "mastered": True,
            "ease_factor": 2.5,
            "interval": 6,
            "repetitions": 2,
            "next_review_date": (today + timedelta(days=6)).isoformat(),
            "last_reviewed_at": f"{today.isoformat()}T12:00:00Z",
        }
    ch2_questions = logic.load_chapter_questions(2)
    ch2_states = {}
    for index, question in enumerate(ch2_questions):
        ch2_states[question["id"]] = {
            "times_seen": 2,
            "times_correct": 0,
            "correct_count": 0,
            "mastered": False,
            "ease_factor": 1.3,
            "interval": 1,
            "repetitions": 0,
            "next_review_date": yesterday,
            "last_reviewed_at": f"{yesterday}T12:00:00Z",
        }
        if index >= 1:
            break
    user["chapters"] = {
        "ch01": _chapter_bucket(ch1_states),
        "ch02": _chapter_bucket(ch2_states),
    }
    rows = {row["chapter"]: row for row in logic.chapter_mastery_rows(user, today=today)}
    assert rows[1]["mastery_pct"] == 100
    assert rows[2]["has_progress"] is True
    assert rows[2]["overdue_count"] >= 1
    assert rows[3]["has_progress"] is False
    assert logic.pick_weakest_chapter(user, today=today) == 2


def test_weakest_chapter_falls_back_to_lowest_unattempted_when_attempted_are_done():
    today = sr.app_today()
    user = _base_user()
    chapters = {}
    for ch_num in (1, 2):
        states = {}
        for question in logic.load_chapter_questions(ch_num):
            states[question["id"]] = {
                "times_seen": 3,
                "times_correct": 3,
                "correct_count": 3,
                "mastered": True,
                "ease_factor": 2.5,
                "interval": 6,
                "repetitions": 2,
                "next_review_date": (today + timedelta(days=6)).isoformat(),
                "last_reviewed_at": f"{today.isoformat()}T12:00:00Z",
            }
        chapters[f"ch{ch_num:02d}"] = _chapter_bucket(states)
    user["chapters"] = chapters
    rows = {row["chapter"]: row for row in logic.chapter_mastery_rows(user, today=today)}
    assert rows[1]["mastery_pct"] == 100
    assert rows[2]["mastery_pct"] == 100
    assert rows[1]["due_count"] == 0
    assert rows[2]["due_count"] == 0
    assert logic.pick_weakest_chapter(user, today=today) == 3
