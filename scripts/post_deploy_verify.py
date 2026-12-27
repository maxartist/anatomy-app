#!/usr/bin/env python3
"""Post-deploy smoke test and backup verification for the A&P app.

Stdlib-only so it can run on the EC2 host with no extra packages.
Never prints secrets or environment-file contents.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_BASE_URL = "https://ap.collegeconnect.biz"
DEFAULT_DATA_DIR = "/opt/anatomy-app-data"
DEFAULT_BACKUP_DIR = "/var/backups/anatomy-app/leads-weekly"
DEFAULT_CONTAINER = "anatomy-app"
HTTP_TIMEOUT_SECONDS = 10
PROTECTED_STATUSES = {301, 302, 303, 307, 308, 401, 403}


class _RefuseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(_RefuseRedirects)


def repo_root():
    return Path(__file__).resolve().parents[1]


def is_safe_http_url(url):
    raw = (url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if "@" in (parsed.netloc or ""):
        return False
    if not parsed.hostname:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return False
    return True


def join_url(base_url, path):
    return base_url.rstrip("/") + path


def http_get(url, timeout=HTTP_TIMEOUT_SECONDS):
    request = Request(url, method="GET", headers={"User-Agent": "anatomy-post-deploy-verify/1.0"})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            body = response.read()
            return {
                "status": int(response.status),
                "headers": {key.lower(): value for key, value in response.headers.items()},
                "body": body,
                "error": "",
            }
    except HTTPError as exc:
        body = b""
        try:
            body = exc.read() or b""
        except Exception:
            body = b""
        return {
            "status": int(exc.code or 0),
            "headers": {key.lower(): value for key, value in (exc.headers.items() if exc.headers else [])},
            "body": body,
            "error": "",
        }
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        return {"status": 0, "headers": {}, "body": b"", "error": str(exc.__class__.__name__)}


def check_http(base_url):
    results = []
    probes = (
        ("/healthz", {200}, False),
        ("/access", {200}, False),
        ("/manifest.webmanifest", {200}, True),
        ("/sw.js", {200}, False),
        ("/admin/leads", PROTECTED_STATUSES, False),
        ("/admin/funnel/summary", PROTECTED_STATUSES, False),
    )
    for path, allowed, expect_json in probes:
        url = join_url(base_url, path)
        response = http_get(url)
        status = response["status"]
        ok = status in allowed and status != 0
        detail = f"{path} -> {status or response['error'] or 'error'}"
        if path.startswith("/admin/") and status == 200:
            ok = False
            detail = f"{path} returned 200 without authentication"
        if expect_json and ok:
            try:
                payload = json.loads(response["body"].decode("utf-8"))
                if not isinstance(payload, dict):
                    ok = False
                    detail = f"{path} JSON was not an object"
            except Exception:
                ok = False
                detail = f"{path} did not return valid JSON"
        results.append({"name": f"http:{path}", "ok": ok, "detail": detail})
    return results


def check_static_image(base_url, verify_images=False, root=None):
    results = []
    sample = http_get(join_url(base_url, "/static/images/skeleton_front.svg"))
    sample_ok = sample["status"] == 200 and bool(sample["body"])
    results.append({
        "name": "static:skeleton_front.svg",
        "ok": sample_ok,
        "detail": f"/static/images/skeleton_front.svg -> {sample['status'] or sample['error'] or 'error'}",
    })
    if verify_images:
        verifier = repo_root() / "ops" / "verify_static_images.py"
        command = [sys.executable, str(verifier)]
        if root:
            command.extend(["--root", str(root)])
        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=120,
            )
            ok = completed.returncode == 0
            detail = (completed.stdout or completed.stderr or "").strip().splitlines()
            summary = detail[0] if detail else f"exit {completed.returncode}"
        except Exception as exc:
            ok = False
            summary = exc.__class__.__name__
        results.append({"name": "static:manifest", "ok": ok, "detail": summary})
    return results


def check_lead_db(data_dir):
    data_path = Path(data_dir)
    db_path = data_path / "anatomy_leads.db"
    progress_path = data_path / "progress.json"
    results = []
    if not db_path.exists():
        results.append({
            "name": "leads:db",
            "ok": True,
            "detail": "0 leads (DB not yet initialized)",
        })
    else:
        try:
            uri = db_path.resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5)
            try:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()
                integrity_ok = bool(integrity) and str(integrity[0]).lower() == "ok"
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                if "leads" not in tables:
                    results.append({
                        "name": "leads:db",
                        "ok": False,
                        "detail": "anatomy_leads.db is missing the leads table",
                    })
                else:
                    count = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
                    results.append({
                        "name": "leads:db",
                        "ok": integrity_ok,
                        "detail": (
                            f"integrity_check={'ok' if integrity_ok else integrity[0]}; "
                            f"{int(count)} leads"
                        ),
                    })
            finally:
                conn.close()
        except Exception as exc:
            results.append({
                "name": "leads:db",
                "ok": False,
                "detail": f"lead DB unreadable ({exc.__class__.__name__})",
            })

    if progress_path.exists():
        try:
            payload = json.loads(progress_path.read_text(encoding="utf-8-sig"))
            ok = isinstance(payload, dict)
            detail = "progress.json is valid JSON" if ok else "progress.json is not an object"
        except Exception:
            ok = False
            detail = "progress.json is not valid JSON"
        results.append({"name": "progress:json", "ok": ok, "detail": detail})
    else:
        results.append({
            "name": "progress:json",
            "ok": True,
            "detail": "progress.json not present",
        })
    return results


def _latest_backup(backup_dir):
    path = Path(backup_dir)
    if not path.is_dir():
        return None
    candidates = [item for item in path.iterdir() if item.is_file()]
    if not candidates:
        return None
    return max(candidates, key=lambda item: item.stat().st_mtime)


def check_backup(backup_dir, max_age_days=8):
    latest = _latest_backup(backup_dir)
    if latest is None:
        return [{
            "name": "backup:freshness",
            "ok": False,
            "detail": f"no backup files in {backup_dir}",
        }]
    size = latest.stat().st_size
    age_days = (time.time() - latest.stat().st_mtime) / 86400.0
    ok = size > 0 and age_days <= float(max_age_days)
    detail = (
        f"{latest.name} size={size} age_days={age_days:.2f} "
        f"max_age_days={max_age_days}"
    )
    if size <= 0:
        detail = f"{latest.name} is empty"
    elif age_days > float(max_age_days):
        detail = f"{latest.name} is older than {max_age_days} days"
    return [{"name": "backup:freshness", "ok": ok, "detail": detail}]


def _parse_percent(text):
    raw = (text or "").strip().replace("%", "")
    try:
        return float(raw)
    except ValueError:
        return None


def check_runtime(container, max_disk_pct, max_mem_pct, disk_path="/"):
    results = []
    docker = shutil.which("docker")
    if not docker:
        results.append({
            "name": "runtime:memory",
            "ok": True,
            "detail": "docker not available; memory check skipped",
        })
    else:
        try:
            completed = subprocess.run(
                [docker, "stats", "--no-stream", "--format", "{{.MemPerc}}", container],
                check=False,
                capture_output=True,
                text=True,
                timeout=20,
            )
            mem_pct = _parse_percent(completed.stdout)
            if completed.returncode != 0 or mem_pct is None:
                results.append({
                    "name": "runtime:memory",
                    "ok": False,
                    "detail": f"could not read memory for container {container}",
                })
            else:
                ok = mem_pct <= float(max_mem_pct)
                results.append({
                    "name": "runtime:memory",
                    "ok": ok,
                    "detail": f"{container} memory {mem_pct:.1f}% (max {max_mem_pct}%)",
                })
        except Exception as exc:
            results.append({
                "name": "runtime:memory",
                "ok": False,
                "detail": f"memory check failed ({exc.__class__.__name__})",
            })

    try:
        usage = shutil.disk_usage(disk_path)
        disk_pct = (usage.used / usage.total) * 100.0 if usage.total else 0.0
        ok = disk_pct <= float(max_disk_pct)
        results.append({
            "name": "runtime:disk",
            "ok": ok,
            "detail": f"disk {disk_pct:.1f}% used (max {max_disk_pct}%)",
        })
    except Exception as exc:
        results.append({
            "name": "runtime:disk",
            "ok": False,
            "detail": f"disk check failed ({exc.__class__.__name__})",
        })
    return results


def build_parser():
    parser = argparse.ArgumentParser(description="Post-deploy smoke test and backup verification.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--local-url", default="")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR)
    parser.add_argument("--backup-dir", default=DEFAULT_BACKUP_DIR)
    parser.add_argument("--max-backup-age-days", type=float, default=8)
    parser.add_argument("--container", default=DEFAULT_CONTAINER)
    parser.add_argument("--max-disk-pct", type=float, default=85)
    parser.add_argument("--max-mem-pct", type=float, default=85)
    parser.add_argument("--disk-path", default="/")
    parser.add_argument("--skip-http", action="store_true")
    parser.add_argument("--skip-images", action="store_true")
    parser.add_argument("--verify-images", action="store_true")
    parser.add_argument("--skip-backup", action="store_true")
    parser.add_argument("--skip-docker", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--root", default=str(repo_root()))
    return parser


def run_checks(args):
    checks = []
    target_url = (args.local_url or args.base_url or "").strip()
    if not args.skip_http:
        if not is_safe_http_url(target_url):
            checks.append({
                "name": "http:base-url",
                "ok": False,
                "detail": "base URL is missing or unsafe",
            })
        else:
            checks.extend(check_http(target_url))
            if not args.skip_images:
                checks.extend(
                    check_static_image(
                        target_url,
                        verify_images=args.verify_images,
                        root=args.root,
                    )
                )
    checks.extend(check_lead_db(args.data_dir))
    if args.skip_backup:
        checks.append({
            "name": "backup:freshness",
            "ok": True,
            "detail": "backup check skipped",
        })
    else:
        checks.extend(check_backup(args.backup_dir, args.max_backup_age_days))
    if args.skip_docker:
        checks.append({
            "name": "runtime:memory",
            "ok": True,
            "detail": "docker/runtime checks skipped",
        })
        checks.append({
            "name": "runtime:disk",
            "ok": True,
            "detail": "disk check skipped",
        })
    else:
        checks.extend(
            check_runtime(
                args.container,
                args.max_disk_pct,
                args.max_mem_pct,
                disk_path=args.disk_path,
            )
        )
    return checks


def format_human(checks):
    lines = []
    for check in checks:
        mark = "PASS" if check["ok"] else "FAIL"
        lines.append(f"{mark} {check['name']}: {check['detail']}")
    failed = sum(1 for check in checks if not check["ok"])
    lines.append(f"{len(checks) - failed} passed, {failed} failed")
    return "\n".join(lines)


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    checks = run_checks(args)
    ok = all(check["ok"] for check in checks)
    payload = {
        "ok": ok,
        "checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "checks": checks,
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(format_human(checks))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
