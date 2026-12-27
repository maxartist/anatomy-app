"""Zero-PII study funnel analytics for the A&P study app.

Events are stored in a dedicated SQLite database next to anatomy_leads.db.
This module never stores emails, usernames, IP addresses, user-agents, or
free-text. Only an allowlisted event name, a short sanitized context label,
and a UTC timestamp are persisted.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

ALLOWED_EVENTS = (
    "quiz_started",
    "quiz_completed",
    "review_session_completed",
    "collegeconnect_cta_clicked",
)
CLIENT_EVENTS = ("collegeconnect_cta_clicked",)
# Exact CTA IDs rendered by templates and accepted from POST /api/funnel-event.
ALLOWED_CLIENT_CONTEXTS = frozenset(
    {
        "cta_footer",
        "cta_quiz_results",
        "cta_exam_results",
        "cta_progress",
    }
)
ALLOWED_SERVER_CONTEXTS = frozenset(
    {
        "cta_footer",
        "cta_quiz_results",
        "cta_exam_results",
        "cta_progress",
        "exam",
        "review",
        "custom",
        "quiz",
        "app",
        "set1",
        "set2",
        "set3",
        "final_exam",
    }
    | {f"ch{n:02d}" for n in range(1, 29)}
)
CONTEXT_RE = re.compile(r"^[a-z0-9_]{1,32}$")
MAX_CONTEXT_LEN = 32

_DB_LOCK = threading.Lock()
_SCHEMA_READY = set()
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS funnel_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_name TEXT NOT NULL,
    chapter_or_context TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""
_PII_KEYS = {
    "email",
    "username",
    "user",
    "user_name",
    "ip",
    "ip_address",
    "user_agent",
    "user-agent",
    "ua",
    "name",
    "display_name",
    "lead_email",
    "text",
    "message",
    "comment",
    "free_text",
}


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_data_dir():
    """Resolve the same persistent data directory the rest of the app uses."""
    for key in ("FUNNEL_DATA_DIR", "APP_DATA_DIR", "PERSIST_DIR"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    if os.path.isdir("/app/data"):
        return "/app/data"
    if os.path.isdir("/data"):
        return "/data"
    return os.path.dirname(os.path.abspath(__file__))


def get_funnel_db_path():
    override = (os.environ.get("FUNNEL_DB_PATH") or "").strip()
    if override:
        return override
    return os.path.join(default_data_dir(), "funnel_events.db")


def sanitize_context(value, default="app"):
    """Return a short label such as ch01, exam, or cta_footer.

    This only normalizes characters. Callers that persist events must still
    check the result against ALLOWED_SERVER_CONTEXTS / ALLOWED_CLIENT_CONTEXTS.
    """
    text = str(value or "").strip().lower()
    text = text.replace("-", "_")
    text = re.sub(r"[^a-z0-9_]", "", text)
    if not text:
        text = default
    text = text[:MAX_CONTEXT_LEN]
    if not CONTEXT_RE.fullmatch(text):
        return default
    return text


def normalize_client_context(value):
    """Return an allowlisted client CTA context, or empty if it is not allowed."""
    text = str(value or "").strip().lower().replace("-", "_")
    if text in ALLOWED_CLIENT_CONTEXTS:
        return text
    return ""


def is_allowed_server_context(value):
    text = str(value or "").strip().lower()
    return text in ALLOWED_SERVER_CONTEXTS


def is_allowed_event(event_name):
    return str(event_name or "").strip() in ALLOWED_EVENTS


def payload_contains_pii(payload):
    """True when a client payload includes disallowed identity or free-text keys."""
    if not isinstance(payload, dict):
        return True
    for key in payload:
        lowered = str(key or "").strip().lower().replace(" ", "_")
        if lowered in _PII_KEYS:
            return True
    return False


def _connect(db_path=None):
    path = db_path or get_funnel_db_path()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema(db_path=None):
    path = db_path or get_funnel_db_path()
    with _DB_LOCK:
        if path in _SCHEMA_READY and os.path.exists(path):
            return path
        conn = _connect(path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(_SCHEMA_SQL)
            conn.commit()
        finally:
            conn.close()
        _SCHEMA_READY.add(path)
    return path


def record_event(event_name, chapter_or_context="app", db_path=None, created_at=None):
    """Insert one allowlisted anonymous event. Returns True on success."""
    name = str(event_name or "").strip()
    if name not in ALLOWED_EVENTS:
        return False
    context = str(chapter_or_context or "").strip().lower()
    if context not in ALLOWED_SERVER_CONTEXTS:
        return False
    stamp = created_at or utc_now_iso()
    path = ensure_schema(db_path)
    with _DB_LOCK:
        conn = _connect(path)
        try:
            conn.execute(
                "INSERT INTO funnel_events (event_name, chapter_or_context, created_at) "
                "VALUES (?, ?, ?)",
                (name, context, stamp),
            )
            conn.commit()
        finally:
            conn.close()
    return True


def record_event_safely(event_name, chapter_or_context="app"):
    """Never raise into the request path."""
    try:
        return record_event(event_name, chapter_or_context)
    except Exception:
        return False


def _count_since(conn, since_iso=None):
    counts = {name: 0 for name in ALLOWED_EVENTS}
    if since_iso:
        rows = conn.execute(
            "SELECT event_name, COUNT(*) AS n FROM funnel_events "
            "WHERE created_at >= ? GROUP BY event_name",
            (since_iso,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT event_name, COUNT(*) AS n FROM funnel_events GROUP BY event_name"
        ).fetchall()
    for row in rows:
        name = row["event_name"]
        if name in counts:
            counts[name] = int(row["n"] or 0)
    return counts


def summarize_events(db_path=None, now=None):
    """Return aggregated counts by event_name for 7 days, 30 days, and all time."""
    path = ensure_schema(db_path)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    since_7 = (now - timedelta(days=7)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    since_30 = (now - timedelta(days=30)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    conn = _connect(path)
    try:
        summary = {
            "last_7_days": _count_since(conn, since_7),
            "last_30_days": _count_since(conn, since_30),
            "all_time": _count_since(conn, None),
        }
    finally:
        conn.close()
    return summary


def list_event_columns(db_path=None):
    """Return stored column names so tests can assert the schema stays PII-free."""
    path = ensure_schema(db_path)
    conn = _connect(path)
    try:
        rows = conn.execute("PRAGMA table_info(funnel_events)").fetchall()
    finally:
        conn.close()
    return [row["name"] for row in rows]


def list_events(db_path=None):
    path = ensure_schema(db_path)
    conn = _connect(path)
    try:
        rows = conn.execute(
            "SELECT id, event_name, chapter_or_context, created_at "
            "FROM funnel_events ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]
