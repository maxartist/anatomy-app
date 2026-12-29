"""
Anatomy & Physiology Practice App — Flask Web Version
Run:  python web_app.py
Open: http://localhost:5000
"""

from flask import (Flask, render_template, request,
                   redirect, url_for, session, jsonify, send_from_directory)
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename
import logic
import leads
import funnel
import shares
import engagement
import collegeconnect
import random
import secrets
import json
import os
import re
import sys
import subprocess
import shutil
import platform
import threading
import time
import base64
import hashlib
import hmac
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import Request, urlopen
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import timedelta, datetime

def _required_env(name):
    """Return a required secret/config value from the environment (no insecure fallback)."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set (see /opt/anatomy-runtime/.env)")
    return value


app = Flask(__name__)
app.secret_key = _required_env("APP_SECRET_KEY")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)


def _env_flag_disabled(name):
    value = os.environ.get(name)
    if value is None:
        return False
    return value.strip().lower() in {"0", "false", "no", "off"}


def session_cookie_secure_enabled(testing=None):
    """Production cookies default to Secure; local HTTP/testing can opt out."""
    if testing is None:
        testing = bool(app.config.get("TESTING") or app.testing)
    if testing:
        return False
    if _env_flag_disabled("ANATOMY_COOKIE_SECURE"):
        return False
    flask_env = (os.environ.get("FLASK_ENV") or os.environ.get("ENV") or "").strip().lower()
    if flask_env in {"testing", "development"}:
        return False
    return True


def apply_session_cookie_config():
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = session_cookie_secure_enabled()


apply_session_cookie_config()

APP_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DATA_DIR = os.environ.get("APP_DATA_DIR", "/data" if os.path.isdir("/data") else APP_DIR)
os.makedirs(APP_DATA_DIR, exist_ok=True)
# Runtime-mutable files (authored 3D positions) go to the persistent Docker volume
# so they survive container rebuilds.  The presets file is read-only from the image.
_PERSIST_DIR = os.environ.get("PERSIST_DIR",
    "/app/data" if os.path.isdir("/app/data") else
    "/data"     if os.path.isdir("/data")     else APP_DIR)
MODEL_HOTSPOTS_PATH         = os.path.join(_PERSIST_DIR,  "model_hotspots.json")
MODEL_HOTSPOT_PRESETS_PATH  = os.path.join(APP_DATA_DIR,  "model_hotspot_presets.json")
SETTINGS_PATH               = os.path.join(_PERSIST_DIR,  "settings.json")

# ── Avatar storage ─────────────────────────────────────────────────────────────
AVATARS_DIR = os.path.join(APP_DIR, "avatars")
os.makedirs(AVATARS_DIR, exist_ok=True)

_PHOTO_EXTS = {"png", "jpg", "jpeg", "gif", "webp"}
APP_ACCESS_USERNAME = _required_env("APP_ACCESS_USERNAME")
APP_ACCESS_PASSWORD = _required_env("APP_ACCESS_PASSWORD")
APP_ACCESS_MAX_FAILS = int(os.environ.get("APP_ACCESS_MAX_FAILS", "5"))
APP_ACCESS_LOCK_SECONDS = int(os.environ.get("APP_ACCESS_LOCK_SECONDS", "300"))
AP_SSO_SHARED_SECRET = os.environ.get("AP_SSO_SHARED_SECRET", "").strip()  # empty disables /sso
AP_SSO_MAX_AGE_SECONDS = int(os.environ.get("AP_SSO_MAX_AGE_SECONDS", "300"))
COLLEGECONNECT_SSO_URL = (
    os.environ.get("COLLEGECONNECT_SSO_URL", "").strip()
    or "https://collegeconnect.biz/profile/ap-sso?provider=google"
)
DEFAULT_AP_DASHBOARD_URL = "https://collegeconnect.biz/"
_AP_DASHBOARD_HOST = "collegeconnect.biz"
_SSO_NONCE_MAX_ENTRIES = 4096
_SSO_SEEN_NONCES = {}
_SSO_NONCE_LOCK = threading.Lock()
_GOOGLE_PHOTO_HOST_SUFFIXES = (
    "googleusercontent.com",
    "ggpht.com",
    "collegeconnect.biz",
)

def _load_settings():
    if not os.path.exists(SETTINGS_PATH):
        return {}
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}

def _save_settings(data):
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, SETTINGS_PATH)

def _apply_settings_overrides():
    """Override env-var passwords with any admin-saved values from the persist volume."""
    global APP_ACCESS_PASSWORD, ADMIN_ACCESS_PASSWORD
    s = _load_settings()
    if s.get("app_password"):
        APP_ACCESS_PASSWORD = s["app_password"]
    if s.get("admin_password"):
        ADMIN_ACCESS_PASSWORD = s["admin_password"]

ADMIN_ACCESS_USERNAME   = _required_env("ADMIN_ACCESS_USERNAME")
ADMIN_ACCESS_PASSWORD   = _required_env("ADMIN_ACCESS_PASSWORD")
# One-click token for trusted external admin pages (e.g. collegeconnect.biz admin)
ADMIN_AUTO_LOGIN_TOKEN  = os.environ.get("ADMIN_AUTO_LOGIN_TOKEN", "").strip()  # empty disables auto-login and /admin/api/grant


def _admin_token_ok(token):
    """Constant-time check of the shared admin token; always False when it is not configured."""
    if not ADMIN_AUTO_LOGIN_TOKEN or not token:
        return False
    return hmac.compare_digest(str(token).encode("utf-8"), ADMIN_AUTO_LOGIN_TOKEN.encode("utf-8"))


_PASSAGE_STOPWORDS = {
    "about", "after", "also", "and", "are", "because", "been", "before",
    "being", "could", "does", "from", "have", "into", "it", "its",
    "just", "many", "more", "most", "much", "not", "only", "other",
    "over", "same", "should", "some", "such", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "those",
    "through", "under", "very", "what", "when", "where", "which", "while",
    "with", "would", "your"
}
_AMBIGUOUS_ANSWER_TEXTS = {"all of the above", "none of the above"}
_ACCESS_ALLOWED_ENDPOINTS = {"access_login", "admin_access_login", "admin_auto_login", "static", "healthz",
                             "admin_panel", "admin_user_detail", "admin_action", "admin_stats_json",
                             "api_tts", "admin_api_grant", "sso_login", "api_leads",
                             "pwa_manifest", "pwa_service_worker", "pwa_offline",
                             "share_landing", "index", "public_practice", "robots_txt", "sitemap_xml"}


def _allowed_photo(filename):
    return "." in filename and filename.rsplit(".", 1)[-1].lower() in _PHOTO_EXTS


def _passage_tokens(text):
    return {
        word for word in re.findall(r"\b[a-zA-Z][a-zA-Z\-']{3,}\b", (text or "").lower())
        if word not in _PASSAGE_STOPWORDS
    }


def _normalize_passage_text(text):
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def _passage_metrics(question_text, answer_text, passage_text):
    passage_norm = _normalize_passage_text(passage_text)
    question_norm = _normalize_passage_text(question_text).replace("________", "").strip(" .?")
    answer_norm = _normalize_passage_text(answer_text)
    answer_phrase_supported = bool(
        answer_norm and answer_norm not in _AMBIGUOUS_ANSWER_TEXTS and answer_norm in passage_norm
    )
    requires_direct_answer_support = bool(answer_norm) and answer_norm not in _AMBIGUOUS_ANSWER_TEXTS
    answer_overlap = len(_passage_tokens(answer_text) & _passage_tokens(passage_text))
    question_overlap = len(_passage_tokens(question_text) & _passage_tokens(passage_text))
    passage_token_count = len(_passage_tokens(passage_text))
    echoes_question = bool(question_norm) and question_norm in passage_norm
    possible_contradiction = bool(
        re.search(r"\b(not|never|incapable|cannot|unable|fails?)\b", passage_norm)
    ) and not answer_phrase_supported and answer_overlap == 0
    generic_only = (
        bool(passage_text.strip()) and
        not answer_phrase_supported and
        answer_overlap == 0 and
        question_overlap <= 1 and
        passage_token_count > 25
    )
    too_short = len((passage_text or "").strip()) < 180
    is_valid = (
        bool((passage_text or "").strip()) and
        not echoes_question and
        not generic_only and
        not possible_contradiction and
        ((answer_phrase_supported or answer_overlap > 0) if requires_direct_answer_support else question_overlap > 1) and
        not (too_short and not answer_phrase_supported and answer_overlap == 0)
    )
    score = (
        int(is_valid),
        int(answer_phrase_supported),
        answer_overlap,
        question_overlap,
        -int(echoes_question),
        -int(generic_only),
        -int(possible_contradiction),
        len((passage_text or "").strip()),
    )
    return {
        "is_valid": is_valid,
        "score": score,
    }


def _best_study_passage(q):
    answer_key = str(q.get("answer", "")).strip().upper()
    answer_text = q.get("options", {}).get(answer_key, "")
    candidates = []
    seen = set()

    for source in (
        q.get("passage", ""),
        logic.get_topic_passage(q.get("chapter"), q.get("topic", "")),
    ):
        text = (source or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        metrics = _passage_metrics(q.get("question", ""), answer_text, text)
        candidates.append((metrics["score"], metrics["is_valid"], text))

    # Feature 3 — append MOI clinical passage when keywords match
    combined_text = " ".join(filter(None, [
        q.get("question", ""), answer_text, q.get("passage", ""),
        q.get("explanation", ""), q.get("topic", ""),
    ]))
    moi = logic.get_moi_passage(combined_text)
    if moi:
        moi_text = f"{moi['label']}\n\n{moi['passage']}"
        if moi_text not in seen:
            metrics = _passage_metrics(q.get("question", ""), answer_text, moi_text)
            candidates.append((metrics["score"], metrics["is_valid"], moi_text))

    if not candidates:
        return ""

    best_score, is_valid, best_text = max(candidates)
    return best_text if is_valid else ""


def _has_app_access():
    return bool(session.get("app_access_granted"))


def _has_admin_access():
    return bool(session.get("admin_access_granted"))


def _safe_next_url(next_url, default="/admin/leads"):
    next_url = (next_url or "").strip()
    if not next_url:
        return default
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in next_url):
        return default
    if "\\" in next_url:
        return default
    if not next_url.startswith("/"):
        return default
    if next_url.startswith("//"):
        return default
    try:
        parsed = urlparse(next_url)
    except Exception:
        return default
    if parsed.scheme or parsed.netloc:
        return default
    if not (parsed.path or "").startswith("/") or (parsed.path or "").startswith("//"):
        return default
    return next_url


def _is_allowed_ap_dashboard_url(value):
    """Allow https://collegeconnect.biz URLs and same-origin relative paths."""
    value = (value or "").strip()
    if not value:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    if "\\" in value:
        return False
    if value.startswith("/"):
        if value.startswith("//"):
            return False
        try:
            parsed = urlparse(value)
        except Exception:
            return False
        if parsed.scheme or parsed.netloc:
            return False
        path = parsed.path or ""
        return path.startswith("/") and not path.startswith("//")
    try:
        parsed = urlparse(value)
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    if parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if host != _AP_DASHBOARD_HOST:
        return False
    if parsed.port not in (None, 443):
        return False
    return True


def resolve_ap_dashboard_url(raw=None):
    """Return a safe Dashboard href from AP_DASHBOARD_URL, or the default."""
    if raw is None:
        raw = os.environ.get("AP_DASHBOARD_URL")
    value = (raw or "").strip()
    if _is_allowed_ap_dashboard_url(value):
        return value
    return DEFAULT_AP_DASHBOARD_URL


def _clear_user_session():
    keep = {
        "app_access_granted": session.get("app_access_granted"),
        "admin_access_granted": session.get("admin_access_granted"),
        "subject": session.get("subject"),
        "csrf_token": session.get("csrf_token"),
    }
    session.clear()
    for key, value in keep.items():
        if value:
            session[key] = value
    session.pop("lead_email", None)


def _b64url_decode(text):
    text = (text or "").strip()
    if not text:
        raise ValueError("missing token segment")
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _verify_ap_sso_token(token):
    if not AP_SSO_SHARED_SECRET:
        return None
    token = (token or "").strip()
    if "." not in token:
        return None
    payload_part, sig_part = token.split(".", 1)
    try:
        payload_bytes = _b64url_decode(payload_part)
        got_sig = _b64url_decode(sig_part)
    except Exception:
        return None

    expected_sig = hmac.new(
        AP_SSO_SHARED_SECRET.encode("utf-8"),
        payload_bytes,
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(got_sig, expected_sig):
        return None

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None

    now = int(time.time())
    exp = int(payload.get("exp") or 0)
    iat = int(payload.get("iat") or 0)
    if exp <= now or iat <= 0 or iat > now + 60:
        return None
    if (exp - iat) > AP_SSO_MAX_AGE_SECONDS:
        return None

    name = str(payload.get("name") or "").strip()
    if not name:
        return None
    user_key = str(payload.get("user_key") or "").strip().lower()
    if user_key and not re.fullmatch(r"[a-z0-9_\-]{8,80}", user_key):
        return None
    payload["user_key"] = user_key
    payload["name"] = name
    payload["picture"] = str(payload.get("picture") or "").strip()
    payload["nonce"] = str(payload.get("nonce") or "").strip()
    payload["exp"] = exp
    return payload


def reset_sso_nonce_cache():
    with _SSO_NONCE_LOCK:
        _SSO_SEEN_NONCES.clear()


def _sso_enabled():
    return bool((AP_SSO_SHARED_SECRET or "").strip())


def _google_sso_start_url(raw_next=None):
    """Build the CollegeConnect Google SSO start URL, forwarding a safe relative next."""
    if not _sso_enabled():
        return ""
    base = (COLLEGECONNECT_SSO_URL or "").strip() or (
        "https://collegeconnect.biz/profile/ap-sso?provider=google"
    )
    raw_next = (raw_next or "").strip()
    if not raw_next:
        return base
    safe_next = _safe_next_url(raw_next, default="")
    if not safe_next:
        return base
    separator = "&" if "?" in base else "?"
    return f"{base}{separator}next={quote(safe_next, safe='')}"


def _consume_sso_nonce(nonce, exp):
    """Record a one-time SSO nonce until exp. Missing nonce is allowed; replay is not."""
    nonce = str(nonce or "").strip()
    if not nonce:
        return True
    if len(nonce) > 128:
        return False
    now = int(time.time())
    try:
        expires_at = int(exp or 0)
    except (TypeError, ValueError):
        expires_at = 0
    if expires_at <= now:
        return False
    with _SSO_NONCE_LOCK:
        expired = [key for key, until in _SSO_SEEN_NONCES.items() if until <= now]
        for key in expired:
            _SSO_SEEN_NONCES.pop(key, None)
        if nonce in _SSO_SEEN_NONCES:
            return False
        if len(_SSO_SEEN_NONCES) >= _SSO_NONCE_MAX_ENTRIES:
            oldest = min(_SSO_SEEN_NONCES, key=_SSO_SEEN_NONCES.get)
            _SSO_SEEN_NONCES.pop(oldest, None)
        _SSO_SEEN_NONCES[nonce] = expires_at
        return True


def _sso_secure_response(response):
    if not hasattr(response, "headers"):
        response = app.make_response(response)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _resolve_sso_profile_key(users, user_key):
    """Reuse only a profile already bound to this SSO user_key; never match by display name."""
    user_key = (user_key or "").strip().lower()
    if not user_key or not isinstance(users, dict):
        return None
    for key, profile in users.items():
        if not isinstance(profile, dict):
            continue
        bound = str(profile.get("sso_user_key") or "").strip().lower()
        if bound == user_key:
            return key
    existing = users.get(user_key)
    if not isinstance(existing, dict):
        return user_key
    bound = str(existing.get("sso_user_key") or "").strip().lower()
    if bound == user_key:
        return user_key
    # The user_key slot is occupied by a local or differently bound profile.
    suffix = 1
    candidate = f"{user_key}-sso"
    while candidate in users:
        suffix += 1
        candidate = f"{user_key}-sso{suffix}"
    return candidate


def _sync_avatar_from_google_photo(username, photo_url):
    username = (username or "").strip()
    photo_url = (photo_url or "").strip()
    if not username or not photo_url:
        return False

    try:
        parsed = urlparse(photo_url)
    except Exception:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    if not any(host == suffix or host.endswith(f".{suffix}") for suffix in _GOOGLE_PHOTO_HOST_SUFFIXES):
        return False

    try:
        req = Request(photo_url, headers={"User-Agent": "CollegeConnect-AP-SSO/1.0"})
        with urlopen(req, timeout=8) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            ext = "jpg"
            if "png" in ctype:
                ext = "png"
            elif "webp" in ctype:
                ext = "webp"
            elif "gif" in ctype:
                ext = "gif"

            data = resp.read(3 * 1024 * 1024 + 1)
            if not data or len(data) > 3 * 1024 * 1024:
                return False
    except Exception:
        return False

    for old_ext in _PHOTO_EXTS:
        old = os.path.join(AVATARS_DIR, f"{username}.{old_ext}")
        if os.path.exists(old):
            try:
                os.remove(old)
            except OSError:
                pass

    out_path = os.path.join(AVATARS_DIR, f"{username}.{ext}")
    try:
        with open(out_path, "wb") as fh:
            fh.write(data)
    except OSError:
        return False
    return True


@app.before_request
def require_app_access():
    endpoint = request.endpoint or ""
    if endpoint.startswith("admin_"):
        return None
    if endpoint in _ACCESS_ALLOWED_ENDPOINTS or endpoint.startswith("static"):
        return None
    if _has_app_access():
        return None
    next_url = request.full_path if request.query_string else request.path
    qa_raw = (request.args.get("qa") or "").strip().lower()
    attribution = _attribution_query_args()
    if qa_raw in {"1", "true", "yes", "on"}:
        session["qa_lead"] = True
        return redirect(url_for("access_login", next=next_url, qa="1", **attribution))
    if qa_raw in {"0", "false", "no", "off"}:
        session.pop("qa_lead", None)
    return redirect(url_for("access_login", next=next_url, **attribution))


def _require_admin_access():
    if _has_admin_access():
        return None
    next_url = request.full_path if request.query_string else request.path
    return redirect(url_for("admin_access_login", next=next_url))


def _csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(16)
        session["csrf_token"] = token
    return token


def _csrf_ok():
    expected = session.get("csrf_token") or ""
    provided = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token")
        or ((request.get_json(silent=True) or {}).get("csrf_token") if request.is_json else "")
        or ""
    )
    if not expected or not provided:
        return False
    return hmac.compare_digest(str(provided), str(expected))


def _origin_ok():
    origin = (request.headers.get("Origin") or "").strip()
    if not origin:
        return True
    try:
        parsed = urlparse(origin)
    except Exception:
        return False
    return parsed.netloc == request.host


def _qa_flag_from_next(next_url):
    try:
        values = parse_qs(urlparse(next_url or "").query).get("qa") or []
    except Exception:
        return ""
    return (values[0] if values else "").strip().lower()


def _qa_lead_requested():
    raw = (request.values.get("qa") or "").strip().lower()
    if not raw:
        raw = _qa_flag_from_next(request.values.get("next") or "")
    if raw in {"0", "false", "no", "off"}:
        session.pop("qa_lead", None)
        return False
    if raw in {"1", "true", "yes", "on"}:
        session["qa_lead"] = True
        return True
    return bool(session.get("qa_lead"))


def _attribution_from_mapping(payload):
    if payload is None:
        payload = {}
    getter = payload.get if hasattr(payload, "get") else lambda key, default="": default
    return leads.sanitize_attribution(
        utm_source=getter("utm_source", ""),
        utm_medium=getter("utm_medium", ""),
        utm_campaign=getter("utm_campaign", ""),
        referral_source=getter("referral_source", ""),
        ref=getter("ref", ""),
    )


def _attribution_query_args(payload=None):
    clean = _attribution_from_mapping(payload if payload is not None else request.args)
    args = {}
    if clean.get("utm_source"):
        args["utm_source"] = clean["utm_source"]
    if clean.get("utm_medium"):
        args["utm_medium"] = clean["utm_medium"]
    if clean.get("utm_campaign"):
        args["utm_campaign"] = clean["utm_campaign"]
    if clean.get("referral_source"):
        args["ref"] = clean["referral_source"]
    return args


def _remember_attribution(payload=None):
    incoming = _attribution_from_mapping(payload if payload is not None else request.values)
    existing = session.get("lead_attribution") if isinstance(session.get("lead_attribution"), dict) else {}
    merged = {}
    for key in ("utm_source", "utm_medium", "utm_campaign", "referral_source"):
        merged[key] = leads.sanitize_attribution_value(existing.get(key)) or incoming.get(key) or ""
    if any(merged.values()):
        session["lead_attribution"] = merged
    return merged


def _session_attribution():
    stored = session.get("lead_attribution") if isinstance(session.get("lead_attribution"), dict) else {}
    incoming = _attribution_from_mapping(request.values)
    merged = {}
    for key in ("utm_source", "utm_medium", "utm_campaign", "referral_source"):
        merged[key] = incoming.get(key) or leads.sanitize_attribution_value(stored.get(key)) or ""
    return merged


def _admin_auth_configured():
    return bool((ADMIN_ACCESS_PASSWORD or "").strip() and (ADMIN_ACCESS_USERNAME or "").strip())


def _admin_html_denied():
    if not _admin_auth_configured():
        response = app.response_class("Admin authentication is not configured.", status=503)
        response.headers["Cache-Control"] = "no-store"
        return response
    return None


def _admin_json_denied():
    if not _admin_auth_configured():
        return _no_store_json({"ok": False, "error": "admin_unconfigured"}, 503)
    if not _is_admin_user():
        return _no_store_json({"ok": False, "error": "unauthorized"}, 401)
    return None


def _capture_lead_safely(
    email,
    career_interest="",
    *,
    consent_text_version=None,
    consent_text_sha256=None,
    consent_at=None,
    is_test=None,
    allow_is_test_override=False,
    attribution=None,
):
    attribution = leads.sanitize_attribution(attribution or {})
    try:
        return leads.capture_and_forward(
            email,
            career_interest,
            consent_text_version=consent_text_version,
            consent_text_sha256=consent_text_sha256,
            consent_at=consent_at,
            is_test=is_test,
            allow_is_test_override=allow_is_test_override,
            utm_source=attribution.get("utm_source", ""),
            utm_medium=attribution.get("utm_medium", ""),
            utm_campaign=attribution.get("utm_campaign", ""),
            referral_source=attribution.get("referral_source", ""),
        )
    except Exception:
        app.logger.exception("Lead capture failed")
        return None


def _mark_lead_quiz_activity():
    email = session.get("lead_email") or ""
    if not email:
        return
    try:
        leads.mark_engagement_active(email)
    except Exception:
        app.logger.exception("Lead engagement update failed")


LEAD_API_MAX_BYTES = 4096
LEAD_API_RATE_LIMIT = 10
LEAD_API_RATE_WINDOW_SECONDS = 60
LEAD_API_HITS_PRUNE_CAP = 500
LEAD_API_HITS_PRUNE_EVERY = 25
_LEAD_API_HITS = {}
_LEAD_API_HITS_LOCK = threading.Lock()
_LEAD_API_HITS_REQUESTS = 0


def reset_lead_api_rate_limit():
    global _LEAD_API_HITS_REQUESTS
    with _LEAD_API_HITS_LOCK:
        _LEAD_API_HITS.clear()
        _LEAD_API_HITS_REQUESTS = 0


def _prune_lead_api_hits_locked(now=None, force=False):
    """Drop expired IP keys. Caller must hold _LEAD_API_HITS_LOCK."""
    now = time.time() if now is None else now
    if not force and len(_LEAD_API_HITS) <= LEAD_API_HITS_PRUNE_CAP:
        if _LEAD_API_HITS_REQUESTS % LEAD_API_HITS_PRUNE_EVERY != 0:
            return 0
    stale = []
    for key, stamps in _LEAD_API_HITS.items():
        fresh = [stamp for stamp in stamps if now - stamp < LEAD_API_RATE_WINDOW_SECONDS]
        if fresh:
            _LEAD_API_HITS[key] = fresh
        else:
            stale.append(key)
    for key in stale:
        _LEAD_API_HITS.pop(key, None)
    return len(stale)


