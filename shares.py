"""Zero-PII share cards for A&P quiz, exam, and chapter mastery results.

Share records store only a random token plus a sanitized study summary.
They never persist emails, usernames, or other student identifiers.
"""

from __future__ import annotations

import os
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

ALLOWED_KINDS = ("exam", "quiz", "chapter", "progress")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .,:;/'&()+%-]{0,79}$")
MAX_LABEL_LEN = 80
MAX_SCORE = 10000
SHARE_TTL_DAYS = 90
SHARE_RECORD_CAP = 2000
PUBLIC_BASE_HOST = "ap.collegeconnect.biz"

_DB_LOCK = threading.Lock()
_SCHEMA_READY = set()
_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS share_cards (
    token TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    score INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    pct INTEGER NOT NULL DEFAULT 0,
    mastered INTEGER NOT NULL DEFAULT 0,
    questions INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
)
"""
_PII_MARKERS = ("@", "<", ">", "javascript:", "http://", "https://")


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def utc_now_iso(now=None):
    stamp = now or utc_now()
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_data_dir():
    for key in ("SHARE_DATA_DIR", "APP_DATA_DIR", "PERSIST_DIR"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    if os.path.isdir("/app/data"):
        return "/app/data"
    if os.path.isdir("/data"):
        return "/data"
    return os.path.dirname(os.path.abspath(__file__))


def get_share_db_path():
    override = (os.environ.get("SHARE_DB_PATH") or "").strip()
    if override:
        return override
    return os.path.join(default_data_dir(), "share_cards.db")


def _as_bounded_int(value, default=0, minimum=0, maximum=MAX_SCORE):
    if isinstance(value, bool):
        return int(default)
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)
    if number < minimum:
        return int(minimum)
    if number > maximum:
        return int(maximum)
    return number


def sanitize_label(value, default="A&P study result"):
    text = " ".join(str(value or "").split())
    text = text.replace("&amp;", "&")
    if not text:
        return default
    lowered = text.lower()
    if any(marker in lowered for marker in _PII_MARKERS):
        return default
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return default
    text = text[:MAX_LABEL_LEN]
    if not LABEL_RE.fullmatch(text):
        cleaned = re.sub(r"[^A-Za-z0-9 .,:;/'&()+%-]", "", text).strip()
        cleaned = cleaned[:MAX_LABEL_LEN]
        if cleaned and LABEL_RE.fullmatch(cleaned):
            return cleaned
        return default
    return text


def is_valid_token(token):
    return bool(TOKEN_RE.fullmatch(str(token or "")))


def new_token():
    return secrets.token_urlsafe(18)


def build_share_payload(
    kind,
    label,
    *,
    score=0,
    total=0,
    pct=None,
    mastered=0,
    questions=0,
):
    resolved_kind = str(kind or "").strip().lower()
    if resolved_kind not in ALLOWED_KINDS:
        raise ValueError("invalid share kind")
    safe_total = _as_bounded_int(total, 0, 0, MAX_SCORE)
    safe_score = _as_bounded_int(score, 0, 0, safe_total if safe_total else MAX_SCORE)
    if pct is None:
        safe_pct = int(round((safe_score / safe_total) * 100)) if safe_total else 0
    else:
        safe_pct = _as_bounded_int(pct, 0, 0, 100)
    return {
        "kind": resolved_kind,
        "label": sanitize_label(label),
        "score": safe_score,
        "total": safe_total,
        "pct": safe_pct,
        "mastered": _as_bounded_int(mastered, 0, 0, MAX_SCORE),
        "questions": _as_bounded_int(questions, 0, 0, MAX_SCORE),
    }


def public_share_view(record):
    """Return the only fields that may appear on a public share page."""
    if not isinstance(record, dict):
        return None
    payload = build_share_payload(
        record.get("kind"),
        record.get("label"),
        score=record.get("score"),
        total=record.get("total"),
        pct=record.get("pct"),
        mastered=record.get("mastered"),
        questions=record.get("questions"),
    )
    payload["token"] = record.get("token") if is_valid_token(record.get("token")) else ""
    return payload


def share_referral_query(token):
    safe_token = token if is_valid_token(token) else ""
    params = {
        "utm_source": "share",
        "utm_medium": "referral",
        "utm_campaign": "study_group",
    }
    if safe_token:
        params["ref"] = safe_token
    return params


def _connect(db_path=None):
    path = db_path or get_share_db_path()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def ensure_schema(db_path=None):
    path = db_path or get_share_db_path()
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


def _row_to_record(row):
    if row is None:
        return None
    return {
        "token": row["token"],
        "kind": row["kind"],
        "label": row["label"],
        "score": int(row["score"] or 0),
        "total": int(row["total"] or 0),
        "pct": int(row["pct"] or 0),
        "mastered": int(row["mastered"] or 0),
        "questions": int(row["questions"] or 0),
        "created_at": row["created_at"] or "",
        "expires_at": row["expires_at"] or "",
    }


def prune_shares(db_path=None, now=None, cap=SHARE_RECORD_CAP):
    path = ensure_schema(db_path)
    stamp = utc_now_iso(now)
    limit = max(1, int(cap or SHARE_RECORD_CAP))
    with _DB_LOCK:
        conn = _connect(path)
        try:
            conn.execute("DELETE FROM share_cards WHERE expires_at <= ?", (stamp,))
            count = conn.execute("SELECT COUNT(*) AS n FROM share_cards").fetchone()["n"]
            extra = int(count or 0) - limit
            if extra > 0:
                conn.execute(
                    "DELETE FROM share_cards WHERE token IN ("
                    "SELECT token FROM share_cards ORDER BY created_at ASC, token ASC LIMIT ?"
                    ")",
                    (extra,),
                )
            conn.commit()
        finally:
            conn.close()


def create_share(payload, db_path=None, now=None, ttl_days=SHARE_TTL_DAYS):
    clean = build_share_payload(
        payload.get("kind"),
        payload.get("label"),
        score=payload.get("score"),
        total=payload.get("total"),
        pct=payload.get("pct"),
        mastered=payload.get("mastered"),
        questions=payload.get("questions"),
    )
    created = now or utc_now()
    expires = created + timedelta(days=max(1, int(ttl_days or SHARE_TTL_DAYS)))
    path = ensure_schema(db_path)
    prune_shares(path, now=created)
    token = new_token()
    record = {
        "token": token,
        **clean,
        "created_at": utc_now_iso(created),
        "expires_at": utc_now_iso(expires),
    }
    with _DB_LOCK:
        conn = _connect(path)
        try:
            conn.execute(
                "INSERT INTO share_cards ("
                "token, kind, label, score, total, pct, mastered, questions, created_at, expires_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record["token"],
                    record["kind"],
                    record["label"],
                    record["score"],
                    record["total"],
                    record["pct"],
                    record["mastered"],
                    record["questions"],
                    record["created_at"],
                    record["expires_at"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
    return record


def get_share(token, db_path=None, now=None):
    if not is_valid_token(token):
        return None
    path = ensure_schema(db_path)
    stamp = utc_now_iso(now)
    conn = _connect(path)
    try:
        row = conn.execute(
            "SELECT token, kind, label, score, total, pct, mastered, questions, created_at, expires_at "
            "FROM share_cards WHERE token = ?",
            (token,),
        ).fetchone()
    finally:
        conn.close()
    record = _row_to_record(row)
    if not record:
        return None
    if record["expires_at"] and record["expires_at"] <= stamp:
        return None
    return record


def list_share_columns(db_path=None):
    path = ensure_schema(db_path)
    conn = _connect(path)
    try:
        rows = conn.execute("PRAGMA table_info(share_cards)").fetchall()
    finally:
        conn.close()
    return [row["name"] for row in rows]


def count_shares(db_path=None):
    path = ensure_schema(db_path)
    conn = _connect(path)
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM share_cards").fetchone()
    finally:
        conn.close()
    return int(row["n"] if row else 0)
