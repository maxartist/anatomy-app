import json
import os
import sqlite3
import threading
from pathlib import Path

import logic
import progress_store
from scripts import migrate_progress_to_sqlite as migrate_cli


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "realistic_user_progress.json"


def _paths(tmp_path):
    json_path = tmp_path / "progress.json"
    db_path = tmp_path / "progress.db"
    return json_path, db_path


def _load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_migration_round_trip_realistic_fixture(tmp_path):
    json_path, db_path = _paths(tmp_path)
    original = FIXTURE.read_bytes()
    json_path.write_bytes(original)
    before = json_path.read_bytes()
    mtime = json_path.stat().st_mtime_ns

    report = progress_store.migrate_from_json(str(json_path), str(db_path), dry_run=False)
    assert report["ok"] is True
    assert report["equivalent"] is True
    assert report["counts"]["users"] == 3
    assert report["counts"]["question_states"] > 40
    assert json_path.read_bytes() == before
    assert json_path.stat().st_mtime_ns == mtime

    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    expected = _load_fixture()
    assert progress_store.payloads_equivalent(expected, loaded)

    conn = sqlite3.connect(str(db_path))
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        questions = conn.execute("SELECT COUNT(*) FROM question_states").fetchone()[0]
        alex = conn.execute(
            "SELECT display_name, email FROM users WHERE user_key = ?",
            ("alex.chen",),
        ).fetchone()
        sm2 = conn.execute(
            "SELECT ease_factor, next_review_date FROM question_states "
            "WHERE user_key = ? AND question_id = ?",
            ("alex.chen", "ch01_q001"),
        ).fetchone()
    finally:
        conn.close()
    assert str(mode).lower() == "wal"
    assert users == 3
    assert questions == report["counts"]["question_states"]
    assert alex[0] == "Alex Chen"
    assert alex[1] == "alex.chen@example.edu"
    assert sm2[0] is not None
    assert sm2[1]


def test_dry_run_does_not_write_db_or_json(tmp_path, capsys):
    json_path, db_path = _paths(tmp_path)
    json_path.write_bytes(FIXTURE.read_bytes())
    before = json_path.read_bytes()
    code = migrate_cli.main([
        "--json-path", str(json_path),
        "--db-path", str(db_path),
        "--dry-run",
    ])
    captured = capsys.readouterr()
    assert code == 0
    assert "dry-run" in captured.out
    assert "users=3" in captured.out
    assert "equivalent=yes" in captured.out
    assert not db_path.exists()
    assert json_path.read_bytes() == before


def test_migration_is_idempotent(tmp_path):
    json_path, db_path = _paths(tmp_path)
    json_path.write_bytes(FIXTURE.read_bytes())
    first = progress_store.migrate_from_json(str(json_path), str(db_path))
    second = progress_store.migrate_from_json(str(json_path), str(db_path))
    assert first["ok"] is True and first["skipped"] is False
    assert second["ok"] is True and second["skipped"] is True
    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    assert loaded["users"]["alex.chen"]["display_name"] == "Alex Chen"
    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 3
    finally:
        conn.close()
    assert json_path.read_bytes() == FIXTURE.read_bytes()


def test_startup_auto_import_when_db_empty(tmp_path, monkeypatch):
    json_path, db_path = _paths(tmp_path)
    json_path.write_bytes(FIXTURE.read_bytes())
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(json_path))
    monkeypatch.setenv("PROGRESS_DB_PATH", str(db_path))
    loaded = logic.load_progress()
    assert "alex.chen" in loaded["users"]
    assert loaded["users"]["alex.chen"]["sets"]["set1"]["questions"]
    assert json_path.read_bytes() == FIXTURE.read_bytes()
    assert db_path.exists()


