import json
from datetime import timedelta

import logic
import spaced_repetition as sr
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress
from tests.test_review_regressions import _chapter_question_ids, _due_state


TODAY = sr.app_today()
YESTERDAY = (TODAY - timedelta(days=1)).isoformat()
TOMORROW = (TODAY + timedelta(days=1)).isoformat()
STAMP = "2026-12-27T12:00:00Z"


def _chapter_bucket(questions):
    return {
        "questions": questions,
        "badges_earned": [],
        "trophy_earned": False,
        "streak": 0,
        "last_session_date": None,
        "session_history": [],
    }


def _attempt_state(
    times_seen=4,
    times_correct=1,
    ease_factor=2.5,
    next_review_date=TOMORROW,
    mastered=False,
    **extra,
):
    state = {
        "times_seen": times_seen,
        "times_correct": times_correct,
        "correct_count": times_correct,
        "mastered": mastered,
        "ease_factor": ease_factor,
        "interval": 1,
        "repetitions": 1,
        "next_review_date": next_review_date,
        "last_reviewed_at": STAMP,
    }
    state.update(extra)
    return state


def _user_with_chapters(chapters, **extra_buckets):
    user = _base_user()
    user["chapters"] = chapters
    user.update(extra_buckets)
    return user


def test_low_accuracy_topics_rank_ahead_of_milder_weak_topics():
    user = _user_with_chapters({
        "ch01": _chapter_bucket({
            "ch01_q001": _attempt_state(times_seen=5, times_correct=1, ease_factor=2.4),
            "ch01_q002": _attempt_state(times_seen=5, times_correct=1, ease_factor=2.4),
            "ch01_q003": _attempt_state(times_seen=5, times_correct=3, ease_factor=2.3),
        }),
    })
    result = logic.get_weak_topics(user, today=TODAY)
    topics = [row["topic"] for row in result["topics"]]
    assert "Overview of Anatomy and Physiology" in topics
    assert "Structural Organization of the Human Body" in topics
    assert topics[0] == "Overview of Anatomy and Physiology"
    overview = result["topics"][0]
    assert overview["acc_pct"] == 20
    assert overview["missed"] == 8
    assert overview["status_label"] == "Needs Focus"
    assert overview["chapter"] == 1


def test_low_ease_factor_surfaces_topic_even_with_high_accuracy():
    user = _user_with_chapters({
        "ch01": _chapter_bucket({
            "ch01_q001": _attempt_state(times_seen=4, times_correct=4, ease_factor=1.5),
            "ch01_q002": _attempt_state(times_seen=4, times_correct=4, ease_factor=1.6),
        }),
    })
    result = logic.get_weak_topics(user, today=TODAY)
    assert len(result["topics"]) == 1
    topic = result["topics"][0]
    assert topic["topic"] == "Overview of Anatomy and Physiology"
    assert topic["acc_pct"] == 100
    assert topic["avg_ease"] < 2.1
    assert topic["status"] in {"needs_focus", "shaky"}


def test_due_reviews_surface_otherwise_strong_topics():
    user = _user_with_chapters({
        "ch01": _chapter_bucket({
            "ch01_q001": _attempt_state(
                times_seen=4, times_correct=4, ease_factor=2.5, next_review_date=YESTERDAY
            ),
        }),
    })
    result = logic.get_weak_topics(user, today=TODAY)
    assert len(result["topics"]) == 1
    topic = result["topics"][0]
    assert topic["due_count"] == 1
    assert topic["status_label"] == "Due for Review"


def test_strong_topics_are_excluded_from_weak_list():
    user = _user_with_chapters({
        "ch01": _chapter_bucket({
            "ch01_q001": _attempt_state(times_seen=5, times_correct=5, ease_factor=2.5),
            "ch01_q002": _attempt_state(times_seen=4, times_correct=4, ease_factor=2.4),
            "ch01_q003": _attempt_state(times_seen=5, times_correct=1, ease_factor=1.8),
        }),
    })
    result = logic.get_weak_topics(user, today=TODAY)
    topics = [row["topic"] for row in result["topics"]]
    assert topics == ["Structural Organization of the Human Body"]
    assert result["empty_reason"] is None


def test_empty_progress_reports_insufficient_data():
    result = logic.get_weak_topics(_base_user(), today=TODAY)
    assert result["topics"] == []
    assert result["attempted_count"] == 0
    assert result["total_weak_count"] == 0
    assert result["empty_reason"] == "insufficient"


