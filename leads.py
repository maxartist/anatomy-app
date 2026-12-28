"""CollegeConnect-compatible lead capture for the A&P study app.

Leads are stored in a dedicated SQLite database under the app data directory.
This module never opens or writes the shared YNP runtime leads database.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

SOURCE = "anatomy-app"
SOURCE_TAG = "source:anatomy-app"
FORWARD_TIMEOUT_SECONDS = 2.0
FORWARD_MAX_ATTEMPTS = 3
FORWARD_RETRY_BACKOFF_SECONDS = (0.25, 0.75)
FORWARD_RETRY_BACKOFF_CAP_SECONDS = 5.0
_LOGGER = logging.getLogger("anatomy.leads")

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

# Canonical CollegeConnect notice shown on /access. Keep this string identical
# to templates/access_login.html so stored SHA-256 digests stay auditable.
CONSENT_TEXT = (
    "Optional — enter your email for study updates and matching healthcare program info from CollegeConnect."
)
CONSENT_TEXT_VERSION = "v2-2026-12-28"
CONSENT_TEXT_SHA256 = hashlib.sha256(CONSENT_TEXT.encode("utf-8")).hexdigest()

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
    forwarded_status TEXT NOT NULL,
    consent_text_version TEXT NOT NULL DEFAULT '',
    consent_text_sha256 TEXT NOT NULL DEFAULT '',
    consent_at TEXT NOT NULL DEFAULT '',
    is_test INTEGER NOT NULL DEFAULT 0,
    utm_source TEXT NOT NULL DEFAULT '',
    utm_medium TEXT NOT NULL DEFAULT '',
    utm_campaign TEXT NOT NULL DEFAULT '',
    referral_source TEXT NOT NULL DEFAULT ''
)
"""
_LEAD_COLUMN_MIGRATIONS = (
    ("consent_text_version", "TEXT NOT NULL DEFAULT ''"),
    ("consent_text_sha256", "TEXT NOT NULL DEFAULT ''"),
    ("consent_at", "TEXT NOT NULL DEFAULT ''"),
    ("is_test", "INTEGER NOT NULL DEFAULT 0"),
    ("utm_source", "TEXT NOT NULL DEFAULT ''"),
    ("utm_medium", "TEXT NOT NULL DEFAULT ''"),
    ("utm_campaign", "TEXT NOT NULL DEFAULT ''"),
    ("referral_source", "TEXT NOT NULL DEFAULT ''"),
)
_LEAD_SELECT_COLUMNS = (
    "email, career_interest, source, tags, engagement_level, "
    "visit_count, created_at, last_seen_at, forwarded_status, "
    "consent_text_version, consent_text_sha256, consent_at, is_test, "
    "utm_source, utm_medium, utm_campaign, referral_source"
)
ATTRIBUTION_MAX_LEN = 64
_ATTRIBUTION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
ATTRIBUTION_KEYS = ("utm_source", "utm_medium", "utm_campaign", "referral_source", "ref")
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


def canonical_consent_fields(now=None):
    stamp = now or utc_now_iso()
    return {
        "consent_text_version": CONSENT_TEXT_VERSION,
        "consent_text_sha256": CONSENT_TEXT_SHA256,
        "consent_at": stamp,
    }


def _as_bool_flag(value, default=False):
    if value is None or value == "":
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return bool(default)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value) != 0
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return bool(default)


def normalize_consent_version(value, default=CONSENT_TEXT_VERSION):
    text = str(value or "").strip()
    if not text:
        return default
    if len(text) > 64:
        return default
    if not re.fullmatch(r"[A-Za-z0-9._:-]+", text):
        return default
    return text