def prune_lead_api_hits(now=None, force=False):
    with _LEAD_API_HITS_LOCK:
        return _prune_lead_api_hits_locked(now=now, force=force)


def _lead_api_client_key():
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    ip = forwarded or (request.remote_addr or "unknown")
    session_key = session.get("csrf_token") or session.get("lead_email") or "anon"
    return f"{ip}|{session_key}"


def _lead_api_rate_limited():
    global _LEAD_API_HITS_REQUESTS
    now = time.time()
    key = _lead_api_client_key()
    with _LEAD_API_HITS_LOCK:
        _LEAD_API_HITS_REQUESTS += 1
        _prune_lead_api_hits_locked(now=now, force=len(_LEAD_API_HITS) > LEAD_API_HITS_PRUNE_CAP)
        hits = [stamp for stamp in _LEAD_API_HITS.get(key, []) if now - stamp < LEAD_API_RATE_WINDOW_SECONDS]
        if len(hits) >= LEAD_API_RATE_LIMIT:
            _LEAD_API_HITS[key] = hits
            return True
        hits.append(now)
        _LEAD_API_HITS[key] = hits
        return False


def _lead_api_payload_too_large():
    length = request.content_length
    if length is not None and length > LEAD_API_MAX_BYTES:
        return True
    raw = request.get_data(cache=True) or b""
    return len(raw) > LEAD_API_MAX_BYTES


def _parse_passage_updates(raw_text):
    raw_text = (raw_text or "").strip()
    if not raw_text:
        return {}, []

    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            updates = {}
            for qid, passage in parsed.items():
                if isinstance(qid, str) and isinstance(passage, str) and passage.strip():
                    updates[qid.strip()] = passage.strip()
            return updates, []
    except json.JSONDecodeError:
        pass

    updates = {}
    errors = []
    current_id = None
    buffer = []

    def flush_current():
        nonlocal current_id, buffer
        if current_id is None:
            return
        text = "\n".join(buffer).strip()
        if text:
            updates[current_id] = text
        else:
            errors.append(f"{current_id}: missing passage text")
        current_id = None
        buffer = []

    for line in raw_text.splitlines():
        match = re.match(r"^\s*([A-Za-z0-9_]+)\s*:\s*(.*)$", line)
        if match:
            candidate_id = match.group(1).strip()
            remainder = match.group(2)
            if candidate_id.lower().startswith("ch") or candidate_id.lower().startswith("alg"):
                flush_current()
                current_id = candidate_id
                if remainder.strip():
                    buffer.append(remainder.strip())
                continue
        if current_id is None:
            if line.strip():
                errors.append(f"Unrecognized line: {line.strip()}")
            continue
        buffer.append(line)

    flush_current()
    return updates, errors


@app.context_processor
def _inject_avatar():
    """Make current_avatar_url available in every template."""
    username = session.get("username", "")
    payload = {
        "current_avatar_url": None,
        "csrf_token": "",
        "collegeconnect_cta": None,
        "ap_dashboard_url": resolve_ap_dashboard_url(),
    }
    if username:
        payload["csrf_token"] = _csrf_token()
        for ext in _PHOTO_EXTS:
            path = os.path.join(AVATARS_DIR, f"{username}.{ext}")
            if os.path.exists(path):
                payload["current_avatar_url"] = url_for("avatar_file", username=username, ext=ext)
                break
        if session.get("subject") != "algebra" and session.get("quiz_subject") != "algebra":
            payload["collegeconnect_cta"] = collegeconnect.build_cta(
                _session_career_interest(),
                "",
            )
    return payload


def _session_career_interest():
    """Return the lead/profile career interest for the current session, if any."""
    email = leads.normalize_email(session.get("lead_email") or "")
    if not email:
        return ""
    try:
        record = leads.get_lead(email)
    except Exception:
        return ""
    if not record:
        return ""
    return leads.canonicalize_career_interest(record.get("career_interest") or "")


SET_LABELS = logic.SET_LABELS
BADGE_DATA = logic.BADGE_MILESTONES
RANK_ICONS = logic.RANK_ICONS


# ── Subject helpers ───────────────────────────────────────────────────────────

def _subject():
    """Return the active subject: 'anatomy' or 'algebra'."""
    return session.get("subject", "anatomy")


def _eff_user(user):
    """Return effective user namespace for current subject (for progress recording)."""
    if _subject() == "algebra" or (session.get("quiz_q_ids") and session.get("quiz_subject") == "algebra"):
        return user.setdefault("algebra", logic._empty_algebra_data())
    return user


def _quiz_subject():
    """Return the subject tied to the current quiz session."""
    return session.get("quiz_subject") or _subject()


def _subject_chapters_index(subject=None):
    subject = subject or _subject()
    if subject == "algebra":
        return logic.load_algebra_chapters_index()
    return logic.load_chapters_index()


def _subject_chapter_questions(ch_num, subject=None):
    subject = subject or _subject()
    if subject == "algebra":
        return logic.load_algebra_chapter_questions(int(ch_num))
    return logic.load_chapter_questions(int(ch_num))


def _subject_badges(subject=None):
    subject = subject or _subject()
    if subject == "algebra":
        return logic.ALGEBRA_CHAPTER_BADGES
    return logic.CHAPTER_BADGES


def _chapter_badge_target(total_questions, subject=None):
    subject = subject or _subject()
    total_questions = int(total_questions or 0)
    if total_questions <= 0:
        return 0
    threshold = (
        logic.ALGEBRA_CHAPTER_BADGE_THRESHOLD
        if subject == "algebra"
        else logic.CHAPTER_BADGE_THRESHOLD
    )
    return (total_questions * threshold + 99) // 100


def _subject_all_chapter_questions(subject=None):
    subject = subject or _subject()
    all_q = []
    for ch in _subject_chapters_index(subject):
        all_q.extend(_subject_chapter_questions(ch["chapter"], subject))
    return all_q


def _context_questions(subject=None, set_id=None):
    subject = subject or _subject()
    set_id = set_id or _active_set()
    if set_id == "custom":
        chapters = session.get("quiz_custom_chapters", [])
        return [q for ch in chapters for q in _subject_chapter_questions(int(ch), subject)]
    if set_id == "review":
        wanted = set(session.get("quiz_q_ids") or [])
        bank = _review_question_bank(subject)
        if wanted:
            return [q for q in bank if q.get("id") in wanted]
        return bank
    if set_id.startswith("ch") and set_id[2:].isdigit():
        return _subject_chapter_questions(int(set_id[2:]), subject)
    if subject == "algebra":
        return _subject_all_chapter_questions(subject)
    if set_id == "final_exam":
        return []
    return logic.load_questions(set_id)


REVIEW_BATCH_LIMIT = 20


def _review_question_bank(subject=None):
    """All questions that can appear in a spaced-repetition review session."""
    subject = subject or _quiz_subject()
    if subject == "algebra":
        return _subject_all_chapter_questions(subject)
    questions = list(_subject_all_chapter_questions("anatomy"))
    all_q = logic.load_all_questions()
    for qs in all_q.values():
        questions.extend(qs)
    return questions


def _badge_questions_for_set(eff_set_id, fallback=None):
    """Return only the questions that belong to the progress bucket being scored."""
    if isinstance(eff_set_id, str) and eff_set_id.startswith("ch") and eff_set_id[2:].isdigit():
        return _subject_chapter_questions(int(eff_set_id[2:]), _quiz_subject())
    if eff_set_id in ("set1", "set2", "set3"):
        return logic.load_questions(eff_set_id)
    if eff_set_id == "final_exam":
        return fallback or []
    return fallback or []


def _question_set_id(q, subject=None, set_id=None):
    subject = subject or _subject()
    set_id = set_id or _active_set()
    if set_id in ("custom", "review"):
        return session.get("quiz_qid_setid", {}).get(q.get("id"), set_id)
    if set_id.startswith("ch") and set_id[2:].isdigit():
        return set_id
    if subject == "algebra":
        ch_num = q.get("chapter")
        if ch_num:
            return f"ch{int(ch_num):02d}"
    return set_id


def _context_stats(user_data, questions, subject=None, set_id=None):
    subject = subject or _subject()
    set_id = set_id or _active_set()
    stats = {}
    for q in questions:
        topic = q.get("topic", "General")
        q_set_id = _question_set_id(q, subject, set_id)
        st = logic.get_question_progress(user_data, q["id"], q_set_id)
        stats.setdefault(topic, {"seen": 0, "correct": 0, "mastered": 0, "total": 0})
        stats[topic]["total"] += 1
        stats[topic]["seen"] += int(st.get("times_seen", 0))
        stats[topic]["correct"] += int(st.get("times_correct", 0))
        if st.get("mastered"):
            stats[topic]["mastered"] += 1
    return stats


def _subject_rank_data(user, subject=None):
    subject = subject or _subject()
    if subject == "algebra":
        alg = user.setdefault("algebra", logic._empty_algebra_data())
        rank = alg.get("current_rank", "Algebra Apprentice")
        return rank, logic.ALGEBRA_RANK_ICONS.get(rank, "📐")
    rank = user.get("current_rank", "Pre-Physical Therapist Assistant")
    return rank, RANK_ICONS.get(rank, "📚")


# ── Shared helpers ───────────────────────────────────────────────────────────

def _grade_single(q, selected):
    return selected == q.get("answer"), {}


def _has_answer(selected):
    return bool(selected and selected.strip())


def _pretty_correct(q):
    opts = q.get("options", {})
    ans  = q.get("answer", "")
    return f"{ans}. {opts.get(ans, '')}".strip()


def _all_question_states(user):
    out = {}
    for sid in ("set1", "set2", "set3"):
        sd  = user.get("sets", {}).get(sid, {})
        qs  = sd.get("questions", {})
        if isinstance(qs, dict):
            for qid, st in qs.items():
                if isinstance(st, dict):
                    out[qid] = st
    fe = user.get("final_exam", {})
    for qid, st in fe.get("questions", {}).items():
        if isinstance(st, dict):
            out[qid] = st
    return out


def _progress():
    return logic.load_progress()


def _get_user():
    username = session.get("username")
    if not username:
        return None, None
    progress = _progress()
    user = logic.get_user(progress, username)
    return progress, user


def _save(progress):
    logic.save_progress(progress)


def _anatomy_user(user):
    return session.get("subject") != "algebra" and session.get("quiz_subject") != "algebra"


def _record_study_activity(user, review=False):
    if not user or not _anatomy_user(user):
        return
    logic.record_study_activity(user, review=review)


def _funnel_context_from_session():
    set_id = session.get("active_set") or ""
    if set_id == "review":
        return "review"
    if set_id == "exam" or session.get("exam_id"):
        return "exam"
    if set_id == "custom":
        return "custom"
    ch_num = session.get("quiz_ch_num")
    if ch_num:
        try:
            return f"ch{int(ch_num):02d}"
        except (TypeError, ValueError):
            return "chapter"
    if isinstance(set_id, str) and set_id.startswith("ch") and set_id[2:].isdigit():
        return f"ch{int(set_id[2:]):02d}"
    if set_id in {"set1", "set2", "set3", "final_exam"}:
        return set_id
    return "quiz"


def _record_funnel_event(event_name, chapter_or_context=None):
    if session.get("subject") == "algebra" or session.get("quiz_subject") == "algebra":
        return
    funnel.record_event_safely(event_name, chapter_or_context or _funnel_context_from_session())


def _quiz_started(context=None):
    session["funnel_quiz_started"] = True
    session.pop("funnel_quiz_completed", None)
    _record_funnel_event("quiz_started", context)


def _load_model_hotspots():
    if not os.path.exists(MODEL_HOTSPOTS_PATH):
        return {}
    try:
        with open(MODEL_HOTSPOTS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_model_hotspots(data):
    tmp_path = MODEL_HOTSPOTS_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp_path, MODEL_HOTSPOTS_PATH)


def _load_model_hotspot_presets():
    if not os.path.exists(MODEL_HOTSPOT_PRESETS_PATH):
        return {}
    try:
        with open(MODEL_HOTSPOT_PRESETS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _chapter_hotspots(ch_num):
    data = _load_model_hotspots()
    items = data.get(str(ch_num), [])
    return items if isinstance(items, list) else []


def _sanitize_hotspot_preset(raw_item):
    if not isinstance(raw_item, dict):
        return None
    label = str(raw_item.get("label", "")).strip()[:24]
    title = str(raw_item.get("title", "")).strip()[:120]
    text = str(raw_item.get("text", "")).strip()[:600]
    if not title:
        return None
    return {
        "label": label,
        "title": title,
        "text": text,
    }


def _chapter_hotspot_presets(ch_num):
    data = _load_model_hotspot_presets()
    items = data.get(str(ch_num), [])
    if not isinstance(items, list):
        return []
    cleaned = []
    for raw_item in items:
        preset = _sanitize_hotspot_preset(raw_item)
        if preset:
            cleaned.append(preset)
    return cleaned


# ── Chapter 11 muscle sub-region groupings ──────────────────────────────────
# Each key is the URL slug; value has a display name, emoji, and the set of
# muscle *titles* that belong to that region (titles are unique, unlike labels).
CH11_REGIONS = {
    "head-neck": {
        "name":   "Muscles of the Head and Neck",
        "emoji":  "🗣️",
        "titles": {
            "Buccinator", "Digastric Anterior Belly", "Digastric Posterior Belly",
            "Depressor Anguli Oris", "Depressor Labii Inferioris", "Depressor Supercilii",
            "Frontalis", "Levator Labii Superioris", "Levator Labii Superioris Alaeque Nasi",
            "Platysma", "Mylohyoid", "Masseter", "Mentalis", "Nasalis", "Occipitalis",
            "Omohyoid", "Orbicularis Oris", "Orbicularis Oculi", "Procerus",
            "Splenius Capitis", "Semispinalis Capitis", "Scalenus Medius",
            "Sternohyoid", "Sternocleidomastoid", "Stylohyoid", "Levator Scapulae",
            "Temporalis", "Thyrohyoid", "Trapezius",
            "Zygomaticus Minor", "Zygomaticus Major",
        },
    },
    "trunk": {
        "name":   "Muscles of the Trunk",
        "emoji":  "🫁",
        "titles": {
            "Aponeurosis", "External Oblique", "Erector Spinae",
            "Latissimus Dorsi", "Pectoralis Major", "Rhomboids",
            "Rectus Abdominis", "Serratus Anterior",
        },
    },
    "upper-limb": {
        "name":   "Muscles of the Upper Limb",
        "emoji":  "💪",
        "titles": {
            "Anconeus", "Abductor Digiti Minimi", "Abductor Pollicis Brevis",
            "Abductor Pollicis Longus", "Brachialis", "Biceps Brachii",
            "Brachioradialis", "Coracobrachialis", "Deltoid",
            "Extensor Carpi Radialis Brevis", "Extensor Carpi Radialis Longus",
            "Extensor Carpi Ulnaris", "Extensor Digitorum", "Extensor Digiti Minimi",
            "Extensor Pollicis Brevis", "Flexor Carpi Radialis", "Flexor Carpi Ulnaris",
            "First Dorsal Interosseous", "Flexor Digitorum Superficialis",
            "Infraspinatus", "Palmaris Longus", "Pronator Teres",
            "Triceps Brachii", "Thenar Eminence", "Teres Major", "Teres Minor",
            "Triceps Tendon",
        },
    },
    "lower-limb": {
        "name":   "Muscles of the Lower Limb",
        "emoji":  "🦵",
        "titles": {
            "Abductor Hallucis", "Adductor Longus", "Adductor Magnus",
            "Biceps Femoris", "Extensor Digitorum Brevis", "Extensor Digitorum Longus",
            "Flexor Digitorum Longus", "Gracilis", "Gastrocnemius",
            "Gluteus Medius", "Gluteus Maximus", "Gastrocnemius Tendon",
            "Iliopsoas", "Iliotibial Tract", "Peroneus Brevis", "Pectineus",
            "Peroneus Longus", "Peroneus Tertius", "Rectus Femoris", "Sartorius",
            "Semitendinosus", "Semimembranosus", "Soleus", "Tibialis Anterior",
            "Tensor Fasciae Latae", "Vastus Lateralis", "Vastus Medialis",
        },
    },
}

# Lazily-computed set of anatomy chapter numbers that have ≥1 verified
# figure-matched diagram question (same filter used by the /quiz2d route).
_CHAPTER_2D_CONTENT_CACHE = None

def _chapter_2d_content():
    """Return the set of chapter nums with ≥1 verified diagram quiz question."""
    global _CHAPTER_2D_CONTENT_CACHE
    if _CHAPTER_2D_CONTENT_CACHE is not None:
        return _CHAPTER_2D_CONTENT_CACHE
    import re as _re
    _STOPWORDS_2D = {
        "muscle","muscles","bone","bones","body","cells","cell","tissue","tissues",
        "protein","proteins","fluid","fluids","structure","structures","system","systems",
        "organ","organs","blood","human","figure","anatomy","physiology","nerve","nerves",
        "following","features","involved","molecules","molecule","called","they","which",
        "function","functions","role","type","types","found","produce","produced",
        "release","released","form","forms","primary","main","major","large","small",
        "contain","contains","result","results","that","this","with","from","into",
        "about","also","only","most","more","some","both","each","have","been",
        "their","these","those","through","show","shows","shown","used","using",
    }
    def _tw(text):
        return set(w for w in _re.findall(r'\b[a-z]{4,}\b', text.lower())) - _STOPWORDS_2D
    text_index_path = os.path.join(app.root_path, "diagram_text_index.json")
    diagram_text = {}
    if os.path.exists(text_index_path):
        with open(text_index_path, encoding="utf-8") as _fi:
            diagram_text = json.load(_fi)
    _fig_pat = _re.compile(r'^FIGURE', _re.IGNORECASE)
    result = set()
    for ch_num in range(1, 29):
        qs = logic.load_chapter_questions(ch_num)
        for q in qs:
            alt = diagram_text.get(q.get("source_image", ""), "").strip()
            if not _fig_pat.match(alt):
                continue
            title_part = _re.sub(r'^FIGURE\s*[\.\d]*\s*', '', alt, flags=_re.IGNORECASE)
            m = _re.match(r'^([^.]+)', title_part)
            fig_title = m.group(1).strip() if m else ""
            ans_key  = q.get("answer", "")
            ans_text = q.get("options", {}).get(ans_key, "")
            q_text   = q.get("question", "") + " " + ans_text
            if _tw(fig_title) & _tw(q_text):
                result.add(ch_num)
                break  # found one match for this chapter, no need to check more
    _CHAPTER_2D_CONTENT_CACHE = result
    return result


def _sanitize_hotspot(raw_item, fallback_idx):
    if not isinstance(raw_item, dict):
        return None
    label = str(raw_item.get("label", "")).strip()[:24]
    title = str(raw_item.get("title", "")).strip()[:120]
    text = str(raw_item.get("text", "")).strip()[:600]
    if not title:
        return None

    def _vec3(values):
        out = []
        for value in values:
            try:
                out.append(round(float(value), 6))
            except (TypeError, ValueError):
                return None
        return out if len(out) == 3 else None

    points = []
    raw_points = raw_item.get("points")
    if isinstance(raw_points, list):
        for point_idx, raw_point in enumerate(raw_points[:25]):
            if not isinstance(raw_point, dict):
                continue
            position = _vec3(raw_point.get("position")) if isinstance(raw_point.get("position"), list) else None
            eye = _vec3(raw_point.get("eye")) if isinstance(raw_point.get("eye"), list) else None
            target = _vec3(raw_point.get("target")) if isinstance(raw_point.get("target"), list) else None
            if position is None or eye is None or target is None:
                continue
            points.append({
                "id": str(raw_point.get("id") or f"{raw_item.get('id') or f'h{fallback_idx + 1}'}-p{point_idx + 1}"),
                "position": position,
                "eye": eye,
                "target": target,
            })

    if not points:
        position = _vec3(raw_item.get("position")) if isinstance(raw_item.get("position"), list) else None
        eye = _vec3(raw_item.get("eye")) if isinstance(raw_item.get("eye"), list) else None
        target = _vec3(raw_item.get("target")) if isinstance(raw_item.get("target"), list) else None
        if position is None or eye is None or target is None:
            return None
        points.append({
            "id": f"{raw_item.get('id') or f'h{fallback_idx + 1}'}-p1",
            "position": position,
            "eye": eye,
            "target": target,
        })

    first_point = points[0]
    if not first_point:
        return None
    return {
        "id": str(raw_item.get("id") or f"h{fallback_idx + 1}"),
        "label": label,
        "title": title,
        "text": text,
        "position": first_point["position"],
        "eye": first_point["eye"],
        "target": first_point["target"],
        "points": points,
    }


def _hotspot_merge_key(raw_item):
    title = re.sub(r"\s+", " ", str((raw_item or {}).get("title", "")).strip().lower())
    if not title:
        return ""
    label = re.sub(r"\s+", " ", str((raw_item or {}).get("label", "")).strip().lower())
    return f"{label}||{title}"


def _hotspot_point_signature(point):
    return tuple(point.get("position", []) + point.get("eye", []) + point.get("target", []))


def _merge_hotspot_items(existing_item, incoming_item):
    merged_points = []
    seen = set()
    for point in (existing_item.get("points") or []) + (incoming_item.get("points") or []):
        signature = _hotspot_point_signature(point)
        if signature in seen:
            continue
        seen.add(signature)
        merged_points.append(point)

    merged = {
        "id": existing_item.get("id") or incoming_item.get("id"),
        "label": incoming_item.get("label") or existing_item.get("label") or "",
        "title": incoming_item.get("title") or existing_item.get("title") or "",
        "text": incoming_item.get("text") or existing_item.get("text") or "",
        "points": merged_points,
    }
    if merged_points:
        merged["position"] = merged_points[0]["position"]
        merged["eye"] = merged_points[0]["eye"]
        merged["target"] = merged_points[0]["target"]
    return merged


def _dedupe_hotspots(items):
    merged = []
    key_to_index = {}
    for item in items:
        key = _hotspot_merge_key(item)
        if key and key in key_to_index:
            target_index = key_to_index[key]
            merged[target_index] = _merge_hotspot_items(merged[target_index], item)
            continue
        key_to_index[key] = len(merged)
        merged.append(item)
    return merged


def _mastery_bar(correct_count, mastered, set_id="set1"):
    if mastered:
        return "MASTERED! ✅"
    threshold = logic.MASTERY_THRESHOLD.get(set_id, 3)
    filled = "●" * correct_count
    empty  = "○" * max(0, threshold - correct_count)
    return filled + empty + f"  ({correct_count}/{threshold})"


def _active_set():
    return session.get("active_set", "set1")


def _q_setid(qid):
    """For a custom quiz, look up the real chapter set_id for the given question id."""
    return session.get("quiz_qid_setid", {}).get(qid) or _active_set()


def _active_set_label():
    set_id = _active_set()
    subject = _subject()
    if set_id == "evaluation" and subject == "algebra":
        return "Algebra Evaluation Test"
    if set_id == "custom":
        chapters = session.get("quiz_custom_chapters", [])
        if chapters:
            return "🧪 Custom Mix — Ch " + ", ".join(str(c) for c in sorted(chapters))
        return "🧪 Custom Mix Quiz"
    if set_id == "review":
        return "Review Due Today"
    if set_id.startswith("ch"):
        try:
            ch_num = int(set_id[2:])
            index = _subject_chapters_index(subject)
            for ch in index:
                if ch["chapter"] == ch_num:
                    return f"Chapter {ch_num}: {ch['title']}"
        except Exception:
            pass
        return "Chapter Knowledge"
    if subject == "algebra":
        return "All Algebra Chapters"
    return SET_LABELS.get(set_id, "")


def _check_badges_session(user, questions, set_id):
    new_badges, _ = logic.check_new_badges(user, len(questions), set_id)
    result = []

    # Chapter body-part badge (awarded at 80% mastery)
    if set_id.startswith("ch"):
        try:
            ch_num = int(set_id[2:])
            if _quiz_subject() == "algebra" or _subject() == "algebra":
                body_badge = logic.check_algebra_chapter_badge(user, ch_num, questions)
            else:
                body_badge = logic.check_chapter_badge(user, ch_num)
            if body_badge:
                result.append({
                    "type":  "body_part",
                    "emoji": body_badge["emoji"],
                    "title": (f"ALGEBRA CHAPTER MASTERED: {body_badge['part'].upper()}"
                              if (_quiz_subject() == "algebra" or _subject() == "algebra")
                              else f"BODY PART UNLOCKED: {body_badge['part'].upper()}"),
                    "color": "#3a7abf" if (_quiz_subject() == "algebra" or _subject() == "algebra") else "#6b8f3e",
                    "msg":   body_badge["msg"],
                })
        except (ValueError, IndexError):
            pass

    for badge in new_badges:
        if badge == "trophy":
            result.append({"type": "trophy", "color": "#fbbf24",
                           "title": "SET TROPHY 🏆",
                           "msg": f"ALL {SET_LABELS.get(set_id, set_id).upper()} QUESTIONS MASTERED!"})
        elif badge in BADGE_DATA:
            title, color, msg = BADGE_DATA[badge]
            result.append({"type": "badge", "n": badge, "title": title, "color": color, "msg": msg})
    return result


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ LOGIN / LOGOUT â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _public_landing_response():
    """Indexable public landing page with four client-side sample questions."""
    sample_questions = list(collegeconnect.load_sample_questions())
    structured_data = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebApplication",
                "name": collegeconnect.LANDING_HEADLINE,
                "url": collegeconnect.PUBLIC_CANONICAL_URL,
                "applicationCategory": "EducationalApplication",
                "operatingSystem": "Any",
                "description": collegeconnect.LANDING_SUBHEAD,
                "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
            },
            {
                "@type": "Quiz",
                "name": collegeconnect.LANDING_HEADLINE,
                "about": "Anatomy and Physiology",
                "educationalLevel": "Undergraduate",
                "numberOfQuestions": len(sample_questions),
                "hasPart": [
                    {
                        "@type": "Question",
                        "name": item["question"],
                        "eduQuestionType": "Multiple choice",
                    }
                    for item in sample_questions
                ],
            },
        ],
    }
    response = app.make_response(
        render_template(
            "public_landing.html",
            landing_headline=collegeconnect.LANDING_HEADLINE,
            landing_subhead=collegeconnect.LANDING_SUBHEAD,
            landing_sample_prompt=collegeconnect.LANDING_SAMPLE_PROMPT,
            landing_gate_cta=collegeconnect.LANDING_GATE_CTA,
            canonical_url=collegeconnect.PUBLIC_CANONICAL_URL,
            sample_questions=sample_questions,
            structured_data=structured_data,
        )
    )
    response.headers["Cache-Control"] = "public, max-age=120"
    return response


