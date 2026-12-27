import json
from datetime import timedelta

import logic
import spaced_repetition as sr
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


def test_streak_counts_consecutive_days_and_longest_run():
    today = sr.app_today()
    user = {
        "study_dates": [
            (today - timedelta(days=5)).isoformat(),
            (today - timedelta(days=4)).isoformat(),
            (today - timedelta(days=2)).isoformat(),
            (today - timedelta(days=1)).isoformat(),
            today.isoformat(),
        ]
    }
    summary = logic.compute_study_streaks(user, today=today)
    assert summary["current_streak_days"] == 3
    assert summary["longest_streak_days"] == 3
    assert summary["studied_today"] is True


def test_streak_stays_alive_if_studied_yesterday_and_resets_after_gap():
    today = sr.app_today()
    alive = {
        "study_dates": [
            (today - timedelta(days=2)).isoformat(),
            (today - timedelta(days=1)).isoformat(),
        ]
    }
    assert logic.compute_study_streaks(alive, today=today)["current_streak_days"] == 2

    stale = {"study_dates": [(today - timedelta(days=3)).isoformat()]}
    stale_summary = logic.compute_study_streaks(stale, today=today)
    assert stale_summary["current_streak_days"] == 0
    assert stale_summary["longest_streak_days"] == 1


def test_record_study_activity_tracks_dates_and_review_count():
    today = sr.app_today()
    user = {}
    logic.record_study_activity(user, today=today, review=False)
    logic.record_study_activity(user, today=today, review=True)
    logic.record_study_activity(user, today=today, review=True)
    assert user["study_dates"] == [today.isoformat()]
    assert user["sm2_reviewed_today"] == 2
    review = logic.today_review_summary(user, today=today)
    assert review["reviewed_today"] == 2
    assert review["due_remaining"] == 0
    assert review["total_today"] == 2
    assert review["pct"] == 100


def test_legacy_daily_last_date_seeds_streak_without_corrupting_progress():
    today = sr.app_today()
    user = {"daily_streak": 4, "daily_last_date": today.isoformat(), "sets": {"set1": {}}}
    summary = logic.compute_study_streaks(user, today=today)
    assert summary["current_streak_days"] == 1
    assert "sets" in user


def test_home_renders_streak_and_today_review_card(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    today = sr.app_today()
    yesterday = (today - timedelta(days=1)).isoformat()
    user = _base_user()
    user["study_dates"] = [yesterday, today.isoformat()]
    user["sm2_reviewed_date"] = today.isoformat()
    user["sm2_reviewed_today"] = 1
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
    response = client.get("/home")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Study Streak and Today's Review" in html
    assert "Reviewed today" in html
    assert "Today's review:" in html
    summary = logic.study_dashboard_summary(user, today=today)
    assert summary["current_streak_days"] == 2
    assert summary["reviewed_today"] == 1
    assert summary["due_remaining"] >= 1
    assert summary["total_today"] == summary["reviewed_today"] + summary["due_remaining"]


def test_quiz_answer_records_study_date(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    start = client.get("/chapter/1?q_count=1", follow_redirects=True)
    assert start.status_code == 200
    question = logic.load_chapter_questions(1)[0]
    with client.session_transaction() as sess:
        qid = sess["quiz_q_ids"][0]
    question = next(q for q in logic.load_chapter_questions(1) if q["id"] == qid)
    client.post("/quiz/submit", data={"answer": question["answer"]}, follow_redirects=True)
    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    stored = saved["users"]["reviewer"]
    assert sr.app_today().isoformat() in stored.get("study_dates", [])


def test_chapter_page_load_does_not_record_study_day(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    start = client.get("/chapter/1?q_count=1", follow_redirects=False)
    assert start.status_code == 302
    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    stored = saved["users"]["reviewer"]
    assert stored.get("study_dates") in (None, [])


def test_corrupt_review_counts_and_future_dates_do_not_crash_or_wipe_streaks():
    today = sr.app_today()
    yesterday = today - timedelta(days=1)
    user = {
        "study_dates": [yesterday.isoformat(), today.isoformat(), (today + timedelta(days=3)).isoformat()],
        "sm2_reviewed_date": today.isoformat(),
        "sm2_reviewed_today": float("inf"),
    }
    assert logic.reviewed_today_count(user, today=today) == 0
    summary = logic.compute_study_streaks(user, today=today)
    assert summary["current_streak_days"] == 2
    assert summary["studied_today"] is True

    for bad in (float("inf"), float("nan"), True, "bad", -4):
        broken = {
            "study_dates": [today.isoformat()],
            "sm2_reviewed_date": today.isoformat(),
            "sm2_reviewed_today": bad,
        }
        assert logic.reviewed_today_count(broken, today=today) == 0
        logic.record_study_activity(broken, today=today, review=True)
        assert broken["sm2_reviewed_today"] == 1
