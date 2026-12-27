import json
import math
from datetime import timedelta

import logic
import spaced_repetition as sr
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


TODAY = sr.app_today()
STAMP = "2026-12-27T12:00:00Z"


def _due_state(next_review_date, repetitions=1, interval=1):
    return {
        "times_seen": 1,
        "times_correct": 1,
        "correct_count": 1,
        "mastered": False,
        "ease_factor": 2.5,
        "interval": interval,
        "repetitions": repetitions,
        "next_review_date": next_review_date,
        "last_reviewed_at": STAMP,
    }


def _chapter_question_ids(limit):
    ids = []
    for ch in logic.load_chapters_index():
        for question in logic.load_chapter_questions(int(ch["chapter"])):
            ids.append((question["id"], f"ch{int(ch['chapter']):02d}"))
            if len(ids) >= limit:
                return ids
    return ids


def test_review_due_caps_batch_and_keeps_session_cookie_small(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    chapters = {}
    for qid, set_id in _chapter_question_ids(30):
        chapters.setdefault(set_id, {"questions": {}, "badges_earned": [], "trophy_earned": False,
                                     "streak": 0, "last_session_date": None, "session_history": []})
        chapters[set_id]["questions"][qid] = _due_state(yesterday)
    user["chapters"] = chapters
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)

    home = client.get("/home")
    html = home.get_data(as_text=True)
    assert home.status_code == 200
    assert "Reviewing next 20 of 30 due" in html

    start = client.get("/review/due", follow_redirects=False)
    assert start.status_code == 302
    cookie = client.get_cookie("session")
    assert cookie is not None
    assert len(cookie.value) < 4096

    with client.session_transaction() as sess:
        assert len(sess["quiz_q_ids"]) == web_app.REVIEW_BATCH_LIMIT
        assert len(sess["quiz_qid_setid"]) == web_app.REVIEW_BATCH_LIMIT
        assert sess["quiz_review_note"] == "Reviewing next 20 of 30 due"

    ready = client.get("/quiz/ready")
    assert "Reviewing next 20 of 30 due" in ready.get_data(as_text=True)


def test_correct_reviews_recover_ease_factor_after_misses():
    state = {"ease_factor": 2.5, "interval": 6, "repetitions": 2}
    for _ in range(3):
        state = sr.schedule_sm2(state, sr.QUALITY_INCORRECT, today=TODAY, reviewed_at=STAMP)
    assert state["ease_factor"] == sr.MIN_EASE_FACTOR

    recovered = sr.schedule_sm2(state, sr.QUALITY_CORRECT, today=TODAY, reviewed_at=STAMP)
    assert recovered["ease_factor"] > sr.MIN_EASE_FACTOR
    assert recovered["ease_factor"] <= sr.MAX_EASE_FACTOR