@app.route("/")
def index():
    """Public landing page for visitors; logged-in students go to their dashboard."""
    qa_raw = (request.args.get("qa") or "").strip().lower()
    if not _has_app_access():
        if qa_raw in {"1", "true", "yes", "on"}:
            session["qa_lead"] = True
            return redirect(url_for("access_login", next=request.full_path, qa="1"))
        return _public_landing_response()
    if session.get("username"):
        return redirect(url_for("home"))
    if not session.get("subject"):
        return render_template("subject_select.html")
    return redirect(url_for("login"))


@app.route("/practice")
def public_practice():
    """Dedicated public practice URL that mirrors the logged-out landing page."""
    if session.get("username"):
        return redirect(url_for("home"))
    if _has_app_access():
        if not session.get("subject"):
            return render_template("subject_select.html")
        return redirect(url_for("login"))
    return _public_landing_response()


@app.route("/robots.txt")
def robots_txt():
    """Allow the public landing page and keep authenticated areas out of the index."""
    body = "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            "Disallow: /admin/",
            "Disallow: /api/",
            "Disallow: /exam/",
            "Disallow: /progress",
            "Disallow: /stats",
            "Disallow: /home",
            "Disallow: /chapters",
            "Disallow: /review",
            "Disallow: /quiz",
            "Disallow: /login",
            "Sitemap: https://ap.collegeconnect.biz/sitemap.xml",
            "",
        ]
    )
    response = app.make_response(body)
    response.headers["Content-Type"] = "text/plain; charset=utf-8"
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@app.route("/sitemap.xml")
def sitemap_xml():
    """Public sitemap listing the indexable landing page."""
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url>\n"
        f"    <loc>{collegeconnect.PUBLIC_CANONICAL_URL}</loc>\n"
        "  </url>\n"
        "</urlset>\n"
    )
    response = app.make_response(body)
    response.headers["Content-Type"] = "application/xml; charset=utf-8"
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@app.route("/access", methods=["GET", "POST"])
def access_login():
    error = None
    next_url = _safe_next_url(request.values.get("next"), url_for("index"))
    qa_mode = _qa_lead_requested()
    attribution = _remember_attribution(request.values)
    now_ts = int(time.time())
    lock_until = int(session.get("app_access_lock_until", 0) or 0)
    lock_remaining = max(0, lock_until - now_ts)
    username_value = ""
    email_value = ""
    career_interest_value = ""

    if request.method == "POST":
        username_value = request.form.get("username", "").strip()
        email_value = leads.normalize_email(request.form.get("email", ""))
        career_interest_value = leads.canonicalize_career_interest(
            request.form.get("career_interest", "")
        )
        if lock_remaining > 0:
            mins, secs = divmod(lock_remaining, 60)
            error = f"Too many failed attempts. Try again in {mins}m {secs:02d}s."
        else:
            username = username_value
            password = request.form.get("password", "")
            if username.lower() != APP_ACCESS_USERNAME.lower() or password != APP_ACCESS_PASSWORD:
                fail_count = int(session.get("app_access_fail_count", 0) or 0) + 1
                session["app_access_fail_count"] = fail_count
                attempts_left = max(0, APP_ACCESS_MAX_FAILS - fail_count)
                if fail_count >= APP_ACCESS_MAX_FAILS:
                    session["app_access_lock_until"] = now_ts + APP_ACCESS_LOCK_SECONDS
                    mins, secs = divmod(APP_ACCESS_LOCK_SECONDS, 60)
                    error = f"Too many failed attempts. Try again in {mins}m {secs:02d}s."
                else:
                    plural = "attempt" if attempts_left == 1 else "attempts"
                    error = f"Incorrect username or password. {attempts_left} {plural} remaining."
            elif email_value and not leads.is_valid_email(email_value):
                error = "Enter a valid email address to unlock the app."
            else:
                session.permanent = True
                session["app_access_granted"] = True
                session.pop("app_access_fail_count", None)
                session.pop("app_access_lock_until", None)
                if email_value:
                    session["lead_email"] = email_value
                    _capture_lead_safely(
                        email_value,
                        career_interest_value,
                        consent_text_version=leads.CONSENT_TEXT_VERSION,
                        consent_text_sha256=leads.CONSENT_TEXT_SHA256,
                        consent_at=leads.utc_now_iso(),
                        is_test=qa_mode,
                        attribution=_session_attribution(),
                    )
                else:
                    session.pop("lead_email", None)
                session.pop("lead_attribution", None)
                return redirect(next_url)

    if lock_remaining <= 0 and lock_until:
        session.pop("app_access_lock_until", None)

    lock_remaining = max(0, int(session.get("app_access_lock_until", 0) or 0) - int(time.time()))
    return render_template(
        "access_login.html",
        error=error,
        next_url=next_url,
        lock_remaining=lock_remaining,
        username_value=username_value,
        email_value=email_value,
        career_interest_value=career_interest_value,
        career_interest_choices=leads.CAREER_INTERESTS,
        qa_mode=qa_mode,
        attribution=attribution,
        google_sso_url=_google_sso_start_url(request.values.get("next")),
    )


@app.route("/api/leads", methods=["GET", "POST"])
def api_leads():
    """Save a tagged lead. Requires an app or admin session and a CSRF token."""
    if not (_has_app_access() or _has_admin_access()):
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    if request.method == "GET":
        return jsonify({"ok": True, "csrf_token": _csrf_token()})
    if _lead_api_payload_too_large():
        return jsonify({"ok": False, "error": "payload_too_large"}), 413
    if _lead_api_rate_limited():
        return jsonify({"ok": False, "error": "rate_limited"}), 429
    if not _origin_ok() or not _csrf_ok():
        return jsonify({"ok": False, "error": "csrf"}), 403

    payload = request.get_json(silent=True) if request.is_json else None
    if not isinstance(payload, dict):
        payload = request.form
    email = leads.normalize_email(payload.get("email", ""))
    career_interest = payload.get("career_interest", "")
    if not leads.is_valid_email(email):
        return jsonify({"ok": False, "error": "invalid_email"}), 400

    if not _is_admin_user():
        own_email = leads.normalize_email(session.get("lead_email") or "")
        if not own_email or email != own_email:
            return jsonify({"ok": False, "error": "forbidden"}), 403

    admin_session = _is_admin_user()
    if admin_session:
        consent_version = payload.get("consent_text_version")
        consent_sha = payload.get("consent_text_sha256")
        consent_at = payload.get("consent_at")
        is_test = payload.get("is_test")
        allow_is_test_override = True
    else:
        consent_version = None
        consent_sha = None
        consent_at = None
        is_test = True if session.get("qa_lead") else None
        allow_is_test_override = False
    record = _capture_lead_safely(
        email,
        career_interest,
        consent_text_version=consent_version,
        consent_text_sha256=consent_sha,
        consent_at=consent_at,
        is_test=is_test,
        allow_is_test_override=allow_is_test_override,
        attribution=_attribution_from_mapping(payload),
    )
    if not record:
        stored = leads.get_lead(email)
        if not stored:
            return jsonify({"ok": False, "error": "save_failed"}), 500
        record = stored
    if not _is_admin_user():
        session["lead_email"] = email
        own_record = {
            "email": record.get("email"),
            "career_interest": record.get("career_interest"),
            "source": record.get("source"),
            "tags": record.get("tags"),
            "engagement_level": record.get("engagement_level"),
            "visit_count": record.get("visit_count"),
            "created_at": record.get("created_at"),
            "last_seen_at": record.get("last_seen_at"),
            "forwarded_status": record.get("forwarded_status"),
        }
        return jsonify({"ok": True, "lead": own_record})
    session["lead_email"] = email
    return jsonify({"ok": True, "lead": record})


FUNNEL_API_MAX_BYTES = 1024
FUNNEL_API_RATE_LIMIT = 20
FUNNEL_API_RATE_WINDOW_SECONDS = 60
FUNNEL_API_HITS_CAP = 500
_FUNNEL_API_HITS = {}
_FUNNEL_API_HITS_LOCK = threading.Lock()
_FUNNEL_ALLOWED_KEYS = {"event_name", "chapter_or_context", "csrf_token"}


def reset_funnel_api_rate_limit():
    with _FUNNEL_API_HITS_LOCK:
        _FUNNEL_API_HITS.clear()


def _funnel_api_client_key():
    username = (session.get("username") or "").strip().lower() or "anon"
    ip = request.remote_addr or "unknown"
    return f"{username}|{ip}"


def _evict_funnel_api_hits_locked(now):
    stale = [
        item for item, stamps in _FUNNEL_API_HITS.items()
        if not any(now - stamp < FUNNEL_API_RATE_WINDOW_SECONDS for stamp in stamps)
    ]
    for item in stale:
        _FUNNEL_API_HITS.pop(item, None)
    overflow = len(_FUNNEL_API_HITS) - FUNNEL_API_HITS_CAP
    if overflow > 0:
        oldest = sorted(
            _FUNNEL_API_HITS.items(),
            key=lambda pair: max(pair[1]) if pair[1] else 0,
        )
        for item, _stamps in oldest[:overflow]:
            _FUNNEL_API_HITS.pop(item, None)


def _funnel_api_rate_limited():
    now = time.time()
    key = _funnel_api_client_key()
    with _FUNNEL_API_HITS_LOCK:
        hits = [stamp for stamp in _FUNNEL_API_HITS.get(key, []) if now - stamp < FUNNEL_API_RATE_WINDOW_SECONDS]
        if len(hits) >= FUNNEL_API_RATE_LIMIT:
            _FUNNEL_API_HITS[key] = hits
            _evict_funnel_api_hits_locked(now)
            return True
        hits.append(now)
        _FUNNEL_API_HITS[key] = hits
        _evict_funnel_api_hits_locked(now)
        return False


def _funnel_api_read_body():
    """Return (raw_bytes, too_large). Never buffers more than MAX+1 bytes."""
    length = request.content_length
    if length is not None and length > FUNNEL_API_MAX_BYTES:
        return b"", True
    if length is None:
        raw = request.stream.read(FUNNEL_API_MAX_BYTES + 1) or b""
    else:
        raw = request.get_data(cache=True) or b""
        if len(raw) > FUNNEL_API_MAX_BYTES:
            return raw, True
    if len(raw) > FUNNEL_API_MAX_BYTES:
        return raw[: FUNNEL_API_MAX_BYTES + 1], True
    request._cached_data = raw
    return raw, False


def _funnel_api_payload(raw):
    if request.is_json or (request.content_type or "").startswith("application/json"):
        try:
            payload = json.loads(raw.decode("utf-8") or "null")
        except Exception:
            payload = None
        if isinstance(payload, dict):
            return payload
    if request.form:
        return request.form.to_dict()
    return {}


def _funnel_csrf_ok(payload):
    expected = session.get("csrf_token") or ""
    provided = (
        request.headers.get("X-CSRF-Token")
        or (payload.get("csrf_token") if isinstance(payload, dict) else "")
        or request.form.get("csrf_token")
        or ""
    )
    if not expected or not provided:
        return False
    return hmac.compare_digest(str(provided), str(expected))


