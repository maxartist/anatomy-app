"""Admin engagement KPIs derived from the progress store and lead records.

All date math uses America/New_York. Corrupt, missing, or future values
are ignored so the admin dashboard never 500s on bad data.
"""

from __future__ import annotations

import os
from datetime import timedelta

import leads
import logic
import progress_store
import spaced_repetition


def _safe_pct(numerator, denominator):
    try:
        top = float(numerator)
        bottom = float(denominator)
    except (TypeError, ValueError):
        return 0.0
    if bottom <= 0 or top != top or bottom != bottom:
        return 0.0
    pct = (top / bottom) * 100.0
    if pct != pct or pct in (float("inf"), float("-inf")):
        return 0.0
    return round(max(0.0, pct), 1)


def read_progress_snapshot(progress_file=None):
    """Read user progress without rewriting progress.json.

    Live reads come from SQLite. An explicit empty path still returns no users.
    A non-empty path is treated as a JSON fixture for isolated tests and is
    imported into the sibling progress.db when that database is empty.
    """
    if progress_file == "":
        return {"users": {}}
    if progress_file is None:
        json_path, db_path = logic._progress_paths()
    else:
        json_path = progress_file
        db_path = os.path.join(os.path.dirname(progress_file) or ".", "progress.db")
        override = (os.environ.get("PROGRESS_DB_PATH") or "").strip()
        if override and os.path.abspath(progress_file) == os.path.abspath(logic.PROGRESS_FILE):
            db_path = override
    if not json_path:
        return {"users": {}}
    try:
        data = progress_store.read_snapshot(json_path, db_path)
    except Exception:
        return {"users": {}}
    if not isinstance(data, dict):
        return {"users": {}}
    users = data.get("users")
    if not isinstance(users, dict):
        return {"users": {}}
    clean = {}
    for key, user in users.items():
        if isinstance(user, dict):
            clean[str(key)] = user
    return {"users": clean}


def _user_study_dates(user, today):
    dates = []
    raw = user.get("study_dates") if isinstance(user, dict) else None
    if isinstance(raw, (list, tuple)):
        for value in raw:
            parsed = spaced_repetition.parse_iso_date(value)
            if parsed is None or parsed > today:
                continue
            dates.append(parsed)
    last = spaced_repetition.parse_iso_date((user or {}).get("daily_last_date"))
    if last is not None and last <= today:
        dates.append(last)
    return dates


def active_learner_counts(users, today=None):
    today = today or spaced_repetition.app_today()
    window_7 = today - timedelta(days=6)
    window_30 = today - timedelta(days=29)
    active_7 = 0
    active_30 = 0
    if not isinstance(users, dict):
        return {"active_7d": 0, "active_30d": 0, "learner_count": 0}
    for user in users.values():
        if not isinstance(user, dict):
            continue
        dates = _user_study_dates(user, today)
        if any(window_7 <= day <= today for day in dates):
            active_7 += 1
        if any(window_30 <= day <= today for day in dates):
            active_30 += 1
    return {
        "active_7d": int(active_7),
        "active_30d": int(active_30),
        "learner_count": int(len([user for user in users.values() if isinstance(user, dict)])),
    }


def sm2_review_completion(users, today=None):
    today = today or spaced_repetition.app_today()
    reviewed = 0
    due_remaining = 0
    if isinstance(users, dict):
        for user in users.values():
            if not isinstance(user, dict):
                continue
            try:
                summary = logic.today_review_summary(user, today=today)
            except Exception:
                continue
            reviewed += logic._safe_count(summary.get("reviewed_today"), 0)
            due_remaining += logic._safe_count(summary.get("due_remaining"), 0)
    total = reviewed + due_remaining
    return {
        "reviewed_today": int(reviewed),
        "due_remaining": int(due_remaining),
        "total_today": int(total),
        "completion_pct": _safe_pct(reviewed, total),
    }


def lead_interest_breakdown(records):
    counts = {choice: 0 for choice in leads.CAREER_INTERESTS}
    counts[""] = 0
    rows = records if isinstance(records, list) else []
    for record in rows:
        if not isinstance(record, dict):
            continue
        interest = record.get("career_interest") or ""
        if interest in counts:
            counts[interest] += 1
        else:
            counts[""] += 1
    total = sum(counts.values())
    breakdown = []
    for key, count in list(counts.items()):
        label = key or "Unspecified"
        breakdown.append({
            "interest": label,
            "count": int(count),
            "pct": _safe_pct(count, total),
        })
    return {"total": int(total), "rows": breakdown}


def engagement_tier_counts(records):
    tiers = {
        leads.ENGAGEMENT_NEW: 0,
        leads.ENGAGEMENT_RETURNING: 0,
        leads.ENGAGEMENT_ACTIVE: 0,
    }
    rows = records if isinstance(records, list) else []
    for record in rows:
        if not isinstance(record, dict):
            continue
        level = str(record.get("engagement_level") or leads.ENGAGEMENT_NEW).strip().lower()
        if level not in tiers:
            level = leads.ENGAGEMENT_NEW
        tiers[level] += 1
    total = sum(tiers.values())
    return {
        "total": int(total),
        "new": int(tiers[leads.ENGAGEMENT_NEW]),
        "returning": int(tiers[leads.ENGAGEMENT_RETURNING]),
        "active": int(tiers[leads.ENGAGEMENT_ACTIVE]),
        "pct": {
            "new": _safe_pct(tiers[leads.ENGAGEMENT_NEW], total),
            "returning": _safe_pct(tiers[leads.ENGAGEMENT_RETURNING], total),
            "active": _safe_pct(tiers[leads.ENGAGEMENT_ACTIVE], total),
        },
    }


def _safe_lead_records(include_test=False):
    try:
        return leads.list_leads(include_test=include_test)
    except Exception:
        return []


def build_engagement_summary(include_test=False, progress_file=None, today=None):
    today = today or spaced_repetition.app_today()
    snapshot = read_progress_snapshot(progress_file)
    users = snapshot.get("users") or {}
    records = _safe_lead_records(include_test=include_test)
    learners = active_learner_counts(users, today=today)
    reviews = sm2_review_completion(users, today=today)
    interests = lead_interest_breakdown(records)
    tiers = engagement_tier_counts(records)
    return {
        "timezone": spaced_repetition.APP_TIMEZONE_NAME,
        "today": today.isoformat() if hasattr(today, "isoformat") else str(today),
        "active_learners": learners,
        "sm2_review": reviews,
        "leads_by_interest": interests,
        "engagement_tiers": tiers,
        "lead_total": int(interests.get("total") or 0),
    }