def test_legacy_partial_nan_and_non_string_dates_are_safe():
    user = _user_with_chapters({
        "ch01": _chapter_bucket({
            "ch01_q001": {
                "times_seen": "4",
                "times_correct": None,
            },
            "ch01_q002": {
                "times_seen": 3,
                "ease_factor": float("nan"),
                "next_review_date": 20200101,
            },
            "ch01_q003": {
                "times_seen": 2,
                "times_correct": 0,
                "ease_factor": float("inf"),
                "next_review_date": ["bad"],
                "mastered": False,
            },
        }),
    })
    snapshot = json.dumps(user, default=str)
    result = logic.get_weak_topics(user, today=TODAY)
    assert json.dumps(user, default=str) == snapshot
    assert result["attempted_count"] == 3
    topics = {row["topic"]: row for row in result["topics"]}
    assert "Overview of Anatomy and Physiology" in topics
    assert "Structural Organization of the Human Body" in topics
    overview = topics["Overview of Anatomy and Physiology"]
    assert overview["avg_ease"] == sr.DEFAULT_EASE_FACTOR or overview["avg_ease"] < 2.1
    assert overview["missed"] >= 3
    structural = topics["Structural Organization of the Human Body"]
    assert structural["acc_pct"] == 0
    assert structural["avg_ease"] == sr.DEFAULT_EASE_FACTOR


def test_stale_qids_are_ignored_and_duplicate_qids_are_not_double_counted():
    weak = _attempt_state(times_seen=4, times_correct=1, ease_factor=1.7)
    user = _user_with_chapters(
        {
            "ch01": _chapter_bucket({
                "ch01_q001": dict(weak),
                "deleted_q999": _attempt_state(times_seen=9, times_correct=0, ease_factor=1.3),
            }),
        },
        sets={
            "set1": {
                **logic._empty_set_data(),
                "questions": {"ch01_q001": dict(weak)},
            },
            "set2": logic._empty_set_data(),
            "set3": logic._empty_set_data(),
        },
        final_exam={
            **logic._empty_final_exam(),
            "questions": {"ch01_q001": dict(weak)},
        },
    )
    result = logic.get_weak_topics(user, today=TODAY)
    assert result["attempted_count"] == 1
    assert len(result["topics"]) == 1
    topic = result["topics"][0]
    assert topic["seen"] == 4
    assert topic["correct"] == 1
    assert topic["missed"] == 3
    assert "deleted_q999" not in json.dumps(result)