def _no_store_json(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@app.route("/api/funnel-event", methods=["POST"])
def api_funnel_event():
    """Record a zero-PII CollegeConnect CTA click. Rejects identity fields."""
    if not session.get("username"):
        return _no_store_json({"ok": False, "error": "login_required"}, 401)
    raw, too_large = _funnel_api_read_body()
    if too_large:
        return _no_store_json({"ok": False, "error": "too_large"}, 413)
    if _funnel_api_rate_limited():
        return _no_store_json({"ok": False, "error": "rate_limited"}, 429)
    payload = _funnel_api_payload(raw)
    if not _origin_ok() or not _funnel_csrf_ok(payload):
        return _no_store_json({"ok": False, "error": "csrf"}, 403)

    if funnel.payload_contains_pii(payload):
        return _no_store_json({"ok": False, "error": "pii_rejected"}, 400)
    extra = set(payload.keys()) - _FUNNEL_ALLOWED_KEYS
    if extra:
        return _no_store_json({"ok": False, "error": "unexpected_fields"}, 400)

    event_name = str(payload.get("event_name") or "").strip()
    if event_name not in funnel.CLIENT_EVENTS:
        return _no_store_json({"ok": False, "error": "invalid_event"}, 400)
    context = funnel.normalize_client_context(payload.get("chapter_or_context") or "cta_footer")
    if not context:
        return _no_store_json({"ok": False, "error": "invalid_context"}, 400)
    if not funnel.record_event_safely(event_name, context):
        return _no_store_json({"ok": False, "error": "save_failed"}, 500)
    return _no_store_json({"ok": True})


@app.route("/admin/funnel/summary")
def admin_funnel_summary():
    if not _is_admin_user():
        return _no_store_json({"ok": False, "error": "forbidden"}, 403)
    summary = funnel.summarize_events()
    return _no_store_json({"ok": True, "counts": summary})


SHARE_API_MAX_BYTES = 2048
SHARE_CREATE_RATE_LIMIT = 20
SHARE_CREATE_RATE_WINDOW_SECONDS = 60
_SHARE_CREATE_HITS = {}
_SHARE_CREATE_HITS_LOCK = threading.Lock()


def reset_share_create_rate_limit():
    with _SHARE_CREATE_HITS_LOCK:
        _SHARE_CREATE_HITS.clear()


SHARE_CREATE_HITS_CAP = 500


def _evict_share_create_hits_locked(now):
    stale = [
        hit_key for hit_key, hit_stamps in _SHARE_CREATE_HITS.items()
        if not hit_stamps or now - hit_stamps[-1] >= SHARE_CREATE_RATE_WINDOW_SECONDS
    ]
    for hit_key in stale:
        _SHARE_CREATE_HITS.pop(hit_key, None)
    overflow = len(_SHARE_CREATE_HITS) - SHARE_CREATE_HITS_CAP
    if overflow > 0:
        oldest = sorted(
            _SHARE_CREATE_HITS.items(),
            key=lambda item: item[1][-1] if item[1] else 0,
        )
        for hit_key, _stamps in oldest[:overflow]:
            _SHARE_CREATE_HITS.pop(hit_key, None)


def _share_create_rate_limited():
    username = str(session.get("username") or "").strip().lower() or "anon"
    key = f"{username}|{request.remote_addr or ''}"
    now = time.time()
    with _SHARE_CREATE_HITS_LOCK:
        stamps = [stamp for stamp in _SHARE_CREATE_HITS.get(key, []) if now - stamp < SHARE_CREATE_RATE_WINDOW_SECONDS]
        if len(stamps) >= SHARE_CREATE_RATE_LIMIT:
            _SHARE_CREATE_HITS[key] = stamps
            _evict_share_create_hits_locked(now)
            return True
        stamps.append(now)
        _SHARE_CREATE_HITS[key] = stamps
        if len(_SHARE_CREATE_HITS) > SHARE_CREATE_HITS_CAP:
            _evict_share_create_hits_locked(now)
        return False


def _share_api_read_body():
    """Return (raw_bytes, too_large). Never buffers more than MAX+1 bytes."""
    length = request.content_length
    if length is not None and length > SHARE_API_MAX_BYTES:
        return b"", True
    if length is None:
        raw = request.stream.read(SHARE_API_MAX_BYTES + 1) or b""
    else:
        raw = request.get_data(cache=True) or b""
        if len(raw) > SHARE_API_MAX_BYTES:
            return raw, True
    if len(raw) > SHARE_API_MAX_BYTES:
        return raw[: SHARE_API_MAX_BYTES + 1], True
    request._cached_data = raw
    return raw, False


def _share_api_payload(raw):
    if request.is_json or (request.content_type or "").startswith("application/json"):
        try:
            payload = json.loads((raw or b"").decode("utf-8") or "null")
        except Exception:
            payload = None
        if isinstance(payload, dict):
            return payload
        return {}
    if request.form:
        return request.form.to_dict()
    return {}


def _clear_exam_and_share_session():
    session.pop("exam_id", None)
    session.pop("last_quiz_share", None)


def _quiz_share_owner_ok(snapshot):
    if not isinstance(snapshot, dict):
        return False
    owner = str(snapshot.get("username") or "").strip().lower()
    current = str(session.get("username") or "").strip().lower()
    return bool(owner) and bool(current) and owner == current


def _share_payload_from_server(kind, chapter=None):
    kind = str(kind or "").strip().lower()
    if kind not in shares.ALLOWED_KINDS:
        return None
    progress, user = _get_user()
    if not user or _subject() == "algebra":
        return None
    if kind == "exam":
        state = get_exam_state() or {}
        result = state.get("result") if isinstance(state, dict) else None
        if not isinstance(result, dict):
            return None
        return shares.build_share_payload(
            "exam",
            "Timed Exam",
            score=result.get("score"),
            total=result.get("total"),
            pct=result.get("pct"),
            questions=result.get("total"),
        )
    if kind == "quiz":
        snapshot = session.get("last_quiz_share")
        if not _quiz_share_owner_ok(snapshot):
            session.pop("last_quiz_share", None)
            return None
        return shares.build_share_payload(
            "quiz",
            snapshot.get("label") or "Quiz session",
            score=snapshot.get("score"),
            total=snapshot.get("total"),
            pct=snapshot.get("pct"),
            mastered=snapshot.get("mastered"),
            questions=snapshot.get("questions") or snapshot.get("total"),
        )
    if kind == "chapter":
        try:
            ch_num = int(chapter)
        except (TypeError, ValueError):
            return None
        rows = {row["chapter"]: row for row in logic.chapter_mastery_rows(user)}
        row = rows.get(ch_num)
        if not row:
            return None
        title = row.get("title") or f"Chapter {ch_num}"
        return shares.build_share_payload(
            "chapter",
            f"Chapter {ch_num}: {title}",
            score=row.get("mastered"),
            total=row.get("available"),
            pct=row.get("mastery_pct"),
            mastered=row.get("mastered"),
            questions=row.get("available"),
        )
    rows = logic.chapter_mastery_rows(user)
    mastered = sum(int(row.get("mastered") or 0) for row in rows)
    available = sum(int(row.get("available") or 0) for row in rows)
    pct = int(round((mastered / available) * 100)) if available else 0
    attempted = sum(1 for row in rows if row.get("has_progress"))
    return shares.build_share_payload(
        "progress",
        "Chapter mastery",
        score=mastered,
        total=available,
        pct=pct,
        mastered=mastered,
        questions=available or attempted,
    )


def _share_public_url(token):
    query = shares.share_referral_query(token)
    return url_for("share_landing", token=token, **query, _external=False)


@app.route("/share/<token>")
def share_landing(token):
    record = shares.get_share(token)
    view = shares.public_share_view(record) if record else None
    if not view or not view.get("token"):
        response = app.response_class(
            render_template("share_missing.html"),
            status=404,
        )
        response.headers["Cache-Control"] = "no-store"
        return response
    access_args = shares.share_referral_query(view["token"])
    cta_url = url_for("access_login", **access_args)
    response = app.response_class(
        render_template(
            "share_card.html",
            card=view,
            cta_url=cta_url,
            public_host=shares.PUBLIC_BASE_HOST,
        )
    )
    response.headers["Cache-Control"] = "public, max-age=300"
    response.headers["X-Robots-Tag"] = "noindex"
    return response


@app.route("/api/share", methods=["POST"])
def api_create_share():
    if not session.get("username"):
        return _no_store_json({"ok": False, "error": "login_required"}, 401)
    if _subject() == "algebra":
        return _no_store_json({"ok": False, "error": "algebra_isolated"}, 403)
    raw, too_large = _share_api_read_body()
    if too_large:
        return _no_store_json({"ok": False, "error": "too_large"}, 413)
    if _share_create_rate_limited():
        return _no_store_json({"ok": False, "error": "rate_limited"}, 429)
    payload = _share_api_payload(raw)
    if not _origin_ok() or not _funnel_csrf_ok(payload):
        return _no_store_json({"ok": False, "error": "csrf"}, 403)
    kind = str(payload.get("kind") or "").strip().lower()
    built = _share_payload_from_server(kind, chapter=payload.get("chapter"))
    if not built:
        return _no_store_json({"ok": False, "error": "unavailable"}, 400)
    try:
        record = shares.create_share(built)
    except Exception:
        app.logger.exception("Share card create failed")
        return _no_store_json({"ok": False, "error": "save_failed"}, 500)
    view = shares.public_share_view(record)
    share_path = _share_public_url(record["token"])
    return _no_store_json({
        "ok": True,
        "token": record["token"],
        "url": share_path,
        "card": {
            "kind": view["kind"],
            "label": view["label"],
            "score": view["score"],
            "total": view["total"],
            "pct": view["pct"],
            "mastered": view["mastered"],
            "questions": view["questions"],
        },
    })


@app.route("/admin/engagement/summary")
def admin_engagement_summary():
    denied = _admin_json_denied()
    if denied:
        return denied
    include_raw = (request.args.get("include_test") or "").strip().lower()
    include_test = include_raw in {"1", "true", "yes", "on"}
    try:
        summary = engagement.build_engagement_summary(include_test=include_test)
    except Exception:
        app.logger.exception("Engagement summary failed")
        summary = engagement.build_engagement_summary(include_test=False, progress_file="")
    return _no_store_json({"ok": True, "summary": summary})


@app.route("/admin/access", methods=["GET", "POST"])
def admin_access_login():
    error = None
    next_url = _safe_next_url(request.values.get("next"), default="/admin/leads")
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if username.lower() != ADMIN_ACCESS_USERNAME.lower() or password != ADMIN_ACCESS_PASSWORD:
            error = "Incorrect admin username or password."
        else:
            session.permanent = True
            session["admin_access_granted"] = True
            session["username"] = ADMIN_ACCESS_USERNAME
            return redirect(next_url)
    return render_template("admin_access_login.html", error=error, next_url=next_url)


@app.route("/admin/auto-login")
def admin_auto_login():
    """One-click admin login via the shared ADMIN_AUTO_LOGIN_TOKEN (used by the collegeconnect.biz admin page).
    Disabled when ADMIN_AUTO_LOGIN_TOKEN is not set.
    """
    token = request.args.get("token", "")
    if _admin_token_ok(token):
        session.permanent = True
        session["admin_access_granted"] = True
        session["username"] = ADMIN_ACCESS_USERNAME
        return redirect(url_for("admin_panel"))
    return redirect(url_for("admin_access_login"))


@app.route("/subject/<name>")
def set_subject(name):
    """Set the active subject and redirect to login."""
    if name in ("anatomy", "algebra"):
        session["subject"] = name
        for key in ["active_set", "quiz_subject", "quiz_ch_num", "quiz_custom_chapters", "quiz_qid_setid"]:
            session.pop(key, None)
        _clear_exam_and_share_session()
    return redirect(url_for("login"))


@app.route("/sso")
def sso_login():
    """Signed SSO handoff from College Connect to auto-select the matching A&P student profile."""
    fail_redirect = _sso_secure_response(
        redirect(url_for("access_login", next=url_for("login")))
    )
    payload = _verify_ap_sso_token(request.args.get("token", ""))
    if not payload:
        return fail_redirect

    display_name = payload.get("name", "").strip()
    canonical_user_key = (payload.get("user_key") or "").strip().lower()
    if not display_name or not canonical_user_key:
        return fail_redirect
    if not _consume_sso_nonce(payload.get("nonce"), payload.get("exp")):
        return fail_redirect

    progress = _progress()
    users = progress.setdefault("users", {}) if isinstance(progress, dict) else {}
    target_key = _resolve_sso_profile_key(users, canonical_user_key)
    if not target_key:
        return fail_redirect

    existing = users.get(target_key)
    if isinstance(existing, dict) and existing.get("blocked"):
        return fail_redirect

    user = logic.get_user(progress, target_key)
    if user.get("blocked"):
        return fail_redirect
    user["display_name"] = display_name
    user["sso_user_key"] = canonical_user_key
    _save(progress)

    session.permanent = True
    session["app_access_granted"] = True
    _clear_exam_and_share_session()
    session["username"] = target_key
    if not session.get("subject"):
        session["subject"] = "anatomy"

    _sync_avatar_from_google_photo(target_key, payload.get("picture", ""))
    next_url = _safe_next_url(request.args.get("next"), default=url_for("home"))
    return _sso_secure_response(redirect(next_url))


@app.route("/switch-to-algebra")
def switch_to_algebra():
    """Switch to algebra subject (requires algebra_access permission)."""
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if not user.get("algebra_access"):
        return redirect(url_for("home"))
    session["subject"] = "algebra"
    for key in ["active_set", "quiz_subject", "quiz_ch_num", "quiz_custom_chapters", "quiz_qid_setid"]:
        session.pop(key, None)
    _clear_exam_and_share_session()
    return redirect(url_for("home"))


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            error = "Please enter your name."
        else:
            progress = _progress()
            logic.get_user(progress, name)
            # Check blocked status
            ukey = name.lower().strip()
            if progress["users"].get(ukey, {}).get("blocked"):
                error = "This account has been suspended. Please contact your instructor."
            else:
                _save(progress)
                _clear_exam_and_share_session()
                session["username"] = name
                return redirect(url_for("home"))
    progress = _progress()
    user_tmp = None
    if session.get("username"):
        user_tmp = logic.get_user(progress, session["username"])
    subj = _subject()
    default_quote = ("The human body is a masterpiece. Let\u2019s learn it.", "A&P Practice App") if subj == "anatomy" else ("Algebra is the poetry of reason.", "Sophie Germain")
    quote, src = logic.get_quote(user_tmp or {}, "general") if user_tmp else default_quote
    if user_tmp:
        _save(progress)
    saved_users = logic.list_users()
    return render_template("login.html", quote=quote, src=src, error=error,
                           saved_users=saved_users, subject=subj)


@app.route("/pick/<path:name>")
def pick_user(name):
    """One-tap login for an existing saved user."""
    name = name.strip()
    if not name:
        return redirect(url_for("login"))
    progress = _progress()
    logic.get_user(progress, name)
    ukey = name.lower().strip()
    if progress["users"].get(ukey, {}).get("blocked"):
        return redirect(url_for("login"))
    _save(progress)
    _clear_exam_and_share_session()
    session["username"] = name
    return redirect(url_for("home"))


@app.route("/logout")
def logout():
    _clear_user_session()
    return redirect(url_for("index"))


@app.route("/admin/passages", methods=["GET", "POST"])
def admin_passages():
    access_redirect = _require_admin_access()
    if access_redirect:
        return access_redirect

    status = None
    status_kind = "success"
    applied_updates = []
    parse_errors = []
    raw_input = ""

    if request.method == "POST":
        raw_input = request.form.get("updates", "")
        new_updates, parse_errors = _parse_passage_updates(raw_input)
        if not new_updates and not parse_errors:
            status_kind = "error"
            status = "No passage updates were detected."
        elif parse_errors:
            status_kind = "error"
            status = "Some updates could not be parsed."
        else:
            overrides = logic.load_passage_overrides().copy()
            overrides.update(new_updates)
            logic.save_passage_overrides(overrides)
            applied_updates = sorted(new_updates.keys())
            status = f"Applied {len(applied_updates)} passage override(s)."
            raw_input = ""

    overrides = logic.load_passage_overrides()
    return render_template(
        "admin_passages.html",
        status=status,
        status_kind=status_kind,
        applied_updates=applied_updates,
        parse_errors=parse_errors,
        raw_input=raw_input,
        override_count=len(overrides),
    )


# ── Avatar file serving ──────────────────────────────────────────────────────

@app.route("/avatars/<username>.<ext>")
def avatar_file(username, ext):
    from flask import send_from_directory
    return send_from_directory(AVATARS_DIR, f"{username}.{ext}")


# ── Profile page ─────────────────────────────────────────────────────────────

@app.route("/profile")
def profile():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    return render_template("profile.html",
                           display_name=user.get("display_name", ""),
                           set_label=_active_set_label())


@app.route("/config/upload_photo", methods=["POST"])
def upload_photo():
    if not session.get("username"):
        return redirect(url_for("login"))
    username = session["username"]
    if "photo" not in request.files:
        return redirect(url_for("profile"))
    f = request.files["photo"]
    if not f or not f.filename or not _allowed_photo(f.filename):
        return redirect(url_for("profile"))
    ext = secure_filename(f.filename).rsplit(".", 1)[-1].lower()
    # Remove old avatars for this user
    for old_ext in _PHOTO_EXTS:
        old = os.path.join(AVATARS_DIR, f"{username}.{old_ext}")
        if os.path.exists(old):
            os.remove(old)
    save_path = os.path.join(AVATARS_DIR, f"{username}.{ext}")
    f.save(save_path)
    return redirect(url_for("profile"))


@app.route("/config/remove_photo", methods=["POST"])
def remove_photo():
    if not session.get("username"):
        return redirect(url_for("login"))
    username = session["username"]
    for ext in _PHOTO_EXTS:
        path = os.path.join(AVATARS_DIR, f"{username}.{ext}")
        if os.path.exists(path):
            os.remove(path)
    return redirect(url_for("profile"))



# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ HOME â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/home")
def home():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    subj = _subject()

    if subj == "algebra":
        alg = user.setdefault("algebra", logic._empty_algebra_data())
        new_ranks    = logic.check_algebra_rank_up(alg)
        quote, src   = logic.get_quote(alg, "general")
        body_progress = logic.get_algebra_body_progress(alg)
        earned_badges = alg.get("chapter_badges", [])
        ch_index      = logic.load_algebra_chapters_index()
        chapters_prog = alg.get("chapters", {})
        ch_preview    = []
        for ch in ch_index:
            ch_num   = ch["chapter"]
            ch_key   = f"ch{ch_num:02d}"
            sd       = chapters_prog.get(ch_key, {})
            q_st     = sd.get("questions", {})
            mastered = sum(1 for s in q_st.values() if s.get("mastered"))
            total    = ch.get("count", 0)
            badge_target = _chapter_badge_target(total, "algebra")
            info     = logic.ALGEBRA_CHAPTER_BADGES.get(ch_num, ("?", "\u2753", "", ""))
            ch_preview.append({
                "chapter":      ch_num,
                "title":        ch["title"],
                "emoji":        ch.get("emoji", info[1]),
                "pct":          int(mastered / total * 100) if total else 0,
                "count":        total,
                "mastered":     mastered,
                "badge_target": badge_target,
                "part":         info[0],
                "badge_earned":  ch_num in earned_badges,
            })
        _save(progress)
        rank         = alg.get("current_rank", "Algebra Apprentice")
        rank_icon    = logic.ALGEBRA_RANK_ICONS.get(rank, "\U0001f4d0")
        daily_streak = alg.get("daily_streak", 0)
        return render_template("home_algebra.html",
            display_name=user["display_name"],
            rank=rank, rank_icon=rank_icon,
            belt=alg.get("belt_earned", False),
            body_progress=body_progress,
            ch_preview=ch_preview,
            quote=quote, src=src,
            new_ranks=new_ranks,
            daily_streak=daily_streak)

    # ── Anatomy (default) ─────────────────────────────────────────────────
    new_ranks = logic.check_rank_up(user)
    logic.check_final_exam_unlock(user)

    quote, src = logic.get_quote(user, "general")

    # Body progress + chapter preview for home page
    body_progress  = logic.get_body_progress(user)
    earned_badges  = user.get("chapter_badges", [])
    ch_index       = logic.load_chapters_index()
    chapters_prog  = user.get("chapters", {})
    ch_preview     = []
    for ch in ch_index:
        ch_num  = ch["chapter"]
        ch_key  = f"ch{ch_num:02d}"
        sd      = chapters_prog.get(ch_key, {})
        q_st    = sd.get("questions", {})
        mastered = sum(1 for s in q_st.values() if s.get("mastered"))
        total    = ch.get("count", 0)
        badge_target = _chapter_badge_target(total, "anatomy")
        info     = logic.CHAPTER_BADGES.get(ch_num, ("?", "\u2753", ""))
        ch_preview.append({
            "chapter":     ch_num,
            "title":       ch["title"],
            "pct":         int(mastered / total * 100) if total else 0,
            "count":       total,
            "mastered":    mastered,
            "badge_target": badge_target,
            "part":        info[0],
            "emoji":       info[1],
            "badge_earned": ch_num in earned_badges,
        })

    _save(progress)

    rank        = user.get("current_rank", "Pre-Physical Therapist Assistant")
    rank_icon   = RANK_ICONS.get(rank, "")
    daily_streak = user.get("daily_streak", 0)
    due_reviews = logic.get_due_reviews(user)
    due_reviews["batch_limit"] = REVIEW_BATCH_LIMIT
    if due_reviews.get("due_count", 0) > REVIEW_BATCH_LIMIT:
        due_reviews["batch_note"] = (
            f"Reviewing next {REVIEW_BATCH_LIMIT} of {due_reviews['due_count']} due"
        )
    else:
        due_reviews["batch_note"] = None

    return render_template("home.html",
        display_name=user["display_name"],
        rank=rank,
        rank_icon=rank_icon,
        belt=user.get("belt_earned", False),
        body_progress=body_progress,
        ch_preview=ch_preview,
        quote=quote, src=src,
        new_ranks=new_ranks,
        daily_streak=daily_streak,
        due_reviews=due_reviews,
        study_summary=logic.study_dashboard_summary(user),
        weakest_chapter=logic.pick_weakest_chapter(user),
        algebra_access=user.get("algebra_access", False) or _is_admin_user(),
        total_oian_muscles=len(logic.OIAN_MUSCLES))


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ SELECT SET â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/select_set/<set_id>")
def select_set(set_id):
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if set_id == "final_exam" and not user["final_exam"].get("unlocked"):
        return redirect(url_for("home"))
    session["active_set"] = set_id
    return redirect(url_for("setup"))


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ SETUP â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/setup", methods=["GET", "POST"])
def setup():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    set_id = _active_set()

    # Final Exam: skip setup
    if set_id == "final_exam":
        fe = user["final_exam"]
        if not fe.get("unlocked"):
            return redirect(url_for("home"))
        all_q = logic.load_all_questions()
        q_ids = fe.get("question_ids", [])
        if not q_ids:
            q_ids = logic.build_final_exam(user, all_q)
            _save(progress)
        all_flat = [q for qs in all_q.values() for q in qs]
        q_map       = {q["id"]: q for q in all_flat}
        session_qs  = [q_map[qid] for qid in q_ids if qid in q_map]
        logic.update_streak(user, set_id="set1")
        _save(progress)
        session["quiz_q_ids"]     = [q["id"] for q in session_qs]
        session["quiz_index"]     = 0
        session["quiz_score"]     = 0
        session["quiz_log"]       = []
        session["quiz_timer"]     = 0
        session["quiz_state"]     = "asking"
        session["quiz_feedback"]  = None
        session["quiz_wrong_ans"] = None
        _quiz_started("final_exam")
        return redirect(url_for("prequiz"))

    questions = logic.load_questions(set_id)
    topics    = logic.get_topics(questions)

    if request.method == "POST":
        q_count         = int(request.form.get("q_count", 10))
        timer_seconds   = int(request.form.get("timer_seconds", 0))
        selected_topics = request.form.getlist("topics")
        incl_mastered   = "incl_mastered" in request.form

        if not selected_topics:
            return render_template("setup.html", topics=topics,
                                   set_label=_active_set_label(),
                                   error="Please select at least one topic.")

        session_qs = logic.get_session_questions(
            user, questions, q_count, set_id=set_id,
            topics=selected_topics, include_mastered=incl_mastered)

        if not session_qs:
            return render_template("setup.html", topics=topics,
                                   set_label=_active_set_label(),
                                   error="No questions found. Try different filters or enable 'Include mastered'.")

        logic.update_streak(user, set_id=set_id)
        logic.update_global_streak(user)
        _save(progress)

        session["quiz_q_ids"]     = [q["id"] for q in session_qs]
        session["quiz_index"]     = 0
        session["quiz_score"]     = 0
        session["quiz_log"]       = []
        session["quiz_timer"]     = timer_seconds
        session["quiz_state"]     = "asking"
        session["quiz_feedback"]  = None
        session["quiz_wrong_ans"] = None
        _quiz_started(set_id if set_id in {"set1", "set2", "set3"} else "quiz")
        return redirect(url_for("prequiz"))

    return render_template("setup.html", topics=topics,
                           set_label=_active_set_label(), error=None)


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ PRE-QUIZ â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/quiz/ready")
def prequiz():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if not session.get("quiz_q_ids"):
        return redirect(url_for("setup"))
    quote_user = _eff_user(user) if _quiz_subject() == "algebra" else user
    quote, src = logic.get_quote(quote_user, "pre")
    _save(progress)
    active = _active_set()
    ch_num = int(active[2:]) if active and active.startswith("ch") and active[2:].isdigit() else None
    return render_template("prequiz.html",
        quote=quote, src=src,
        set_label=_active_set_label(),
        q_count=len(session.get("quiz_q_ids", [])),
        ch_num=ch_num,
        review_note=session.get("quiz_review_note") if active == "review" else None)


@app.route("/evaluation")
def algebra_evaluation():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() != "algebra":
        return redirect(url_for("home"))

    eff_user = _eff_user(user)
    session.pop("evaluation_followup", None)
    session_qs, qid_setid, chapter_nums = logic.build_algebra_evaluation_quiz(count=9)
    if not session_qs:
        return redirect(url_for("custom_quiz"))

    for ch_num in chapter_nums:
        logic.update_streak(eff_user, set_id=f"ch{int(ch_num):02d}")
    logic.update_global_streak(user)
    _save(progress)

    session["active_set"] = "evaluation"
    session["quiz_subject"] = "algebra"
    session["quiz_qid_setid"] = qid_setid
    session["quiz_q_ids"] = [q["id"] for q in session_qs]
    session["quiz_index"] = 0
    session["quiz_score"] = 0
    session["quiz_log"] = []
    session["quiz_timer"] = 0
    session["quiz_state"] = "asking"
    session["quiz_feedback"] = None
    session["quiz_wrong_ans"] = None
    session["quiz_custom_chapters"] = chapter_nums
    session.pop("quiz_ch_num", None)
    return redirect(url_for("prequiz"))


@app.route("/evaluation/plan", methods=["GET", "POST"])
def evaluation_plan():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() != "algebra":
        return redirect(url_for("home"))

    plan = session.get("evaluation_followup")
    if not plan:
        return redirect(url_for("home"))

    user_data = _eff_user(user)
    error = None

    if request.method == "POST":
        try:
            q_count = max(4, min(int(request.form.get("q_count") or plan.get("recommended_count", 9)), 20))
        except (TypeError, ValueError):
            q_count = plan.get("recommended_count", 9)
        try:
            timer_seconds = int(request.form.get("timer_seconds") or 0)
        except (TypeError, ValueError):
            timer_seconds = 0
        incl_mastered = "incl_mastered" in request.form

        chapter_nums = plan.get("chapter_nums", [])
        selected_topics = plan.get("topics") or None

        session_qs, qid_setid = logic.build_algebra_custom_quiz(
            user_data, chapter_nums, q_count,
            topics=selected_topics,
            include_mastered=incl_mastered)
        if not session_qs and selected_topics:
            session_qs, qid_setid = logic.build_algebra_custom_quiz(
                user_data, chapter_nums, q_count,
                topics=None,
                include_mastered=incl_mastered)
        if not session_qs and not incl_mastered:
            session_qs, qid_setid = logic.build_algebra_custom_quiz(
                user_data, chapter_nums, q_count,
                topics=selected_topics,
                include_mastered=True)
        if not session_qs and selected_topics:
            session_qs, qid_setid = logic.build_algebra_custom_quiz(
                user_data, chapter_nums, q_count,
                topics=None,
                include_mastered=True)

        if session_qs:
            for ch_num in chapter_nums:
                logic.update_streak(user_data, set_id=f"ch{int(ch_num):02d}")
            _save(progress)

            session["active_set"] = "custom"
            session["quiz_custom_chapters"] = chapter_nums
            session["quiz_qid_setid"] = qid_setid
            session["quiz_subject"] = "algebra"
            session["quiz_q_ids"] = [q["id"] for q in session_qs]
            session["quiz_index"] = 0
            session["quiz_score"] = 0
            session["quiz_log"] = []
            session["quiz_timer"] = timer_seconds
            session["quiz_state"] = "asking"
            session["quiz_feedback"] = None
            session["quiz_wrong_ans"] = None
            session.pop("quiz_ch_num", None)
            return redirect(url_for("prequiz"))

        error = "No targeted practice questions were available for that plan. Try including mastered questions or rerun the evaluation."

    return render_template("evaluation_plan.html", plan=plan, error=error)


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ QUIZ â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/quiz", methods=["GET"])
def quiz():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    set_id = _active_set()
    q_ids  = session.get("quiz_q_ids")
    index  = session.get("quiz_index", 0)
    state  = session.get("quiz_state", "asking")

    if not q_ids:
        return redirect(url_for("setup"))
    if index >= len(q_ids):
        return redirect(url_for("results"))

    # Load question map — custom quiz pulls from multiple chapters
    if set_id == "review":
        all_flat = _review_question_bank(_quiz_subject())
        q_map = {q["id"]: q for q in all_flat}
    elif set_id == "custom":
        custom_chapters = session.get("quiz_custom_chapters", [])
        all_ch_qs = [q for ch in custom_chapters
                     for q in _subject_chapter_questions(int(ch), _quiz_subject())]
        q_map = {q["id"]: q for q in all_ch_qs}
    elif session.get("quiz_ch_num"):
        ch_qs = _subject_chapter_questions(int(session["quiz_ch_num"]), _quiz_subject())
        q_map = {q["id"]: q for q in ch_qs}
    else:
        if _quiz_subject() == "algebra":
            all_flat = _subject_all_chapter_questions("algebra")
        else:
            all_q = logic.load_all_questions()
            all_flat = [q for qs in all_q.values() for q in qs]
        q_map    = {q["id"]: q for q in all_flat}

    q = q_map.get(q_ids[index])
    if not q:
        return redirect(url_for("results"))

    # For custom quizzes use the per-question chapter bucket for progress display
    eff_set_id = _q_setid(q["id"]) if set_id in ("custom", "evaluation", "review") else set_id

    total_qs   = len(q_ids)
    timer_secs = session.get("quiz_timer", 0)
    progress_user = _eff_user(user) if _quiz_subject() == "algebra" else user
    qp         = logic.get_question_progress(progress_user, q["id"], eff_set_id)
    sd         = logic._set_data(progress_user, eff_set_id)
    mastered_n = sum(1 for qq in sd.get("questions", {}).values() if qq.get("mastered"))

    hint_text  = session.pop("quiz_hint", None)

    if _quiz_subject() == "algebra":
        passage = q.get("passage", "")
    else:
        passage = _best_study_passage(q)
    img_caption = ""   # diagram_text_index pulled raw PDF review-question text — not useful; passage covers it

    if state == "feedback":
        fb   = session.get("quiz_feedback", {})
        opts = q.get("options", {})
        ans  = q.get("answer", "")
        fb["explanation"]    = q.get("explanation", "")
        fb["correct_pretty"] = _pretty_correct(q)
        fb["correct_key"]    = ans
        fb["correct_text"]   = opts.get(ans, "")
        return render_template("quiz.html",
            mode="feedback", q=q, index=index, total=total_qs,
            score=session.get("quiz_score", 0),
            mastered_n=mastered_n, qp=qp,
            mastery_bar=_mastery_bar(qp.get("correct_count", 0), qp.get("mastered", False), eff_set_id),
            fb=fb, set_label=_active_set_label(), set_id=eff_set_id,
            hint_text=hint_text, passage=passage, img_caption=img_caption)

    return render_template("quiz.html",
        mode="question" if state == "asking" else "second_chance",
        q=q, index=index, total=total_qs,
        score=session.get("quiz_score", 0),
        mastered_n=mastered_n, qp=qp,
        mastery_bar=_mastery_bar(qp.get("correct_count", 0), qp.get("mastered", False), eff_set_id),
        timer_secs=timer_secs,
        wrong_ans=session.get("quiz_wrong_ans"),
        fb=None, set_label=_active_set_label(), set_id=eff_set_id,
        hint_text=hint_text, passage=passage, img_caption=img_caption)


@app.route("/quiz/submit", methods=["POST"])
def quiz_submit():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    set_id = _active_set()
    q_ids  = session.get("quiz_q_ids", [])
    index  = session.get("quiz_index", 0)
    state  = session.get("quiz_state", "asking")

    if not q_ids or index >= len(q_ids):
        return redirect(url_for("results"))

    # Load question map — custom pulls from multiple chapters; single chapter or sets otherwise
    if set_id == "review":
        all_flat = _review_question_bank(_quiz_subject())
        q_map = {q["id"]: q for q in all_flat}
    elif set_id == "custom":
        custom_chapters = session.get("quiz_custom_chapters", [])
        all_flat = [q for ch in custom_chapters
                    for q in _subject_chapter_questions(int(ch), _quiz_subject())]
        q_map = {q["id"]: q for q in all_flat}
    elif session.get("quiz_ch_num"):
        ch_qs = _subject_chapter_questions(int(session["quiz_ch_num"]), _quiz_subject())
        q_map    = {q["id"]: q for q in ch_qs}
        all_flat = ch_qs
    else:
        if _quiz_subject() == "algebra":
            all_flat = _subject_all_chapter_questions("algebra")
        else:
            all_q = logic.load_all_questions()
            all_flat = [q for qs in all_q.values() for q in qs]
        q_map    = {q["id"]: q for q in all_flat}

    q = q_map[q_ids[index]]

    # Resolve effective set_id for progress recording
    eff_set_id = _q_setid(q["id"]) if set_id in ("custom", "evaluation", "review") else set_id

    timed_out = (request.form.get("timed_out") == "1")
    selected  = (request.form.get("answer", "") or "").strip()

    questions = _badge_questions_for_set(eff_set_id, all_flat)

    if state == "feedback":
        return redirect(url_for("quiz"))

    if timed_out or not _has_answer(selected):
        eff_u = _eff_user(user)
        logic.record_answer(eff_u, q["id"], first_attempt_correct=False, set_id=eff_set_id)
        _record_study_activity(user, review=(set_id == "review"))
        log = session.get("quiz_log", [])
        log.append({"q": q["id"], "c": 0})
        session["quiz_log"]      = log
        session["quiz_state"]    = "feedback"
        session["quiz_feedback"] = {
            "correct": False, "timed_out": True, "second_chance": False,
            "selected": selected or "—",
        }
        _save(progress)
        _check_badges_session(eff_u, questions, eff_set_id)
        _mark_lead_quiz_activity()
        if session.get("quiz_subject") != "algebra":
            _handle_exam_complete(user, progress)
        return redirect(url_for("quiz"))

    correct, _ = _grade_single(q, selected)

    if state == "asking":
        if correct:
            eff_u = _eff_user(user)
            logic.record_answer(eff_u, q["id"], first_attempt_correct=True, set_id=eff_set_id)
            _record_study_activity(user, review=(set_id == "review"))
            _save(progress)
            new_badges = _check_badges_session(eff_u, questions, eff_set_id)
            if session.get("quiz_subject") == "algebra":
                new_ranks = logic.check_algebra_rank_up(eff_u)
            else:
                new_ranks = logic.check_rank_up(user)
                logic.check_final_exam_unlock(user)
                _handle_exam_complete(user, progress)
            _save(progress)
            _mark_lead_quiz_activity()
            qp = logic.get_question_progress(eff_u, q["id"], eff_set_id)
            session["quiz_score"] = session.get("quiz_score", 0) + 1
            log = session.get("quiz_log", [])
            log.append({"q": q["id"], "c": 1})
            session["quiz_log"]      = log
            session["quiz_state"]    = "feedback"
            session["quiz_feedback"] = {
                "correct": True, "timed_out": False, "second_chance": False,
                "selected": selected,
                "new_badges": new_badges,
                "new_ranks":  new_ranks,
                "mastered_now": qp.get("mastered", False),
            }
        else:
            session["quiz_state"]     = "second_chance"
            session["quiz_wrong_ans"] = selected
        return redirect(url_for("quiz"))

    elif state == "second_chance":
        eff_u = _eff_user(user)
        logic.record_answer(eff_u, q["id"], first_attempt_correct=False, set_id=eff_set_id)
        _record_study_activity(user, review=(set_id == "review"))
        if correct:
            logic.record_second_attempt(eff_u, q["id"], correct=True, set_id=eff_set_id)
            session["quiz_score"] = session.get("quiz_score", 0) + 1
        _save(progress)
        _check_badges_session(eff_u, questions, eff_set_id)
        _mark_lead_quiz_activity()
        if session.get("quiz_subject") != "algebra":
            _handle_exam_complete(user, progress)
        log = session.get("quiz_log", [])
        log.append({"q": q["id"], "c": 0})
        session["quiz_log"]       = log
        session["quiz_state"]     = "feedback"
        session["quiz_wrong_ans"] = None
        session["quiz_feedback"]  = {
            "correct": correct, "timed_out": False, "second_chance": True,
            "selected": selected, "new_badges": [],
        }
        return redirect(url_for("quiz"))

    return redirect(url_for("quiz"))


def _handle_exam_complete(user, progress):
    if logic.check_final_exam_complete(user):
        user["belt_earned"] = True
        logic.check_rank_up(user)
        _save(progress)


@app.route("/quiz/next", methods=["POST"])
def quiz_next():
    session["quiz_index"]     = session.get("quiz_index", 0) + 1
    session["quiz_state"]     = "asking"
    session["quiz_feedback"]  = None
    session["quiz_wrong_ans"] = None
    session.pop("quiz_hint", None)
    return redirect(url_for("quiz"))


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ RESULTS â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/results")
def results():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    set_id      = _active_set()
    ch_num      = session.get("quiz_ch_num")
    subject     = _quiz_subject()
    user_data   = _eff_user(user) if subject == "algebra" else user
    session_log = session.get("quiz_log", [])
    score       = session.get("quiz_score", 0)
    quiz_q_ids  = session.get("quiz_q_ids", [])
    total       = len(quiz_q_ids)
    pct         = int(score / total * 100) if total else 0

    question_lookup = {q["id"]: q for q in _subject_all_chapter_questions(subject)} if subject == "algebra" else {}

    if set_id == "custom":
        custom_chapters = session.get("quiz_custom_chapters", [])
        questions = [q for ch in custom_chapters for q in _subject_chapter_questions(int(ch), subject)]
        stats = _context_stats(user_data, questions, subject, set_id) if questions else {}
    elif set_id == "review":
        q_map = {q["id"]: q for q in _review_question_bank(subject)}
        questions = [q_map[qid] for qid in quiz_q_ids if qid in q_map]
        stats = _context_stats(user_data, questions, subject, set_id) if questions else {}
    elif set_id == "evaluation" and subject == "algebra":
        questions = [question_lookup[qid] for qid in quiz_q_ids if qid in question_lookup]
        stats = _context_stats(user_data, questions, subject, set_id) if questions else {}
    elif ch_num:
        questions = _subject_chapter_questions(int(ch_num), subject)
        stats = _context_stats(user_data, questions, subject, f"ch{int(ch_num):02d}") if questions else {}
    elif set_id != "final_exam":
        questions = _context_questions(subject, set_id)
        stats = _context_stats(user_data, questions, subject, set_id) if questions else {}
    else:
        questions = []
        stats = {}

    newly_mastered = sum(
        1 for l in session_log
        if l.get("c") and logic.get_question_progress(
            user_data, l.get("q", ""),
            session.get("quiz_qid_setid", {}).get(l.get("q", ""), set_id)
        )["mastered"]
    )

    weak = sorted(
        [(t, d["correct"] / d["seen"] if d["seen"] > 0 else 0)
         for t, d in stats.items()],
        key=lambda x: x[1]
    )[:3]

    weak_chapters = []
    evaluation_plan = None
    if set_id == "evaluation" and subject == "algebra":
        by_chapter = {}
        for entry in session_log:
            q = question_lookup.get(entry.get("q"))
            if not q:
                continue
            ch_val = int(q.get("chapter", 0))
            bucket = by_chapter.setdefault(ch_val, {
                "chapter": ch_val,
                "title": q.get("chapter_title") or next((item["title"] for item in _subject_chapters_index(subject) if int(item["chapter"]) == ch_val), f"Chapter {ch_val}"),
                "correct": 0,
                "total": 0,
            })
            bucket["total"] += 1
            bucket["correct"] += 1 if entry.get("c") else 0
        weak_chapters = sorted(
            [
                {**data, "acc": (data["correct"] / data["total"] if data["total"] else 0)}
                for data in by_chapter.values()
            ],
            key=lambda item: (item["acc"], item["chapter"])
        )[:3]

        chapter_index = {int(item["chapter"]): item for item in _subject_chapters_index(subject)}
        wrong_questions = [question_lookup[entry["q"]] for entry in session_log if not entry.get("c") and entry.get("q") in question_lookup]
        target_chapters = []
        for question in wrong_questions:
            ch_val = int(question.get("chapter", 0))
            if ch_val and ch_val not in target_chapters:
                target_chapters.append(ch_val)
        for item in weak_chapters:
            ch_val = int(item["chapter"])
            if ch_val not in target_chapters:
                target_chapters.append(ch_val)
            if len(target_chapters) >= 3:
                break

        focus_topics = []
        for question in wrong_questions:
            topic = (question.get("topic") or "").strip()
            if topic and topic not in focus_topics:
                focus_topics.append(topic)
        if not focus_topics:
            for topic_name, acc in weak:
                if acc < 1.0 and topic_name not in focus_topics:
                    focus_topics.append(topic_name)
        if not focus_topics:
            for ch_val in target_chapters:
                fallback_topic = chapter_index.get(ch_val, {}).get("topic")
                if fallback_topic and fallback_topic not in focus_topics:
                    focus_topics.append(fallback_topic)

        chapter_cards = []
        weak_map = {int(item["chapter"]): item for item in weak_chapters}
        for ch_val in target_chapters:
            meta = chapter_index.get(ch_val, {})
            chapter_cards.append({
                "chapter": ch_val,
                "title": meta.get("title", f"Chapter {ch_val}"),
                "emoji": meta.get("emoji", "📐"),
                "topic": meta.get("topic", "General"),
                "acc": weak_map.get(ch_val, {}).get("acc", 0),
            })

        available_total = sum(int(chapter_index.get(ch_val, {}).get("count", 0)) for ch_val in target_chapters)
        recommended_count = min(12, max(6, available_total if available_total else len(target_chapters) * 3))
        evaluation_plan = {
            "chapter_nums": target_chapters,
            "chapters": chapter_cards,
            "topics": focus_topics[:4],
            "recommended_count": recommended_count,
        }

    belt_earned = user_data.get("belt_earned", False) and set_id == "final_exam"
    rank, rank_icon = _subject_rank_data(user, subject)
    quote, src  = logic.get_quote(user_data, "post")

    if set_id == "evaluation" and subject == "algebra":
        restart_url = url_for("algebra_evaluation")
    elif set_id == "review":
        restart_url = url_for("review_due")
    elif set_id == "custom":
        restart_url = url_for("custom_quiz")
    elif ch_num:
        restart_url = url_for("chapter_quiz", ch_num=int(ch_num))
    elif set_id == "final_exam":
        restart_url = url_for("select_set", set_id="final_exam")
    else:
        restart_url = url_for("setup")

    # ── Cumulative accuracy tracking ──────────────────────────────────────────
    user_data["total_correct"]  = user_data.get("total_correct", 0) + score
    user_data["total_answered"] = user_data.get("total_answered", 0) + total
    cum_total   = user_data["total_answered"]
    cum_correct = user_data["total_correct"]
    cum_pct     = int(cum_correct / cum_total * 100) if cum_total else 0
    cum_badge_new = False
    if cum_pct >= 80 and cum_total >= 20 and not user_data.get("cum_badge_80"):
        user_data["cum_badge_80"] = True
        cum_badge_new = True

    # ── Chapter mastery badge check ───────────────────────────────────────────
    new_part_badges = []
    chapters_to_check = []
    if ch_num:
        chapters_to_check = [int(ch_num)]
    elif set_id == "custom":
        chapters_to_check = [int(c) for c in session.get("quiz_custom_chapters", [])]
    elif set_id == "evaluation" and subject == "algebra":
        chapters_to_check = sorted({int(set_id_val[2:]) for set_id_val in session.get("quiz_qid_setid", {}).values() if set_id_val.startswith("ch")})
    for _ch in chapters_to_check:
        if subject == "algebra":
            badge = logic.check_algebra_chapter_badge(user_data, _ch, _subject_chapter_questions(_ch, subject))
            if badge:
                new_part_badges.append({**badge, "ch_num": _ch})
        else:
            badge = logic.check_chapter_badge(user, _ch)
            if badge:
                new_part_badges.append(badge)
            for mb in logic.check_chapter_milestones(user, _ch):
                new_part_badges.append(mb)

    if subject != "algebra" and not session.get("funnel_quiz_completed"):
        if set_id == "review":
            _record_funnel_event("review_session_completed", "review")
        else:
            _record_funnel_event("quiz_completed")
        session["funnel_quiz_completed"] = True
        _record_study_activity(user, review=False)

    _save(progress)

    if subject != "algebra" and total:
        session["last_quiz_share"] = {
            "kind": "quiz",
            "username": str(session.get("username") or "").strip().lower(),
            "label": shares.sanitize_label(_active_set_label() or "Quiz session"),
            "score": int(score or 0),
            "total": int(total or 0),
            "pct": int(pct or 0),
            "mastered": int(newly_mastered or 0),
            "questions": int(total or 0),
        }
    elif subject == "algebra":
        session.pop("last_quiz_share", None)

    # Collect wrong question IDs for mistake review before clearing session
    wrong_ids = [l["q"] for l in session_log if not l.get("c")]
    session["review_wrong_ids"] = wrong_ids
    if evaluation_plan:
        session["evaluation_followup"] = evaluation_plan
    else:
        session.pop("evaluation_followup", None)

    for k in ["quiz_q_ids", "quiz_index", "quiz_score", "quiz_log",
              "quiz_timer", "quiz_state", "quiz_feedback", "quiz_wrong_ans",
              "quiz_ch_num", "quiz_qid_setid", "quiz_custom_chapters", "quiz_subject",
              "quiz_review_note"]:
        session.pop(k, None)

    return render_template("results.html",
        score=score, total=total, pct=pct,
        newly_mastered=newly_mastered,
        weak=weak,
        weak_chapters=weak_chapters,
        evaluation_mode=(set_id == "evaluation" and subject == "algebra"),
        evaluation_plan=evaluation_plan,
        wrong_count=len(wrong_ids),
        quote=quote, src=src,
        belt_earned=belt_earned,
        rank=rank, rank_icon=rank_icon,
        set_label=_active_set_label(),
        cum_pct=cum_pct, cum_correct=cum_correct, cum_total=cum_total,
        cum_badge_new=cum_badge_new,
        new_part_badges=new_part_badges,
        subject=subject,
        restart_url=restart_url,
        share_enabled=(subject != "algebra"),
        share_kind="quiz")


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ MASTERED â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/review/due")
def review_due():
    """Start a quiz session containing questions currently due for SM-2 review."""
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("home"))

    due = logic.get_due_reviews(user)
    due_items = [item for item in due.get("items", []) if item.get("qid")]
    if not due_items:
        return redirect(url_for("home"))

    q_map = {q["id"]: q for q in _review_question_bank("anatomy")}
    session_ids = []
    qid_setid = {}
    chapters = []
    for item in due_items:
        qid = item["qid"]
        if qid not in q_map or qid in qid_setid:
            continue
        session_ids.append(qid)
        qid_setid[qid] = item.get("set_id") or "set1"
        chapter = item.get("chapter")
        if chapter and chapter not in chapters:
            chapters.append(chapter)
        if len(session_ids) >= REVIEW_BATCH_LIMIT:
            break

    if not session_ids:
        return redirect(url_for("home"))

    total_due = int(due.get("due_count") or len(due_items))
    review_note = None
    if total_due > len(session_ids):
        review_note = f"Reviewing next {len(session_ids)} of {total_due} due"

    session["active_set"]           = "review"
    session["quiz_q_ids"]           = session_ids
    session["quiz_index"]           = 0
    session["quiz_score"]           = 0
    session["quiz_log"]             = []
    session["quiz_timer"]           = 0
    session["quiz_state"]           = "asking"
    session["quiz_feedback"]        = None
    session["quiz_wrong_ans"]       = None
    session["quiz_qid_setid"]       = qid_setid
    session["quiz_custom_chapters"] = chapters
    session["quiz_subject"]         = "anatomy"
    session["quiz_review_note"]     = review_note
    session.pop("quiz_ch_num", None)
    _quiz_started("review")
    return redirect(url_for("prequiz"))