def test_empty_and_corrupt_json_leave_file_untouched(tmp_path):
    json_path, db_path = _paths(tmp_path)
    missing = progress_store.migrate_from_json(str(json_path), str(db_path))
    assert missing["ok"] is True
    assert missing["skipped"] is True

    json_path.write_text("", encoding="utf-8")
    empty_report = progress_store.migrate_from_json(str(json_path), str(db_path))
    assert empty_report["ok"] is False
    assert json_path.read_text(encoding="utf-8") == ""

    json_path.write_text("{not-json", encoding="utf-8")
    corrupt = progress_store.migrate_from_json(str(json_path), str(db_path))
    assert corrupt["ok"] is False
    assert json_path.read_text(encoding="utf-8") == "{not-json"
    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    assert loaded["users"] == {}
    assert json_path.read_text(encoding="utf-8") == "{not-json"

    json_path.write_text(json.dumps({"users": {}}), encoding="utf-8")
    empty_ok = progress_store.migrate_from_json(str(json_path), str(db_path))
    assert empty_ok["ok"] is True
    assert empty_ok["counts"]["users"] == 0
    assert json.loads(json_path.read_text(encoding="utf-8")) == {"users": {}}


def test_save_and_load_round_trip_without_writing_json(tmp_path, monkeypatch):
    json_path, db_path = _paths(tmp_path)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(json_path))
    monkeypatch.setenv("PROGRESS_DB_PATH", str(db_path))
    logic.save_progress({"users": {"atomic": {"display_name": "Atomic", "custom_flag": "x"}}})
    loaded = logic.load_progress()
    assert loaded["users"]["atomic"]["display_name"] == "Atomic"
    assert loaded["users"]["atomic"]["custom_flag"] == "x"
    assert not json_path.exists()


