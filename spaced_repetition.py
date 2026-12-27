"""SM-2 spaced repetition helpers for per-question progress tracking."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


DEFAULT_EASE_FACTOR = 2.5
MIN_EASE_FACTOR = 1.3
MAX_EASE_FACTOR = 2.5
MAX_INTERVAL_DAYS = 3650
QUALITY_CORRECT = 5
QUALITY_INCORRECT = 1
APP_TIMEZONE_NAME = "America/New_York"


def app_timezone():
    """Shared calendar timezone for streaks and SM-2 due dates."""
    if ZoneInfo is None:
        return None
    try:
        return ZoneInfo(APP_TIMEZONE_NAME)
    except Exception:
        return None


def app_today():
    """Return today's date in the app timezone (America/New_York)."""
    tz = app_timezone()
    if tz is None:
        return date.today()
    return datetime.now(tz).date()


def utc_today():
    """Backward-compatible alias for the shared app calendar date."""
    return app_today()


def utc_now_iso():
    """Return a UTC ISO-8601 timestamp with a trailing Z."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_date(value):
    """Parse YYYY-MM-DD (or a longer ISO timestamp) into a date, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        text = str(value)
    else:
        text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    if text.isdigit() and len(text) == 8:
        try:
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            return None
    return None


def normalized_review_date(value):
    """Return a YYYY-MM-DD string for sorting/display, or None if unparseable."""
    parsed = parse_iso_date(value)
    return parsed.isoformat() if parsed else None


def _as_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _as_int(value, default=0):
    if isinstance(value, bool):
        return int(default)
    try:
        if isinstance(value, float) and not math.isfinite(value):
            return int(default)
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def clamp_ease_factor(value):
    """Return a valid SM-2 ease factor, never below 1.3 or above the recovery cap."""
    ease = _as_float(value, DEFAULT_EASE_FACTOR)
    if not math.isfinite(ease):
        return DEFAULT_EASE_FACTOR
    if ease < MIN_EASE_FACTOR:
        return MIN_EASE_FACTOR
    if ease > MAX_EASE_FACTOR:
        return MAX_EASE_FACTOR
    return round(ease, 2)


def clamp_interval(value):
    """Keep SM-2 intervals inside a safe positive day range."""
    interval = _as_int(value, 0)
    if interval < 0:
        return 0
    return min(MAX_INTERVAL_DAYS, interval)


def quality_from_correct(correct):
    """Map a binary quiz result onto a standard SM-2 quality rating."""
    return QUALITY_CORRECT if correct else QUALITY_INCORRECT


def read_sm2_state(progress_state):
    """Read SM-2 fields from a progress entry, filling safe defaults for legacy data."""
    state = progress_state if isinstance(progress_state, dict) else {}
    next_review = parse_iso_date(state.get("next_review_date"))
    return {
        "ease_factor": clamp_ease_factor(state.get("ease_factor", DEFAULT_EASE_FACTOR)),
        "interval": clamp_interval(state.get("interval", 0)),
        "repetitions": max(0, _as_int(state.get("repetitions", 0), 0)),
        "next_review_date": next_review.isoformat() if next_review else None,
        "last_reviewed_at": state.get("last_reviewed_at") or None,
    }


def has_been_reviewed(progress_state):
    """True when a question has existing study history, including legacy progress."""
    if not isinstance(progress_state, dict):
        return False
    if _as_int(progress_state.get("times_seen", 0), 0) > 0:
        return True
    if progress_state.get("last_reviewed_at") or progress_state.get("next_review_date"):
        return True
    if _as_int(progress_state.get("repetitions", 0), 0) > 0:
        return True
    if _as_int(progress_state.get("interval", 0), 0) > 0:
        return True
    return False


def is_due(progress_state, today=None):
    """A reviewed question is due when next_review_date is missing or on/before today."""
    today = today or app_today()
    if not has_been_reviewed(progress_state):
        return False
    next_review = parse_iso_date(
        progress_state.get("next_review_date") if isinstance(progress_state, dict) else None
    )
    if next_review is None:
        # Legacy reviewed questions have no schedule yet, so they are due now.
        return True
    return next_review <= today


def is_overdue(progress_state, today=None):
    today = today or app_today()
    if not is_due(progress_state, today):
        return False
    next_review = parse_iso_date(
        progress_state.get("next_review_date") if isinstance(progress_state, dict) else None
    )
    return next_review is not None and next_review < today


def schedule_sm2(progress_state, quality, today=None, reviewed_at=None):
    """Apply one SM-2 review and return the updated scheduler fields.

    Successful reviews (quality >= 3):
      - first success  -> interval 1 day
      - second success -> interval 6 days
      - later success  -> interval round(previous_interval * ease_factor)
    Failed reviews reset repetitions to 0 and interval to 1 day.
    Ease is always adjusted, floored at 1.3, and capped at 2.5 so correct
    answers can recover from earlier misses.
    """
    today = today or app_today()
    reviewed_at = reviewed_at or utc_now_iso()
    current = read_sm2_state(progress_state)
    quality = max(0, min(5, _as_int(quality, QUALITY_INCORRECT)))

    ease = current["ease_factor"]
    interval = current["interval"]
    repetitions = current["repetitions"]

    if quality >= 3:
        if repetitions == 0:
            interval = 1
        elif repetitions == 1:
            interval = 6
        else:
            interval = max(1, int(round(interval * ease)))
        repetitions += 1
    else:
        repetitions = 0
        interval = 1

    interval = clamp_interval(max(1, interval))
    ease = ease + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02))
    ease = clamp_ease_factor(ease)

    next_review = today + timedelta(days=interval)
    return {
        "ease_factor": ease,
        "interval": int(interval),
        "repetitions": int(repetitions),
        "next_review_date": next_review.isoformat(),
        "last_reviewed_at": reviewed_at,
    }


def apply_review(progress_state, correct, today=None, reviewed_at=None):
    """Update a question progress dict in place with the next SM-2 schedule."""
    if not isinstance(progress_state, dict):
        raise TypeError("progress_state must be a dict")
    updated = schedule_sm2(
        progress_state,
        quality_from_correct(bool(correct)),
        today=today,
        reviewed_at=reviewed_at,
    )
    progress_state.update(updated)
    return progress_state