@app.route("/review/mistakes")
def review_mistakes():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    wrong_ids = session.get("review_wrong_ids", [])
    if not wrong_ids:
        return redirect(url_for("home"))

    subject = _quiz_subject()
    if subject == "algebra":
        all_flat = _subject_all_chapter_questions(subject)
    else:
        all_q    = logic.load_all_questions()
        all_flat = [q for qs in all_q.values() for q in qs]
    q_map    = {q["id"]: q for q in all_flat}
    valid_ids = [qid for qid in wrong_ids if qid in q_map]
    if not valid_ids:
        return redirect(url_for("home"))

    # Tag each question with its real set for progress tracking
    qid_setid = {}
    for q in all_flat:
        if q["id"] in valid_ids:
            ch = q.get("chapter")
            if ch:
                qid_setid[q["id"]] = f"ch{int(ch):02d}"

    session["active_set"]     = "custom"
    session["quiz_q_ids"]     = valid_ids
    session["quiz_index"]     = 0
    session["quiz_score"]     = 0
    session["quiz_log"]       = []
    session["quiz_timer"]     = 0
    session["quiz_state"]     = "asking"
    session["quiz_feedback"]  = None
    session["quiz_wrong_ans"] = None
    session["quiz_qid_setid"] = qid_setid
    session["quiz_subject"]   = subject
    session.pop("review_wrong_ids", None)
    return redirect(url_for("prequiz"))


@app.route("/mastered")
def mastered():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    subject     = _subject()
    set_id      = _active_set()
    user_data   = _eff_user(user) if subject == "algebra" else user
    questions   = _context_questions(subject, set_id)
    mastered_qs = []
    for q in questions:
        q_set_id = _question_set_id(q, subject, set_id)
        if logic.get_question_progress(user_data, q["id"], q_set_id).get("mastered"):
            mastered_qs.append(q)
    by_topic    = {}
    for q in mastered_qs:
        by_topic.setdefault(q["topic"], []).append(q)
    return render_template("mastered.html",
        by_topic=dict(sorted(by_topic.items())),
        count=len(mastered_qs),
        total=len(questions),
        set_label=_active_set_label(),
        subject=subject)


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ STATS â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/stats")
@app.route("/progress")
def stats():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    subject   = _subject()
    user_data = _eff_user(user) if subject == "algebra" else user
    set_id    = _active_set()
    questions = _context_questions(subject, set_id)
    raw_stats = _context_stats(user_data, questions, subject, set_id)
    rows = []
    for topic, d in sorted(raw_stats.items()):
        acc = d["correct"] / d["seen"] if d["seen"] > 0 else 0
        rows.append({
            "topic":    topic,
            "seen":     d["seen"],
            "correct":  d["correct"],
            "acc_pct":  int(acc * 100),
            "mastered": d["mastered"],
            "total":    d["total"],
            "color":    "green" if acc >= 0.7 else "orange" if acc >= 0.4 else "red",
        })
    if subject == "algebra":
        earned_set = set(user_data.get("chapter_badges", []))
        body_regions = []
        body_parts = []
        for ch in _subject_chapters_index(subject):
            ch_num = int(ch["chapter"])
            info = logic.ALGEBRA_CHAPTER_BADGES.get(ch_num, (ch.get("title", f"Chapter {ch_num}"), ch.get("emoji", "📐"), "", ch.get("title", "")))
            body_parts.append({
                "ch_num": ch_num,
                "part": info[0],
                "emoji": ch.get("emoji", info[1]),
                "topic": info[3],
                "earned": ch_num in earned_set,
            })
        body_progress = logic.get_algebra_body_progress(user_data)
        total_earned = len(earned_set)
    else:
        earned_set = set(user.get("chapter_badges", []))
        _body_region_defs = [
            {"name": "Nervous System", "color": "#7c3aed", "chs": [12,13,14,15,16]},
            {"name": "Endocrine",      "color": "#0d9488", "chs": [17]},
            {"name": "Chest",          "color": "#dc2626", "chs": [18,19,20,21,22]},
            {"name": "Digestion",      "color": "#059669", "chs": [23,24]},
            {"name": "Pelvis",         "color": "#2563eb", "chs": [25,26,27,28]},
            {"name": "Muscles",        "color": "#ea580c", "chs": [10,11]},
            {"name": "Skeleton",       "color": "#78350f", "chs": [5,6,7,8,9]},
            {"name": "Foundation",     "color": "#374151", "chs": [1,2,3,4]},
        ]
        body_regions = []
        for r in _body_region_defs:
            earned = sum(1 for c in r["chs"] if c in earned_set)
            body_regions.append({
                "name":   r["name"],
                "color":  r["color"],
                "earned": earned,
                "total":  len(r["chs"]),
                "pct":    int(earned / len(r["chs"]) * 100) if r["chs"] else 0,
            })
        body_progress = logic.get_body_progress(user)
        body_parts    = body_progress["badges"]
        total_earned = len(earned_set)
    cum_total   = user_data.get("total_answered", 0)
    cum_correct = user_data.get("total_correct", 0)
    cum_pct     = int(cum_correct / cum_total * 100) if cum_total else 0
    weak_topics = (
        logic.get_weak_topics(user)
        if subject != "algebra"
        else {
            "topics": [],
            "total_weak_count": 0,
            "attempted_count": 0,
            "has_enough_data": False,
            "empty_reason": None,
        }
    )
    return render_template("stats.html", rows=rows, set_label=_active_set_label(),
                           body_regions=body_regions, total_earned=total_earned,
                           body_parts=body_parts,
                           milestone_earned=body_progress["milestone_earned"],
                           milestone_total=body_progress["milestone_total"],
                           cum_pct=cum_pct, cum_correct=cum_correct, cum_total=cum_total,
                           subject=subject, total_parts=body_progress["total"],
                           body_progress=body_progress,
                           weak_topics=weak_topics,
                           share_enabled=(subject != "algebra"),
                           share_kind="progress")


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ DIAGRAM VIEWER â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ CHAPTER QUIZZES â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route("/chapters")
def chapters():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    if _subject() == "algebra":
        alg           = _eff_user(user)
        index         = logic.load_algebra_chapters_index()
        earned_badges = alg.get("chapter_badges", [])
        body_progress = logic.get_algebra_body_progress(alg)
        ch_data       = []
        chapters_prog = alg.get("chapters", {})
        for ch in index:
            ch_num   = ch["chapter"]
            ch_key   = f"ch{ch_num:02d}"
            sd       = chapters_prog.get(ch_key, {})
            q_states = sd.get("questions", {})
            mastered = sum(1 for st in q_states.values() if st.get("mastered"))
            total    = ch.get("count", 0)
            badge_target = _chapter_badge_target(total, "algebra")
            info     = logic.ALGEBRA_CHAPTER_BADGES.get(ch_num, ("?", "❓", "", ""))
            ch_data.append({
                "chapter":      ch_num,
                "title":        ch["title"],
                "count":        total,
                "mastered":     mastered,
                "badge_target": badge_target,
                "needed_for_badge": max(badge_target - mastered, 0),
                "pct":          int(mastered / total * 100) if total else 0,
                "trophy":       sd.get("trophy_earned", False),
                "badge_earned": ch_num in earned_badges,
                "part":         info[0],
                "emoji":        ch.get("emoji", info[1]),
            })
        rank = alg.get("current_rank", "Algebra Apprentice")
        rank_icon = logic.ALGEBRA_RANK_ICONS.get(rank, "📐")
        return render_template("chapters.html",
            chapters=ch_data,
            body_progress=body_progress,
            rank=rank, rank_icon=rank_icon,
            subject="algebra")

    index         = logic.load_chapters_index()
    earned_badges = user.get("chapter_badges", [])
    body_progress = logic.get_body_progress(user)
    ch_data       = []
    chapters_prog = user.get("chapters", {})
    for ch in index:
        ch_num   = ch["chapter"]
        ch_key   = f"ch{ch_num:02d}"
        sd       = chapters_prog.get(ch_key, {})
        q_states = sd.get("questions", {})
        mastered = sum(1 for st in q_states.values() if st.get("mastered"))
        total    = ch.get("count", 0)
        badge_target = _chapter_badge_target(total, "anatomy")
        info     = logic.CHAPTER_BADGES.get(ch_num, ("?", "❓", ""))
        ch_data.append({
            "chapter":        ch_num,
            "title":          ch["title"],
            "count":          total,
            "mastered":       mastered,
            "badge_target":   badge_target,
            "needed_for_badge": max(badge_target - mastered, 0),
            "pct":            int(mastered / total * 100) if total else 0,
            "trophy":         sd.get("trophy_earned", False),
            "badge_earned":   ch_num in earned_badges,
            "part":           info[0],
            "emoji":          info[1],
            "video_star":     ch_num in user.get("video_stars", []),
            "videos_watched": len(user.get("chapter_videos", {}).get(ch_key, [])),
            "videos_total":   logic.get_chapter_video_count(ch_num),
            "quiz3d_star":    ch_num in user.get("quiz3d_stars", []),
            "has_3d":         ch_num in logic.CHAPTER_3D_CONTENT,
            "quiz2d_star":    ch_num in user.get("quiz2d_stars", []),
            "has_2d":         ch_num in _chapter_2d_content(),
        })
    mastery_rows = {row["chapter"]: row for row in logic.chapter_mastery_rows(user)}
    for row in ch_data:
        mastery = mastery_rows.get(row["chapter"], {})
        row["mastery_pct"] = mastery.get("mastery_pct", row.get("pct", 0))
        row["overdue_count"] = mastery.get("overdue_count", 0)
        row["accuracy_pct"] = mastery.get("accuracy_pct", 0)
        row["attempted"] = mastery.get("attempted", 0)
    rank = user.get("current_rank", "Pre-Physical Therapist Assistant")
    weakest_chapter = logic.pick_weakest_chapter(user)
    weakest_row = mastery_rows.get(weakest_chapter, {})
    return render_template("chapters.html",
        chapters=ch_data,
        body_progress=body_progress,
        rank=rank,
        rank_icon=RANK_ICONS.get(rank, "📚"),
        subject="anatomy",
        weakest_chapter=weakest_chapter,
        weakest_title=weakest_row.get("title") or f"Chapter {weakest_chapter}",
        weakest_mastery=weakest_row.get("mastery_pct", 0),
        share_enabled=True,
        share_kind="progress")
