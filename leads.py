"""CollegeConnect-compatible lead capture for the A&P study app.

Leads are stored in a dedicated SQLite database under the app data directory.
This module never opens or writes the shared YNP runtime leads database.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

SOURCE = "anatomy-app"
SOURCE_TAG = "source:anatomy-app"
FORWARD_TIMEOUT_SECONDS = 2.0

CAREER_INTERESTS = (
    "PT",
    "PTA",
    "Nursing",
    "Radiology",
    "Medical Assistant",
    "Other",
)

INTEREST_TAGS = {
    "PT": "interest:pt",
    "PTA": "interest:pta",
    "Nursing": "interest:nursing",
    "Radiology": "interest:radiology",
    "Medical Assistant": "interest:medical-assistant",
    "Other": "interest:other",
}

ENGAGEMENT_NEW = "new"
ENGAGEMENT_RETURNING = "returning"
ENGAGEMENT_ACTIVE = "active"

FORWARDED_SKIPPED = "skipped"
FORWARDED_OK = "forwarded"
FORWARDED_FAILED = "failed"

_LOCAL_RE = re.compile(r"^[a-z0-9._%+\-]+$")
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")
_CSV_FORMULA_MARKERS = ("=", "+", "-", "@")
_DB_LOCK = threading.Lock()
_SCHEMA_READY = set()
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS leads (
    email TEXT PRIMARY KEY,
    career_interest TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    tags TEXT NOT NULL,
    engagement_level TEXT NOT NULL,
    visit_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    forwarded_status TEXT NOT NULL
)
"""
_DELETE_TRIGGER_SQL = """
CREATE TRIGGER IF NOT EXISTS prevent_leads_delete
BEFORE DELETE ON leads
BEGIN
    SELECT RAISE(ABORT, 'leads table is append-only');
END;
"""


