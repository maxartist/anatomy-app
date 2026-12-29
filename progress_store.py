"""SQLite-backed user progress store for the A&P app.

Replaces progress.json as the live read/write path. The JSON file is never
deleted or rewritten; it remains a fallback backup and the one-time import
source when the database is empty.

WAL mode, a busy timeout, parameterized queries, and BEGIN IMMEDIATE
transactions keep overlapping threads from corrupting the file. Production
currently runs a single `python web_app.py` process; this module does not
claim multi-worker gunicorn safety.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone

logger = logging.getLogger("progress_store")

BUSY_TIMEOUT_MS = 30000
SCHEMA_VERSION = "1"
MIGRATION_META_KEY = "json_migration"
MIGRATION_DONE = "done"
SQLITE_INT_MIN = -(2 ** 63)
SQLITE_INT_MAX = (2 ** 63) - 1
RESERVED_USER_KEYS = frozenset({"__containers__", "__user_keys__"})

PROGRESS_BUCKET_KEYS = ("sets", "chapters", "final_exam", "algebra")

USER_TEXT_FIELDS = (
    "display_name",
    "current_rank",
    "sm2_reviewed_date",
    "daily_last_date",
    "email",
    "sso_user_key",
)
USER_INT_FIELDS = (
    "sm2_reviewed_today",
    "daily_streak",
)
USER_BOOL_FIELDS = (
    "belt_earned",
    "blocked",
    "algebra_access",
    "ap_access",
)
USER_JSON_FIELDS = (
    "ranks_earned",
    "seen_quotes",
    "study_dates",
    "assignments",
    "clinical3d_stars",
    "quiz3d_stars",
    "quiz2d_stars",
    "quiz3d_region_stars",
    "chapter_badges",
    "milestone_badges",
    "chapter_videos",
    "video_stars",
    "video_star_milestones",
    "book_notes",
    "email_history",
)
USER_KNOWN_FIELDS = frozenset(
    USER_TEXT_FIELDS + USER_INT_FIELDS + USER_BOOL_FIELDS + USER_JSON_FIELDS + PROGRESS_BUCKET_KEYS
)

QUESTION_INT_FIELDS = (
    "times_seen",
    "times_correct",
    "correct_count",
    "interval",
    "repetitions",
)
QUESTION_REAL_FIELDS = ("ease_factor",)
QUESTION_BOOL_FIELDS = ("mastered",)
QUESTION_TEXT_FIELDS = ("next_review_date", "last_reviewed_at")
QUESTION_KNOWN_FIELDS = frozenset(
    QUESTION_INT_FIELDS + QUESTION_REAL_FIELDS + QUESTION_BOOL_FIELDS + QUESTION_TEXT_FIELDS
)

BUCKET_JSON_FIELDS = ("badges_earned", "session_history")
BUCKET_BOOL_FIELDS = ("trophy_earned",)
BUCKET_INT_FIELDS = ("streak",)
BUCKET_TEXT_FIELDS = ("last_session_date",)
BUCKET_KNOWN_FIELDS = frozenset(
    ("questions",)
    + BUCKET_JSON_FIELDS
    + BUCKET_BOOL_FIELDS
    + BUCKET_INT_FIELDS
    + BUCKET_TEXT_FIELDS
)

ALGEBRA_TEXT_FIELDS = ("current_rank", "daily_last_date")
ALGEBRA_INT_FIELDS = ("daily_streak", "total_correct", "total_answered")
ALGEBRA_BOOL_FIELDS = ("belt_earned",)
ALGEBRA_JSON_FIELDS = ("ranks_earned", "chapter_badges", "seen_quotes")
ALGEBRA_KNOWN_FIELDS = frozenset(
    ("chapters",) + ALGEBRA_TEXT_FIELDS + ALGEBRA_INT_FIELDS + ALGEBRA_BOOL_FIELDS + ALGEBRA_JSON_FIELDS
)

FINAL_EXAM_BOOL_FIELDS = ("unlocked", "completed")
FINAL_EXAM_JSON_FIELDS = ("question_ids",)
FINAL_EXAM_KNOWN_FIELDS = frozenset(("questions",) + FINAL_EXAM_BOOL_FIELDS + FINAL_EXAM_JSON_FIELDS)

_LOCK = threading.RLock()
_TLS = threading.local()
_SCHEMA_READY = set()
_IMPORT_SETTLED = set()
_CORRUPT_LOGGED = set()

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS progress_root (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_key TEXT PRIMARY KEY,
    display_name TEXT,
    current_rank TEXT,
    ranks_earned TEXT,
    belt_earned INTEGER,
    seen_quotes TEXT,
    study_dates TEXT,
    sm2_reviewed_today INTEGER,
    sm2_reviewed_date TEXT,
    daily_streak INTEGER,
    daily_last_date TEXT,
    blocked INTEGER,
    email TEXT,
    algebra_access INTEGER,
    ap_access INTEGER,
    sso_user_key TEXT,
    assignments TEXT,
    clinical3d_stars TEXT,
    quiz3d_stars TEXT,
    quiz2d_stars TEXT,
    quiz3d_region_stars TEXT,
    chapter_badges TEXT,
    milestone_badges TEXT,
    chapter_videos TEXT,
    video_stars TEXT,
    video_star_milestones TEXT,
    book_notes TEXT,
    email_history TEXT,
    profile_keys TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS buckets (
    user_key TEXT NOT NULL,
    bucket_kind TEXT NOT NULL,
    bucket_id TEXT NOT NULL,
    badges_earned TEXT,
    trophy_earned INTEGER,
    streak INTEGER,
    last_session_date TEXT,
    session_history TEXT,
    field_keys TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (user_key, bucket_kind, bucket_id),
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS question_states (
    user_key TEXT NOT NULL,
    bucket_kind TEXT NOT NULL,
    bucket_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    times_seen INTEGER,
    times_correct INTEGER,
    correct_count INTEGER,
    mastered INTEGER,
    ease_factor REAL,
    interval INTEGER,
    repetitions INTEGER,
    next_review_date TEXT,
    last_reviewed_at TEXT,
    field_keys TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (user_key, bucket_kind, bucket_id, question_id),
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS final_exam_meta (
    user_key TEXT PRIMARY KEY,
    unlocked INTEGER,
    completed INTEGER,
    question_ids TEXT,
    field_keys TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS algebra_profiles (
    user_key TEXT PRIMARY KEY,
    current_rank TEXT,
    ranks_earned TEXT,
    belt_earned INTEGER,
    chapter_badges TEXT,
    daily_streak INTEGER,
    daily_last_date TEXT,
    total_correct INTEGER,
    total_answered INTEGER,
    seen_quotes TEXT,
    field_keys TEXT NOT NULL DEFAULT '[]',
    extra_json TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY (user_key) REFERENCES users(user_key) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_question_states_user
    ON question_states (user_key);
CREATE INDEX IF NOT EXISTS idx_question_states_review
    ON question_states (next_review_date);
CREATE INDEX IF NOT EXISTS idx_buckets_user
    ON buckets (user_key);
"""


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_data_dir():
    for key in ("APP_DATA_DIR", "PERSIST_DIR"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    if os.path.isdir("/app/data"):
        return "/app/data"
    if os.path.isdir("/data"):
        return "/data"
    return os.path.dirname(os.path.abspath(__file__))


def default_json_path():
    return os.path.join(default_data_dir(), "progress.json")


def default_db_path():
    override = (os.environ.get("PROGRESS_DB_PATH") or "").strip()
    if override:
        return override
    return os.path.join(default_data_dir(), "progress.db")


def reset_thread_state():
    _TLS.snapshot = None
    _TLS.loaded = False
    _TLS.root = None
    _TLS.db_path = None


def _json_dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _json_load(text, default=None):
    if text is None or text == "":
        return default
    return json.loads(text)


def _is_plain_int(value):
    return type(value) is int and SQLITE_INT_MIN <= value <= SQLITE_INT_MAX


def _is_plain_float(value):
    return type(value) is float


def _is_plain_str(value):
    return type(value) is str


def _is_plain_bool(value):
    return type(value) is bool


def _as_bool_int(value):
    if value is None:
        return None
    if not _is_plain_bool(value):
        return None
    return 1 if value else 0


def _from_bool_int(value):
    if value is None:
        return None
    return bool(value)


def _store_typed(extra, field, value, predicate):
    """Return a SQLite-safe column value, or None after parking mismatches in extra."""
    if value is None:
        return None
    if predicate(value):
        return value
    extra[field] = value
    return None


def _restrict_permissions(path):
    if not path:
        return
    for candidate in (path, path + "-wal", path + "-shm"):
        try:
            if os.path.exists(candidate):
                os.chmod(candidate, 0o600)
        except OSError:
            pass


def _ensure_db_file(db_path):
    directory = os.path.dirname(db_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    if os.path.exists(db_path):
        return
    old_umask = os.umask(0o077)
    try:
        try:
            fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except FileExistsError:
            pass
    finally:
        os.umask(old_umask)
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass


def connect(db_path):
    _ensure_db_file(db_path)
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_MS / 1000.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    _restrict_permissions(db_path)
    return conn


def connect_readonly(db_path):
    """Open an existing database read-only. Does not create files or change journal mode."""
    uri = os.path.abspath(db_path)
    conn = sqlite3.connect(f"file:{uri}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_MS / 1000.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA query_only=ON")
    return conn


def connect_memory():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def ensure_schema(db_path):
    with _LOCK:
        if db_path in _SCHEMA_READY and os.path.exists(db_path) and os.path.getsize(db_path) > 0:
            return db_path
        conn = connect(db_path)
        try:
            conn.executescript(_SCHEMA_SQL)
            conn.execute(
                "INSERT OR IGNORE INTO schema_meta (key, value) VALUES (?, ?)",
                ("schema_version", SCHEMA_VERSION),
            )
            conn.commit()
        finally:
            conn.close()
        _restrict_permissions(db_path)
        _SCHEMA_READY.add(db_path)
    return db_path


def _meta_get(conn, key):
    row = conn.execute(
        "SELECT value FROM schema_meta WHERE key = ?",
        (key,),
    ).fetchone()
    return None if row is None else row["value"]


def _meta_set(conn, key, value):
    conn.execute(
        "INSERT INTO schema_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def _user_count(conn):
    row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
    return int(row["n"] if row is not None else 0)


def migration_done(conn):
    return _meta_get(conn, MIGRATION_META_KEY) == MIGRATION_DONE


def db_needs_import(db_path):
    if not os.path.exists(db_path):
        return True
    conn = connect(db_path)
    try:
        ensure_schema_on_conn(conn)
        if migration_done(conn):
            return False
        return _user_count(conn) == 0
    finally:
        conn.close()


def ensure_schema_on_conn(conn):
    conn.executescript(_SCHEMA_SQL)
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta (key, value) VALUES (?, ?)",
        ("schema_version", SCHEMA_VERSION),
    )


def _log_corrupt_once(json_path, reason):
    key = (os.path.abspath(json_path) if json_path else "", reason)
    if key in _CORRUPT_LOGGED:
        return
    _CORRUPT_LOGGED.add(key)
    logger.error("progress migration failed: %s", reason)


def read_json_file(json_path):
    """Read progress.json without modifying it. Returns (data, error)."""
    if not json_path or not os.path.exists(json_path):
        return None, "missing"
    try:
        with open(json_path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except Exception as exc:
        return None, f"corrupt ({exc.__class__.__name__})"
    if not isinstance(data, dict):
        return None, "not an object"
    users = data.get("users")
    if users is None:
        data = dict(data)
        data["users"] = {}
    elif not isinstance(users, dict):
        return None, "users is not an object"
    return data, None


def count_payload(data):
    users = data.get("users") if isinstance(data, dict) else {}
    if not isinstance(users, dict):
        users = {}
    user_count = 0
    bucket_count = 0
    question_count = 0
    attempts = 0
    mastered = 0
    for user in users.values():
        if not isinstance(user, dict):
            continue
        user_count += 1
        for kind, bucket_id, bucket in _iter_buckets(user):
            bucket_count += 1
            questions = bucket.get("questions") if isinstance(bucket, dict) else None
            if not isinstance(questions, dict):
                continue
            for state in questions.values():
                if not isinstance(state, dict):
                    continue
                question_count += 1
                try:
                    attempts += int(state.get("times_seen") or 0)
                except (TypeError, ValueError):
                    pass
                if state.get("mastered"):
                    mastered += 1
        final_exam = user.get("final_exam")
        if isinstance(final_exam, dict):
            questions = final_exam.get("questions")
            if isinstance(questions, dict):
                # final_exam questions are counted in _iter_buckets
                pass
    return {
        "users": user_count,
        "buckets": bucket_count,
        "question_states": question_count,
        "attempts": attempts,
        "mastered": mastered,
        "root_keys": len([key for key in data.keys() if key != "users"]) if isinstance(data, dict) else 0,
    }


def _iter_buckets(user):
    sets = user.get("sets")
    if isinstance(sets, dict):
        for set_id, bucket in sets.items():
            if isinstance(bucket, dict):
                yield "set", str(set_id), bucket
    chapters = user.get("chapters")
    if isinstance(chapters, dict):
        for chapter_id, bucket in chapters.items():
            if isinstance(bucket, dict):
                yield "chapter", str(chapter_id), bucket
    final_exam = user.get("final_exam")
    if isinstance(final_exam, dict):
        yield "final_exam", "", final_exam
    algebra = user.get("algebra")
    if isinstance(algebra, dict):
        chapters = algebra.get("chapters")
        if isinstance(chapters, dict):
            for chapter_id, bucket in chapters.items():
                if isinstance(bucket, dict):
                    yield "algebra_chapter", str(chapter_id), bucket


def _split_known(mapping, known_fields):
    extra = {}
    if not isinstance(mapping, dict):
        return extra
    for key, value in mapping.items():
        if key not in known_fields:
            extra[str(key)] = value
    return extra


def _insert_user(conn, user_key, user):
    profile_keys = [
        key for key in user.keys()
        if key not in PROGRESS_BUCKET_KEYS and key not in RESERVED_USER_KEYS
    ]
    extra = _split_known({key: user[key] for key in profile_keys}, USER_KNOWN_FIELDS)
    for name in PROGRESS_BUCKET_KEYS:
        if name in user and not isinstance(user[name], dict):
            extra[name] = user[name]
    values = {
        "user_key": user_key,
        "profile_keys": _json_dump(profile_keys),
        "extra_json": _json_dump(extra),
    }
    for field in USER_TEXT_FIELDS:
        if field not in user:
            values[field] = None
        else:
            values[field] = _store_typed(extra, field, user[field], _is_plain_str)
    for field in USER_INT_FIELDS:
        if field not in user:
            values[field] = None
        else:
            values[field] = _store_typed(extra, field, user[field], _is_plain_int)
    for field in USER_BOOL_FIELDS:
        if field not in user or user[field] is None:
            values[field] = None
            if field in user and user[field] is None:
                pass
        elif _is_plain_bool(user[field]):
            values[field] = 1 if user[field] else 0
        else:
            extra[field] = user[field]
            values[field] = None
    for field in USER_JSON_FIELDS:
        values[field] = _json_dump(user[field]) if field in user else None
    values["extra_json"] = _json_dump(extra)
    conn.execute(
        """
        INSERT INTO users (
            user_key, display_name, current_rank, ranks_earned, belt_earned, seen_quotes,
            study_dates, sm2_reviewed_today, sm2_reviewed_date, daily_streak, daily_last_date,
            blocked, email, algebra_access, ap_access, sso_user_key, assignments,
            clinical3d_stars, quiz3d_stars, quiz2d_stars, quiz3d_region_stars, chapter_badges,
            milestone_badges, chapter_videos, video_stars, video_star_milestones, book_notes,
            email_history, profile_keys, extra_json
        ) VALUES (
            :user_key, :display_name, :current_rank, :ranks_earned, :belt_earned, :seen_quotes,
            :study_dates, :sm2_reviewed_today, :sm2_reviewed_date, :daily_streak, :daily_last_date,
            :blocked, :email, :algebra_access, :ap_access, :sso_user_key, :assignments,
            :clinical3d_stars, :quiz3d_stars, :quiz2d_stars, :quiz3d_region_stars, :chapter_badges,
            :milestone_badges, :chapter_videos, :video_stars, :video_star_milestones, :book_notes,
            :email_history, :profile_keys, :extra_json
        )
        ON CONFLICT(user_key) DO UPDATE SET
            display_name = excluded.display_name,
            current_rank = excluded.current_rank,
            ranks_earned = excluded.ranks_earned,
            belt_earned = excluded.belt_earned,
            seen_quotes = excluded.seen_quotes,
            study_dates = excluded.study_dates,
            sm2_reviewed_today = excluded.sm2_reviewed_today,
            sm2_reviewed_date = excluded.sm2_reviewed_date,
            daily_streak = excluded.daily_streak,
            daily_last_date = excluded.daily_last_date,
            blocked = excluded.blocked,
            email = excluded.email,
            algebra_access = excluded.algebra_access,
            ap_access = excluded.ap_access,
            sso_user_key = excluded.sso_user_key,
            assignments = excluded.assignments,
            clinical3d_stars = excluded.clinical3d_stars,
            quiz3d_stars = excluded.quiz3d_stars,
            quiz2d_stars = excluded.quiz2d_stars,
            quiz3d_region_stars = excluded.quiz3d_region_stars,
            chapter_badges = excluded.chapter_badges,
            milestone_badges = excluded.milestone_badges,
            chapter_videos = excluded.chapter_videos,
            video_stars = excluded.video_stars,
            video_star_milestones = excluded.video_star_milestones,
            book_notes = excluded.book_notes,
            email_history = excluded.email_history,
            profile_keys = excluded.profile_keys,
            extra_json = excluded.extra_json
        """,
        values,
    )

    conn.execute("DELETE FROM buckets WHERE user_key = ?", (user_key,))
    conn.execute("DELETE FROM question_states WHERE user_key = ?", (user_key,))
    conn.execute("DELETE FROM final_exam_meta WHERE user_key = ?", (user_key,))
    conn.execute("DELETE FROM algebra_profiles WHERE user_key = ?", (user_key,))

    sets = user.get("sets")
    if isinstance(sets, dict):
        for set_id, bucket in sets.items():
            if isinstance(bucket, dict):
                _insert_bucket(conn, user_key, "set", str(set_id), bucket)
    chapters = user.get("chapters")
    if isinstance(chapters, dict):
        for chapter_id, bucket in chapters.items():
            if isinstance(bucket, dict):
                _insert_bucket(conn, user_key, "chapter", str(chapter_id), bucket)
    final_exam = user.get("final_exam")
    if isinstance(final_exam, dict):
        _insert_final_exam(conn, user_key, final_exam)
        questions = final_exam.get("questions")
        if isinstance(questions, dict):
            for qid, state in questions.items():
                if isinstance(state, dict):
                    _insert_question(conn, user_key, "final_exam", "", str(qid), state)
    algebra = user.get("algebra")
    if isinstance(algebra, dict):
        _insert_algebra(conn, user_key, algebra)
        algebra_chapters = algebra.get("chapters")
        if isinstance(algebra_chapters, dict):
            for chapter_id, bucket in algebra_chapters.items():
                if isinstance(bucket, dict):
                    _insert_bucket(conn, user_key, "algebra_chapter", str(chapter_id), bucket)


def _insert_bucket(conn, user_key, kind, bucket_id, bucket):
    field_keys = list(bucket.keys())
    extra = _split_known(bucket, BUCKET_KNOWN_FIELDS)
    if "questions" in bucket and not isinstance(bucket.get("questions"), dict):
        extra["questions"] = bucket.get("questions")
    values = {
        "user_key": user_key,
        "bucket_kind": kind,
        "bucket_id": bucket_id,
        "badges_earned": _json_dump(bucket["badges_earned"]) if "badges_earned" in bucket else None,
        "trophy_earned": None,
        "streak": None,
        "last_session_date": None,
        "session_history": _json_dump(bucket["session_history"]) if "session_history" in bucket else None,
        "field_keys": _json_dump(field_keys),
        "extra_json": _json_dump(extra),
    }
    if "trophy_earned" in bucket:
        if bucket["trophy_earned"] is None or _is_plain_bool(bucket["trophy_earned"]):
            values["trophy_earned"] = _as_bool_int(bucket["trophy_earned"])
        else:
            extra["trophy_earned"] = bucket["trophy_earned"]
    if "streak" in bucket:
        values["streak"] = _store_typed(extra, "streak", bucket["streak"], _is_plain_int)
    if "last_session_date" in bucket:
        values["last_session_date"] = _store_typed(
            extra, "last_session_date", bucket["last_session_date"], _is_plain_str
        )
    values["extra_json"] = _json_dump(extra)
    conn.execute(
        """
        INSERT INTO buckets (
            user_key, bucket_kind, bucket_id, badges_earned, trophy_earned, streak,
            last_session_date, session_history, field_keys, extra_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            values["user_key"],
            values["bucket_kind"],
            values["bucket_id"],
            values["badges_earned"],
            values["trophy_earned"],
            values["streak"],
            values["last_session_date"],
            values["session_history"],
            values["field_keys"],
            values["extra_json"],
        ),
    )
    questions = bucket.get("questions")
    if isinstance(questions, dict):
        for qid, state in questions.items():
            if isinstance(state, dict):
                _insert_question(conn, user_key, kind, bucket_id, str(qid), state)


def _insert_question(conn, user_key, kind, bucket_id, question_id, state):
    field_keys = list(state.keys())
    extra = _split_known(state, QUESTION_KNOWN_FIELDS)
    values = {
        "times_seen": None,
        "times_correct": None,
        "correct_count": None,
        "mastered": None,
        "ease_factor": None,
        "interval": None,
        "repetitions": None,
        "next_review_date": None,
        "last_reviewed_at": None,
    }
    if "mastered" in state:
        if state["mastered"] is None or _is_plain_bool(state["mastered"]):
            values["mastered"] = _as_bool_int(state["mastered"])
        else:
            extra["mastered"] = state["mastered"]
    for field in QUESTION_INT_FIELDS:
        if field in state:
            values[field] = _store_typed(extra, field, state[field], _is_plain_int)
    if "ease_factor" in state:
        values["ease_factor"] = _store_typed(extra, "ease_factor", state["ease_factor"], _is_plain_float)
    if "next_review_date" in state:
        values["next_review_date"] = _store_typed(
            extra, "next_review_date", state["next_review_date"], _is_plain_str
        )
    if "last_reviewed_at" in state:
        values["last_reviewed_at"] = _store_typed(
            extra, "last_reviewed_at", state["last_reviewed_at"], _is_plain_str
        )
    conn.execute(
        """
        INSERT INTO question_states (
            user_key, bucket_kind, bucket_id, question_id, times_seen, times_correct,
            correct_count, mastered, ease_factor, interval, repetitions,
            next_review_date, last_reviewed_at, field_keys, extra_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_key,
            kind,
            bucket_id,
            question_id,
            values["times_seen"],
            values["times_correct"],
            values["correct_count"],
            values["mastered"],
            values["ease_factor"],
            values["interval"],
            values["repetitions"],
            values["next_review_date"],
            values["last_reviewed_at"],
            _json_dump(field_keys),
            _json_dump(extra),
        ),
    )


def _insert_final_exam(conn, user_key, final_exam):
    field_keys = [key for key in final_exam.keys() if key != "questions"]
    extra = _split_known(
        {key: final_exam[key] for key in field_keys},
        FINAL_EXAM_KNOWN_FIELDS,
    )
    if "questions" in final_exam and not isinstance(final_exam.get("questions"), dict):
        extra["questions"] = final_exam.get("questions")
    unlocked = None
    completed = None
    if "unlocked" in final_exam:
        if final_exam["unlocked"] is None or _is_plain_bool(final_exam["unlocked"]):
            unlocked = _as_bool_int(final_exam["unlocked"])
        else:
            extra["unlocked"] = final_exam["unlocked"]
    if "completed" in final_exam:
        if final_exam["completed"] is None or _is_plain_bool(final_exam["completed"]):
            completed = _as_bool_int(final_exam["completed"])
        else:
            extra["completed"] = final_exam["completed"]
    conn.execute(
        """
        INSERT INTO final_exam_meta (
            user_key, unlocked, completed, question_ids, field_keys, extra_json
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            user_key,
            unlocked,
            completed,
            _json_dump(final_exam["question_ids"]) if "question_ids" in final_exam else None,
            _json_dump(list(final_exam.keys())),
            _json_dump(extra),
        ),
    )


def _insert_algebra(conn, user_key, algebra):
    field_keys = [key for key in algebra.keys() if key != "chapters"]
    extra = _split_known(
        {key: algebra[key] for key in algebra.keys() if key != "chapters"},
        ALGEBRA_KNOWN_FIELDS,
    )
    if "chapters" in algebra and not isinstance(algebra.get("chapters"), dict):
        extra["chapters"] = algebra.get("chapters")
    values = {
        "current_rank": None,
        "ranks_earned": _json_dump(algebra["ranks_earned"]) if "ranks_earned" in algebra else None,
        "belt_earned": None,
        "chapter_badges": _json_dump(algebra["chapter_badges"]) if "chapter_badges" in algebra else None,
        "daily_streak": None,
        "daily_last_date": None,
        "total_correct": None,
        "total_answered": None,
        "seen_quotes": _json_dump(algebra["seen_quotes"]) if "seen_quotes" in algebra else None,
    }
    if "current_rank" in algebra:
        values["current_rank"] = _store_typed(extra, "current_rank", algebra["current_rank"], _is_plain_str)
    if "daily_last_date" in algebra:
        values["daily_last_date"] = _store_typed(
            extra, "daily_last_date", algebra["daily_last_date"], _is_plain_str
        )
    if "belt_earned" in algebra:
        if algebra["belt_earned"] is None or _is_plain_bool(algebra["belt_earned"]):
            values["belt_earned"] = _as_bool_int(algebra["belt_earned"])
        else:
            extra["belt_earned"] = algebra["belt_earned"]
    for field in ("daily_streak", "total_correct", "total_answered"):
        if field in algebra:
            values[field] = _store_typed(extra, field, algebra[field], _is_plain_int)
    conn.execute(
        """
        INSERT INTO algebra_profiles (
            user_key, current_rank, ranks_earned, belt_earned, chapter_badges,
            daily_streak, daily_last_date, total_correct, total_answered, seen_quotes,
            field_keys, extra_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_key,
            values["current_rank"],
            values["ranks_earned"],
            values["belt_earned"],
            values["chapter_badges"],
            values["daily_streak"],
            values["daily_last_date"],
            values["total_correct"],
            values["total_answered"],
            values["seen_quotes"],
            _json_dump(list(algebra.keys())),
            _json_dump(extra),
        ),
    )


def _row_present(row, field, keys):
    return field in keys


def _reconstruct_question(row):
    keys = _json_load(row["field_keys"], [])
    extra = _json_load(row["extra_json"], {})
    state = {}
    for field in QUESTION_INT_FIELDS:
        if field in keys:
            state[field] = extra[field] if field in extra else row[field]
    for field in QUESTION_REAL_FIELDS:
        if field in keys:
            state[field] = extra[field] if field in extra else row[field]
    for field in QUESTION_BOOL_FIELDS:
        if field in keys:
            state[field] = extra[field] if field in extra else _from_bool_int(row[field])
    for field in QUESTION_TEXT_FIELDS:
        if field in keys:
            state[field] = extra[field] if field in extra else row[field]
    for key, value in extra.items():
        if key not in state:
            state[key] = value
    # Preserve original key order when possible.
    ordered = {}
    for key in keys:
        if key in state:
            ordered[key] = state[key]
        elif key in extra:
            ordered[key] = extra[key]
    for key, value in state.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def _reconstruct_bucket(row, questions):
    keys = _json_load(row["field_keys"], [])
    extra = _json_load(row["extra_json"], {})
    bucket = {}
    if "questions" in keys:
        bucket["questions"] = extra["questions"] if "questions" in extra else questions
    if "badges_earned" in keys:
        bucket["badges_earned"] = _json_load(row["badges_earned"], [])
    if "trophy_earned" in keys:
        bucket["trophy_earned"] = extra["trophy_earned"] if "trophy_earned" in extra else _from_bool_int(row["trophy_earned"])
    if "streak" in keys:
        bucket["streak"] = extra["streak"] if "streak" in extra else row["streak"]
    if "last_session_date" in keys:
        bucket["last_session_date"] = extra["last_session_date"] if "last_session_date" in extra else row["last_session_date"]
    if "session_history" in keys:
        bucket["session_history"] = _json_load(row["session_history"], [])
    for key, value in extra.items():
        if key not in bucket:
            bucket[key] = value
    ordered = {}
    for key in keys:
        if key in bucket:
            ordered[key] = bucket[key]
    for key, value in bucket.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def load_from_db(conn):
    data = {"users": {}}
    for row in conn.execute("SELECT key, value_json FROM progress_root"):
        data[row["key"]] = _json_load(row["value_json"])

    questions_by_bucket = {}
    for row in conn.execute(
        "SELECT * FROM question_states ORDER BY user_key, bucket_kind, bucket_id, question_id"
    ):
        key = (row["user_key"], row["bucket_kind"], row["bucket_id"])
        questions_by_bucket.setdefault(key, {})[row["question_id"]] = _reconstruct_question(row)

    buckets_by_user = {}
    for row in conn.execute(
        "SELECT * FROM buckets ORDER BY user_key, bucket_kind, bucket_id"
    ):
        questions = questions_by_bucket.get((row["user_key"], row["bucket_kind"], row["bucket_id"]), {})
        buckets_by_user.setdefault(row["user_key"], []).append((row, questions))

    final_exam_rows = {
        row["user_key"]: row
        for row in conn.execute("SELECT * FROM final_exam_meta")
    }
    algebra_rows = {
        row["user_key"]: row
        for row in conn.execute("SELECT * FROM algebra_profiles")
    }

    for row in conn.execute("SELECT * FROM users ORDER BY user_key"):
        user_key = row["user_key"]
        profile_keys = _json_load(row["profile_keys"], [])
        extra = _json_load(row["extra_json"], {})
        user = {}
        for field in USER_TEXT_FIELDS:
            if field in profile_keys:
                user[field] = extra[field] if field in extra else row[field]
        for field in USER_INT_FIELDS:
            if field in profile_keys:
                user[field] = extra[field] if field in extra else row[field]
        for field in USER_BOOL_FIELDS:
            if field in profile_keys:
                user[field] = extra[field] if field in extra else _from_bool_int(row[field])
        for field in USER_JSON_FIELDS:
            if field in profile_keys:
                user[field] = extra[field] if field in extra else _json_load(row[field])
        for key, value in extra.items():
            if key in RESERVED_USER_KEYS:
                continue
            if key not in user:
                user[key] = value

        sets = {}
        chapters = {}
        algebra_chapters = {}
        saw_sets = False
        saw_chapters = False
        for bucket_row, questions in buckets_by_user.get(user_key, []):
            reconstructed = _reconstruct_bucket(bucket_row, questions)
            if bucket_row["bucket_kind"] == "set":
                sets[bucket_row["bucket_id"]] = reconstructed
                saw_sets = True
            elif bucket_row["bucket_kind"] == "chapter":
                chapters[bucket_row["bucket_id"]] = reconstructed
                saw_chapters = True
            elif bucket_row["bucket_kind"] == "algebra_chapter":
                algebra_chapters[bucket_row["bucket_id"]] = reconstructed

        # Presence of sets/chapters/final_exam/algebra is tracked in extra or by rows.
        # Store those container keys on the user extra payload via profile? They are
        # excluded from profile_keys. Reconstruct from dedicated tables / a keys list
        # saved on users.extra under reserved keys if the container was present but empty.
        container_keys = extra.get("__containers__")
        if not isinstance(container_keys, list):
            container_keys = []
            if saw_sets:
                container_keys.append("sets")
            if saw_chapters:
                container_keys.append("chapters")
            if user_key in final_exam_rows:
                container_keys.append("final_exam")
            if user_key in algebra_rows:
                container_keys.append("algebra")

        if "sets" in extra:
            user["sets"] = extra["sets"]
        elif "sets" in container_keys or saw_sets:
            user["sets"] = sets
        if "chapters" in extra:
            user["chapters"] = extra["chapters"]
        elif "chapters" in container_keys or saw_chapters:
            user["chapters"] = chapters
        if "final_exam" in extra:
            user["final_exam"] = extra["final_exam"]
        elif user_key in final_exam_rows or "final_exam" in container_keys:
            user["final_exam"] = _reconstruct_final_exam(
                final_exam_rows.get(user_key),
                questions_by_bucket.get((user_key, "final_exam", ""), {}),
            )
        if "algebra" in extra:
            user["algebra"] = extra["algebra"]
        elif user_key in algebra_rows or "algebra" in container_keys:
            user["algebra"] = _reconstruct_algebra(
                algebra_rows.get(user_key),
                algebra_chapters,
            )

        # Restore original profile key order, then containers.
        ordered = {}
        stored_order = extra.get("__user_keys__")
        key_order = stored_order if isinstance(stored_order, list) else profile_keys
        for key in key_order:
            if key in user:
                ordered[key] = user[key]
        for key, value in user.items():
            if key not in ordered:
                ordered[key] = value
        data["users"][user_key] = ordered
    return data


def _reconstruct_final_exam(row, questions):
    if row is None:
        return {"questions": questions} if questions else {}
    keys = _json_load(row["field_keys"], [])
    extra = _json_load(row["extra_json"], {})
    final_exam = {}
    if "unlocked" in keys:
        final_exam["unlocked"] = extra["unlocked"] if "unlocked" in extra else _from_bool_int(row["unlocked"])
    if "completed" in keys:
        final_exam["completed"] = extra["completed"] if "completed" in extra else _from_bool_int(row["completed"])
    if "question_ids" in keys:
        final_exam["question_ids"] = _json_load(row["question_ids"], [])
    if "questions" in keys:
        final_exam["questions"] = extra["questions"] if "questions" in extra else questions
    for key, value in extra.items():
        if key not in final_exam:
            final_exam[key] = value
    ordered = {}
    for key in keys:
        if key in final_exam:
            ordered[key] = final_exam[key]
    for key, value in final_exam.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def _reconstruct_algebra(row, chapters):
    if row is None:
        return {"chapters": chapters} if chapters else {}
    keys = _json_load(row["field_keys"], [])
    extra = _json_load(row["extra_json"], {})
    algebra = {}
    if "current_rank" in keys:
        algebra["current_rank"] = extra["current_rank"] if "current_rank" in extra else row["current_rank"]
    if "ranks_earned" in keys:
        algebra["ranks_earned"] = _json_load(row["ranks_earned"], [])
    if "belt_earned" in keys:
        algebra["belt_earned"] = extra["belt_earned"] if "belt_earned" in extra else _from_bool_int(row["belt_earned"])
    if "chapter_badges" in keys:
        algebra["chapter_badges"] = _json_load(row["chapter_badges"], [])
    if "daily_streak" in keys:
        algebra["daily_streak"] = extra["daily_streak"] if "daily_streak" in extra else row["daily_streak"]
    if "daily_last_date" in keys:
        algebra["daily_last_date"] = extra["daily_last_date"] if "daily_last_date" in extra else row["daily_last_date"]
    if "total_correct" in keys:
        algebra["total_correct"] = extra["total_correct"] if "total_correct" in extra else row["total_correct"]
    if "total_answered" in keys:
        algebra["total_answered"] = extra["total_answered"] if "total_answered" in extra else row["total_answered"]
    if "seen_quotes" in keys:
        algebra["seen_quotes"] = _json_load(row["seen_quotes"], [])
    if "chapters" in keys:
        algebra["chapters"] = extra["chapters"] if "chapters" in extra else chapters
    for key, value in extra.items():
        if key not in algebra:
            algebra[key] = value
    ordered = {}
    for key in keys:
        if key in algebra:
            ordered[key] = algebra[key]
    for key, value in algebra.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


def _write_root(conn, data):
    conn.execute("DELETE FROM progress_root")
    if not isinstance(data, dict):
        return
    for key, value in data.items():
        if key == "users":
            continue
        conn.execute(
            "INSERT INTO progress_root (key, value_json) VALUES (?, ?)",
            (str(key), _json_dump(value)),
        )


def _replace_all(conn, data):
    users = data.get("users") if isinstance(data, dict) else {}
    if not isinstance(users, dict):
        users = {}
    existing = {
        row["user_key"]
        for row in conn.execute("SELECT user_key FROM users")
    }
    incoming = set()
    for user_key, user in users.items():
        if not isinstance(user, dict):
            continue
        key = str(user_key)
        incoming.add(key)
        payload = dict(user)
        extra_containers = [name for name in PROGRESS_BUCKET_KEYS if name in payload]
        # Stash container presence and original key order in extra via the user dict
        # copy used only for insert bookkeeping.
        payload_for_insert = dict(payload)
        _insert_user_with_meta(conn, key, payload_for_insert, extra_containers, list(payload.keys()))
    for user_key in existing - incoming:
        conn.execute("DELETE FROM users WHERE user_key = ?", (user_key,))
    _write_root(conn, data if isinstance(data, dict) else {"users": {}})


def _insert_user_with_meta(conn, user_key, user, containers, user_keys):
    # Attach reconstruct metadata into extra_json after the normal insert path by
    # temporarily injecting reserved keys that _insert_user will place in extra.
    working = dict(user)
    working["__containers__"] = list(containers)
    working["__user_keys__"] = list(user_keys)
    _insert_user(conn, user_key, working)
    # Reserved keys must not appear as real profile fields. Move them from the
    # reconstructed extra by rewriting extra_json after insert.
    row = conn.execute(
        "SELECT extra_json, profile_keys FROM users WHERE user_key = ?",
        (user_key,),
    ).fetchone()
    extra = _json_load(row["extra_json"], {})
    profile_keys = _json_load(row["profile_keys"], [])
    extra["__containers__"] = list(containers)
    extra["__user_keys__"] = list(user_keys)
    profile_keys = [key for key in profile_keys if key not in ("__containers__", "__user_keys__")]
    conn.execute(
        "UPDATE users SET extra_json = ?, profile_keys = ? WHERE user_key = ?",
        (_json_dump(extra), _json_dump(profile_keys), user_key),
    )


def payloads_equivalent(left, right):
    return _canonical(left) == _canonical(right)


def _canonical(value):
    return json.loads(json.dumps(value, sort_keys=True))


def format_report(counts, equivalent=None, action="import"):
    parts = [
        f"action={action}",
        f"users={counts.get('users', 0)}",
        f"buckets={counts.get('buckets', 0)}",
        f"question_states={counts.get('question_states', 0)}",
        f"attempts={counts.get('attempts', 0)}",
        f"mastered={counts.get('mastered', 0)}",
        f"root_keys={counts.get('root_keys', 0)}",
    ]
    if equivalent is not None:
        parts.append(f"equivalent={'yes' if equivalent else 'no'}")
    return "progress migration: " + " ".join(parts)


def _expected_payload(source):
    expected = dict(source)
    expected["users"] = {
        str(key): value
        for key, value in (source.get("users") or {}).items()
        if isinstance(value, dict)
    }
    return expected


def round_trip_in_memory(source):
    conn = connect_memory()
    try:
        ensure_schema_on_conn(conn)
        _replace_all(conn, source)
        return load_from_db(conn)
    finally:
        conn.close()


def _readonly_db_populated(db_path):
    if not db_path or not os.path.exists(db_path) or os.path.getsize(db_path) == 0:
        return False
    conn = None
    try:
        conn = connect_readonly(db_path)
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if "schema_meta" not in tables or "users" not in tables:
            return False
        return migration_done(conn) or _user_count(conn) > 0
    except sqlite3.Error:
        return False
    finally:
        if conn is not None:
            conn.close()


def migrate_from_json(json_path, db_path, dry_run=False):
    """Import progress.json into SQLite. Never modifies the JSON file.

    Idempotent: skips when the database already has users or a completed import.
    """
    report = {
        "ok": False,
        "dry_run": bool(dry_run),
        "skipped": False,
        "reason": "",
        "counts": {},
        "equivalent": None,
        "json_path": json_path,
        "db_path": db_path,
    }
    source, error = read_json_file(json_path)
    if error == "missing":
        report["reason"] = "progress.json not present"
        report["ok"] = True
        report["skipped"] = True
        logger.info("progress migration skipped: %s", report["reason"])
        return report
    if error:
        report["reason"] = f"progress.json {error}"
        _log_corrupt_once(json_path, report["reason"])
        return report

    counts = count_payload(source)
    report["counts"] = counts

    if dry_run:
        reconstructed = round_trip_in_memory(source)
        equivalent = payloads_equivalent(_expected_payload(source), reconstructed)
        db_counts = count_payload(reconstructed)
        would_skip = _readonly_db_populated(db_path)
        report["ok"] = bool(equivalent)
        report["skipped"] = would_skip
        report["equivalent"] = equivalent
        report["counts"] = db_counts
        report["reason"] = "dry-run; database already populated" if would_skip else "dry-run"
        logger.info("%s", format_report(db_counts, equivalent=equivalent, action="dry-run"))
        return report

    ensure_schema(db_path)
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if migration_done(conn) or _user_count(conn) > 0:
            conn.commit()
            report["ok"] = True
            report["skipped"] = True
            report["reason"] = "database already populated"
            logger.info("progress migration skipped: %s", report["reason"])
            return report
        _replace_all(conn, source)
        reconstructed = load_from_db(conn)
        equivalent = payloads_equivalent(_expected_payload(source), reconstructed)
        db_counts = count_payload(reconstructed)
        if not equivalent or db_counts["users"] != counts["users"] or db_counts["question_states"] != counts["question_states"]:
            conn.rollback()
            report["reason"] = "imported data did not match progress.json"
            report["equivalent"] = False
            report["counts"] = db_counts
            logger.error("%s", format_report(db_counts, equivalent=False, action="import-failed"))
            return report
        _meta_set(conn, MIGRATION_META_KEY, MIGRATION_DONE)
        _meta_set(conn, "json_migrated_at", utc_now_iso())
        _meta_set(conn, "json_source_users", str(counts["users"]))
        conn.commit()
        report["ok"] = True
        report["equivalent"] = True
        report["reason"] = "imported"
        report["counts"] = db_counts
        logger.info("%s", format_report(db_counts, equivalent=True, action="import"))
        _restrict_permissions(db_path)
        _IMPORT_SETTLED.add(db_path)
        return report
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.exception("progress migration failed")
        report["reason"] = "import exception"
        return report
    finally:
        conn.close()


def _mark_migration_done(db_path, reason):
    ensure_schema(db_path)
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not migration_done(conn):
            _meta_set(conn, MIGRATION_META_KEY, MIGRATION_DONE)
            _meta_set(conn, "json_migrated_at", utc_now_iso())
            _meta_set(conn, "json_migration_reason", reason)
        conn.commit()
    finally:
        conn.close()
    _IMPORT_SETTLED.add(db_path)


def ensure_ready(json_path, db_path):
    """Create schema and auto-import progress.json when the DB is empty."""
    ensure_schema(db_path)
    if db_path in _IMPORT_SETTLED:
        return db_path
    conn = connect(db_path)
    try:
        done = migration_done(conn)
        empty = _user_count(conn) == 0
    finally:
        conn.close()
    if done or not empty:
        _IMPORT_SETTLED.add(db_path)
        return db_path
    if json_path and os.path.exists(json_path):
        report = migrate_from_json(json_path, db_path, dry_run=False)
        if report.get("ok"):
            _IMPORT_SETTLED.add(db_path)
        return db_path
    _mark_migration_done(db_path, "no-json")
    return db_path


def load_progress(json_path, db_path, remember_snapshot=True):
    ensure_ready(json_path, db_path)
    conn = connect(db_path)
    try:
        data = load_from_db(conn)
    finally:
        conn.close()
    if not isinstance(data, dict):
        data = {"users": {}}
    users = data.get("users")
    if not isinstance(users, dict):
        data["users"] = {}
    if remember_snapshot:
        _TLS.snapshot = copy.deepcopy(data.get("users") or {})
        _TLS.loaded = True
        _TLS.root = copy.deepcopy({k: v for k, v in data.items() if k != "users"})
        _TLS.db_path = db_path
    return data


def read_snapshot(json_path, db_path):
    """Read-only snapshot for admin KPIs. Never writes progress.json."""
    try:
        return load_progress(json_path, db_path, remember_snapshot=False)
    except Exception:
        logger.exception("progress snapshot read failed")
        return {"users": {}}


def save_progress(progress, json_path, db_path):
    if not isinstance(progress, dict):
        progress = {"users": {}}
    users = progress.get("users")
    if not isinstance(users, dict):
        progress = dict(progress)
        progress["users"] = {}
        users = progress["users"]

    ensure_ready(json_path, db_path)
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        snapshot = getattr(_TLS, "snapshot", None) if getattr(_TLS, "loaded", False) else None
        if snapshot is None or getattr(_TLS, "db_path", None) != db_path:
            _replace_all(conn, progress)
        else:
            _merge_save(conn, progress, snapshot)
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()
        _restrict_permissions(db_path)

    _TLS.snapshot = copy.deepcopy(users)
    _TLS.loaded = True
    _TLS.root = copy.deepcopy({k: v for k, v in progress.items() if k != "users"})
    _TLS.db_path = db_path


def _merge_save(conn, progress, snapshot):
    incoming = progress.get("users") if isinstance(progress.get("users"), dict) else {}

    snapshot_keys = set(snapshot.keys())
    incoming_keys = {str(key) for key, user in incoming.items() if isinstance(user, dict)}

    for user_key in snapshot_keys - incoming_keys:
        conn.execute("DELETE FROM users WHERE user_key = ?", (user_key,))

    for user_key, user in incoming.items():
        if not isinstance(user, dict):
            continue
        key = str(user_key)
        previous = snapshot.get(key)
        if previous is not None and payloads_equivalent(previous, user):
            # Unchanged by this request: leave the current row alone, even if
            # another request deleted it after this snapshot was loaded.
            continue
        containers = [name for name in PROGRESS_BUCKET_KEYS if name in user]
        _insert_user_with_meta(conn, key, dict(user), containers, list(user.keys()))

    root = {k: v for k, v in progress.items() if k != "users"}
    previous_root = getattr(_TLS, "root", None)
    if previous_root is None or not payloads_equivalent(previous_root, root):
        _write_root(conn, progress)


def list_display_names(json_path, db_path):
    try:
        data = load_progress(json_path, db_path, remember_snapshot=False)
    except Exception:
        return []
    users = data.get("users") if isinstance(data, dict) else {}
    if not isinstance(users, dict):
        return []
    names = []
    for key, user in users.items():
        if isinstance(user, dict):
            names.append(user.get("display_name", key))
        else:
            names.append(key)
    return sorted(names)


def backup_db(src_path, dest_path):
    """Copy a live SQLite database with Connection.backup() into a 0600 file."""
    if not src_path or not os.path.exists(src_path):
        return False
    dest_dir = os.path.dirname(dest_path)
    if dest_dir:
        os.makedirs(dest_dir, exist_ok=True)
    if os.path.exists(dest_path):
        os.remove(dest_path)
    old_umask = os.umask(0o077)
    try:
        fd = os.open(dest_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    finally:
        os.umask(old_umask)
    src = sqlite3.connect(src_path, timeout=BUSY_TIMEOUT_MS / 1000.0)
    dst = sqlite3.connect(dest_path)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()
    os.chmod(dest_path, 0o600)
    return True


def export_to_json(db_path, out_path):
    """Write the current SQLite progress payload to a JSON file for rollback."""
    if not db_path or not os.path.exists(db_path):
        raise FileNotFoundError(db_path)
    conn = connect_readonly(db_path)
    try:
        data = load_from_db(conn)
    finally:
        conn.close()
    directory = os.path.dirname(out_path) or "."
    os.makedirs(directory, exist_ok=True)
    tmp_path = out_path + ".tmp"
    old_umask = os.umask(0o077)
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, out_path)
    finally:
        os.umask(old_umask)
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    os.chmod(out_path, 0o600)
    return count_payload(data)


def db_status(db_path):
    if not db_path or not os.path.exists(db_path):
        return {"exists": False, "ok": True, "users": 0, "detail": "progress.db not yet initialized"}
    conn = None
    try:
        conn = connect(db_path)
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        integrity_ok = bool(integrity) and str(integrity[0]).lower() == "ok"
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        required = {"users", "question_states", "buckets", "schema_meta"}
        missing = sorted(required - tables)
        users = _user_count(conn) if "users" in tables else 0
        mode = conn.execute("PRAGMA journal_mode").fetchone()
        journal = str(mode[0]).lower() if mode else ""
        ok = integrity_ok and not missing
        detail = (
            f"integrity_check={'ok' if integrity_ok else integrity[0]}; "
            f"journal_mode={journal}; {users} users"
        )
        if missing:
            detail += f"; missing tables: {', '.join(missing)}"
        return {"exists": True, "ok": ok, "users": users, "detail": detail}
    except Exception as exc:
        return {
            "exists": True,
            "ok": False,
            "users": 0,
            "detail": f"progress.db unreadable ({exc.__class__.__name__})",
        }
    finally:
        if conn is not None:
            conn.close()