@app.route("/api/quiz3d/complete/<int:ch_num>", methods=["POST"])
def api_quiz3d_complete(ch_num):
    """Record completion of a 3-D anatomy quiz round for a chapter."""
    progress, user = _get_user()
    if not user:
        return jsonify({"ok": False, "error": "not logged in"}), 401
    data   = request.get_json(force=True, silent=True) or {}
    score  = int(data.get("score", 0))
    total  = int(data.get("total", 10))
    region = str(data.get("region", "")).strip()

    # For Ch11 sub-region quizzes track each region completion separately.
    # Award the overall quiz3d star only once all 4 sub-regions are done.
    if ch_num == 11 and region in CH11_REGIONS:
        region_key   = f"11:{region}"
        region_stars = user.setdefault("quiz3d_region_stars", [])
        if region_key not in region_stars:
            region_stars.append(region_key)
        all_done = all(f"11:{slug}" in region_stars for slug in CH11_REGIONS)
        result   = logic.check_quiz3d_star(user, ch_num, score, total) if all_done else None
    else:
        result = logic.check_quiz3d_star(user, ch_num, score, total)

    badge = logic.check_chapter_badge(user, ch_num) if result else None
    _save(progress)
    return jsonify({"ok": True, "star_earned": bool(result), "badge": badge,
                    "region_key": f"11:{region}" if region else None})


@app.route("/chapter/<int:ch_num>")
def chapter_quiz(ch_num):
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    subj = _subject()
    if subj == "algebra":
        questions = logic.load_algebra_chapter_questions(ch_num)
        eff_user  = _eff_user(user)
    else:
        questions = logic.load_chapter_questions(ch_num)
        eff_user  = user

    if not questions:
        return redirect(url_for("chapters"))
    try:
        requested_count = int(request.args.get("q_count") or 5)
    except (ValueError, TypeError):
        requested_count = 5
    q_count = max(1, min(requested_count, len(questions)))
    topic = (request.args.get("topic") or "").strip()
    topics = [topic] if topic else None
    set_id = f"ch{ch_num:02d}"
    session["active_set"]     = set_id
    session["quiz_ch_num"]    = ch_num
    session["quiz_subject"]   = subj
    session.pop("quiz_review_note", None)
    session_qs = logic.get_session_questions(
        eff_user, questions, q_count, set_id=set_id,
        topics=topics, include_mastered=True)
    if not session_qs and topics:
        session_qs = logic.get_session_questions(
            eff_user, questions, q_count, set_id=set_id,
            topics=None, include_mastered=True)
    logic.update_streak(eff_user, set_id=set_id)
    _save(progress)
    session["quiz_q_ids"]     = [q["id"] for q in session_qs]
    session["quiz_index"]     = 0
    session["quiz_score"]     = 0
    session["quiz_log"]       = []
    session["quiz_timer"]     = 0
    session["quiz_state"]     = "asking"
    session["quiz_feedback"]  = None
    session["quiz_wrong_ans"] = None
    if subj != "algebra":
        _quiz_started(f"ch{int(ch_num):02d}")
    return redirect(url_for("prequiz"))


@app.route("/practice/weakest")
def practice_weakest():
    """Launch a focused practice quiz for the student's weakest chapter."""
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("chapters"))
    ch_num = logic.pick_weakest_chapter(user)
    return redirect(url_for("chapter_quiz", ch_num=int(ch_num), q_count=5))


# ─────────────────────── CUSTOM / À LA CARTE QUIZ ───────────────────────────

@app.route("/custom_quiz", methods=["GET", "POST"])
def custom_quiz():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    subject = _subject()
    user_data = _eff_user(user) if subject == "algebra" else user
    if subject == "algebra":
        ch_index = logic.load_algebra_chapters_index()
        ch_search_index = logic.build_algebra_chapter_search_index()
        set_summary = {}
        fe = {"unlocked": False, "completed": False}
        chapter_badges = logic.ALGEBRA_CHAPTER_BADGES
    else:
        ch_index = logic.load_chapters_index()
        ch_search_index = logic.build_chapter_search_index()  # {ch_num: text_blob}
        set_summary = logic.get_set_summary(user)
        fe = user["final_exam"]
        chapter_badges = logic.CHAPTER_BADGES
    _ctx = dict(
        ch_index=ch_index,
        chapter_badges=chapter_badges,
        ch_search_index=ch_search_index,
        set_summary=set_summary,
        final_exam_unlocked=fe.get("unlocked", False),
        final_exam_complete=fe.get("completed", False),
        subject=subject,
    )

    if request.method == "GET":
        # Pre-select chapters sent as ?ch=19&ch=20 etc.
        preselect = request.args.getlist("ch", type=int)
        return render_template("custom_quiz.html",
                               **_ctx,
                               preselect=preselect,
                               topics=[],
                               error=None)

    # ── POST step 1: chapter selection → show topics ─────────────────────────
    if "load_topics" in request.form:
        selected_chs = request.form.getlist("chapters", type=int)
        if not selected_chs:
            return render_template("custom_quiz.html", **_ctx,
                                   preselect=[], topics=[],
                                   error="Pick at least one chapter first.")
        if subject == "algebra":
            topics = logic.get_algebra_custom_topics(selected_chs)
        else:
            topics = logic.get_custom_topics(selected_chs)
        return render_template("custom_quiz.html", **_ctx,
                               preselect=selected_chs, topics=topics, error=None)

    # ── POST step 2: launch the quiz ─────────────────────────────────────────
    selected_chs    = request.form.getlist("chapters", type=int)
    selected_topics = request.form.getlist("topic_filter") or None
    try:
        q_count = max(1, min(int(request.form.get("q_count") or 5), 100))
    except (ValueError, TypeError):
        q_count = 5
    try:
        timer_seconds = int(request.form.get("timer_seconds") or 0)
    except (ValueError, TypeError):
        timer_seconds = 0
    incl_mastered   = "incl_mastered" in request.form

    if not selected_chs:
        return render_template("custom_quiz.html", **_ctx,
                               preselect=[], topics=[],
                               error="Pick at least one chapter.")

    if subject == "algebra":
        session_qs, qid_setid = logic.build_algebra_custom_quiz(
            user_data, selected_chs, q_count,
            topics=selected_topics,
            include_mastered=incl_mastered)
    else:
        session_qs, qid_setid = logic.build_custom_quiz(
            user, selected_chs, q_count,
            topics=selected_topics,
            include_mastered=incl_mastered)

    if not session_qs:
        if subject == "algebra":
            topics = logic.get_algebra_custom_topics(selected_chs)
        else:
            topics = logic.get_custom_topics(selected_chs)
        return render_template("custom_quiz.html", **_ctx,
                               preselect=selected_chs, topics=topics,
                               error="No questions matched those filters. Try including mastered or picking more topics.")

    # Update streak for each involved chapter
    for ch in selected_chs:
        logic.update_streak(user_data, set_id=f"ch{int(ch):02d}")
    _save(progress)

    session["active_set"]          = "custom"
    session["quiz_custom_chapters"] = selected_chs
    session["quiz_qid_setid"]      = qid_setid
    session["quiz_subject"]        = subject
    session["quiz_q_ids"]          = [q["id"] for q in session_qs]
    session["quiz_index"]          = 0
    session["quiz_score"]          = 0
    session["quiz_log"]            = []
    session["quiz_timer"]          = timer_seconds
    session["quiz_state"]          = "asking"
    session["quiz_feedback"]       = None
    session["quiz_wrong_ans"]      = None
    session.pop("quiz_ch_num", None)
    if subject != "algebra":
        _quiz_started("custom")
    return redirect(url_for("prequiz"))


_EXAM_STORE_LOCK = threading.Lock()


def _exam_store_dir():
    override = (os.environ.get("EXAM_STORE_DIR") or "").strip()
    path = override or os.path.join(_PERSIST_DIR, "exam_sessions")
    os.makedirs(path, exist_ok=True)
    return path


def _exam_store_path(exam_id):
    safe = re.sub(r"[^a-zA-Z0-9_-]", "", str(exam_id or ""))
    if not safe:
        return None
    return os.path.join(_exam_store_dir(), f"{safe}.json")


def _delete_exam_state(exam_id):
    path = _exam_store_path(exam_id)
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass


def _prune_exam_sessions(max_age_seconds=24 * 60 * 60):
    directory = _exam_store_dir()
    now = time.time()
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    removed = 0
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(directory, name)
        try:
            age = now - os.path.getmtime(path)
        except OSError:
            continue
        if age > max_age_seconds:
            try:
                os.remove(path)
                removed += 1
            except OSError:
                pass
    return removed


def get_exam_state():
    """Load the current user's server-side exam session, if any."""
    path = _exam_store_path(session.get("exam_id"))
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return None
    if not isinstance(data, dict):
        session.pop("exam_id", None)
        return None
    owner = str(data.get("username") or "").lower().strip()
    current = str(session.get("username") or "").lower().strip()
    if not owner or not current or owner != current:
        session.pop("exam_id", None)
        return None
    return data


def save_exam_state(state):
    exam_id = session.get("exam_id")
    if not exam_id:
        exam_id = secrets.token_hex(16)
        session["exam_id"] = exam_id
    path = _exam_store_path(exam_id)
    if not path:
        return None
    tmp = path + ".tmp"
    with _EXAM_STORE_LOCK:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, path)
    return state


def _exam_remaining_seconds(state=None):
    state = state if state is not None else get_exam_state() or {}
    started = state.get("started_at")
    limit = int(state.get("limit_seconds") or 0)
    if not started or limit <= 0:
        return 0
    elapsed = max(0, int(time.time() - float(started)))
    return max(0, limit - elapsed)


def _exam_question_map(state=None):
    state = state if state is not None else get_exam_state() or {}
    chapters = state.get("chapters") or []
    questions = []
    for ch in chapters:
        questions.extend(logic.load_chapter_questions(int(ch)))
    return {q["id"]: q for q in questions}


def _finalize_exam(user, progress, timed_out=False):
    """Score the exam, record unanswered misses into SM-2, and store results."""
    state = get_exam_state() or {}
    q_ids = list(state.get("q_ids") or [])
    answers = dict(state.get("answers") or {})
    qid_setid = dict(state.get("qid_setid") or {})
    qid_chapter = dict(state.get("qid_chapter") or {})
    for qid in q_ids:
        if qid in answers:
            continue
        set_id = qid_setid.get(qid) or "ch01"
        logic.record_answer(user, qid, first_attempt_correct=False, set_id=set_id)
        answers[qid] = {"selected": "", "correct": False, "timed_out": True}
        _record_study_activity(user, review=False)
    state["answers"] = answers
    answer_log = {qid: bool((answers.get(qid) or {}).get("correct")) for qid in q_ids}
    breakdown = logic.exam_score_breakdown(answer_log, qid_chapter)
    started = float(state.get("started_at") or time.time())
    limit = int(state.get("limit_seconds") or 0)
    used = min(limit, max(0, int(time.time() - started))) if limit else max(0, int(time.time() - started))
    result = {
        "score": breakdown["correct"],
        "total": breakdown["total"] or len(q_ids),
        "pct": breakdown["pct"],
        "time_used_seconds": used,
        "time_limit_seconds": limit,
        "timed_out": bool(timed_out),
        "chapters": breakdown["chapters"],
        "systems": breakdown["systems"],
        "question_count": len(q_ids),
    }
    state["result"] = result
    state["active"] = False
    save_exam_state(state)
    if not session.get("funnel_quiz_completed"):
        _record_funnel_event("quiz_completed", "exam")
        session["funnel_quiz_completed"] = True
    _record_study_activity(user, review=False)
    _save(progress)
    return result


@app.route("/exam", methods=["GET", "POST"])
def exam_setup():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("home"))

    ch_index = logic.load_chapters_index()
    systems = logic.EXAM_BODY_SYSTEMS
    error = None
    if request.method == "POST":
        try:
            q_count = int(request.form.get("question_count") or 10)
        except (TypeError, ValueError):
            q_count = 10
        try:
            minutes = int(request.form.get("time_limit") or 10)
        except (TypeError, ValueError):
            minutes = 10
        if q_count not in logic.EXAM_QUESTION_COUNTS:
            q_count = 10
        if minutes not in logic.EXAM_TIME_LIMITS_MINUTES:
            minutes = 10
        scope = (request.form.get("scope") or "all").strip().lower()
        selected_chs = request.form.getlist("chapters", type=int)
        selected_systems = request.form.getlist("systems")
        if scope == "all":
            chapters = logic.resolve_exam_chapters(scope="all")
        else:
            chapters = logic.resolve_exam_chapters(
                scope="selected", chapters=selected_chs, systems=selected_systems
            )
        if not chapters:
            error = "Pick all chapters, or choose at least one chapter or body system."
        else:
            questions, qid_setid, qid_chapter = logic.build_exam_quiz(user, chapters, q_count)
            if not questions:
                error = "No questions were available for that exam. Try more chapters."
            else:
                previous_exam_id = session.get("exam_id")
                if previous_exam_id:
                    _delete_exam_state(previous_exam_id)
                _prune_exam_sessions()
                session["exam_id"] = secrets.token_hex(16)
                save_exam_state({
                    "username": (session.get("username") or "").lower().strip(),
                    "active": True,
                    "q_ids": [q["id"] for q in questions],
                    "qid_setid": qid_setid,
                    "qid_chapter": {str(k): int(v) for k, v in qid_chapter.items()},
                    "chapters": chapters,
                    "index": 0,
                    "answers": {},
                    "started_at": time.time(),
                    "limit_seconds": minutes * 60,
                    "question_count": len(questions),
                    "result": None,
                })
                session.pop("funnel_quiz_completed", None)
                _quiz_started("exam")
                return redirect(url_for("exam_take"))

    return render_template(
        "exam.html",
        ch_index=ch_index,
        systems=systems,
        question_counts=logic.EXAM_QUESTION_COUNTS,
        time_limits=logic.EXAM_TIME_LIMITS_MINUTES,
        error=error,
    )


@app.route("/exam/take", methods=["GET", "POST"])
def exam_take():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("home"))
    state = get_exam_state() or {}
    if not state.get("active") or not state.get("q_ids"):
        if state.get("result"):
            return redirect(url_for("exam_results"))
        return redirect(url_for("exam_setup"))

    remaining = _exam_remaining_seconds(state)
    if remaining <= 0:
        _finalize_exam(user, progress, timed_out=True)
        return redirect(url_for("exam_results"))

    q_ids = state.get("q_ids") or []
    index = int(state.get("index") or 0)
    if index >= len(q_ids):
        _finalize_exam(user, progress, timed_out=False)
        return redirect(url_for("exam_results"))

    q_map = _exam_question_map(state)
    qid = q_ids[index]
    question = q_map.get(qid)
    if not question:
        state["index"] = index + 1
        save_exam_state(state)
        return redirect(url_for("exam_take"))

    if request.method == "POST":
        if request.form.get("timed_out") == "1" or _exam_remaining_seconds(state) <= 0:
            _finalize_exam(user, progress, timed_out=True)
            return redirect(url_for("exam_results"))
        selected = (request.form.get("answer") or "").strip()
        answers = dict(state.get("answers") or {})
        if qid not in answers:
            correct = False
            if selected:
                correct, _ = _grade_single(question, selected)
            set_id = (state.get("qid_setid") or {}).get(qid) or "ch01"
            logic.record_answer(user, qid, first_attempt_correct=bool(correct), set_id=set_id)
            _record_study_activity(user, review=False)
            answers[qid] = {"selected": selected, "correct": bool(correct), "timed_out": False}
            state["answers"] = answers
            _save(progress)
        state["index"] = index + 1
        save_exam_state(state)
        if state["index"] >= len(q_ids):
            _finalize_exam(user, progress, timed_out=False)
            return redirect(url_for("exam_results"))
        return redirect(url_for("exam_take"))

    return render_template(
        "exam_take.html",
        q=question,
        index=index,
        total=len(q_ids),
        remaining=remaining,
        limit_seconds=int(state.get("limit_seconds") or 0),
    )


@app.route("/exam/finish", methods=["POST"])
def exam_finish():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("home"))
    state = get_exam_state() or {}
    if state.get("active") and state.get("q_ids"):
        timed_out = _exam_remaining_seconds(state) <= 0 or request.form.get("timed_out") == "1"
        _finalize_exam(user, progress, timed_out=timed_out)
        return redirect(url_for("exam_results"))
    if state.get("result"):
        return redirect(url_for("exam_results"))
    return redirect(url_for("exam_setup"))


@app.route("/exam/results")
def exam_results():
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("home"))
    state = get_exam_state() or {}
    result = state.get("result")
    if not result:
        return redirect(url_for("exam_setup"))
    used = int(result.get("time_used_seconds") or 0)
    minutes = used // 60
    seconds = used % 60
    return render_template(
        "exam_results.html",
        result=result,
        time_used_label=f"{minutes} min {seconds} sec",
        share_enabled=True,
        share_kind="exam",
    )


@app.route("/diagrams")
def diagrams():
    if not session.get("username"):
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("home"))
    # Collect all diagrams referenced in questions
    static_dir  = os.path.join(app.root_path, "static", "images")
    images = []
    if os.path.isdir(static_dir):
        for fname in sorted(os.listdir(static_dir)):
            if fname.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")):
                images.append(fname)
    all_q        = logic.load_all_questions()
    diagram_map  = {}
    # Index set questions
    for sid, qs in all_q.items():
        for q in qs:
            img = q.get("source_image", "")
            if img:
                diagram_map[img] = {
                    "topic":    q.get("topic", ""),
                    "question": q.get("question", ""),
                    "fun_fact": q.get("fun_fact", ""),
                }
    # Also index chapter questions (they have a much larger image set)
    chapters_idx = logic.load_chapters_index()
    for ch in chapters_idx:
        ch_qs = logic.load_chapter_questions(ch["chapter"])
        for q in ch_qs:
            img = q.get("source_image", "")
            if img and img not in diagram_map:
                diagram_map[img] = {
                    "topic":    q.get("topic", ""),
                    "question": q.get("question", ""),
                    "fun_fact": q.get("fun_fact", ""),
                }
    # Load pre-built diagram text index (PDF page text per image)
    text_index_path = os.path.join(app.root_path, "diagram_text_index.json")
    diagram_text = {}
    if os.path.exists(text_index_path):
        with open(text_index_path, "r", encoding="utf-8") as _f:
            diagram_text = json.load(_f)

    return render_template("diagrams.html", images=images,
                           diagram_map=diagram_map, diagram_text=diagram_text)


# ─────────────────────── CHAPTER SUMMARY ────────────────────────────────────

@app.route("/chapter/<int:ch_num>/summary")
def chapter_summary(ch_num):
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    subject    = _subject()
    summary    = logic.load_algebra_chapter_summary(ch_num) if subject == "algebra" else logic.load_chapter_summary(ch_num)
    ch_index   = _subject_chapters_index(subject)
    ch_info    = next((c for c in ch_index if c["chapter"] == ch_num), {})
    badge_info = _subject_badges(subject).get(ch_num, ("", "", "", ""))
    user_data  = _eff_user(user) if subject == "algebra" else user
    sd         = user_data.get("chapters", {}).get(f"ch{ch_num:02d}", {})
    mastered   = sum(1 for st in sd.get("questions", {}).values() if st.get("mastered"))
    total      = ch_info.get("count", 0)
    rank, rank_icon = _subject_rank_data(user, subject)
    return render_template("summary.html",
        ch_num=ch_num,
        title=ch_info.get("title", f"Chapter {ch_num}"),
        part=badge_info[0],
        emoji=ch_info.get("emoji", badge_info[1]),
        chapter_count=total,
        chapter_mastered=mastered,
        badge_target=_chapter_badge_target(total, subject),
        summary=summary,
        rank=rank,
        rank_icon=rank_icon,
        subject=subject)


@app.route("/chapter/<int:ch_num>/review-videos")
def chapter_review_videos(ch_num):
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    subject    = _subject()
    ch_index   = _subject_chapters_index(subject)
    ch_info    = next((c for c in ch_index if c["chapter"] == ch_num), {})
    badge_info = logic.CHAPTER_BADGES.get(ch_num, ("", "📖", "", ""))

    data         = logic.load_chapter_review_videos(ch_num)
    if data is None:
        data = {"ch_num": ch_num, "title": ch_info.get("title", f"Chapter {ch_num}"),
                "review_sections": [], "videos": []}

    total_videos = len(data["videos"])
    prog         = logic.get_video_progress(user, ch_num, total_videos)

    # For the Start Quiz modal
    sd           = user.get("chapters", {}).get(f"ch{ch_num:02d}", {})
    mastered     = sum(1 for st in sd.get("questions", {}).values() if st.get("mastered"))
    total_qs     = ch_info.get("count", 0)

    rank, rank_icon = _subject_rank_data(user, subject)
    return render_template("chapter_review_videos.html",
        ch_num=ch_num,
        title=ch_info.get("title", data["title"]),
        part=badge_info[0],
        emoji=ch_info.get("emoji", badge_info[1]),
        review_sections=data["review_sections"],
        videos=data["videos"],
        video_prog=prog,
        watched_ids=prog["watched_ids"],
        video_star_earned=ch_num in user.get("video_stars", []),
        chapter_count=total_qs,
        chapter_mastered=mastered,
        badge_target=_chapter_badge_target(total_qs, subject),
        rank=rank, rank_icon=rank_icon,
        subject=subject)