def normalize_consent_sha256(value, default=CONSENT_TEXT_SHA256):
    text = str(value or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", text):
        return text
    return default


def normalize_consent_at(value, default=None):
    text = str(value or "").strip()
    if text:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        except (TypeError, ValueError):
            pass
    return default or utc_now_iso()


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


def sanitize_attribution_value(value):
    """Return a length-capped attribution token, or empty if unsafe."""
    text = str(value or "").strip()
    if not text or len(text) > ATTRIBUTION_MAX_LEN:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return ""
    lowered = text.lower()
    if "@" in text or "<" in text or ">" in text or "/" in text or "\\" in text:
        return ""
    if "javascript:" in lowered or "http:" in lowered or "https:" in lowered:
        return ""
    if not _ATTRIBUTION_RE.fullmatch(text):
        return ""
    return text


def sanitize_attribution(payload=None, **kwargs):
    """Collect sanitized referral / UTM fields from a mapping or keywords."""
    source = {}
    if isinstance(payload, dict):
        source.update(payload)
    source.update(kwargs)
    referral = sanitize_attribution_value(
        source.get("referral_source") or source.get("ref") or ""
    )
    return {
        "utm_source": sanitize_attribution_value(source.get("utm_source")),
        "utm_medium": sanitize_attribution_value(source.get("utm_medium")),
        "utm_campaign": sanitize_attribution_value(source.get("utm_campaign")),
        "referral_source": referral,
    }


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
    consent_text_version=None,
    consent_text_sha256=None,
    consent_at=None,
    is_test=False,
    utm_source="",
    utm_medium="",
    utm_campaign="",
    referral_source="",
):
    normalized = normalize_email(email)
    canonical_interest = canonicalize_career_interest(career_interest)
    now = utc_now_iso()
    created = created_at or now
    seen = last_seen_at or now
    level = engagement_level or ENGAGEMENT_NEW
    resolved_source = (source or SOURCE).strip() or SOURCE
    consent = canonical_consent_fields(consent_at or now)
    attribution = sanitize_attribution(
        utm_source=utm_source,
        utm_medium=utm_medium,
        utm_campaign=utm_campaign,
        referral_source=referral_source,
    )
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
        "consent_text_version": _resolved_consent_version(consent_text_version, consent["consent_text_version"]),
        "consent_text_sha256": _resolved_consent_sha256(consent_text_sha256, consent["consent_text_sha256"]),
        "consent_at": _resolved_consent_at(consent_at, consent["consent_at"]),
        "is_test": 1 if _as_bool_flag(is_test) else 0,
        "utm_source": attribution["utm_source"],
        "utm_medium": attribution["utm_medium"],
        "utm_campaign": attribution["utm_campaign"],
        "referral_source": attribution["referral_source"],
    }


def _resolved_consent_version(value, default):
    if value is None:
        return default
    text = str(value).strip()
    if text == "":
        return ""
    return normalize_consent_version(text, default=default)


def _resolved_consent_sha256(value, default):
    if value is None:
        return default
    text = str(value).strip()
    if text == "":
        return ""
    return normalize_consent_sha256(text, default=default)


def _resolved_consent_at(value, default):
    if value is None:
        return default
    text = str(value).strip()
    if text == "":
        return ""
    return normalize_consent_at(text, default=default)


def _nonempty_consent_value(incoming, existing):
    """Keep an existing audit value when the incoming field is empty or whitespace."""
    incoming_text = "" if incoming is None else str(incoming).strip()
    existing_text = str(existing or "").strip()
    if not incoming_text:
        return existing_text or None
    return incoming_text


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


def _existing_lead_columns(conn):
    return {row[1] for row in conn.execute("PRAGMA table_info(leads)").fetchall()}


def _migrate_lead_columns(conn):
    """Add consent/QA columns to existing databases without dropping rows or the trigger."""
    existing = _existing_lead_columns(conn)
    if not existing:
        return
    for name, decl in _LEAD_COLUMN_MIGRATIONS:
        if name not in existing:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {name} {decl}")


