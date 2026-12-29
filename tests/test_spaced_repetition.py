import json
from datetime import date

import logic
import spaced_repetition as sr


TODAY = date(2026, 12, 27)
STAMP = "2026-12-27T12:00:00Z"


def test_first_correct_review_schedules_one_day():
    state = {}
    updated = sr.schedule_sm2(state, sr.QUALITY_CORRECT, today=TODAY, reviewed_at=STAMP)
    assert updated["repetitions"] == 1
    assert updated["interval"] == 1
    assert updated["next_review_date"] == "2026-12-28"
    assert updated["ease_factor"] == 2.5
    assert updated["last_reviewed_at"] == STAMP


def test_second_correct_review_schedules_six_days():
    state = {
        "ease_factor": 2.5,
        "interval": 1,
        "repetitions": 1,
        "next_review_date": "2026-12-27",
    }
    updated = sr.schedule_sm2(state, sr.QUALITY_CORRECT, today=TODAY, reviewed_at=STAMP)
    assert updated["repetitions"] == 2
    assert updated["interval"] == 6
    assert updated["next_review_date"] == "2027-01-02"


def test_subsequent_correct_review_multiplies_interval_by_ease():
    state = {
        "ease_factor": 2.5,
        "interval": 6,
        "repetitions": 2,
        "next_review_date": "2026-12-27",
    }
    updated = sr.schedule_sm2(state, sr.QUALITY_CORRECT, today=TODAY, reviewed_at=STAMP)
    assert updated["repetitions"] == 3
    assert updated["interval"] == 15  # round(6 * 2.5)
    assert updated["next_review_date"] == "2027-01-11"


def test_incorrect_review_resets_repetitions_and_interval():
    state = {
        "ease_factor": 2.5,
        "interval": 15,
        "repetitions": 3,
        "next_review_date": "2026-12-27",
    }
    updated = sr.schedule_sm2(state, sr.QUALITY_INCORRECT, today=TODAY, reviewed_at=STAMP)
    assert updated["repetitions"] == 0
    assert updated["interval"] == 1
    assert updated["next_review_date"] == "2026-12-28"
    assert updated["ease_factor"] < 2.5
    assert updated["ease_factor"] >= sr.MIN_EASE_FACTOR


def test_ease_factor_never_drops_below_floor():
    state = {"ease_factor": 1.3, "interval": 1, "repetitions": 0}
    for _ in range(6):
        state = sr.schedule_sm2(state, sr.QUALITY_INCORRECT, today=TODAY, reviewed_at=STAMP)
    assert state["ease_factor"] == sr.MIN_EASE_FACTOR