@app.route("/api/video_watched", methods=["POST"])
def api_video_watched():
    progress, user = _get_user()
    if not user:
        return jsonify({"error": "not logged in"}), 401

    try:
        body     = request.get_json(force=True) or {}
        ch_num   = int(body.get("ch_num", 0))
        video_id = str(body.get("video_id", "")).strip()
    except (ValueError, TypeError):
        return jsonify({"error": "bad request"}), 400

    import re as _re
    if not ch_num or not video_id or not _re.match(r'^[A-Za-z0-9_\-]{1,80}$', video_id):
        return jsonify({"error": "invalid fields"}), 400

    data         = logic.load_chapter_review_videos(ch_num) or {}
    total_videos = len(data.get("videos", []))

    logic.record_video_watched(user, ch_num, video_id)
    star_result = logic.check_chapter_video_star(user, ch_num, total_videos)
    _save(progress)

    prog = logic.get_video_progress(user, ch_num, total_videos)
    return jsonify({
        "ok":          True,
        "watched":     prog["watched"],
        "total":       prog["total"],
        "pct":         prog["pct"],
        "all_done":    prog["all_done"],
        "star_earned": star_result is not None,
        "star":        star_result,
    })


# ─────────────────────────────── AUTO-UPDATE ─────────────────────────────────

@app.route("/update", methods=["POST"])
def update_app():
    if not session.get("username"):
        return jsonify({"error": "not logged in"}), 403

    app_dir       = os.path.dirname(os.path.abspath(__file__))
    progress_path = os.path.join(app_dir, "progress.json")
    backup_path   = os.path.join(app_dir, "progress.json.bak")
    progress_db   = logic.progress_db_path()
    progress_db_bak = progress_db + ".bak"

    # 1) Back up progress data (JSON remains a fallback; SQLite is the live store)
    if os.path.exists(progress_path):
        shutil.copy(progress_path, backup_path)
    if os.path.exists(progress_db):
        import progress_store
        progress_store.backup_db(progress_db, progress_db_bak)

    # 2) Check git is available
    if subprocess.run(["git", "--version"], capture_output=True).returncode != 0:
        return jsonify({"output": "❌ git not found on this machine.", "restarting": False})

    # 3) git pull origin main
    result = subprocess.run(
        ["git", "pull", "origin", "main"],
        capture_output=True, text=True, cwd=app_dir
    )
    output = (result.stdout + result.stderr).strip()

    # 4) Restore the JSON fallback only. Never copy a backup over a live WAL database.
    if os.path.exists(backup_path):
        shutil.copy(backup_path, progress_path)

    # 5) Auto-restart on Linux/Android; instruct user to restart on Windows
    is_linux = platform.system() != "Windows"
    if is_linux and result.returncode == 0:
        def _restart():
            time.sleep(2)
            os.execv(sys.executable, [sys.executable] + sys.argv)
        threading.Thread(target=_restart, daemon=True).start()

    return jsonify({"output": output, "restarting": is_linux and result.returncode == 0})


# ─────────────────────────── BOOK READER ────────────────────────────────────

@app.route("/quiz2d/<int:ch_num>")
def quiz2d(ch_num):
    """2-D diagram quiz page for a single chapter."""
    _, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    questions = logic.load_chapter_questions(ch_num)
    # Use only questions that have a source image
    questions = [q for q in questions if q.get("source_image")]
    if not questions:
        return redirect(url_for("book_chapter", ch_num=ch_num))

    # Load diagram text index; keep only questions whose source_image is a real
    # figure AND whose figure title is topically relevant to the question/answer.
    import re as _re
    text_index_path = os.path.join(app.root_path, "diagram_text_index.json")
    diagram_text = {}
    if os.path.exists(text_index_path):
        with open(text_index_path, encoding="utf-8") as _fi:
            diagram_text = json.load(_fi)

    # Words too generic to constitute a meaningful topic match
    _STOPWORDS = {
        "muscle","muscles","bone","bones","body","cells","cell","tissue","tissues",
        "protein","proteins","fluid","fluids","structure","structures","system","systems",
        "organ","organs","blood","human","figure","anatomy","physiology","nerve","nerves",
        "following","features","involved","molecules","molecule","called","they","which",
        "function","functions","role","type","types","found","produce","produced",
        "release","released","form","forms","primary","main","major","large","small",
        "contain","contains","result","results","that","this","with","from","into",
        "about","also","only","most","more","some","both","each","have","been",
        "their","these","those","through","show","shows","shown","used","using",
    }

    def _topic_words(text):
        return set(w for w in _re.findall(r'\b[a-z]{4,}\b', text.lower())) - _STOPWORDS

    _figure_pat = _re.compile(r'^FIGURE', _re.IGNORECASE)
    matched = []
    for q in questions:
        alt = diagram_text.get(q.get("source_image", ""), "").strip()
        if not _figure_pat.match(alt):
            continue  # not a real figure image
        # Extract figure title (first sentence after "FIGURE X. " prefix)
        title_part = _re.sub(r'^FIGURE\s*[\.\d]*\s*', '', alt, flags=_re.IGNORECASE)
        m = _re.match(r'^([^.]+)', title_part)
        fig_title = m.group(1).strip() if m else ""
        # Require topical overlap between figure title and question+answer text
        ans_key  = q.get("answer", "")
        ans_text = q.get("options", {}).get(ans_key, "")
        q_text   = q.get("question", "") + " " + ans_text
        if not (_topic_words(fig_title) & _topic_words(q_text)):
            continue  # figure not relevant to this question
        q["figure_caption"] = fig_title
        matched.append(q)
    questions = matched
    if not questions:
        return redirect(url_for("book_chapter", ch_num=ch_num))

    ch_index = logic.get_book_index() or []
    ch_title = ch_index[ch_num - 1].get("title", f"Chapter {ch_num}") if ch_index else f"Chapter {ch_num}"
    import json as _json
    return render_template(
        "quiz2d.html",
        ch_num=ch_num,
        ch_title=ch_title,
        q_count=len(questions),
        questions_json=_json.dumps(questions),
    )


@app.route("/api/quiz2d/complete/<int:ch_num>", methods=["POST"])
def api_quiz2d_complete(ch_num):
    """Record completion of a 2-D diagram quiz round."""
    progress, user = _get_user()
    if not user:
        return jsonify({"ok": False, "error": "not logged in"}), 401
    data  = request.get_json(force=True, silent=True) or {}
    score = int(data.get("score", 0))
    total = int(data.get("total", 1))
    result = logic.check_quiz2d_star(user, ch_num, score, total)
    badge  = logic.check_chapter_badge(user, ch_num) if result else None
    _save(progress)
    return jsonify({"ok": True, "star_earned": bool(result), "badge": badge})


@app.route("/quiz3d")
def quiz3d_select():
    """Chapter selector for the 3-D anatomy quiz."""
    _, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    region_stars = set(user.get("quiz3d_region_stars", []))
    chapters_with_3d = []
    for ch_num in sorted(logic.CHAPTER_3D_CONTENT):
        info = logic.CHAPTER_BADGES.get(ch_num, ("?", "❓", ""))
        presets = _chapter_hotspot_presets(ch_num)
        hotspot_count = len(presets) if presets else len(_chapter_hotspots(1))
        ch_title = (logic.get_book_index() or [{}])[ch_num - 1].get("title", f"Chapter {ch_num}") if logic.get_book_index() else f"Chapter {ch_num}"

        if ch_num == 11:
            # Expand Ch11 into its sub-region cards instead of one big quiz
            sub_regions = []
            for slug, rdef in CH11_REGIONS.items():
                region_key   = f"11:{slug}"
                region_count = sum(1 for p in presets if p.get("title", "").strip() in rdef["titles"])
                sub_regions.append({
                    "slug":          slug,
                    "name":          rdef["name"],
                    "emoji":         rdef["emoji"],
                    "count":         region_count,
                    "completed":     region_key in region_stars,
                    "url":           url_for("book_chapter", ch_num=11) + f"?region={slug}#quiz",
                })
            chapters_with_3d.append({
                "chapter":       ch_num,
                "title":         ch_title,
                "part":          info[0],
                "emoji":         info[1],
                "hotspot_count": hotspot_count,
                "quiz3d_star":   ch_num in user.get("quiz3d_stars", []),
                "sub_regions":   sub_regions,
            })
        else:
            chapters_with_3d.append({
                "chapter":       ch_num,
                "title":         ch_title,
                "part":          info[0],
                "emoji":         info[1],
                "hotspot_count": hotspot_count,
                "quiz3d_star":   ch_num in user.get("quiz3d_stars", []),
                "sub_regions":   [],
            })
    return render_template("quiz3d_select.html", chapters=chapters_with_3d)


# ─────────────────── CLINICAL SCENARIO 3D QUIZ ───────────────────────────────

_CLINICAL3D_QUESTIONS = None

def _load_clinical3d_questions():
    """Load and cache questions_clinical_3d.json."""
    global _CLINICAL3D_QUESTIONS
    if _CLINICAL3D_QUESTIONS is None:
        path = os.path.join(APP_DIR, "questions_clinical_3d.json")
        try:
            with open(path, encoding="utf-8") as fh:
                _CLINICAL3D_QUESTIONS = json.load(fh)
        except Exception:
            _CLINICAL3D_QUESTIONS = []
    return _CLINICAL3D_QUESTIONS


_CLINICAL3D_REGION_META = {
    "head-neck":  {"name": "Head & Neck",  "emoji": "🗣️"},
    "trunk":      {"name": "Trunk",        "emoji": "🫁"},
    "upper-limb": {"name": "Upper Limb",   "emoji": "💪"},
    "lower-limb": {"name": "Lower Limb",   "emoji": "🦵"},
}


@app.route("/quiz/clinical3d")
def clinical3d_select():
    """Region selector for the Clinical Scenario 3D quiz."""
    _, user = _get_user()
    if not user:
        return redirect(url_for("login"))

    questions   = _load_clinical3d_questions()
    stars       = set(user.get("clinical3d_stars", []))
    presets_all = _chapter_hotspot_presets(11) or []

    regions = []
    for slug, meta in _CLINICAL3D_REGION_META.items():
        region_qs = [q for q in questions if q.get("region") == slug]
        region_titles = {q["title"] for q in region_qs}
        structure_count = sum(1 for p in presets_all if p.get("title", "").strip() in region_titles)
        # Feature 2 — attach spinal roots relevant to this region
        spinal_roots = logic.MYOTOME_REGION_MAP.get(slug, [])
        regions.append({
            "slug":         slug,
            "name":         meta["name"],
            "emoji":        meta["emoji"],
            "count":        len(region_qs),
            "structures":   structure_count,
            "completed":    slug in stars,
            "spinal_roots": spinal_roots,
        })

    # Build full myotome data for the filter panel
    myotome_map = {
        root: {
            "movements": data["movements"],
            "muscles":   data["muscles"],
            "regions":   logic.get_regions_for_root(root),
            "dermatome": logic.DERMATOME_MAP.get(root, ""),
        }
        for root, data in logic.MYOTOME_MAP.items()
    }

    return render_template("clinical3d_select.html",
                           regions=regions,
                           myotome_map_json=json.dumps(myotome_map))


@app.route("/quiz/clinical3d/<region>")
def clinical3d_quiz(region):
    """Clinical scenario quiz for one body region."""
    _, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if region not in _CLINICAL3D_REGION_META:
        return redirect(url_for("clinical3d_select"))

    all_questions = _load_clinical3d_questions()
    region_qs     = [q for q in all_questions if q.get("region") == region]
    if not region_qs:
        return redirect(url_for("clinical3d_select"))

    # Build a merged lookup of label+text from ALL preset keys (ch11=muscles,
    # ch1=bones/landmarks, ch7/ch8=other structures).  This ensures bony
    # landmarks that are only in key "1" still get their label and text.
    all_presets_by_title = {}
    for _key_items in (_load_model_hotspot_presets() or {}).values():
        if isinstance(_key_items, list):
            for _p in _key_items:
                if isinstance(_p, dict) and _p.get("title"):
                    _t = _p["title"].strip()
                    if _t not in all_presets_by_title:
                        all_presets_by_title[_t] = _p

    hotspots_full = _chapter_hotspots(1) or []
    pos_by_title  = {h["title"]: h for h in hotspots_full if isinstance(h, dict) and h.get("title")}
    region_titles = {q["title"] for q in region_qs}
    q_label_map   = {q["title"]: q.get("label", "") for q in region_qs}
    hotspots = []
    for title in region_titles:
        p = all_presets_by_title.get(title)
        if p is None:
            continue
        full  = pos_by_title.get(title, {})
        entry = dict(p)
        if not entry.get("label"):
            entry["label"] = q_label_map.get(title, "")
        if full.get("points"):
            entry["points"] = full["points"]
        hotspots.append(entry)

    meta = _CLINICAL3D_REGION_META[region]
    return render_template(
        "clinical3d_quiz.html",
        region=region,
        region_name=meta["name"],
        region_emoji=meta["emoji"],
        questions_json=json.dumps(region_qs),
        hotspots_json=json.dumps(hotspots),
        question_count=len(region_qs),
        already_completed=region in user.get("clinical3d_stars", []),
    )


@app.route("/api/clinical3d/complete/<region>", methods=["POST"])
def api_clinical3d_complete(region):
    """Record completion of a Clinical Scenario 3D quiz for a body region."""
    progress, user = _get_user()
    if not user:
        return jsonify({"ok": False, "error": "not logged in"}), 401
    if region not in _CLINICAL3D_REGION_META:
        return jsonify({"ok": False, "error": "unknown region"}), 400

    data  = request.get_json(force=True, silent=True) or {}
    score = int(data.get("score", 0))
    total = int(data.get("total", 1))

    result = logic.check_clinical3d_star(user, region, score, total)
    _save(progress)
    return jsonify({
        "ok":         True,
        "star_earned": bool(result),
        "star":       result,
    })


@app.route("/book")
def book():
    _, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("chapters"))
    return redirect(url_for("book_chapter", ch_num=1))


@app.route("/book/<int:ch_num>")
def book_chapter(ch_num):
    progress, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if _subject() == "algebra":
        return redirect(url_for("chapters"))

    book_index = logic.get_book_index()
    if not book_index:
        return "Book index not available — cnxml_cache missing.", 503

    ch_num = max(1, min(ch_num, len(book_index)))
    ch_info = book_index[ch_num - 1]

    # Parse all modules for this chapter into HTML sections
    sections = []
    for sec in ch_info["sections"]:
        mod = logic.cnxml_module_to_html(sec["module_id"])
        if mod:
            sections.append({
                "module_id": sec["module_id"],
                "label":     sec["label"],
                "title":     mod.get("title", sec["title"]),
                "html":      mod.get("html", ""),
            })

    # Load saved notes from user's progress
    notes = user.get("book_notes", {})
    hotspots = _chapter_hotspots(ch_num)
    hotspot_presets = _chapter_hotspot_presets(ch_num)
    # If this chapter has no captured hotspots of its own, share chapter 1's
    # (same physical 3D model is used across chapters)
    if ch_num in logic.CHAPTER_3D_CONTENT and not hotspots:
        hotspots = _chapter_hotspots(1)
        if not hotspot_presets:
            hotspot_presets = _chapter_hotspot_presets(1)
    # Filter hotspots to only those that appear in this chapter's preset list
    if hotspot_presets and hotspots:
        preset_keys = {
            (p.get("label", "").strip(), p.get("title", "").strip())
            for p in hotspot_presets
        }
        chapter_hotspots = [
            h for h in hotspots
            if (h.get("label", "").strip(), h.get("title", "").strip()) in preset_keys
        ]
        if chapter_hotspots:
            hotspots = chapter_hotspots

    # If hotspots is still empty but presets exist, use presets directly.
    # The quiz is text-based (definition → name the structure); 3D camera fly-to
    # is skipped automatically when position data is absent.
    if not hotspots and hotspot_presets:
        hotspots = hotspot_presets

    # Optional sub-region filter for Ch11 (passed as ?region=upper-limb etc.)
    quiz_region_slug = ""
    quiz_region_name = ""
    if ch_num == 11:
        region_slug = request.args.get("region", "").strip()
        if region_slug in CH11_REGIONS:
            region_def  = CH11_REGIONS[region_slug]
            region_titles = region_def["titles"]
            filtered_presets = [p for p in hotspot_presets if p.get("title", "").strip() in region_titles]
            filtered_hotspots = [h for h in hotspots if h.get("title", "").strip() in region_titles]
            if filtered_presets:
                hotspot_presets  = filtered_presets
                hotspots         = filtered_hotspots or hotspots
                quiz_region_slug = region_slug
                quiz_region_name = region_def["name"]

    return render_template(
        "book_reader.html",
        ch_num=ch_num,
        ch_info=ch_info,
        sections=sections,
        book_index=book_index,
        notes_json=json.dumps(notes),
        hotspots_json=json.dumps(hotspots),
        hotspot_presets_json=json.dumps(hotspot_presets),
        can_edit_hotspots=_has_admin_access(),
        quiz_region_slug=quiz_region_slug,
        quiz_region_name=quiz_region_name,
        has_3d=ch_num in logic.CHAPTER_3D_CONTENT,
    )


@app.route("/api/book_note", methods=["POST"])
def api_book_note():
    """Save or delete a reader note for a specific anchor point."""
    progress, user = _get_user()
    if not user:
        return jsonify({"error": "not logged in"}), 401
    data = request.get_json(silent=True) or {}
    note_id  = str(data.get("note_id", "")).strip()[:120]
    note_text = str(data.get("text", "")).strip()[:1000]
    if not note_id:
        return jsonify({"error": "missing note_id"}), 400
    notes = user.setdefault("book_notes", {})
    if note_text:
        notes[note_id] = note_text
    else:
        notes.pop(note_id, None)
    _save(progress)
    return jsonify({"ok": True, "count": len(notes)})


@app.route("/api/model_hotspots/<int:ch_num>", methods=["POST"])
def api_model_hotspots(ch_num):
    if not _has_admin_access():
        return jsonify({"error": "admin access required"}), 403

    payload = request.get_json(silent=True) or {}
    raw_hotspots = payload.get("hotspots")
    if not isinstance(raw_hotspots, list):
        return jsonify({"error": "hotspots must be a list"}), 400

    clean_hotspots = []
    for idx, item in enumerate(raw_hotspots[:100]):
        clean_item = _sanitize_hotspot(item, idx)
        if clean_item:
            clean_hotspots.append(clean_item)
    clean_hotspots = _dedupe_hotspots(clean_hotspots)

    data = _load_model_hotspots()
    data[str(ch_num)] = clean_hotspots
    _save_model_hotspots(data)
    return jsonify({"ok": True, "count": len(clean_hotspots)})


# ─────────────────────────── ADMIN PANEL ────────────────────────────────────

# ── TTS endpoint ───────────────────────────────────────────────────────────────
@app.route("/api/tts")
def api_tts():
    """Return cached MP3 for text, generating via OpenAI TTS on first request."""
    if not OPENAI_API_KEY:
        return jsonify({"error": "TTS not configured"}), 503
    text  = request.args.get("text", "").strip()[:4000]
    voice = request.args.get("voice", "coral")  # coral | nova | alloy | echo | fable | onyx | shimmer
    instructions = request.args.get("instructions", "").strip()[:500]
    try:
        speed = float(request.args.get("speed", "1.0"))
        speed = max(0.25, min(4.0, speed))
    except ValueError:
        speed = 1.0
    if not text:
        return jsonify({"error": "no text"}), 400
    import hashlib
    cache_key  = hashlib.sha256((voice + "|" + f"{speed:.2f}" + "|" + instructions + "|" + text).encode()).hexdigest()[:32]
    cache_path = os.path.join(TTS_CACHE_DIR, cache_key + ".mp3")
    if not os.path.exists(cache_path):
        try:
            from openai import OpenAI
            client = OpenAI(api_key=OPENAI_API_KEY)
            params = dict(
                model="gpt-4o-mini-tts",
                voice=voice,
                input=text,
                speed=speed,
            )
            if instructions:
                params["instructions"] = instructions
            response = client.audio.speech.create(**params)
            tmp = cache_path + ".tmp"
            response.stream_to_file(tmp)
            os.replace(tmp, cache_path)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
    from flask import send_file
    return send_file(cache_path, mimetype="audio/mpeg",
                     as_attachment=False,
                     conditional=True)

ADMIN_EMAIL        = os.environ.get("ADMIN_EMAIL",        "maxartistinc@gmail.com")
ADMIN_EMAIL_PASS   = os.environ.get("ADMIN_EMAIL_PASS",   "")   # Gmail app-password (legacy)
# AWS SES SMTP — same as collegeconnect.biz notification email
MAIL_SERVER   = os.environ.get("MAIL_SERVER",       "email-smtp.us-east-1.amazonaws.com")
MAIL_PORT     = int(os.environ.get("MAIL_PORT",     "587"))
MAIL_USE_TLS  = os.environ.get("MAIL_USE_TLS",      "1") == "1"
MAIL_USERNAME = os.environ.get("MAIL_USERNAME",     "")
MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD",     "")
MAIL_FROM     = os.environ.get("MAIL_FROM_ADDRESS", "noreply@collegeconnect.biz")
ADMIN_USERNAME_KEY = "maxp"   # only this account sees the Admin tab

# ── OpenAI TTS ─────────────────────────────────────────────────────────────────
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
TTS_CACHE_DIR  = os.path.join(_PERSIST_DIR, "tts_cache")
os.makedirs(TTS_CACHE_DIR, exist_ok=True)


def _is_admin_user():
    """True if the currently LOGGED-IN user account is the MAXP admin."""
    return (session.get("username", "").lower() == ADMIN_USERNAME_KEY
            and _has_admin_access())


def _email_configured():
    """Return True if we have credentials to send email (SES or Gmail)."""
    return bool(MAIL_USERNAME and MAIL_PASSWORD) or bool(ADMIN_EMAIL_PASS)


def _send_email(to_address, subject, html_body):
    """Send an email via AWS SES SMTP (or Gmail as fallback). Returns (ok, error)."""
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["To"]      = to_address
        msg.attach(MIMEText(html_body, "html"))

        if MAIL_USERNAME and MAIL_PASSWORD:
            # AWS SES SMTP
            msg["From"] = f"A&P Practice <{MAIL_FROM}>"
            with smtplib.SMTP(MAIL_SERVER, MAIL_PORT) as srv:
                if MAIL_USE_TLS:
                    srv.starttls()
                srv.login(MAIL_USERNAME, MAIL_PASSWORD)
                srv.sendmail(MAIL_FROM, to_address, msg.as_string())
        elif ADMIN_EMAIL_PASS:
            # Legacy Gmail fallback
            msg["From"] = ADMIN_EMAIL
            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as srv:
                srv.login(ADMIN_EMAIL, ADMIN_EMAIL_PASS)
                srv.sendmail(ADMIN_EMAIL, to_address, msg.as_string())
        else:
            return False, "Email not configured (no MAIL_USERNAME/MAIL_PASSWORD set)."
        return True, ""
    except Exception as exc:
        return False, str(exc)


