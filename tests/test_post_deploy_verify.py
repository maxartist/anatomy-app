import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from werkzeug.serving import make_server

import leads
import web_app
from scripts import post_deploy_verify as verify


def _start_server():
    server = make_server("127.0.0.1", 0, web_app.app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_rejects_unsafe_and_credentialed_urls():
    assert verify.is_safe_http_url("https://ap.collegeconnect.biz") is True
    assert verify.is_safe_http_url("http://127.0.0.1:5003") is True
    assert verify.is_safe_http_url("http://localhost:5003") is True
    assert verify.is_safe_http_url("http://[::1]:5003") is True
    assert verify.is_safe_http_url("https://user:pass@ap.collegeconnect.biz") is False
    assert verify.is_safe_http_url("http://user@127.0.0.1:5003") is False
    assert verify.is_safe_http_url("file:///etc/passwd") is False
    assert verify.is_safe_http_url("javascript:alert(1)") is False
    assert verify.is_safe_http_url("") is False
    assert verify.is_safe_http_url("http://169.254.169.254/latest/meta-data/") is False
    assert verify.is_safe_http_url("http://evil.com") is False
    assert verify.is_safe_http_url("http://127.0.0.1.evil.com") is False
    assert verify.is_safe_http_url("https://169.254.169.254/latest/meta-data/") is False
    assert verify.is_safe_http_url("https://[fe80::1]/") is False


def test_lead_db_absent_and_readonly_integrity(tmp_path):
    missing = verify.check_lead_db(tmp_path)
    details = {item["name"]: item for item in missing}
    assert details["leads:db"]["ok"] is True
    assert "0 leads (DB not yet initialized)" in details["leads:db"]["detail"]
    assert details["progress:json"]["ok"] is True
    assert details["progress:db"]["ok"] is True

    db_path = tmp_path / "anatomy_leads.db"
    leads.capture_lead("one@example.edu", "PT", db_path=str(db_path))
    before = db_path.read_bytes()
    present = {item["name"]: item for item in verify.check_lead_db(tmp_path)}
    assert present["leads:db"]["ok"] is True
    assert "1 leads" in present["leads:db"]["detail"]
    assert db_path.read_bytes() == before

    (tmp_path / "progress.json").write_text("{bad", encoding="utf-8")
    bad_progress = {item["name"]: item for item in verify.check_lead_db(tmp_path)}
    assert bad_progress["progress:json"]["ok"] is False

    (tmp_path / "progress.json").write_text(json.dumps({"users": {}}), encoding="utf-8")
    good_progress = {item["name"]: item for item in verify.check_lead_db(tmp_path)}
    assert good_progress["progress:json"]["ok"] is True


def test_wal_mode_readonly_db_in_nonwritable_directory(tmp_path):
    db_path = tmp_path / "anatomy_leads.db"
    leads.capture_lead("wal@example.edu", "PT", db_path=str(db_path))
    conn = sqlite3.connect(str(db_path))
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()
    assert str(mode).lower() == "wal"

    original_dir_mode = tmp_path.stat().st_mode
    original_db_mode = db_path.stat().st_mode
    try:
        os.chmod(db_path, 0o444)
        os.chmod(tmp_path, 0o555)
        results = {item["name"]: item for item in verify.check_lead_db(tmp_path)}
        assert results["leads:db"]["ok"] is True
        assert "1 leads" in results["leads:db"]["detail"]
        assert "integrity_check=ok" in results["leads:db"]["detail"]
    finally:
        os.chmod(tmp_path, original_dir_mode)
        os.chmod(db_path, original_db_mode)


def test_backup_freshness_pass_fail_and_skip(tmp_path):
    missing = verify.check_backup(tmp_path / "no-backups")
    assert missing[0]["ok"] is False

    backup_dir = tmp_path / "leads-weekly"
    backup_dir.mkdir()
    stale = backup_dir / "old.db"
    stale.write_bytes(b"backup")
    old = time.time() - (10 * 86400)
    os.utime(stale, (old, old))
    stale_result = verify.check_backup(backup_dir, max_age_days=8)
    assert stale_result[0]["ok"] is False

    fresh = backup_dir / "fresh.db"
    fresh.write_bytes(b"fresh-backup")
    fresh_result = verify.check_backup(backup_dir, max_age_days=8)
    assert fresh_result[0]["ok"] is True

    empty = backup_dir / "empty.db"
    empty.write_bytes(b"")
    # empty is newest, so freshness should fail
    empty_result = verify.check_backup(backup_dir, max_age_days=8)
    assert empty_result[0]["ok"] is False


def test_disk_threshold_and_skip_flags(tmp_path):
    args = verify.build_parser().parse_args([
        "--skip-http",
        "--skip-backup",
        "--skip-docker",
        "--data-dir", str(tmp_path),
        "--json",
    ])
    checks = verify.run_checks(args)
    assert all(item["ok"] for item in checks)

    fail_args = verify.build_parser().parse_args([
        "--skip-http",
        "--skip-backup",
        "--data-dir", str(tmp_path),
        "--max-disk-pct", "0",
        "--disk-path", str(tmp_path),
    ])
    failed = verify.run_checks(fail_args)
    disk = next(item for item in failed if item["name"] == "runtime:disk")
    assert disk["ok"] is False


def test_http_checks_against_local_app_and_admin_protection():
    server = _start_server()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        results = {item["name"]: item for item in verify.check_http(base)}
        assert results["http:/healthz"]["ok"] is True
        assert results["http:/access"]["ok"] is True
        assert results["http:/manifest.webmanifest"]["ok"] is True
        assert results["http:/sw.js"]["ok"] is True
        assert results["http:/admin/leads"]["ok"] is True
        assert results["http:/admin/funnel/summary"]["ok"] is True
        leads_status = verify.http_get(base + "/admin/leads")["status"]
        funnel_status = verify.http_get(base + "/admin/funnel/summary")["status"]
        assert leads_status != 200
        assert funnel_status != 200
        assert leads_status in verify.PROTECTED_STATUSES
        assert funnel_status in verify.PROTECTED_STATUSES
    finally:
        server.shutdown()


def test_cli_json_output_and_unsafe_url_fail(tmp_path, capsys):
    code = verify.main([
        "--base-url", "https://user:secret@ap.collegeconnect.biz",
        "--skip-images",
        "--skip-backup",
        "--skip-docker",
        "--data-dir", str(tmp_path),
        "--json",
    ])
    captured = capsys.readouterr()
    assert code == 1
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    blob = captured.out + captured.err
    assert "secret" not in blob
    assert "APP_SECRET" not in blob
    assert ".env" not in blob


def test_cli_pass_with_local_url(tmp_path):
    server = _start_server()
    try:
        code = verify.main([
            "--local-url", f"http://127.0.0.1:{server.server_port}",
            "--skip-images",
            "--skip-backup",
            "--skip-docker",
            "--data-dir", str(tmp_path),
        ])
        assert code == 0
    finally:
        server.shutdown()


def test_script_source_never_prints_env_files():
    source = Path(verify.__file__).read_text(encoding="utf-8")
    assert "open(" not in source or ".env" not in source
    assert "ADMIN_ACCESS_PASSWORD" not in source
    assert "APP_SECRET_KEY" not in source
    assert "print(os.environ" not in source
    conn = sqlite3.connect(":memory:")
    conn.close()