def _ensure_schema(conn, path):
    key = _schema_key(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(_SCHEMA_SQL)
    _migrate_lead_columns(conn)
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
        "consent_text_version": _row_get(row, "consent_text_version", "") or "",
        "consent_text_sha256": _row_get(row, "consent_text_sha256", "") or "",
        "consent_at": _row_get(row, "consent_at", "") or "",
        "is_test": 1 if _as_bool_flag(_row_get(row, "is_test", 0)) else 0,
        "utm_source": sanitize_attribution_value(_row_get(row, "utm_source", "")),
        "utm_medium": sanitize_attribution_value(_row_get(row, "utm_medium", "")),
        "utm_campaign": sanitize_attribution_value(_row_get(row, "utm_campaign", "")),
        "referral_source": sanitize_attribution_value(_row_get(row, "referral_source", "")),
    }


def _row_get(row, key, default=""):
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def get_lead(email, db_path=None):
    normalized = normalize_email(email)
    if not normalized:
        return None
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT " + _LEAD_SELECT_COLUMNS + " FROM leads WHERE email = ?",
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
            visit_count, created_at, last_seen_at, forwarded_status,
            consent_text_version, consent_text_sha256, consent_at, is_test,
            utm_source, utm_medium, utm_campaign, referral_source
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(email) DO UPDATE SET
            career_interest = excluded.career_interest,
            source = excluded.source,
            tags = excluded.tags,
            engagement_level = excluded.engagement_level,
            visit_count = excluded.visit_count,
            created_at = excluded.created_at,
            last_seen_at = excluded.last_seen_at,
            forwarded_status = excluded.forwarded_status,
            consent_text_version = excluded.consent_text_version,
            consent_text_sha256 = excluded.consent_text_sha256,
            consent_at = excluded.consent_at,
            is_test = excluded.is_test,
            utm_source = excluded.utm_source,
            utm_medium = excluded.utm_medium,
            utm_campaign = excluded.utm_campaign,
            referral_source = excluded.referral_source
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
            record.get("consent_text_version") or "",
            record.get("consent_text_sha256") or "",
            record.get("consent_at") or "",
            1 if _as_bool_flag(record.get("is_test")) else 0,
            sanitize_attribution_value(record.get("utm_source")),
            sanitize_attribution_value(record.get("utm_medium")),
            sanitize_attribution_value(record.get("utm_campaign")),
            sanitize_attribution_value(record.get("referral_source")),
        ),
    )


def _kept_attribution(existing, incoming):
    """Keep the first non-empty sanitized attribution value."""
    existing = existing or {}
    incoming = sanitize_attribution(incoming or {})
    kept = {}
    for key in ("utm_source", "utm_medium", "utm_campaign", "referral_source"):
        kept[key] = sanitize_attribution_value(existing.get(key)) or incoming.get(key) or ""
    return kept