def _admin_user_summary(key, user):
    """Return a compact stats dict for the admin dashboard."""
    # Count questions answered correctly at least once — across sets AND chapters
    def _correct_count(questions_dict):
        return sum(
            1 for v in questions_dict.values()
            if isinstance(v, dict) and v.get("times_correct", 0) > 0
        )

    sets = user.get("sets", {})
    total_q = sum(_correct_count(s.get("questions", {})) for s in sets.values())
    # Also count chapter-mode answers
    for ch_data in user.get("chapters", {}).values():
        total_q += _correct_count(ch_data.get("questions", {}))

    all_history = []
    for s in sets.values():
        all_history.extend(s.get("session_history", []))
    last_session = max((h.get("date", "") for h in all_history), default=None)
    chapter_badges    = user.get("chapter_badges", [])
    quiz3d_stars      = user.get("quiz3d_stars", [])
    quiz2d_stars      = user.get("quiz2d_stars", [])
    clinical3d_stars  = user.get("clinical3d_stars", [])
    assignments       = user.get("assignments", [])
    blocked           = user.get("blocked", False)
    return {
        "key":              key,
        "display_name":     user.get("display_name", key),
        "email":            user.get("email", ""),
        "mastered":         total_q,
        "last_session":     last_session,
        "chapter_badges":   len(chapter_badges),
        "quiz3d_stars":     len(quiz3d_stars),
        "quiz2d_stars":     len(quiz2d_stars),
        "clinical3d_stars": len(clinical3d_stars),
        "assignments":      assignments,
        "blocked":          blocked,
        "rank":             user.get("current_rank", ""),
        "algebra_access":   user.get("algebra_access", False),
    }


@app.route("/admin/panel")
def admin_panel():
    if not _is_admin_user():
        return redirect(url_for("admin_access_login", next=url_for("admin_panel")))
    progress = logic.load_progress()
    users_raw = progress.get("users", {})
    summaries = [
        _admin_user_summary(k, u)
        for k, u in sorted(users_raw.items())
        if k != ADMIN_USERNAME_KEY          # don't list MAXP itself
    ]
    # Chapter list for assignment picker
    book_index = logic.get_book_index() or []
    chapters   = [{"num": i + 1, "title": ch.get("title", f"Chapter {i+1}")}
                  for i, ch in enumerate(book_index)]
    lead_total = 0
    try:
        lead_total = leads.count_leads()
    except Exception:
        app.logger.exception("Lead count failed")
    return render_template("admin_panel.html",
                           summaries=summaries,
                           chapters=chapters,
                           admin_email=ADMIN_EMAIL,
                           email_configured=_email_configured(),
                           mail_from=MAIL_FROM,
                           lead_total=lead_total)


def _admin_lead_filters():
    include_raw = (request.args.get("include_test") or "").strip().lower()
    return {
        "source": (request.args.get("source") or "").strip(),
        "tag": (request.args.get("tag") or "").strip(),
        "email": (request.args.get("email") or "").strip(),
        "include_test": include_raw in {"1", "true", "yes", "on"},
    }


@app.route("/admin/leads")
def admin_leads():
    unconfigured = _admin_html_denied()
    if unconfigured:
        return unconfigured
    if not _is_admin_user():
        response = redirect(url_for("admin_access_login", next=url_for("admin_leads")))
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        return response
    filters = _admin_lead_filters()
    try:
        filtered = leads.list_leads(
            source=filters["source"],
            tag=filters["tag"],
            email_query=filters["email"],
            include_test=filters["include_test"],
        )
        summary = leads.summarize_leads(
            filtered,
            total_count=leads.count_leads(include_test=filters["include_test"]),
        )
        source_choices = leads.distinct_sources(include_test=filters["include_test"])
        tag_choices = leads.distinct_tags(include_test=filters["include_test"])
    except Exception:
        app.logger.exception("Admin leads listing failed")
        filtered = []
        summary = leads.summarize_leads([], total_count=0)
        source_choices = []
        tag_choices = []
    try:
        kpis = engagement.build_engagement_summary(include_test=filters["include_test"])
    except Exception:
        app.logger.exception("Admin engagement KPIs failed")
        kpis = engagement.build_engagement_summary(include_test=False, progress_file="")
    export_url = url_for(
        "admin_leads_export",
        source=filters["source"] or None,
        tag=filters["tag"] or None,
        email=filters["email"] or None,
        include_test=1 if filters["include_test"] else None,
    )
    response = app.response_class(render_template(
        "admin_leads.html",
        leads=filtered,
        summary=summary,
        kpis=kpis,
        source_filter=filters["source"],
        tag_filter=filters["tag"],
        email_filter=filters["email"],
        include_test=filters["include_test"],
        source_choices=source_choices,
        tag_choices=tag_choices,
        career_interest_choices=leads.CAREER_INTERESTS,
        export_url=export_url,
        admin_email=ADMIN_EMAIL,
    ))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@app.route("/admin/leads/export")
def admin_leads_export():
    unconfigured = _admin_html_denied()
    if unconfigured:
        return unconfigured
    if not _is_admin_user():
        response = redirect(url_for("admin_access_login", next=url_for("admin_leads_export")))
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        return response
    filters = _admin_lead_filters()
    filtered = leads.list_leads(
        source=filters["source"],
        tag=filters["tag"],
        email_query=filters["email"],
        include_test=filters["include_test"],
    )
    csv_text = leads.leads_to_csv(filtered)
    response = app.response_class(csv_text, mimetype="text/csv")
    response.headers["Content-Disposition"] = "attachment; filename=anatomy-leads.csv"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@app.route("/admin/user/<key>")
def admin_user_detail(key):
    if not _is_admin_user():
        return redirect(url_for("admin_panel"))
    progress  = logic.load_progress()
    user      = progress["users"].get(key.lower())
    if not user:
        return redirect(url_for("admin_panel"))
    book_index = logic.get_book_index() or []
    chapters   = [{"num": i + 1, "title": ch.get("title", f"Chapter {i+1}")}
                  for i, ch in enumerate(book_index)]
    # Build per-chapter mastery
    ch_detail = []
    for ch in chapters:
        n = ch["num"]
        ch_qs = logic.load_chapter_questions(n)
        mastered = 0
        for q in ch_qs:
            qid = q.get("id", "")
            for s in user.get("sets", {}).values():
                v = s.get("questions", {}).get(qid)
                if isinstance(v, dict) and v.get("first_try_correct", 0) >= 3:
                    mastered += 1
                    break
        ch_detail.append({
            "num":     n,
            "title":   ch["title"],
            "total":   len(ch_qs),
            "mastered": mastered,
            "badge":   n in user.get("chapter_badges", []),
            "quiz3d":  n in user.get("quiz3d_stars", []),
            "quiz2d":  n in user.get("quiz2d_stars", []),
        })
    # 3D region stars
    region_stars = user.get("quiz3d_region_stars", [])
    # Recent sessions
    all_history = []
    for s in user.get("sets", {}).values():
        all_history.extend(s.get("session_history", []))
    all_history.sort(key=lambda h: h.get("date", ""), reverse=True)
    summary = _admin_user_summary(key, user)
    return render_template("admin_user_detail.html",
                           key=key,
                           user=user,
                           summary=summary,
                           ch_detail=ch_detail,
                           region_stars=region_stars,
                           sessions=all_history[:30],
                           chapters=chapters,
                           email_configured=_email_configured(),
                           mail_from=MAIL_FROM)


@app.route("/admin/action", methods=["POST"])
def admin_action():
    """Handle block/unblock/terminate/assign/email/create_user/update_password actions."""
    if not _is_admin_user():
        return jsonify({"ok": False, "error": "unauthorized"}), 403
    data    = request.get_json(force=True, silent=True) or {}
    action  = data.get("action", "")
    target  = data.get("user_key", "").lower().strip()
    progress = logic.load_progress()
    users   = progress.get("users", {})

    # ── actions that don't require an existing target user ──────────────────
    if action == "create_user":
        new_name = str(data.get("name", "")).strip()
        if not new_name or len(new_name) > 80:
            return jsonify({"ok": False, "error": "Name is required (max 80 chars)."})
        new_key = new_name.lower()
        if new_key == ADMIN_USERNAME_KEY or new_key in users:
            return jsonify({"ok": False, "error": f"A user named '{new_name}' already exists."})
        logic.get_user(progress, new_name)  # creates the user record
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"User '{new_name}' created."})

    elif action == "update_password":
        global APP_ACCESS_PASSWORD, ADMIN_ACCESS_PASSWORD
        which  = str(data.get("which", ""))
        new_pw = str(data.get("password", "")).strip()
        if len(new_pw) < 4:
            return jsonify({"ok": False, "error": "Password must be at least 4 characters."})
        settings = _load_settings()
        if which == "app":
            APP_ACCESS_PASSWORD = new_pw
            settings["app_password"] = new_pw
        elif which == "admin":
            ADMIN_ACCESS_PASSWORD = new_pw
            settings["admin_password"] = new_pw
        else:
            return jsonify({"ok": False, "error": "Unknown password type."})
        _save_settings(settings)
        return jsonify({"ok": True, "msg": "Password updated."})

    elif action == "send_email" and not target:
        # Broadcast email — no specific user required
        subject = str(data.get("subject", "")).strip()[:200]
        body    = str(data.get("body",    "")).strip()[:4000]
        to_addr = str(data.get("to",      "")).strip()
        if to_addr and "@" not in to_addr:
            return jsonify({"ok": False, "error": "invalid email address"})
        if not subject or not body:
            return jsonify({"ok": False, "error": "subject and body required"})
        html_body = (
            f"<div style='font-family:Arial,sans-serif;max-width:600px;'>"
            f"<p>{body.replace(chr(10), '<br>')}</p>"
            f"<hr style='margin:24px 0;border:none;border-top:1px solid #ddd;'>"
            f"<p style='font-size:.8rem;color:#888;'>Sent from A&amp;P Practice App — "
            f"<a href='https://ap.collegeconnect.biz'>ap.collegeconnect.biz</a></p></div>"
        )
        if not to_addr:
            recipients = [u.get("email") for u in progress.get("users", {}).values()
                          if u.get("email") and "@" in u["email"]]
            if not recipients:
                return jsonify({"ok": False, "error": "No users have email addresses on file."})
            sent, failed = 0, 0
            for addr in recipients:
                ok, _ = _send_email(addr, subject, html_body)
                if ok: sent += 1
                else:  failed += 1
            return jsonify({"ok": True, "msg": f"Sent to {sent} users" + (f" ({failed} failed)" if failed else ".")})
        ok, err = _send_email(to_addr, subject, html_body)
        return jsonify({"ok": ok, "msg": "Email sent." if ok else None, "error": err if not ok else None})

    # ── actions that require an existing target user ─────────────────────────
    if target == ADMIN_USERNAME_KEY or target not in users:
        return jsonify({"ok": False, "error": "user not found"}), 404
    user = users[target]

    if action == "block":
        user["blocked"] = True
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"{user['display_name']} blocked."})

    elif action == "unblock":
        user["blocked"] = False
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"{user['display_name']} unblocked."})

    elif action == "terminate":
        del users[target]
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"Account deleted."})

    elif action == "assign":
        ch_nums = [int(c) for c in data.get("chapters", []) if str(c).isdigit()]
        due     = str(data.get("due", "")).strip()[:20]
        note    = str(data.get("note", "")).strip()[:200]
        if not ch_nums:
            return jsonify({"ok": False, "error": "no chapters selected"})
        if "assignments" not in user:
            user["assignments"] = []
        user["assignments"].append({
            "id":       f"asgn-{int(time.time())}",
            "chapters": ch_nums,
            "due":      due,
            "note":     note,
            "assigned": datetime.utcnow().strftime("%Y-%m-%d"),
            "completed": False,
        })
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"Assignment created for {user['display_name']}."})

    elif action == "dismiss_assignment":
        asgn_id = data.get("assignment_id", "")
        user["assignments"] = [
            a for a in user.get("assignments", []) if a.get("id") != asgn_id
        ]
        logic.save_progress(progress)
        return jsonify({"ok": True})

    elif action == "send_email":
        to_addr = str(data.get("to", "")).strip()
        subject = str(data.get("subject", "")).strip()[:200]
        body    = str(data.get("body", "")).strip()[:4000]
        if to_addr and "@" not in to_addr:
            return jsonify({"ok": False, "error": "invalid email address"})
        if not subject or not body:
            return jsonify({"ok": False, "error": "subject and body required"})
        html_body = (
            f"<div style='font-family:Arial,sans-serif;max-width:600px;'>"
            f"<p>{body.replace(chr(10), '<br>')}</p>"
            f"<hr style='margin:24px 0;border:none;border-top:1px solid #ddd;'>"
            f"<p style='font-size:.8rem;color:#888;'>Sent from A&amp;P Practice App — "
            f"<a href='https://ap.collegeconnect.biz'>ap.collegeconnect.biz</a></p></div>"
        )
        # If no specific recipient, broadcast to all users who have an email on file
        if not to_addr:
            recipients = [u.get("email") for u in progress.get("users", {}).values()
                          if u.get("email") and "@" in u["email"]]
            if not recipients:
                return jsonify({"ok": False, "error": "No users have email addresses on file."})
            sent, failed = 0, 0
            for addr in recipients:
                ok, _ = _send_email(addr, subject, html_body)
                if ok: sent += 1
                else:  failed += 1
            return jsonify({"ok": True, "msg": f"Sent to {sent} users" + (f" ({failed} failed)" if failed else ".")})
        # Single recipient
        ok, err = _send_email(to_addr, subject, html_body)
        if ok:
            # Store email on user record if we know which user this is
            if user.get("email") != to_addr:
                user["email"] = to_addr
            user.setdefault("email_history", []).append({
                "date":    datetime.utcnow().strftime("%Y-%m-%d %H:%M"),
                "to":      to_addr,
                "subject": subject,
            })
            logic.save_progress(progress)
            return jsonify({"ok": True, "msg": "Email sent."})
        else:
            return jsonify({"ok": False, "error": err})

    elif action == "set_email":
        email_val = str(data.get("email", "")).strip()[:120]
        if email_val and "@" not in email_val:
            return jsonify({"ok": False, "error": "invalid email"})
        user["email"] = email_val
        logic.save_progress(progress)
        return jsonify({"ok": True})

    elif action == "grant_algebra":
        user["algebra_access"] = True
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"{user['display_name']} granted Algebra access."})

    elif action == "revoke_algebra":
        user["algebra_access"] = False
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"Algebra access revoked for {user['display_name']}."})

    return jsonify({"ok": False, "error": "unknown action"}), 400


@app.route("/admin/api/grant", methods=["GET", "POST"])
def admin_api_grant():
    """Token-authenticated API for external systems (e.g. CollegeConnect) to manage student access."""
    if request.method == "POST":
        data = request.get_json(force=True, silent=True) or {}
        token = data.get("token", "")
        action = data.get("action", "")
        user_key = str(data.get("user_key", "")).lower().strip()
    else:
        token = request.args.get("token", "")
        action = request.args.get("action", "")
        user_key = request.args.get("user_key", "").lower().strip()

    if not _admin_token_ok(token):
        return jsonify({"ok": False, "error": "unauthorized"}), 403

    progress = logic.load_progress()
    users = progress.get("users", {})

    if action == "list_users":
        result = [
            {
                "key": k,
                "name": u.get("display_name", k),
                "algebra_access": bool(u.get("algebra_access")),
                "ap_access": bool(u.get("ap_access", True)),
            }
            for k, u in sorted(users.items())
            if k != ADMIN_USERNAME_KEY
        ]
        return jsonify({"ok": True, "users": result})

    if not user_key:
        return jsonify({"ok": False, "error": "user_key required"}), 400

    # Create user if they don't exist (for grant_ap pre-enrollment)
    if action == "create_student":
        display_name = str(data.get("display_name") or user_key).strip() or user_key
        algebra = bool(data.get("algebra"))
        if user_key not in users:
            logic.get_user(progress, display_name)
            logic.save_progress(progress)
            users = progress.get("users", {})
        actual_key = display_name.lower().strip()
        if actual_key not in users:
            actual_key = user_key  # fallback
        if actual_key not in users:
            return jsonify({"ok": False, "error": f"Could not create user '{display_name}'."}), 400
        user = users[actual_key]
        user["ap_access"] = True
        if algebra:
            user["algebra_access"] = True
        logic.save_progress(progress)
        extras = " + Algebra" if algebra else ""
        return jsonify({"ok": True, "msg": f"{user['display_name']} created and granted A&P{extras} access."})

    if user_key not in users and action == "grant_ap":
        logic.get_user(progress, user_key)
        logic.save_progress(progress)
        users = progress.get("users", {})

    if user_key not in users:
        return jsonify({"ok": False, "error": f"User '{user_key}' not found."}), 404

    user = users[user_key]
    if action == "grant_ap":
        user["ap_access"] = True
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"{user['display_name']} granted A&P access."})
    elif action == "revoke_ap":
        user["ap_access"] = False
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"A&P access revoked for {user['display_name']}."})
    elif action == "grant_algebra":
        user["algebra_access"] = True
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"{user['display_name']} granted Algebra access."})
    elif action == "revoke_algebra":
        user["algebra_access"] = False
        logic.save_progress(progress)
        return jsonify({"ok": True, "msg": f"Algebra access revoked for {user['display_name']}."})
    else:
        return jsonify({"ok": False, "error": "unknown action"}), 400


@app.route("/api/admin/stats")
def admin_stats_json():
    """JSON summary of all users for admin dashboard refresh."""
    if not _is_admin_user():
        return jsonify({"error": "unauthorized"}), 403
    progress = logic.load_progress()
    users_raw = progress.get("users", {})
    summaries = [
        _admin_user_summary(k, u)
        for k, u in sorted(users_raw.items())
        if k != ADMIN_USERNAME_KEY
    ]
    return jsonify({"users": summaries})


# ─────────────────────────── HEALTH CHECK ───────────────────────────────────

# ─────────────────────── FEATURE 1: OIAN MUSCLE QUIZ ────────────────────────

@app.route("/quiz/oian")
def oian_quiz():
    """OIAN (Origin · Insertion · Action · Nerve) muscle quiz."""
    _, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    first_q = logic.generate_oian_question()
    return render_template(
        "oian_quiz.html",
        first_question_json=json.dumps(first_q),
        total_muscles=len(logic.OIAN_MUSCLES),
    )


@app.route("/api/oian/question", methods=["POST"])
def api_oian_question():
    """Return a new OIAN question, optionally excluding already-seen muscles."""
    _, user = _get_user()
    if not user:
        return jsonify({"ok": False}), 401
    data    = request.get_json(force=True, silent=True) or {}
    exclude = data.get("exclude", [])
    q       = logic.generate_oian_question(exclude_muscles=exclude)
    return jsonify({"ok": True, "question": q})


# ─────────────── FEATURE 1b: NERVE-DAMAGE CLINICAL 3D QUIZ ──────────────────

@app.route("/quiz/nerve")
def nerve_quiz_select():
    """Region selector for the Nerve-Damage Clinical Scenario 3D quiz."""
    _, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    counts = logic.nerve_quiz_region_counts()
    regions = []
    for slug, meta in logic.NERVE_QUIZ_REGIONS.items():
        regions.append({
            "slug":  slug,
            "name":  meta["name"],
            "emoji": meta["emoji"],
            "count": counts.get(slug, 0),
        })
    return render_template("nerve_quiz_select.html", regions=regions)


@app.route("/quiz/nerve/<region>")
def nerve_quiz(region):
    """Nerve-damage clinical scenario quiz for one body region.

    Generates questions from OIAN_MUSCLES data and renders them using the
    existing clinical3d_quiz template with the ch11 muscle 3D model.
    The same Sketchfab hotspot infrastructure powers both quiz types.
    """
    _, user = _get_user()
    if not user:
        return redirect(url_for("login"))
    if region not in logic.NERVE_QUIZ_REGIONS:
        return redirect(url_for("nerve_quiz_select"))

    questions = logic.generate_nerve_quiz_batch(region=region)
    if not questions:
        return redirect(url_for("nerve_quiz_select"))

    # Load ch11 muscle hotspot data (same model used by clinical3d_quiz)
    all_presets_by_title = {}
    for _key_items in (_load_model_hotspot_presets() or {}).values():
        if isinstance(_key_items, list):
            for _p in _key_items:
                if isinstance(_p, dict) and _p.get("title"):
                    _t = _p["title"].strip()
                    if _t not in all_presets_by_title:
                        all_presets_by_title[_t] = _p

    hotspots_full = _chapter_hotspots(1) or []
    pos_by_title  = {h["title"]: h for h in hotspots_full
                     if isinstance(h, dict) and h.get("title")}

    # Build one hotspot entry per question; use hotspot_key to look up
    # 3D camera position while keeping q["title"] as the display/match key
    seen_titles = set()
    hotspots = []
    for q in questions:
        title       = q["title"]
        hkey        = q.get("hotspot_key", title)   # preset name for position
        if title in seen_titles:
            continue
        seen_titles.add(title)
        p     = all_presets_by_title.get(hkey) or all_presets_by_title.get(title) or {}
        full  = pos_by_title.get(hkey) or pos_by_title.get(title) or {}
        entry = {
            "title": title,
            "label": q.get("label", ""),
            "text":  p.get("text", ""),
        }
        # Prefer chapter hotspot positions (most accurate), fall back to presets
        if full.get("points"):
            entry["points"] = full["points"]
        elif p.get("points"):
            entry["points"] = p["points"]
        hotspots.append(entry)

    meta = logic.NERVE_QUIZ_REGIONS[region]
    return render_template(
        "clinical3d_quiz.html",
        region=region,
        region_name=meta["name"],
        region_emoji=meta["emoji"],
        questions_json=json.dumps(questions),
        hotspots_json=json.dumps(hotspots),
        question_count=len(questions),
        already_completed=False,
    )


@app.route("/manifest.webmanifest")
def pwa_manifest():
    """Public PWA manifest. Contains no user or session data."""
    response = send_from_directory(os.path.join(APP_DIR, "static"), "manifest.webmanifest")
    response.headers["Content-Type"] = "application/manifest+json"
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.route("/sw.js")
def pwa_service_worker():
    """Public service worker with root scope. Never caches authenticated HTML."""
    response = send_from_directory(os.path.join(APP_DIR, "static"), "sw.js")
    response.headers["Content-Type"] = "application/javascript"
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route("/offline")
def pwa_offline():
    """Static offline fallback page with no user or session state."""
    response = send_from_directory(os.path.join(APP_DIR, "static"), "offline.html")
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.route("/healthz")
def healthz():
    """Lightweight liveness probe for the watchdog. No auth required."""
    return jsonify({"status": "ok", "app": "anatomy-physiology"}), 200


@app.errorhandler(500)
def internal_error(exc):
    import traceback
    app.logger.error("Unhandled 500:\n%s", traceback.format_exc())
    return (
        "<h2 style='font-family:Arial;color:#b03030'>Something went wrong</h2>"
        "<p style='font-family:Arial'>The error has been logged. "
        "<a href='/'>Go home</a> or <a href='javascript:history.back()'>go back</a>.</p>",
        500,
    )


@app.errorhandler(Exception)
def unhandled_exception(exc):
    if isinstance(exc, HTTPException):
        return exc
    import traceback
    app.logger.error("Unhandled exception:\n%s", traceback.format_exc())
    return (
        "<h2 style='font-family:Arial;color:#b03030'>Something went wrong</h2>"
        "<p style='font-family:Arial'>The error has been logged. "
        "<a href='/'>Go home</a> or <a href='javascript:history.back()'>go back</a>.</p>",
        500,
    )


# ───────────────────────────── MAIN ─────────────────────────────────────────

_apply_settings_overrides()

_progress_store_started = False
_progress_store_start_lock = threading.Lock()


def ensure_progress_store_started():
    """Import progress.json into SQLite once per process when the DB is empty."""
    global _progress_store_started
    if _progress_store_started:
        return
    with _progress_store_start_lock:
        if _progress_store_started:
            return
        try:
            logic.ensure_progress_store()
        except Exception:
            app.logger.exception("progress store startup failed")
        _progress_store_started = True


@app.before_request
def _ensure_progress_store_on_request():
    ensure_progress_store_started()


@app.teardown_request
def _clear_progress_snapshot(_exc):
    import progress_store
    progress_store.reset_thread_state()


if __name__ == "__main__":
    print("\n  Anatomy & Physiology Practice App\n")
    print("  Local:   http://localhost:5001")
    print("  Network: http://<your-ip>:5001\n")
    ensure_progress_store_started()
    app.run(host="0.0.0.0", port=5001, debug=False)