def test_concurrent_writes_keep_both_users(tmp_path):
    json_path, db_path = _paths(tmp_path)
    progress_store.save_progress(
        {
            "users": {
                "a": {"display_name": "A", "score": 0},
                "b": {"display_name": "B", "score": 0},
            }
        },
        str(json_path),
        str(db_path),
    )
    errors = []

    def worker(user_key):
        try:
            for _ in range(25):
                progress_store.reset_thread_state()
                data = progress_store.load_progress(str(json_path), str(db_path))
                data["users"][user_key]["score"] = int(data["users"][user_key].get("score") or 0) + 1
                progress_store.save_progress(data, str(json_path), str(db_path))
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=("a",)),
        threading.Thread(target=worker, args=("b",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    assert loaded["users"]["a"]["score"] == 25
    assert loaded["users"]["b"]["score"] == 25


def test_terminate_user_deletes_row(tmp_path):
    json_path, db_path = _paths(tmp_path)
    progress_store.reset_thread_state()
    progress_store.save_progress(
        {"users": {"keep": {"display_name": "Keep"}, "gone": {"display_name": "Gone"}}},
        str(json_path),
        str(db_path),
    )
    data = progress_store.load_progress(str(json_path), str(db_path))
    del data["users"]["gone"]
    progress_store.save_progress(data, str(json_path), str(db_path))
    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    assert "keep" in loaded["users"]
    assert "gone" not in loaded["users"]


def test_merge_save_does_not_resurrect_deleted_user(tmp_path):
    json_path, db_path = _paths(tmp_path)
    progress_store.save_progress(
        {
            "users": {
                "alice": {"display_name": "Alice"},
                "bob": {"display_name": "Bob"},
            }
        },
        str(json_path),
        str(db_path),
    )

    progress_store.reset_thread_state()
    request_a = progress_store.load_progress(str(json_path), str(db_path))

    progress_store.reset_thread_state()
    request_b = progress_store.load_progress(str(json_path), str(db_path))
    del request_b["users"]["bob"]
    progress_store.save_progress(request_b, str(json_path), str(db_path))

    request_a["users"]["alice"]["display_name"] = "Alice A"
    progress_store._TLS.snapshot = {
        "alice": {"display_name": "Alice"},
        "bob": {"display_name": "Bob"},
    }
    progress_store._TLS.loaded = True
    progress_store._TLS.db_path = str(db_path)
    progress_store._TLS.root = {}
    progress_store.save_progress(request_a, str(json_path), str(db_path))

    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    assert "alice" in loaded["users"]
    assert loaded["users"]["alice"]["display_name"] == "Alice A"
    assert "bob" not in loaded["users"]


def test_concurrent_importers_do_not_lock(tmp_path):
    json_path, db_path = _paths(tmp_path)
    json_path.write_bytes(FIXTURE.read_bytes())
    errors = []
    reports = []

    def worker():
        try:
            reports.append(progress_store.migrate_from_json(str(json_path), str(db_path)))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert all(report.get("ok") for report in reports)
    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    assert len(loaded["users"]) == 3
    assert json_path.read_bytes() == FIXTURE.read_bytes()


def test_dry_run_does_not_grow_empty_db(tmp_path):
    json_path, db_path = _paths(tmp_path)
    json_path.write_bytes(FIXTURE.read_bytes())
    db_path.write_bytes(b"")
    before = db_path.stat().st_size
    report = progress_store.migrate_from_json(str(json_path), str(db_path), dry_run=True)
    assert report["ok"] is True
    assert report["equivalent"] is True
    assert report["counts"]["users"] == 3
    assert db_path.stat().st_size == before
    assert not Path(str(db_path) + "-wal").exists()


def test_exact_round_trip_nulls_reserved_and_loose_types(tmp_path):
    json_path, db_path = _paths(tmp_path)
    payload = {
        "users": {
            "odd": {
                "display_name": "Odd",
                "__note": "keep-dunder",
                "sets": None,
                "chapters": None,
                "sm2_reviewed_today": "5",
                "daily_streak": 1.5,
                "daily_last_date": 20261227,
                "belt_earned": 1,
                "big": 2 ** 63,
            }
        }
    }
    json_path.write_text(json.dumps(payload), encoding="utf-8")
    report = progress_store.migrate_from_json(str(json_path), str(db_path))
    assert report["ok"] is True
    assert report["equivalent"] is True
    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    user = loaded["users"]["odd"]
    assert user["sets"] is None
    assert user["chapters"] is None
    assert user["__note"] == "keep-dunder"
    assert user["sm2_reviewed_today"] == "5"
    assert user["daily_streak"] == 1.5
    assert user["daily_last_date"] == 20261227
    assert user["belt_earned"] == 1
    assert user["big"] == 2 ** 63


def test_new_db_is_created_mode_0600(tmp_path):
    json_path, db_path = _paths(tmp_path)
    progress_store.ensure_schema(str(db_path))
    assert oct(db_path.stat().st_mode & 0o777) == "0o600"


def test_missing_json_marks_migration_done(tmp_path):
    json_path, db_path = _paths(tmp_path)
    progress_store.ensure_ready(str(json_path), str(db_path))
    conn = sqlite3.connect(str(db_path))
    try:
        value = conn.execute(
            "SELECT value FROM schema_meta WHERE key = ?",
            ("json_migration",),
        ).fetchone()[0]
    finally:
        conn.close()
    assert value == "done"
    json_path.write_bytes(FIXTURE.read_bytes())
    loaded = progress_store.load_progress(str(json_path), str(db_path), remember_snapshot=False)
    assert loaded["users"] == {}


def test_export_round_trip(tmp_path):
    json_path, db_path = _paths(tmp_path)
    json_path.write_bytes(FIXTURE.read_bytes())
    progress_store.migrate_from_json(str(json_path), str(db_path))
    export_path = tmp_path / "progress.export.json"
    code = migrate_cli.main([
        "--db-path", str(db_path),
        "--export",
        "--export-path", str(export_path),
    ])
    assert code == 0
    exported = json.loads(export_path.read_text(encoding="utf-8"))
    assert progress_store.payloads_equivalent(_load_fixture(), exported)
    assert json_path.read_bytes() == FIXTURE.read_bytes()
    assert oct(export_path.stat().st_mode & 0o777) == "0o600"


def test_backup_db_is_mode_0600(tmp_path):
    json_path, db_path = _paths(tmp_path)
    json_path.write_bytes(FIXTURE.read_bytes())
    progress_store.migrate_from_json(str(json_path), str(db_path))
    bak = tmp_path / "progress.db.bak"
    assert progress_store.backup_db(str(db_path), str(bak)) is True
    assert oct(bak.stat().st_mode & 0o777) == "0o600"
    conn = sqlite3.connect(str(bak))
    try:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 3
    finally:
        conn.close()


def test_parameterized_queries_only():
    source = Path(progress_store.__file__).read_text(encoding="utf-8")
    assert "execute(f\"" not in source
    assert "execute(f'" not in source
    assert "PRAGMA busy_timeout = 30000" in source