def test_stats_page_renders_ranked_weak_topics_and_practice_links(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _user_with_chapters({
        "ch01": _chapter_bucket({
            "ch01_q001": _attempt_state(times_seen=5, times_correct=1, ease_factor=1.4),
            "ch01_q006": _attempt_state(
                times_seen=4, times_correct=4, ease_factor=2.5, next_review_date=YESTERDAY
            ),
        }),
    })
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    response = client.get("/stats")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Weak Topics / Needs Practice" in html
    assert "Overview of Anatomy and Physiology" in html
    assert "Needs Focus" in html
    assert "Practice this topic" in html
    assert "/chapter/1?" in html
    assert "topic=Overview" in html
    assert "Start due review" in html
    assert 'href="/review/due"' in html
    assert "Avg ease" in html
    assert "Mastery" in html


def test_stats_page_empty_state_before_enough_answers(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    _write_progress(progress_file, "reviewer", _base_user())
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    html = client.get("/stats").get_data(as_text=True)
    assert "Weak Topics / Needs Practice" in html
    assert "Answer a few quiz questions to see your weak topics here." in html
    assert "No weak topics right now" not in html


def test_stats_page_empty_state_when_all_attempted_topics_are_strong(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _user_with_chapters({
        "ch01": _chapter_bucket({
            "ch01_q001": _attempt_state(times_seen=5, times_correct=5, ease_factor=2.5),
            "ch01_q002": _attempt_state(times_seen=4, times_correct=4, ease_factor=2.4),
        }),
    })
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    html = client.get("/stats").get_data(as_text=True)
    assert "No weak topics right now — great work!" in html
    assert "Answer a few quiz questions" not in html
    assert "Practice this topic" not in html


def test_abandoning_due_review_does_not_leak_review_note_onto_chapter_quiz(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    chapters = {}
    for qid, set_id in _chapter_question_ids(30):
        chapters.setdefault(set_id, _chapter_bucket({}))
        chapters[set_id]["questions"][qid] = _due_state(YESTERDAY)
    user["chapters"] = chapters
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)

    start = client.get("/review/due", follow_redirects=False)
    assert start.status_code == 302
    ready = client.get("/quiz/ready")
    ready_html = ready.get_data(as_text=True)
    assert "Reviewing next 20 of 30 due" in ready_html

    chapter = client.get("/chapter/1", follow_redirects=False)
    assert chapter.status_code == 302
    chapter_ready = client.get("/quiz/ready")
    chapter_html = chapter_ready.get_data(as_text=True)
    assert chapter_ready.status_code == 200
    assert "Reviewing next 20 of 30 due" not in chapter_html
    assert "Review Due Today" not in chapter_html


def _zeroed_chapter_stub(**extra):
    stub = {
        "times_seen": 0,
        "times_correct": 0,
        "correct_count": 0,
        "mastered": False,
    }
    stub.update(extra)
    return stub


def test_safe_count_rejects_bool_nan_and_infinite_values():
    assert logic._safe_count(float("inf")) == 0
    assert logic._safe_count(float("-inf")) == 0
    assert logic._safe_count(float("nan")) == 0
    assert logic._safe_count(True) == 0
    assert logic._safe_count(False) == 0
    assert logic._safe_count(True, default=4) == 4
    assert logic._safe_count("3") == 3
    assert logic._safe_count(-2) == 0


def test_zeroed_chapter_stub_does_not_turn_correct_final_exam_answers_into_needs_focus():
    exam_state = _attempt_state(
        times_seen=3,
        times_correct=3,
        ease_factor=2.5,
        next_review_date=TOMORROW,
    )
    user = _user_with_chapters(
        {"ch01": _chapter_bucket({"ch01_q001": _zeroed_chapter_stub()})},
        final_exam={
            **logic._empty_final_exam(),
            "questions": {"ch01_q001": dict(exam_state)},
        },
    )
    logic.sync_sm2_fields(user, "ch01_q001", user["final_exam"]["questions"]["ch01_q001"])
    stub = user["chapters"]["ch01"]["questions"]["ch01_q001"]
    assert stub["times_seen"] == 0
    assert stub.get("last_reviewed_at")

    result = logic.get_weak_topics(user, today=TODAY)
    assert result["attempted_count"] == 1
    assert result["topics"] == []
    assert result["empty_reason"] == "strong"
    assert result["total_weak_count"] == 0


def test_zeroed_chapter_stub_does_not_hide_failing_final_exam_answers():
    exam_state = _attempt_state(
        times_seen=3,
        times_correct=0,
        ease_factor=1.4,
        next_review_date=TOMORROW,
    )
    user = _user_with_chapters(
        {"ch01": _chapter_bucket({"ch01_q001": _zeroed_chapter_stub()})},
        final_exam={
            **logic._empty_final_exam(),
            "questions": {"ch01_q001": dict(exam_state)},
        },
    )
    result = logic.get_weak_topics(user, today=TODAY)
    assert result["attempted_count"] == 1
    assert len(result["topics"]) == 1
    topic = result["topics"][0]
    assert topic["topic"] == "Overview of Anatomy and Physiology"
    assert topic["seen"] == 3
    assert topic["correct"] == 0
    assert topic["acc_pct"] == 0
    assert topic["status_label"] == "Needs Focus"


def test_weak_topics_limit_reports_total_count_when_truncated():
    chapters = {}
    topic_seeds = [
        (1, "ch01_q001"),
        (1, "ch01_q003"),
        (1, "ch01_q006"),
        (1, "ch01_q009"),
        (1, "ch01_q012"),
        (1, "ch01_q015"),
        (1, "ch01_q019"),
        (2, "ch02_q001"),
        (2, "ch02_q006"),
    ]
    for ch_num, qid in topic_seeds:
        set_id = f"ch{ch_num:02d}"
        chapters.setdefault(set_id, _chapter_bucket({}))
        chapters[set_id]["questions"][qid] = _attempt_state(
            times_seen=4, times_correct=1, ease_factor=1.8
        )
    user = _user_with_chapters(chapters)
    result = logic.get_weak_topics(user, today=TODAY, limit=8)
    assert result["total_weak_count"] == 9
    assert len(result["topics"]) == 8


def test_stats_page_shows_truncated_weak_topic_count(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    chapters = {}
    topic_seeds = [
        (1, "ch01_q001"),
        (1, "ch01_q003"),
        (1, "ch01_q006"),
        (1, "ch01_q009"),
        (1, "ch01_q012"),
        (1, "ch01_q015"),
        (1, "ch01_q019"),
        (2, "ch02_q001"),
        (2, "ch02_q006"),
    ]
    for ch_num, qid in topic_seeds:
        set_id = f"ch{ch_num:02d}"
        chapters.setdefault(set_id, _chapter_bucket({}))
        chapters[set_id]["questions"][qid] = _attempt_state(
            times_seen=4, times_correct=1, ease_factor=1.8
        )
    _write_progress(progress_file, "reviewer", _user_with_chapters(chapters))
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    html = client.get("/stats").get_data(as_text=True)
    assert "Top 8 of 9" in html
    assert "8 topics to revisit" not in html


def test_stats_page_keeps_plain_count_when_weak_topics_are_not_truncated(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _user_with_chapters({
        "ch01": _chapter_bucket({
            "ch01_q001": _attempt_state(times_seen=5, times_correct=1, ease_factor=1.4),
            "ch01_q003": _attempt_state(times_seen=5, times_correct=2, ease_factor=2.0),
        }),
    })
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    client = web_app.app.test_client()
    _login(client)
    html = client.get("/stats").get_data(as_text=True)
    assert "2" in html
    assert "topics to revisit" in html
    assert "Top 2 of" not in html