def test_stale_qids_are_excluded_from_due_count_and_review_queue(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    user = _base_user()
    user["chapters"] = {
        "ch01": {
            "questions": {
                "deleted_qid_999": _due_state(yesterday),
                "ch01_q001": _due_state(yesterday),
            }
        }
    }
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    due = logic.get_due_reviews(user, today=TODAY)
    assert due["due_count"] == 1
    assert due["items"][0]["qid"] == "ch01_q001"

    client = web_app.app.test_client()
    _login(client)
    home = client.get("/home")
    assert "1" in home.get_data(as_text=True)
    start = client.get("/review/due", follow_redirects=False)
    assert start.status_code == 302
    assert "/quiz/ready" in start.headers["Location"]
    with client.session_transaction() as sess:
        assert sess["quiz_q_ids"] == ["ch01_q001"]


def test_duplicate_qid_across_buckets_counts_once_and_stays_cleared(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    older = (TODAY - timedelta(days=3)).isoformat()
    user = _base_user()
    user["chapters"] = {"ch01": {"questions": {"ch01_q001": _due_state(yesterday)}}}
    user["sets"]["set1"]["questions"]["ch01_q001"] = _due_state(older)
    user["final_exam"]["questions"]["ch01_q001"] = _due_state(yesterday)
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    due = logic.get_due_reviews(user, today=TODAY)
    assert due["due_count"] == 1
    assert due["items"][0]["qid"] == "ch01_q001"
    assert due["items"][0]["set_id"] == "ch01"

    client = web_app.app.test_client()
    _login(client)
    start = client.get("/review/due", follow_redirects=True)
    assert start.status_code == 200
    submit = client.post("/quiz/submit", data={"answer": "C"}, follow_redirects=True)
    assert submit.status_code == 200

    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    reviewer = saved["users"]["reviewer"]
    chapter_state = reviewer["chapters"]["ch01"]["questions"]["ch01_q001"]
    set_state = reviewer["sets"]["set1"]["questions"]["ch01_q001"]
    exam_state = reviewer["final_exam"]["questions"]["ch01_q001"]
    assert chapter_state["next_review_date"] == set_state["next_review_date"] == exam_state["next_review_date"]
    assert logic.get_due_reviews(reviewer, today=TODAY)["due_count"] == 0


def test_non_string_next_review_date_does_not_crash_due_sort():
    user = {
        "chapters": {
            "ch01": {
                "questions": {
                    "ch01_q001": {
                        "times_seen": 1,
                        "next_review_date": 20250101,
                    },
                    "ch01_q002": {
                        "times_seen": 1,
                        "next_review_date": "2026-12-26",
                    },
                }
            }
        }
    }
    due = logic.get_due_reviews(user, today=TODAY)
    assert due["due_count"] == 2
    assert {item["qid"] for item in due["items"]} == {"ch01_q001", "ch01_q002"}
    for item in due["items"]:
        assert item["next_review_date"] is None or isinstance(item["next_review_date"], str)


def test_nan_inf_ease_and_long_success_streak_are_safe():
    assert sr.clamp_ease_factor(float("nan")) == sr.DEFAULT_EASE_FACTOR
    assert sr.clamp_ease_factor("nan") == sr.DEFAULT_EASE_FACTOR
    assert sr.clamp_ease_factor(float("inf")) == sr.DEFAULT_EASE_FACTOR
    assert sr.clamp_ease_factor("-inf") == sr.DEFAULT_EASE_FACTOR

    state = {"ease_factor": 2.5, "interval": 6, "repetitions": 2}
    for _ in range(40):
        state = sr.schedule_sm2(state, sr.QUALITY_CORRECT, today=TODAY, reviewed_at=STAMP)
        assert math.isfinite(state["ease_factor"])
        assert 1 <= state["interval"] <= sr.MAX_INTERVAL_DAYS
        assert state["next_review_date"]


def test_partial_legacy_entry_does_not_500_on_quiz_submit(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    user["chapters"] = {
        "ch01": {
            "questions": {
                "ch01_q001": {"times_seen": 1, "next_review_date": "2025-01-01"}
            }
        }
    }
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    with client.session_transaction() as sess:
        sess["active_set"] = "ch01"
        sess["quiz_ch_num"] = 1
        sess["quiz_subject"] = "anatomy"
        sess["quiz_q_ids"] = ["ch01_q001"]
        sess["quiz_index"] = 0
        sess["quiz_score"] = 0
        sess["quiz_log"] = []
        sess["quiz_state"] = "asking"
        sess["quiz_feedback"] = None
        sess["quiz_wrong_ans"] = None

    response = client.post("/quiz/submit", data={"answer": "C"}, follow_redirects=False)
    assert response.status_code in (302, 200)
    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    state = saved["users"]["reviewer"]["chapters"]["ch01"]["questions"]["ch01_q001"]
    assert state["mastered"] is False
    assert "times_correct" in state
    assert state["next_review_date"]


def test_review_awards_chapter_trophy_using_chapter_question_count(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    questions = logic.load_chapter_questions(1)
    user = _base_user()
    chapter_questions = {}
    for index, question in enumerate(questions):
        if index == 0:
            chapter_questions[question["id"]] = {
                "times_seen": 2,
                "times_correct": 2,
                "correct_count": 2,
                "mastered": False,
                "ease_factor": 2.5,
                "interval": 1,
                "repetitions": 1,
                "next_review_date": yesterday,
                "last_reviewed_at": STAMP,
            }
        else:
            chapter_questions[question["id"]] = {
                "times_seen": 3,
                "times_correct": 3,
                "correct_count": 3,
                "mastered": True,
                "ease_factor": 2.5,
                "interval": 6,
                "repetitions": 2,
                "next_review_date": (TODAY + timedelta(days=6)).isoformat(),
                "last_reviewed_at": STAMP,
            }
    user["chapters"] = {
        "ch01": {
            "questions": chapter_questions,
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
    client.get("/review/due")
    client.get("/quiz")
    submit = client.post("/quiz/submit", data={"answer": "C"}, follow_redirects=True)
    assert submit.status_code == 200

    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    chapter = saved["users"]["reviewer"]["chapters"]["ch01"]
    assert chapter["questions"][questions[0]["id"]]["mastered"] is True
    assert chapter.get("trophy_earned") is True


def test_timed_out_post_in_feedback_does_not_double_record_miss(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    user["chapters"] = {
        "ch01": {
            "questions": {
                "ch01_q001": {
                    "times_seen": 0,
                    "times_correct": 0,
                    "correct_count": 0,
                    "mastered": False,
                }
            }
        }
    }
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    with client.session_transaction() as sess:
        sess["active_set"] = "ch01"
        sess["quiz_ch_num"] = 1
        sess["quiz_subject"] = "anatomy"
        sess["quiz_q_ids"] = ["ch01_q001"]
        sess["quiz_index"] = 0
        sess["quiz_score"] = 0
        sess["quiz_log"] = []
        sess["quiz_state"] = "asking"
        sess["quiz_feedback"] = None
        sess["quiz_wrong_ans"] = None

    first = client.post("/quiz/submit", data={"answer": "C"}, follow_redirects=False)
    assert first.status_code == 302
    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    state = saved["users"]["reviewer"]["chapters"]["ch01"]["questions"]["ch01_q001"]
    ease_after_correct = state["ease_factor"]
    seen_after_correct = state["times_seen"]

    replay = client.post("/quiz/submit", data={"timed_out": "1"}, follow_redirects=False)
    assert replay.status_code == 302
    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    state = saved["users"]["reviewer"]["chapters"]["ch01"]["questions"]["ch01_q001"]
    assert state["times_seen"] == seen_after_correct
    assert state["ease_factor"] == ease_after_correct
    assert state["repetitions"] == 1
