import json
import time

import logic
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


def _client_with_user(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user()
    _write_progress(progress_file, "reviewer", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setenv("EXAM_STORE_DIR", str(tmp_path / "exam_sessions"))
    client = web_app.app.test_client()
    _login(client)
    return client, progress_file


def _load_exam_state(client):
    with client.session_transaction() as sess:
        exam_id = sess.get("exam_id")
    assert exam_id
    store_path = web_app._exam_store_path(exam_id)
    return store_path, json.loads(open(store_path, encoding="utf-8").read())


def test_exam_setup_page_lists_counts_timers_and_scope(tmp_path, monkeypatch):
    client, _progress = _client_with_user(tmp_path, monkeypatch)
    response = client.get("/exam")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "Timed Exam" in html
    assert "10 questions" in html
    assert "20 minutes" in html
    assert "All chapters" in html
    assert "Skeletal" in html
    home = client.get("/home").get_data(as_text=True)
    assert "Timed Exam" in home
    assert 'href="/exam"' in home or "Exam" in home


def test_timed_exam_scores_breakdown_and_schedules_missed_questions(tmp_path, monkeypatch):
    client, progress_file = _client_with_user(tmp_path, monkeypatch)
    start = client.post(
        "/exam",
        data={
            "question_count": "10",
            "time_limit": "10",
            "scope": "selected",
            "chapters": ["1", "6"],
        },
        follow_redirects=False,
    )
    assert start.status_code == 302
    assert "/exam/take" in start.headers["Location"]

    _store_path, state = _load_exam_state(client)
    q_ids = list(state["q_ids"])
    qid_chapter = dict(state["qid_chapter"])
    assert len(q_ids) == 10
    chapters_seen = {int(qid_chapter[qid]) for qid in q_ids}
    assert chapters_seen <= {1, 6}

    q_map = {}
    for ch in (1, 6):
        for question in logic.load_chapter_questions(ch):
            q_map[question["id"]] = question

    missed_id = q_ids[0]
    for index, qid in enumerate(q_ids):
        take = client.get("/exam/take")
        assert take.status_code == 200
        html = take.get_data(as_text=True)
        assert f"Question {index + 1} of 10" in html
        assert "Time left:" in html
        answer = q_map[qid]["answer"]
        if qid == missed_id:
            wrong = next(key for key in q_map[qid]["options"] if key != answer)
            submit = client.post("/exam/take", data={"answer": wrong}, follow_redirects=False)
        else:
            submit = client.post("/exam/take", data={"answer": answer}, follow_redirects=False)
        assert submit.status_code == 302

    results = client.get("/exam/results")
    html = results.get_data(as_text=True)
    assert results.status_code == 200
    assert "Exam Results" in html
    assert "Score by Body System" in html
    assert "Score by Chapter" in html
    assert "Time used:" in html
    assert "9 / 10" in html

    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    stored = saved["users"]["reviewer"]
    chapter_key = f"ch{int(qid_chapter[missed_id]):02d}"
    state = stored["chapters"][chapter_key]["questions"][missed_id]
    assert state["times_seen"] >= 1
    assert state["next_review_date"]
    assert state["repetitions"] == 0
    assert "study_dates" in stored
    # Existing progress buckets stay intact.
    assert "sets" in stored
    assert "final_exam" in stored


def test_exam_timeout_submits_unanswered_as_misses(tmp_path, monkeypatch):
    client, progress_file = _client_with_user(tmp_path, monkeypatch)
    client.post(
        "/exam",
        data={"question_count": "10", "time_limit": "10", "scope": "all"},
        follow_redirects=True,
    )
    store_path, state = _load_exam_state(client)
    q_ids = list(state["q_ids"])
    state["started_at"] = time.time() - 700
    state["limit_seconds"] = 600
    open(store_path, "w", encoding="utf-8").write(json.dumps(state))
    expired = client.get("/exam/take", follow_redirects=True)
    html = expired.get_data(as_text=True)
    assert expired.status_code == 200
    assert "Exam Results" in html
    assert "Time ran out" in html
    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    stored = saved["users"]["reviewer"]
    recorded = 0
    for bucket in stored.get("chapters", {}).values():
        recorded += len(bucket.get("questions") or {})
    assert recorded >= len(q_ids)


def test_exam_score_breakdown_groups_by_system():
    breakdown = logic.exam_score_breakdown(
        {"ch06_q001": True, "ch12_q001": False},
        {"ch06_q001": 6, "ch12_q001": 12},
    )
    names = {row["name"] for row in breakdown["systems"]}
    assert "Skeletal" in names
    assert "Nervous" in names
    assert breakdown["correct"] == 1
    assert breakdown["total"] == 2


def test_exam_is_isolated_across_login_and_algebra_mode(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    student1 = _base_user("Student One")
    student2 = _base_user("Student Two")
    student1["algebra_access"] = True
    progress_file.write_text(
        json.dumps({"users": {"student1": student1, "student2": student2}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setenv("EXAM_STORE_DIR", str(tmp_path / "exam_sessions"))

    client = web_app.app.test_client()
    with client.session_transaction() as sess:
        sess["app_access_granted"] = True
        sess["username"] = "student1"
        sess["subject"] = "anatomy"
    start = client.post(
        "/exam",
        data={"question_count": "10", "time_limit": "10", "scope": "all"},
        follow_redirects=False,
    )
    assert start.status_code == 302
    take = client.get("/exam/take")
    assert take.status_code == 200

    switched = client.post("/login", data={"name": "student2"}, follow_redirects=False)
    assert switched.status_code == 302
    leaked = client.get("/exam/take", follow_redirects=False)
    assert leaked.status_code == 302
    assert "/exam/take" not in (leaked.headers.get("Location") or "")
    saved = json.loads(progress_file.read_text(encoding="utf-8"))
    assert saved["users"]["student2"].get("chapters") in ({}, None) or not saved["users"]["student2"].get("chapters")

    with client.session_transaction() as sess:
        sess["username"] = "student1"
        sess["subject"] = "anatomy"
        sess["app_access_granted"] = True
    client.post(
        "/exam",
        data={"question_count": "10", "time_limit": "10", "scope": "all"},
        follow_redirects=False,
    )
    algebra = client.get("/switch-to-algebra", follow_redirects=False)
    assert algebra.status_code == 302
    for path, method in (("/exam/take", "get"), ("/exam/finish", "post"), ("/exam/results", "get")):
        response = getattr(client, method)(path, follow_redirects=False)
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/home")