def test_save_progress_writes_atomically(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    progress_db = tmp_path / "progress.db"
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setenv("PROGRESS_DB_PATH", str(progress_db))
    logic.save_progress({"users": {"atomic": {"display_name": "Atomic"}}})
    loaded = logic.load_progress()
    assert loaded["users"]["atomic"]["display_name"] == "Atomic"
    assert progress_db.exists()
    assert not progress_file.exists()
    leftovers = list(tmp_path.glob("progress.*.tmp"))
    assert leftovers == []


def test_as_int_rejects_bool_nan_and_overflow():
    assert sr._as_int(True) == 0
    assert sr._as_int(False) == 0
    assert sr._as_int(True, default=4) == 4
    assert sr._as_int(float("inf")) == 0
    assert sr._as_int(float("-inf")) == 0
    assert sr._as_int(float("nan")) == 0
    assert sr._as_int("3") == 3
    assert sr._as_int(6) == 6


def test_legacy_progress_reads_safe_sm2_defaults():
    legacy = {
        "times_seen": 4,
        "times_correct": 3,
        "correct_count": 2,
        "mastered": False,
    }
    defaults = sr.read_sm2_state(legacy)
    assert defaults["ease_factor"] == 2.5
    assert defaults["interval"] == 0
    assert defaults["repetitions"] == 0
    assert defaults["next_review_date"] is None
    assert defaults["last_reviewed_at"] is None
    assert "ease_factor" not in legacy


def test_record_answer_adds_sm2_fields_without_wiping_legacy_progress():
    user = {
        "chapters": {
            "ch01": {
                "questions": {
                    "ch01_q001": {
                        "times_seen": 2,
                        "times_correct": 2,
                        "correct_count": 2,
                        "mastered": False,
                        "custom_note": "keep-me",
                    }
                },
                "badges_earned": [],
                "trophy_earned": False,
                "streak": 1,
                "last_session_date": "2026-12-20",
                "session_history": [],
            }
        }
    }
    logic.record_answer(user, "ch01_q001", first_attempt_correct=True, set_id="ch01")
    st = user["chapters"]["ch01"]["questions"]["ch01_q001"]
    assert st["times_seen"] == 3
    assert st["times_correct"] == 3
    assert st["correct_count"] == 3
    assert st["mastered"] is True
    assert st["custom_note"] == "keep-me"
    assert st["ease_factor"] >= sr.MIN_EASE_FACTOR
    assert st["interval"] == 1
    assert st["repetitions"] == 1
    assert st["next_review_date"]
    assert st["last_reviewed_at"]


def test_load_progress_preserves_legacy_entries(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    payload = {
        "users": {
            "legacy": {
                "display_name": "Legacy",
                "sets": {
                    "set1": {
                        "questions": {
                            "q001": {
                                "times_seen": 5,
                                "times_correct": 4,
                                "correct_count": 1,
                                "mastered": False,
                            }
                        },
                        "badges_earned": ["bronze"],
                        "trophy_earned": False,
                        "streak": 2,
                        "last_session_date": "2026-11-01",
                        "session_history": [{"score": 4}],
                    },
                    "set2": {"questions": {}, "badges_earned": [], "trophy_earned": False, "streak": 0, "last_session_date": None, "session_history": []},
                    "set3": {"questions": {}, "badges_earned": [], "trophy_earned": False, "streak": 0, "last_session_date": None, "session_history": []},
                },
                "chapters": {
                    "ch01": {
                        "questions": {
                            "ch01_q001": {
                                "times_seen": 1,
                                "times_correct": 1,
                                "correct_count": 1,
                                "mastered": False,
                            }
                        }
                    }
                },
                "final_exam": {"unlocked": False, "completed": False, "question_ids": [], "questions": {}},
            }
        }
    }
    progress_file.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))

    loaded = logic.load_progress()
    chapter_state = loaded["users"]["legacy"]["chapters"]["ch01"]["questions"]["ch01_q001"]
    set_state = loaded["users"]["legacy"]["sets"]["set1"]["questions"]["q001"]
    assert chapter_state["times_seen"] == 1
    assert set_state["times_correct"] == 4
    assert loaded["users"]["legacy"]["sets"]["set1"]["badges_earned"] == ["bronze"]
    assert "ease_factor" not in chapter_state

    due = logic.get_due_reviews(loaded["users"]["legacy"], today=TODAY)
    due_ids = {item["qid"] for item in due["items"]}
    assert "ch01_q001" in due_ids
    assert "q001" in due_ids


def test_due_today_query_overdue_due_and_future():
    user = {
        "chapters": {
            "ch01": {
                "questions": {
                    "ch01_q001": {
                        "times_seen": 2,
                        "times_correct": 2,
                        "correct_count": 2,
                        "mastered": False,
                        "ease_factor": 2.5,
                        "interval": 1,
                        "repetitions": 1,
                        "next_review_date": "2026-12-26",
                        "last_reviewed_at": "2026-12-25T12:00:00Z",
                    },
                    "ch01_q002": {
                        "times_seen": 1,
                        "times_correct": 1,
                        "correct_count": 1,
                        "mastered": False,
                        "ease_factor": 2.5,
                        "interval": 1,
                        "repetitions": 1,
                        "next_review_date": "2026-12-27",
                        "last_reviewed_at": "2026-12-26T12:00:00Z",
                    },
                    "ch01_q003": {
                        "times_seen": 3,
                        "times_correct": 3,
                        "correct_count": 3,
                        "mastered": True,
                        "ease_factor": 2.6,
                        "interval": 6,
                        "repetitions": 2,
                        "next_review_date": "2026-12-30",
                        "last_reviewed_at": "2026-12-24T12:00:00Z",
                    },
                    "ch01_q004": {
                        "times_seen": 0,
                        "times_correct": 0,
                        "correct_count": 0,
                        "mastered": False,
                    },
                }
            }
        }
    }
    due = logic.get_due_reviews(user, today=TODAY)
    due_ids = [item["qid"] for item in due["items"]]
    assert due_ids == ["ch01_q001", "ch01_q002"]
    assert due["due_count"] == 2
    assert due["has_reviewed"] is True
    assert due["items"][0]["overdue"] is True
    assert due["items"][1]["overdue"] is False
    assert due["breakdown"][0]["chapter"] == 1
    assert due["breakdown"][0]["count"] == 2