class _RefuseRedirects(HTTPRedirectHandler):
    """Block redirect following so Authorization headers cannot leak."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "redirects disabled", headers, fp)


_FORWARD_OPENER = build_opener(_RefuseRedirects)


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_data_dir():
    """Resolve the same persistent data directory the rest of the app uses."""
    for key in ("LEADS_DATA_DIR", "APP_DATA_DIR", "PERSIST_DIR"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    if os.path.isdir("/app/data"):
        return "/app/data"
    if os.path.isdir("/data"):
        return "/data"
    return os.path.dirname(os.path.abspath(__file__))


def get_leads_db_path():
    override = (os.environ.get("LEADS_DB_PATH") or "").strip()
    if override:
        return override
    return os.path.join(default_data_dir(), "anatomy_leads.db")


def normalize_email(value):
    return (value or "").strip().lower()


def is_valid_email(value):
    email = normalize_email(value)
    if not email or len(email) > 254 or email.count("@") != 1:
        return False
    local, domain = email.split("@", 1)
    if not local or len(local) > 64:
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    if not _LOCAL_RE.fullmatch(local):
        return False
    if not domain or domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return False
    labels = domain.split(".")
    if len(labels) < 2 or len(labels[-1]) < 2:
        return False
    return all(_DOMAIN_LABEL_RE.fullmatch(label) for label in labels)


def canonicalize_career_interest(value):
    raw = (value or "").strip()
    if not raw:
        return ""
    for choice in CAREER_INTERESTS:
        if raw.lower() == choice.lower():
            return choice
    return ""


def interest_tag_for(career_interest):
    canonical = canonicalize_career_interest(career_interest)
    return INTEREST_TAGS.get(canonical, "")


def engagement_tag_for(level):
    level = (level or ENGAGEMENT_NEW).strip().lower()
    if level not in {ENGAGEMENT_NEW, ENGAGEMENT_RETURNING, ENGAGEMENT_ACTIVE}:
        level = ENGAGEMENT_NEW
    return f"engagement:{level}"


def source_tag_for(source):
    return f"source:{(source or SOURCE).strip() or SOURCE}"


def build_tags(career_interest="", engagement_level=ENGAGEMENT_NEW, source=SOURCE, extra_tags=None):
    resolved_source = (source or SOURCE).strip() or SOURCE
    tags = {source_tag_for(resolved_source), engagement_tag_for(engagement_level)}
    interest_tag = interest_tag_for(career_interest)
    if interest_tag:
        tags.add(interest_tag)
    for tag in extra_tags or []:
        clean = str(tag).strip()
        if not clean:
            continue
        if clean.startswith(("engagement:", "interest:", "source:")):
            continue
        tags.add(clean)
    return sorted(tags)


def build_lead_record(
    email,
    career_interest="",
    *,
    engagement_level=ENGAGEMENT_NEW,
    visit_count=1,
    created_at=None,
    last_seen_at=None,
    forwarded_status=FORWARDED_SKIPPED,
    source=SOURCE,
    extra_tags=None,
):
    normalized = normalize_email(email)
    canonical_interest = canonicalize_career_interest(career_interest)
    now = utc_now_iso()
    created = created_at or now
    seen = last_seen_at or now
    level = engagement_level or ENGAGEMENT_NEW
    resolved_source = (source or SOURCE).strip() or SOURCE
    return {
        "email": normalized,
        "career_interest": canonical_interest,
        "source": resolved_source,
        "tags": build_tags(canonical_interest, level, resolved_source, extra_tags),
        "engagement_level": level,
        "visit_count": int(visit_count or 1),
        "created_at": created,
        "last_seen_at": seen,
        "forwarded_status": forwarded_status or FORWARDED_SKIPPED,
    }


def _schema_key(path):
    return os.path.abspath(path)


def _table_ready(conn):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'leads'"
    ).fetchone()
    trigger = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = 'prevent_leads_delete'"
    ).fetchone()
    return bool(row) and bool(trigger)


def _ensure_schema(conn, path):
    key = _schema_key(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(_SCHEMA_SQL)
    conn.execute(_DELETE_TRIGGER_SQL)
    conn.commit()
    _SCHEMA_READY.add(key)


def _connect(db_path=None):
    path = db_path or get_leads_db_path()
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    existed = os.path.exists(path)
    key = _schema_key(path)
    if not existed:
        _SCHEMA_READY.discard(key)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    if key not in _SCHEMA_READY or not _table_ready(conn):
        _ensure_schema(conn, path)
    return conn


def _row_to_record(row):
    if row is None:
        return None
    try:
        tags = json.loads(row["tags"] or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        tags = []
    if not isinstance(tags, list):
        tags = []
    clean_tags = sorted({str(tag) for tag in tags if str(tag).strip()})
    return {
        "email": row["email"],
        "career_interest": row["career_interest"] or "",
        "source": row["source"] or SOURCE,
        "tags": clean_tags,
        "engagement_level": row["engagement_level"] or ENGAGEMENT_NEW,
        "visit_count": int(row["visit_count"] or 0),
        "created_at": row["created_at"] or "",
        "last_seen_at": row["last_seen_at"] or "",
        "forwarded_status": row["forwarded_status"] or FORWARDED_SKIPPED,
    }


def get_lead(email, db_path=None):
    normalized = normalize_email(email)
    if not normalized:
        return None
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT email, career_interest, source, tags, engagement_level, "
                "visit_count, created_at, last_seen_at, forwarded_status "
                "FROM leads WHERE email = ?",
                (normalized,),
            ).fetchone()
            return _row_to_record(row)
        finally:
            conn.close()


def _upsert_record(conn, record):
    conn.execute(
        """
        INSERT INTO leads (
            email, career_interest, source, tags, engagement_level,
            visit_count, created_at, last_seen_at, forwarded_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(email) DO UPDATE SET
            career_interest = excluded.career_interest,
            source = excluded.source,
            tags = excluded.tags,
            engagement_level = excluded.engagement_level,
            visit_count = excluded.visit_count,
            created_at = excluded.created_at,
            last_seen_at = excluded.last_seen_at,
            forwarded_status = excluded.forwarded_status
        """,
        (
            record["email"],
            record["career_interest"],
            record["source"],
            json.dumps(record["tags"]),
            record["engagement_level"],
            int(record["visit_count"]),
            record["created_at"],
            record["last_seen_at"],
            record["forwarded_status"],
        ),
    )


def capture_lead(email, career_interest="", db_path=None, now=None):
    """Insert or update a lead after a successful unlock / API save."""
    if not is_valid_email(email):
        raise ValueError("A valid email is required")

    normalized = normalize_email(email)
    incoming_interest = canonicalize_career_interest(career_interest)
    stamp = now or utc_now_iso()

    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            existing_row = conn.execute(
                "SELECT email, career_interest, source, tags, engagement_level, "
                "visit_count, created_at, last_seen_at, forwarded_status "
                "FROM leads WHERE email = ?",
                (normalized,),
            ).fetchone()
            existing = _row_to_record(existing_row)
            if existing:
                previous_level = existing["engagement_level"]
                if previous_level == ENGAGEMENT_ACTIVE:
                    level = ENGAGEMENT_ACTIVE
                else:
                    level = ENGAGEMENT_RETURNING
                interest = incoming_interest or existing["career_interest"]
                record = build_lead_record(
                    normalized,
                    interest,
                    engagement_level=level,
                    visit_count=int(existing["visit_count"] or 0) + 1,
                    created_at=existing["created_at"] or stamp,
                    last_seen_at=stamp,
                    forwarded_status=existing["forwarded_status"] or FORWARDED_SKIPPED,
                    source=existing["source"] or SOURCE,
                    extra_tags=existing.get("tags") or [],
                )
            else:
                record = build_lead_record(
                    normalized,
                    incoming_interest,
                    engagement_level=ENGAGEMENT_NEW,
                    visit_count=1,
                    created_at=stamp,
                    last_seen_at=stamp,
                    forwarded_status=FORWARDED_SKIPPED,
                    source=SOURCE,
                )
            _upsert_record(conn, record)
            conn.commit()
            return record
        finally:
            conn.close()


def mark_engagement_active(email, db_path=None, now=None):
    """Upgrade a captured lead to engagement:active after quiz activity."""
    normalized = normalize_email(email)
    if not is_valid_email(normalized):
        return None
    stamp = now or utc_now_iso()
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            existing_row = conn.execute(
                "SELECT email, career_interest, source, tags, engagement_level, "
                "visit_count, created_at, last_seen_at, forwarded_status "
                "FROM leads WHERE email = ?",
                (normalized,),
            ).fetchone()
            existing = _row_to_record(existing_row)
            if not existing:
                return None
            record = build_lead_record(
                existing["email"],
                existing["career_interest"],
                engagement_level=ENGAGEMENT_ACTIVE,
                visit_count=existing["visit_count"],
                created_at=existing["created_at"],
                last_seen_at=stamp,
                forwarded_status=existing["forwarded_status"],
                source=existing["source"] or SOURCE,
                extra_tags=existing.get("tags") or [],
            )
            _upsert_record(conn, record)
            conn.commit()
            return record
        finally:
            conn.close()


def update_forwarded_status(email, status, db_path=None):
    normalized = normalize_email(email)
    if not normalized:
        return None
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            current = conn.execute(
                "SELECT forwarded_status FROM leads WHERE email = ?",
                (normalized,),
            ).fetchone()
            if (
                current
                and current["forwarded_status"] == FORWARDED_OK
                and status == FORWARDED_SKIPPED
            ):
                conn.commit()
            else:
                conn.execute(
                    "UPDATE leads SET forwarded_status = ? WHERE email = ?",
                    (status, normalized),
                )
                conn.commit()
        finally:
            conn.close()
    return get_lead(normalized, db_path=db_path)


def is_safe_forward_endpoint(endpoint):
    raw = (endpoint or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not scheme or not parsed.netloc or not host:
        return False
    if scheme == "https":
        return True
    if scheme == "http" and host in {"localhost", "127.0.0.1"}:
        return True
    return False


def forward_lead(record, timeout=FORWARD_TIMEOUT_SECONDS):
    """POST the lead to CollegeConnect when configured. Never raises."""
    endpoint = (os.environ.get("COLLEGECONNECT_LEAD_ENDPOINT") or "").strip()
    if not endpoint:
        return FORWARDED_SKIPPED
    if not is_safe_forward_endpoint(endpoint):
        return FORWARDED_FAILED
    token = (os.environ.get("COLLEGECONNECT_LEAD_TOKEN") or "").strip()
    payload = json.dumps(record).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "anatomy-app-lead-forwarder/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(endpoint, data=payload, headers=headers, method="POST")
    try:
        with _FORWARD_OPENER.open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200) or 200
            if 200 <= int(status) < 300:
                return FORWARDED_OK
            return FORWARDED_FAILED
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return FORWARDED_FAILED
    except Exception:
        return FORWARDED_FAILED


def _next_forwarded_status(current, incoming):
    if current == FORWARDED_OK and incoming == FORWARDED_SKIPPED:
        return FORWARDED_OK
    return incoming


def _apply_forwarding(record, db_path=None):
    status = forward_lead(record)
    next_status = _next_forwarded_status(record.get("forwarded_status"), status)
    if next_status != record.get("forwarded_status"):
        updated = update_forwarded_status(record["email"], next_status, db_path=db_path)
        if updated:
            return updated
        record = dict(record)
        record["forwarded_status"] = next_status
    return record


def capture_and_forward(email, career_interest="", db_path=None, sync=False):
    """Save locally first, then forward in a daemon thread unless sync=True."""
    record = capture_lead(email, career_interest, db_path=db_path)
    if sync:
        return _apply_forwarding(record, db_path=db_path)
    worker = threading.Thread(
        target=_apply_forwarding,
        args=(record, db_path),
        daemon=True,
        name="lead-forward",
    )
    worker.start()
    return record


def escape_like_pattern(value):
    return (
        (value or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def list_leads(source="", tag="", email_query="", db_path=None):
    source = (source or "").strip()
    tag = (tag or "").strip()
    email_query = normalize_email(email_query)
    like_query = f"%{escape_like_pattern(email_query)}%" if email_query else ""
    sql = (
        "SELECT email, career_interest, source, tags, engagement_level, "
        "visit_count, created_at, last_seen_at, forwarded_status "
        "FROM leads "
        "WHERE (? = '' OR source = ?) "
        "AND (? = '' OR email LIKE ? ESCAPE '\\') "
        "ORDER BY last_seen_at DESC, email ASC"
    )
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute(sql, (source, source, email_query, like_query)).fetchall()
        finally:
            conn.close()
    records = [_row_to_record(row) for row in rows]
    if tag:
        records = [record for record in records if tag in record["tags"]]
    return records


def summarize_leads(records, total_count=None):
    interest_counts = {choice: 0 for choice in CAREER_INTERESTS}
    interest_counts[""] = 0
    tag_counts = {}
    source_counts = {}
    for record in records:
        interest = record.get("career_interest") or ""
        if interest in interest_counts:
            interest_counts[interest] += 1
        else:
            interest_counts[""] += 1
        source = record.get("source") or SOURCE
        source_counts[source] = source_counts.get(source, 0) + 1
        for tag in record.get("tags") or []:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    return {
        "total": int(total_count if total_count is not None else len(records)),
        "filtered": len(records),
        "by_interest": interest_counts,
        "by_tag": dict(sorted(tag_counts.items())),
        "by_source": dict(sorted(source_counts.items())),
    }


def distinct_sources(db_path=None):
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT DISTINCT source FROM leads ORDER BY source ASC"
            ).fetchall()
        finally:
            conn.close()
    return [row["source"] for row in rows if row["source"]]


def distinct_tags(db_path=None):
    tags = set()
    for record in list_leads(db_path=db_path):
        tags.update(record.get("tags") or [])
    return sorted(tags)


def neutralize_csv_cell(value):
    text = "" if value is None else str(value)
    stripped = text.lstrip(" \t\r\n")
    if text.startswith(_CSV_FORMULA_PREFIXES) or stripped.startswith(_CSV_FORMULA_MARKERS):
        return "'" + text
    return text


def leads_to_csv(records):
    buffer = io.StringIO()
    fieldnames = [
        "email",
        "career_interest",
        "source",
        "tags",
        "engagement_level",
        "visit_count",
        "created_at",
        "last_seen_at",
        "forwarded_status",
    ]
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for record in records:
        row = {
            "email": record.get("email", ""),
            "career_interest": record.get("career_interest", ""),
            "source": record.get("source", ""),
            "tags": ";".join(record.get("tags") or []),
            "engagement_level": record.get("engagement_level", ""),
            "visit_count": record.get("visit_count", ""),
            "created_at": record.get("created_at", ""),
            "last_seen_at": record.get("last_seen_at", ""),
            "forwarded_status": record.get("forwarded_status", ""),
        }
        writer.writerow({key: neutralize_csv_cell(value) for key, value in row.items()})
    return buffer.getvalue()


def count_leads(db_path=None):
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute("SELECT COUNT(*) AS n FROM leads").fetchone()
            return int(row["n"] if row else 0)
        finally:
            conn.close()
