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
from urllib.request import Request, urlopen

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

_EMAIL_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_DB_LOCK = threading.Lock()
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
    if not email or len(email) > 254:
        return False
    if ".." in email or email.startswith(".") or email.endswith("."):
        return False
    return bool(_EMAIL_RE.fullmatch(email))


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


def build_tags(career_interest="", engagement_level=ENGAGEMENT_NEW):
    tags = {SOURCE_TAG, engagement_tag_for(engagement_level)}
    interest_tag = interest_tag_for(career_interest)
    if interest_tag:
        tags.add(interest_tag)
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
):
    normalized = normalize_email(email)
    canonical_interest = canonicalize_career_interest(career_interest)
    now = utc_now_iso()
    created = created_at or now
    seen = last_seen_at or now
    level = engagement_level or ENGAGEMENT_NEW
    return {
        "email": normalized,
        "career_interest": canonical_interest,
        "source": source or SOURCE,
        "tags": build_tags(canonical_interest, level),
        "engagement_level": level,
        "visit_count": int(visit_count or 1),
        "created_at": created,
        "last_seen_at": seen,
        "forwarded_status": forwarded_status or FORWARDED_SKIPPED,
    }


def _connect(db_path=None):
    path = db_path or get_leads_db_path()
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(_SCHEMA_SQL)
    conn.commit()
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
                    source=SOURCE,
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
            conn.execute(
                "UPDATE leads SET forwarded_status = ? WHERE email = ?",
                (status, normalized),
            )
            conn.commit()
        finally:
            conn.close()
    return get_lead(normalized, db_path=db_path)


def forward_lead(record, timeout=FORWARD_TIMEOUT_SECONDS):
    """POST the lead to CollegeConnect when configured. Never raises."""
    endpoint = (os.environ.get("COLLEGECONNECT_LEAD_ENDPOINT") or "").strip()
    if not endpoint:
        return FORWARDED_SKIPPED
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
        with urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200) or 200
            if 200 <= int(status) < 300:
                return FORWARDED_OK
            return FORWARDED_FAILED
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return FORWARDED_FAILED
    except Exception:
        return FORWARDED_FAILED


def capture_and_forward(email, career_interest="", db_path=None):
    """Save locally first, then attempt optional non-blocking forwarding."""
    record = capture_lead(email, career_interest, db_path=db_path)
    status = forward_lead(record)
    if status != record.get("forwarded_status"):
        updated = update_forwarded_status(record["email"], status, db_path=db_path)
        if updated:
            record = updated
        else:
            record["forwarded_status"] = status
    return record


def list_leads(source="", tag="", email_query="", db_path=None):
    source = (source or "").strip()
    tag = (tag or "").strip()
    email_query = normalize_email(email_query)
    like_query = f"%{email_query}%" if email_query else ""
    sql = (
        "SELECT email, career_interest, source, tags, engagement_level, "
        "visit_count, created_at, last_seen_at, forwarded_status "
        "FROM leads "
        "WHERE (? = '' OR source = ?) "
        "AND (? = '' OR email LIKE ?) "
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
    if text.startswith(_CSV_FORMULA_PREFIXES):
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