def capture_lead(
    email,
    career_interest="",
    db_path=None,
    now=None,
    *,
    consent_text_version=None,
    consent_text_sha256=None,
    consent_at=None,
    is_test=None,
    allow_is_test_override=False,
    utm_source="",
    utm_medium="",
    utm_campaign="",
    referral_source="",
    ref="",
):
    """Insert or update a lead after a successful unlock / API save."""
    if not is_valid_email(email):
        raise ValueError("A valid email is required")

    normalized = normalize_email(email)
    incoming_interest = canonicalize_career_interest(career_interest)
    stamp = now or utc_now_iso()
    consent_stamp = consent_at or stamp
    incoming_attribution = sanitize_attribution(
        utm_source=utm_source,
        utm_medium=utm_medium,
        utm_campaign=utm_campaign,
        referral_source=referral_source,
        ref=ref,
    )

    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            existing_row = conn.execute(
                "SELECT " + _LEAD_SELECT_COLUMNS + " FROM leads WHERE email = ?",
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
                existing_test = 1 if existing.get("is_test") else 0
                if allow_is_test_override and is_test is not None:
                    test_flag = 1 if _as_bool_flag(is_test) else 0
                else:
                    test_flag = existing_test
                kept_version = _nonempty_consent_value(
                    consent_text_version, existing.get("consent_text_version")
                )
                kept_sha = _nonempty_consent_value(
                    consent_text_sha256, existing.get("consent_text_sha256")
                )
                kept_at = _nonempty_consent_value(consent_at, existing.get("consent_at"))
                if kept_at is None and (
                    consent_text_version is not None or not existing.get("consent_at")
                ):
                    kept_at = consent_stamp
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
                    consent_text_version=kept_version if kept_version is not None else (existing.get("consent_text_version") or CONSENT_TEXT_VERSION),
                    consent_text_sha256=kept_sha if kept_sha is not None else (existing.get("consent_text_sha256") or CONSENT_TEXT_SHA256),
                    consent_at=kept_at if kept_at is not None else (existing.get("consent_at") or consent_stamp),
                    is_test=test_flag,
                    **_kept_attribution(existing, incoming_attribution),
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
                    consent_text_version=consent_text_version,
                    consent_text_sha256=consent_text_sha256,
                    consent_at=consent_stamp,
                    is_test=is_test,
                    **incoming_attribution,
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
                "SELECT " + _LEAD_SELECT_COLUMNS + " FROM leads WHERE email = ?",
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
                consent_text_version=existing.get("consent_text_version") or "",
                consent_text_sha256=existing.get("consent_text_sha256") or "",
                consent_at=existing.get("consent_at") or "",
                is_test=existing.get("is_test"),
                utm_source=existing.get("utm_source") or "",
                utm_medium=existing.get("utm_medium") or "",
                utm_campaign=existing.get("utm_campaign") or "",
                referral_source=existing.get("referral_source") or "",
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
    if parsed.username is not None or parsed.password is not None:
        return False
    if "@" in (parsed.netloc or ""):
        return False
    if not scheme or not parsed.netloc or not host:
        return False
    if scheme == "https":
        return True
    if scheme == "http" and host in {"localhost", "127.0.0.1"}:
        return True
    return False


def mask_email_for_log(email):
    """Return a log-safe email: first local character plus domain only."""
    normalized = normalize_email(email)
    if not normalized or normalized.count("@") != 1:
        return "***"
    local, domain = normalized.split("@", 1)
    if not domain:
        return "***"
    prefix = local[:1] if local else "*"
    return f"{prefix}***@{domain}"


def _forward_max_attempts():
    raw = (os.environ.get("COLLEGECONNECT_LEAD_FORWARD_ATTEMPTS") or "").strip()
    if not raw:
        return FORWARD_MAX_ATTEMPTS
    try:
        value = int(raw)
    except ValueError:
        return FORWARD_MAX_ATTEMPTS
    if value < 1:
        return FORWARD_MAX_ATTEMPTS
    return min(value, FORWARD_MAX_ATTEMPTS)


def resolve_forward_retry_backoff():
    """Return bounded retry delays. Tests can set COLLEGECONNECT_LEAD_RETRY_BACKOFF=0,0."""
    raw = (os.environ.get("COLLEGECONNECT_LEAD_RETRY_BACKOFF") or "").strip()
    if not raw:
        return tuple(FORWARD_RETRY_BACKOFF_SECONDS)
    delays = []
    for part in raw.split(","):
        text = part.strip()
        if not text:
            continue
        try:
            value = float(text)
        except ValueError:
            return tuple(FORWARD_RETRY_BACKOFF_SECONDS)
        if not math.isfinite(value) or value < 0:
            return tuple(FORWARD_RETRY_BACKOFF_SECONDS)
        delays.append(min(value, FORWARD_RETRY_BACKOFF_CAP_SECONDS))
    return tuple(delays) if delays else tuple(FORWARD_RETRY_BACKOFF_SECONDS)


def _retry_delay_after_attempt(attempt, delays):
    if not delays:
        return 0.0
    index = max(int(attempt) - 1, 0)
    if index < len(delays):
        return float(delays[index])
    return float(delays[-1])


def _sleep_forward_backoff(seconds):
    delay = float(seconds or 0)
    if delay > 0:
        time.sleep(delay)


def _is_retryable_http_status(status):
    try:
        code = int(status)
    except (TypeError, ValueError):
        return False
    return code == 429 or 500 <= code <= 599


def _close_http_error(exc):
    fp = getattr(exc, "fp", None)
    if fp is None:
        return
    try:
        fp.close()
    except Exception:
        return


def _log_forward_health(event, *, email, attempt, max_attempts, status_code=None, reason=""):
    """Structured health log. Never includes tokens, Authorization, or raw emails."""
    try:
        status_text = "-" if status_code is None else str(int(status_code))
    except (TypeError, ValueError):
        status_text = "-"
    _LOGGER.info(
        "lead_forward event=%s email=%s status=%s attempt=%s/%s reason=%s",
        event,
        mask_email_for_log(email),
        status_text,
        int(attempt or 0),
        int(max_attempts or 0),
        reason or "-",
    )


def _build_forward_request(endpoint, record, token):
    payload = json.dumps(record).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "anatomy-app-lead-forwarder/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return Request(endpoint, data=payload, headers=headers, method="POST")


def _post_lead_once(endpoint, record, token, timeout):
    """POST once. Returns (ok, status_code, retryable, reason). Never raises."""
    request = _build_forward_request(endpoint, record, token)
    try:
        with _FORWARD_OPENER.open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            if 200 <= status < 300:
                return True, status, False, "ok"
            return False, status, _is_retryable_http_status(status), "http_status"
    except HTTPError as exc:
        status = getattr(exc, "code", None)
        _close_http_error(exc)
        try:
            status_code = int(status)
        except (TypeError, ValueError):
            status_code = None
        retryable = _is_retryable_http_status(status_code)
        return False, status_code, retryable, "http_error"
    except (TimeoutError, URLError, OSError) as exc:
        return False, None, True, type(exc).__name__
    except ValueError:
        return False, None, False, "ValueError"
    except Exception as exc:
        return False, None, False, type(exc).__name__


def forward_lead(record, timeout=FORWARD_TIMEOUT_SECONDS):
    """POST the lead to CollegeConnect when configured. Never raises."""
    email = ""
    try:
        email = (record or {}).get("email") or ""
    except Exception:
        email = ""
    max_attempts = _forward_max_attempts()
    try:
        endpoint = (os.environ.get("COLLEGECONNECT_LEAD_ENDPOINT") or "").strip()
        if not endpoint:
            return FORWARDED_SKIPPED
        if not is_safe_forward_endpoint(endpoint):
            _log_forward_health(
                "failure",
                email=email,
                attempt=0,
                max_attempts=max_attempts,
                reason="unsafe_endpoint",
            )
            return FORWARDED_FAILED
        token = (os.environ.get("COLLEGECONNECT_LEAD_TOKEN") or "").strip()
        delays = resolve_forward_retry_backoff()
        last_status = None
        last_reason = "failed"
        last_attempt = 0
        for attempt in range(1, max_attempts + 1):
            last_attempt = attempt
            ok, status_code, retryable, reason = _post_lead_once(
                endpoint, record, token, timeout
            )
            last_status = status_code
            last_reason = reason
            if ok:
                _log_forward_health(
                    "success",
                    email=email,
                    attempt=attempt,
                    max_attempts=max_attempts,
                    status_code=status_code,
                    reason=reason,
                )
                return FORWARDED_OK
            if retryable and attempt < max_attempts:
                _log_forward_health(
                    "retry",
                    email=email,
                    attempt=attempt,
                    max_attempts=max_attempts,
                    status_code=status_code,
                    reason=reason,
                )
                _sleep_forward_backoff(_retry_delay_after_attempt(attempt, delays))
                continue
            break
        _log_forward_health(
            "failure",
            email=email,
            attempt=last_attempt,
            max_attempts=max_attempts,
            status_code=last_status,
            reason=last_reason,
        )
        return FORWARDED_FAILED
    except Exception:
        try:
            _log_forward_health(
                "failure",
                email=email,
                attempt=0,
                max_attempts=max_attempts,
                reason="unexpected_error",
            )
        except Exception:
            pass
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


def _apply_forwarding_safe(record, db_path=None):
    """Forward without raising into the caller or daemon thread."""
    try:
        return _apply_forwarding(record, db_path=db_path)
    except Exception:
        try:
            _log_forward_health(
                "failure",
                email=(record or {}).get("email") if isinstance(record, dict) else "",
                attempt=0,
                max_attempts=_forward_max_attempts(),
                reason="forward_apply_error",
            )
        except Exception:
            pass
        return record


def capture_and_forward(
    email,
    career_interest="",
    db_path=None,
    sync=False,
    *,
    consent_text_version=None,
    consent_text_sha256=None,
    consent_at=None,
    is_test=None,
    allow_is_test_override=False,
    utm_source="",
    utm_medium="",
    utm_campaign="",
    referral_source="",
    ref="",
):
    """Save locally first, then forward in a daemon thread unless sync=True."""
    record = capture_lead(
        email,
        career_interest,
        db_path=db_path,
        consent_text_version=consent_text_version,
        consent_text_sha256=consent_text_sha256,
        consent_at=consent_at,
        is_test=is_test,
        allow_is_test_override=allow_is_test_override,
        utm_source=utm_source,
        utm_medium=utm_medium,
        utm_campaign=utm_campaign,
        referral_source=referral_source,
        ref=ref,
    )
    if sync:
        return _apply_forwarding_safe(record, db_path=db_path)
    try:
        worker = threading.Thread(
            target=_apply_forwarding_safe,
            args=(record, db_path),
            daemon=True,
            name="lead-forward",
        )
        worker.start()
    except Exception:
        try:
            _log_forward_health(
                "failure",
                email=record.get("email") if isinstance(record, dict) else "",
                attempt=0,
                max_attempts=_forward_max_attempts(),
                reason="forward_thread_error",
            )
        except Exception:
            pass
    return record


def escape_like_pattern(value):
    return (
        (value or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def list_leads(source="", tag="", email_query="", db_path=None, include_test=False):
    source = (source or "").strip()
    tag = (tag or "").strip()
    email_query = normalize_email(email_query)
    like_query = f"%{escape_like_pattern(email_query)}%" if email_query else ""
    include_test_flag = 1 if _as_bool_flag(include_test) else 0
    sql = (
        "SELECT " + _LEAD_SELECT_COLUMNS + " "
        "FROM leads "
        "WHERE (? = '' OR source = ?) "
        "AND (? = '' OR email LIKE ? ESCAPE '\\') "
        "AND (? = 1 OR is_test = 0) "
        "ORDER BY last_seen_at DESC, email ASC"
    )
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                sql,
                (source, source, email_query, like_query, include_test_flag),
            ).fetchall()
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


def distinct_sources(db_path=None, include_test=False):
    include_test_flag = 1 if _as_bool_flag(include_test) else 0
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT DISTINCT source FROM leads "
                "WHERE (? = 1 OR is_test = 0) "
                "ORDER BY source ASC",
                (include_test_flag,),
            ).fetchall()
        finally:
            conn.close()
    return [row["source"] for row in rows if row["source"]]


def distinct_tags(db_path=None, include_test=False):
    tags = set()
    for record in list_leads(db_path=db_path, include_test=include_test):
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
        "consent_text_version",
        "consent_at",
        "is_test",
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "referral_source",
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
            "consent_text_version": record.get("consent_text_version", ""),
            "consent_at": record.get("consent_at", ""),
            "is_test": 1 if _as_bool_flag(record.get("is_test")) else 0,
            "utm_source": record.get("utm_source", ""),
            "utm_medium": record.get("utm_medium", ""),
            "utm_campaign": record.get("utm_campaign", ""),
            "referral_source": record.get("referral_source", ""),
        }
        writer.writerow({key: neutralize_csv_cell(value) for key, value in row.items()})
    return buffer.getvalue()


def count_leads(db_path=None, include_test=False):
    include_test_flag = 1 if _as_bool_flag(include_test) else 0
    with _DB_LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM leads WHERE (? = 1 OR is_test = 0)",
                (include_test_flag,),
            ).fetchone()
            return int(row["n"] if row else 0)
        finally:
            conn.close()
