"""

Anatomy & Physiology Practice App — Logic / Data Layer

"""

import json

import os

import random

import tempfile

import threading

from datetime import date, datetime, timedelta
from functools import lru_cache

import spaced_repetition

# Single global lock — prevents concurrent Flask threads from interleaving writes
_PROGRESS_LOCK = threading.Lock()



BASE_DIR = os.path.dirname(os.path.abspath(__file__))

_DATA_DIR = (
    "/app/data" if os.path.isdir("/app/data") else
    "/data"     if os.path.isdir("/data")     else
    BASE_DIR
)
PROGRESS_FILE = os.path.join(_DATA_DIR, "progress.json")
PASSAGE_OVERRIDES_FILE = os.environ.get(
    "PASSAGE_OVERRIDES_FILE",
    os.path.join(BASE_DIR, "passage_overrides.json"),
)

QUOTES_FILE   = os.path.join(BASE_DIR, "quotes.json")



QUESTIONS_FILES = {

    "set1": os.path.join(BASE_DIR, "questions_set1.json"),   # A&P 1 Part 1

    "set2": os.path.join(BASE_DIR, "questions_set2.json"),   # A&P 1 Part 2

    "set3": os.path.join(BASE_DIR, "questions_set3.json"),   # A&P 2

}



# Mastery threshold: answer correctly 3Ã— per question

MASTERY_THRESHOLD = {"set1": 3, "set2": 3, "set3": 3, "final_exam": 1}



# Academic progression ranks

RANKS = [

    "Pre-Physical Therapist Assistant",

    "Anatomy Lab Rookie",

    "Tissue Technician",

    "Systems Scholar",

    "Physiology Fellow",

    "Board-Ready Clinician",

]



RANK_REQUIREMENTS = {

    "Anatomy Lab Rookie":    {"sets_mastered": 1},

    "Tissue Technician":     {"sets_mastered": 2},

    "Systems Scholar":       {"sets_mastered": 3},

    "Physiology Fellow":     {"sets_mastered": 3},

    "Board-Ready Clinician": {"belt": True},

}



RANK_ICONS = {

    "Pre-Physical Therapist Assistant": "\U0001f4cb",   # 📋

    "Anatomy Lab Rookie":    "\U0001f52c",              # 🔬

    "Tissue Technician":     "\U0001f9eb",              # 🧫

    "Systems Scholar":       "\U0001f4da",              # 📚

    "Physiology Fellow":     "\U0001fac0",              # 🫀

    "Board-Ready Clinician": "\U0001f3c6",              # 🏆

}



SET_LABELS = {

    "set1":      "A&P 1 — Part 1 (Cells · Tissues · Skin · Skeletal)",

    "set2":      "A&P 1 — Part 2 (Muscular · Nervous · Sensory)",

    "set3":      "A&P 2 (Cardiovascular · Respiratory · Digestive · Renal · Endocrine)",

    "final_exam": "\U0001f393 Final Exam \u2014 Board Prep",   # 🎓

}


def _question_complexity(q):

    question = " ".join(str(q.get("question", "")).split())

    passage = " ".join(str(q.get("passage", "")).split())

    options = " ".join(" ".join(str(v).split()) for v in q.get("options", {}).values())

    return len(question) + (len(options) // 4) + (min(len(passage), 240) // 6)





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ FILE I/O â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



@lru_cache(maxsize=None)
def load_questions(set_id="set1"):

    path = QUESTIONS_FILES.get(set_id)

    if not path or not os.path.exists(path):

        return []

    with open(path, "r", encoding="utf-8-sig") as f:

        data = json.load(f)

    # Ensure every question has a type field

    for q in data:

        q.setdefault("type", "mcq_single")

    _apply_passage_overrides(data)

    return data





def load_all_questions():

    return {sid: load_questions(sid) for sid in ("set1", "set2", "set3")}





@lru_cache(maxsize=None)
def load_chapter_questions(ch_num):

    """Load questions for a single chapter (1-28), normalising option keys to uppercase."""

    path = os.path.join(BASE_DIR, f"questions_ch{int(ch_num):02d}.json")

    if not os.path.exists(path):

        return []

    with open(path, "r", encoding="utf-8-sig") as f:

        data = json.load(f)

    for q in data:

        q.setdefault("type", "mcq_single")

        # Normalise option keys and answer to uppercase so quiz rendering can

        # treat all question sources consistently, regardless of option count.

        opts = q.get("options", {})

        if opts and any(k.islower() for k in opts):

            q["options"] = {k.upper(): v for k, v in opts.items()}

        ans = q.get("answer", "")

        if ans and ans.islower():

            q["answer"] = ans.upper()

    _apply_passage_overrides(data)

    return data


@lru_cache(maxsize=1)
def load_passage_overrides():

    if not os.path.exists(PASSAGE_OVERRIDES_FILE):

        return {}

    with open(PASSAGE_OVERRIDES_FILE, "r", encoding="utf-8") as f:

        data = json.load(f)

    return data if isinstance(data, dict) else {}


def save_passage_overrides(overrides):

    with open(PASSAGE_OVERRIDES_FILE, "w", encoding="utf-8") as f:

        json.dump(overrides, f, ensure_ascii=False, indent=2)

    load_passage_overrides.cache_clear()
    load_questions.cache_clear()
    load_chapter_questions.cache_clear()


def _apply_passage_overrides(questions):

    overrides = load_passage_overrides()

    if not overrides:

        return

    for q in questions:

        override = overrides.get(q.get("id"))

        if override:

            q["passage"] = override





@lru_cache(maxsize=1)
def load_chapters_index():

    """Load the chapters_index.json summary file."""

    path = os.path.join(BASE_DIR, "chapters_index.json")

    if not os.path.exists(path):

        return []

    with open(path, "r", encoding="utf-8-sig") as f:

        return json.load(f)



def load_chapter_summary(ch_num):
    """Load the pre-built CliffNotes summary for a chapter, or None if not built yet."""
    if ch_num is None:
        return None
    path = os.path.join(BASE_DIR, "summaries", f"summary_ch{int(ch_num):02d}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_algebra_chapter_summary(ch_num):
    """Load the pre-built algebra chapter summary, or None if not built yet."""
    if ch_num is None:
        return None
    path = os.path.join(BASE_DIR, "algebra_summaries", f"summary_ch{int(ch_num):02d}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def load_diagram_text_index():
    """Load diagram_text_index.json — maps image filename to OCR/alt text."""
    path = os.path.join(BASE_DIR, "diagram_text_index.json")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_image_caption(filename):
    """Return the diagram text for a given image filename, cleaned up."""
    import re
    if not filename:
        return ""
    text = load_diagram_text_index().get(filename, "")
    if not text:
        return ""
    # Strip review-question noise at the end (lines starting with q-number patterns)
    text = re.sub(r'\s*\d+\.\s+Which of the following.*', '', text, flags=re.DOTALL | re.IGNORECASE)
    # Collapse excess whitespace
    text = re.sub(r'\n{3,}', '\n\n', text.strip())
    return text


def get_topic_passage(ch_num, topic):
    """Return the summary passage for a specific topic within a chapter.

    Matches topic name case-insensitively.  Returns an empty string if the
    chapter summary doesn't exist or the topic isn't found.  Strips common
    boilerplate noise (INTERACTIVE LINK headers, LEARNING OBJECTIVES blocks).
    """
    import re
    summary = load_chapter_summary(ch_num)
    if not summary:
        return ""
    topic_lower = (topic or "").strip().lower()
    for t in summary.get("topics", []):
        if t.get("topic", "").strip().lower() == topic_lower:
            text = t.get("summary", "")
            # Strip leading "INTERACTIVE LINK ... " noise up to first real sentence
            text = re.sub(r"^(INTERACTIVE LINK\s.*?)(?=[A-Z][a-z])", "", text, flags=re.DOTALL)
            # Strip "LEARNING OBJECTIVES By the end of this section, you will be able to:" blocks
            text = re.sub(r"LEARNING OBJECTIVES.*?(?=\n\n|\Z)", "", text, flags=re.DOTALL)
            # Collapse multiple spaces/newlines
            text = re.sub(r"\n{3,}", "\n\n", text)
            # Reverse UTF-8-as-CP1252 mojibake (characters stored wrong during build)
            try:
                text = text.encode("cp1252").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
            # Remove any remaining replacement characters
            text = text.replace("\ufffd", "")
            return text.strip()
    return ""


def list_users():
    """Return a sorted list of display_name strings for all saved users."""
    if not os.path.exists(PROGRESS_FILE):
        return []
    try:
        with _PROGRESS_LOCK:
            with open(PROGRESS_FILE, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        return sorted(u.get("display_name", k) for k, u in data.get("users", {}).items())
    except Exception:
        return []


def load_progress():
    with _PROGRESS_LOCK:
        if not os.path.exists(PROGRESS_FILE):
            data = {"users": {}}
            # write initial file still under the lock
            with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            return data
        try:
            with open(PROGRESS_FILE, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except Exception:
            stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
            corrupt_copy = f"{PROGRESS_FILE}.corrupt_{stamp}"
            try:
                os.replace(PROGRESS_FILE, corrupt_copy)
            except Exception:
                pass
            data = {"users": {}}
            with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            return data

    if not isinstance(data, dict):
        data = {"users": {}}
    users = data.get("users")
    if not isinstance(users, dict):
        data["users"] = {}

    for ukey, user in data["users"].items():
        if isinstance(user, dict) and "sets" not in user:
            _migrate_user(user)
    return data


def save_progress(progress):
    with _PROGRESS_LOCK:
        directory = os.path.dirname(PROGRESS_FILE) or "."
        fd, tmp_path = tempfile.mkstemp(prefix="progress.", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(progress, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, PROGRESS_FILE)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise





def _migrate_user(user):

    old_questions = user.pop("questions", {})

    old_badges    = user.pop("badges_earned", [])

    old_trophy    = user.pop("trophy_earned", False)

    old_streak    = user.pop("streak", 0)

    old_last      = user.pop("last_session_date", None)

    old_history   = user.pop("session_history", [])

    user["sets"] = {

        "set1": {

            "questions":          old_questions,

            "badges_earned":      old_badges,

            "trophy_earned":      old_trophy,

            "streak":             old_streak,

            "last_session_date":  old_last,

            "session_history":    old_history,

        },

        "set2": _empty_set_data(),

        "set3": _empty_set_data(),

    }

    user.setdefault("current_rank",   "Pre-Physical Therapist Assistant")

    user.setdefault("ranks_earned",   ["Pre-Physical Therapist Assistant"])

    user.setdefault("belt_earned",    False)

    user.setdefault("seen_quotes",    [])

    user.setdefault("final_exam",     _empty_final_exam())

    user.setdefault("chapters",       {})





def _empty_set_data():

    return {

        "questions":          {},

        "badges_earned":      [],

        "trophy_earned":      False,

        "streak":             0,

        "last_session_date":  None,

        "session_history":    [],

    }





def _empty_final_exam():

    return {

        "unlocked":     False,

        "completed":    False,

        "question_ids": [],

        "questions":    {},

    }





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ USER â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



def get_user(progress, username):

    key = username.lower().strip()

    if key not in progress["users"]:

        progress["users"][key] = {

            "display_name": username.strip(),

            "sets": {

                "set1": _empty_set_data(),

                "set2": _empty_set_data(),

                "set3": _empty_set_data(),

            },

            "current_rank":  "Pre-Physical Therapist Assistant",

            "ranks_earned":  ["Pre-Physical Therapist Assistant"],

            "belt_earned":   False,

            "seen_quotes":   [],

            "final_exam":    _empty_final_exam(),

            "chapters":      {},

            "algebra":       _empty_algebra_data(),

            "study_dates":   [],

            "sm2_reviewed_today": 0,

            "sm2_reviewed_date": None,

        }

    else:

        user = progress["users"][key]

        if "sets" not in user:

            _migrate_user(user)

        user.setdefault("display_name",  username.strip())

        user.setdefault("current_rank",  "Pre-Physical Therapist Assistant")

        user.setdefault("ranks_earned",  ["Pre-Physical Therapist Assistant"])

        user.setdefault("belt_earned",   False)

        user.setdefault("seen_quotes",   [])

        user.setdefault("final_exam",    _empty_final_exam())

        user.setdefault("chapters",      {})

        for sid in ("set1", "set2", "set3"):

            user["sets"].setdefault(sid, _empty_set_data())

        # Algebra namespace (added in v2)
        user.setdefault("algebra", _empty_algebra_data())

        # Clinical 3D quiz stars (added v3)
        user.setdefault("clinical3d_stars", [])

        # Daily study tracking (added for streaks / today's review summary).
        user.setdefault("study_dates", [])
        user.setdefault("sm2_reviewed_today", 0)
        user.setdefault("sm2_reviewed_date", None)

    return progress["users"][key]





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ SET DATA HELPERS â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



def _set_data(user, set_id):

    if set_id == "final_exam":

        return user["final_exam"]

    if set_id.startswith("ch"):

        chapters = user.setdefault("chapters", {})

        return chapters.setdefault(set_id, _empty_set_data())

    return user["sets"].setdefault(set_id, _empty_set_data())





def _q_state(user, qid, set_id):

    sd = _set_data(user, set_id)

    qs = sd.get("questions")
    if not isinstance(qs, dict):
        qs = {}
        sd["questions"] = qs

    if qid not in qs or not isinstance(qs.get(qid), dict):
        qs[qid] = {"times_seen": 0, "times_correct": 0, "correct_count": 0, "mastered": False}

    st = qs[qid]
    st.setdefault("times_seen", 0)
    st.setdefault("times_correct", 0)
    st.setdefault("correct_count", 0)
    st.setdefault("mastered", False)
    return st





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ QUESTIONS â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



def get_topics(questions):

    seen = set()

    topics = []

    for q in questions:

        t = q.get("topic", "General")

        if t not in seen:

            seen.add(t)

            topics.append(t)

    return topics





def get_session_questions(user, questions, count, set_id="set1",

                          topics=None, include_mastered=False):

    if topics:

        pool = [q for q in questions if q.get("topic") in topics]

    else:

        pool = list(questions)



    if not include_mastered:

        unmastered = [q for q in pool if not _q_state(user, q["id"], set_id)["mastered"]]

        if unmastered:

            pool = unmastered



    random.shuffle(pool)

    return pool[:count]






def build_custom_quiz(user, chapter_nums, count, topics=None, include_mastered=True):
    """Gather questions a-la-carte from any mix of chapters.

    Returns:
        questions  - shuffled/trimmed list of question dicts
        qid_setid  - {qid: set_id_string} so each answer records to the right bucket
    """
    pool = []
    qid_setid = {}
    for ch in chapter_nums:
        ch_key = f"ch{int(ch):02d}"
        qs = load_chapter_questions(int(ch))
        for q in qs:
            if topics and q.get("topic") not in topics:
                continue
            if not include_mastered:
                st = _q_state(user, q["id"], ch_key)
                if st.get("mastered"):
                    continue
            pool.append(q)
            qid_setid[q["id"]] = ch_key
    random.shuffle(pool)
    return pool[:count], qid_setid


def build_algebra_custom_quiz(user, chapter_nums, count, topics=None, include_mastered=True):
    """Gather algebra questions from any mix of chapters."""
    pool = []
    qid_setid = {}
    for ch in chapter_nums:
        ch_key = f"ch{int(ch):02d}"
        qs = load_algebra_chapter_questions(int(ch))
        for q in qs:
            if topics and q.get("topic") not in topics:
                continue
            if not include_mastered:
                st = _q_state(user, q["id"], ch_key)
                if st.get("mastered"):
                    continue
            pool.append(q)
            qid_setid[q["id"]] = ch_key
    random.shuffle(pool)
    return pool[:count], qid_setid


def build_algebra_evaluation_quiz(count=9):
    """Return a short baseline algebra diagnostic: one representative easy question per chapter."""
    selected = []
    qid_setid = {}
    chapter_nums = []
    for ch in load_algebra_chapters_index():
        ch_num = int(ch["chapter"])
        questions = load_algebra_chapter_questions(ch_num)
        if not questions:
            continue

        by_topic = {}
        for q in questions:
            by_topic.setdefault(q.get("topic", "General"), []).append(q)

        topic_candidates = []
        for topic_questions in by_topic.values():
            topic_candidates.append(min(topic_questions, key=lambda item: (_question_complexity(item), item["id"])))

        chosen = min(topic_candidates or questions, key=lambda item: (_question_complexity(item), item["id"]))
        selected.append(chosen)
        qid_setid[chosen["id"]] = f"ch{ch_num:02d}"
        chapter_nums.append(ch_num)

    selected.sort(key=lambda item: (int(item.get("chapter", 0)), _question_complexity(item), item["id"]))
    if count and len(selected) > count:
        selected = selected[:count]
    kept_ids = {q["id"] for q in selected}
    qid_setid = {qid: set_id for qid, set_id in qid_setid.items() if qid in kept_ids}
    chapter_nums = [int(q.get("chapter", qid_setid[q["id"]][2:])) for q in selected]
    return selected, qid_setid, chapter_nums


def get_custom_topics(chapter_nums):
    """Return all unique topics across the given list of chapter numbers."""
    seen = set()
    topics = []
    for ch in chapter_nums:
        for q in load_chapter_questions(int(ch)):
            t = q.get("topic", "General")
            if t not in seen:
                seen.add(t)
                topics.append(t)
    return topics


def get_algebra_custom_topics(chapter_nums):
    """Return all unique topics across the given algebra chapter numbers."""
    seen = set()
    topics = []
    for ch in chapter_nums:
        for q in load_algebra_chapter_questions(int(ch)):
            t = q.get("topic", "General")
            if t not in seen:
                seen.add(t)
                topics.append(t)
    return topics


def build_chapter_search_index():
    """Return {ch_num: lowercase_blob} with all searchable text per chapter.
    Includes question text, all answer options, topic, explanation, fun_fact, definition.
    Used for deep client-side search on the Custom Quiz builder page.
    """
    index = {}
    for ch_num in range(1, 29):
        qs = load_chapter_questions(ch_num)
        parts = []
        for q in qs:
            parts.append(q.get("question", ""))
            parts.append(q.get("topic", ""))
            parts.append(q.get("explanation", ""))
            parts.append(q.get("fun_fact", ""))
            parts.append(q.get("definition", ""))
            for v in q.get("options", {}).values():
                parts.append(str(v))
        index[ch_num] = " ".join(p for p in parts if p).lower()
    return index


def build_algebra_chapter_search_index():
    """Return {ch_num: lowercase_blob} for all searchable algebra chapter text."""
    index = {}
    for ch in load_algebra_chapters_index():
        ch_num = int(ch["chapter"])
        qs = load_algebra_chapter_questions(ch_num)
        parts = []
        for q in qs:
            parts.append(q.get("question", ""))
            parts.append(q.get("topic", ""))
            parts.append(q.get("explanation", ""))
            parts.append(q.get("fun_fact", ""))
            parts.append(q.get("definition", ""))
            parts.append(q.get("passage", ""))
            for v in q.get("options", {}).values():
                parts.append(str(v))
        index[ch_num] = " ".join(p for p in parts if p).lower()
    return index


def get_question_progress(user, qid, set_id="set1"):

    return _q_state(user, qid, set_id)


def iter_existing_question_states(user):
    """Yield (qid, set_id, state) for stored question progress without creating entries."""
    if not isinstance(user, dict):
        return

    chapters = user.get("chapters", {})
    if isinstance(chapters, dict):
        for set_id, sd in chapters.items():
            if not isinstance(sd, dict):
                continue
            questions = sd.get("questions", {})
            if not isinstance(questions, dict):
                continue
            for qid, st in questions.items():
                if isinstance(st, dict):
                    yield qid, set_id, st

    sets = user.get("sets", {})
    if isinstance(sets, dict):
        for set_id, sd in sets.items():
            if not isinstance(sd, dict):
                continue
            questions = sd.get("questions", {})
            if not isinstance(questions, dict):
                continue
            for qid, st in questions.items():
                if isinstance(st, dict):
                    yield qid, set_id, st

    final_exam = user.get("final_exam", {})
    if isinstance(final_exam, dict):
        questions = final_exam.get("questions", {})
        if isinstance(questions, dict):
            for qid, st in questions.items():
                if isinstance(st, dict):
                    yield qid, "final_exam", st


@lru_cache(maxsize=1)
def _anatomy_question_catalog():
    """Map question IDs to chapter/topic metadata for due-review display."""
    catalog = {}
    for ch in load_chapters_index():
        ch_num = int(ch["chapter"])
        set_id = f"ch{ch_num:02d}"
        title = ch.get("title") or f"Chapter {ch_num}"
        for q in load_chapter_questions(ch_num):
            catalog[q["id"]] = {
                "id": q["id"],
                "set_id": set_id,
                "chapter": ch_num,
                "chapter_title": q.get("chapter_title") or title,
                "topic": q.get("topic") or "General",
            }
    for set_id in ("set1", "set2", "set3"):
        for q in load_questions(set_id):
            catalog.setdefault(q["id"], {
                "id": q["id"],
                "set_id": set_id,
                "chapter": None,
                "chapter_title": SET_LABELS.get(set_id, set_id),
                "topic": q.get("topic") or "General",
            })
    return catalog


def _bucket_label(set_id):
    if isinstance(set_id, str) and set_id.startswith("ch") and set_id[2:].isdigit():
        ch_num = int(set_id[2:])
        for ch in load_chapters_index():
            if int(ch["chapter"]) == ch_num:
                return ch.get("title") or f"Chapter {ch_num}"
        return f"Chapter {ch_num}"
    if set_id == "final_exam":
        return "Final Exam"
    return SET_LABELS.get(set_id, set_id or "General")


def _due_item_sort_key(item):
    return (
        item.get("next_review_date") or "0000-00-00",
        item.get("chapter") or 99,
        item.get("qid") or "",
    )


def _canonical_due_item(existing, candidate, catalog):
    """Keep one due entry per qid: prefer the catalog bucket, else the most overdue."""
    catalog_set = (catalog.get(candidate["qid"]) or {}).get("set_id")
    if candidate.get("set_id") == catalog_set and existing.get("set_id") != catalog_set:
        return candidate
    if existing.get("set_id") == catalog_set and candidate.get("set_id") != catalog_set:
        return existing
    if _due_item_sort_key(candidate) < _due_item_sort_key(existing):
        return candidate
    return existing


def get_due_reviews(user, today=None):
    """Return questions due for spaced-repetition review, with a chapter/topic breakdown."""
    today = today or spaced_repetition.app_today()
    catalog = _anatomy_question_catalog()
    due_by_qid = {}
    reviewed_qids = set()

    for qid, set_id, st in iter_existing_question_states(user):
        if qid not in catalog:
            continue
        if spaced_repetition.has_been_reviewed(st):
            reviewed_qids.add(qid)
        if not spaced_repetition.is_due(st, today):
            continue
        meta = catalog.get(qid, {})
        chapter = meta.get("chapter")
        if chapter is None and isinstance(set_id, str) and set_id.startswith("ch") and set_id[2:].isdigit():
            chapter = int(set_id[2:])
        item = {
            "qid": qid,
            "set_id": set_id,
            "chapter": chapter,
            "chapter_title": meta.get("chapter_title") or _bucket_label(set_id),
            "topic": meta.get("topic") or "General",
            "next_review_date": spaced_repetition.normalized_review_date(st.get("next_review_date")),
            "overdue": spaced_repetition.is_overdue(st, today),
        }
        existing = due_by_qid.get(qid)
        due_by_qid[qid] = item if existing is None else _canonical_due_item(existing, item, catalog)

    items = sorted(due_by_qid.values(), key=_due_item_sort_key)

    breakdown_map = {}
    for item in items:
        label = item["chapter_title"]
        bucket = breakdown_map.setdefault(label, {
            "chapter": item.get("chapter"),
            "chapter_title": label,
            "count": 0,
            "topics": [],
        })
        bucket["count"] += 1
        topic = item.get("topic") or "General"
        if topic not in bucket["topics"]:
            bucket["topics"].append(topic)

    breakdown = sorted(
        breakdown_map.values(),
        key=lambda row: (row.get("chapter") is None, row.get("chapter") or 99, row["chapter_title"]),
    )
    return {
        "due_count": len(items),
        "reviewed_count": len(reviewed_qids),
        "has_reviewed": bool(reviewed_qids),
        "items": items,
        "breakdown": breakdown,
        "today": today.isoformat() if hasattr(today, "isoformat") else str(today),
    }


WEAK_EASE_THRESHOLD = 2.1
WEAK_ACCURACY_THRESHOLD = 0.70
FOCUS_ACCURACY_THRESHOLD = 0.40
FOCUS_EASE_THRESHOLD = 1.60
MIN_ATTEMPTS_FOR_WEAK_TOPICS = 1


def _safe_count(value, default=0):
    """Parse a non-negative integer from legacy progress values."""
    if isinstance(value, bool):
        return int(default)
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)
    return count if count > 0 else 0


def _canonical_progress_state(qid, entries, catalog):
    """Pick one stored state per qid so chapters/sets/final_exam do not double-count."""
    if not entries:
        return None
    attempted = [
        item for item in entries
        if _safe_count(item[1].get("times_seen")) > 0
    ]
    pool = attempted or entries
    catalog_set = (catalog.get(qid) or {}).get("set_id")
    for set_id, state in pool:
        if set_id == catalog_set:
            return state
    return max(pool, key=lambda item: _safe_count(item[1].get("times_seen")))[1]


def _topic_status(accuracy, avg_ease, due_count):
    if accuracy < FOCUS_ACCURACY_THRESHOLD or avg_ease < FOCUS_EASE_THRESHOLD:
        return "needs_focus", "Needs Focus"
    if accuracy < WEAK_ACCURACY_THRESHOLD or avg_ease < WEAK_EASE_THRESHOLD:
        return "shaky", "Shaky"
    if due_count > 0:
        return "due", "Due for Review"
    return "strong", "Strong"


def _is_weak_topic(accuracy, avg_ease, due_count, seen):
    if seen <= 0:
        return False
    if accuracy < WEAK_ACCURACY_THRESHOLD:
        return True
    if avg_ease < WEAK_EASE_THRESHOLD:
        return True
    if due_count > 0:
        return True
    return False


def get_weak_topics(user, today=None, limit=8):
    """Rank anatomy topics that need practice from accuracy, ease, and due reviews.

    Ignores stale question IDs, deduplicates by qid, and tolerates partial or
    legacy progress.json entries without mutating stored progress.
    """
    today = today or spaced_repetition.app_today()
    catalog = _anatomy_question_catalog()
    states_by_qid = {}
    for qid, set_id, state in iter_existing_question_states(user):
        if qid not in catalog or not isinstance(state, dict):
            continue
        states_by_qid.setdefault(qid, []).append((set_id, state))

    topic_totals = {}
    for meta in catalog.values():
        key = (meta.get("chapter"), meta.get("topic") or "General")
        topic_totals[key] = topic_totals.get(key, 0) + 1

    buckets = {}
    attempted_qids = 0
    for qid, meta in catalog.items():
        entries = states_by_qid.get(qid)
        if not entries:
            continue
        state = _canonical_progress_state(qid, entries, catalog)
        if not isinstance(state, dict):
            continue
        seen = _safe_count(state.get("times_seen"))
        reviewed = spaced_repetition.has_been_reviewed(state)
        if seen <= 0 and not reviewed:
            continue
        if seen <= 0:
            seen = 1
        correct = min(seen, _safe_count(state.get("times_correct")))
        missed = max(0, seen - correct)
        sm2 = spaced_repetition.read_sm2_state(state)
        due = spaced_repetition.is_due(state, today)
        mastered = bool(state.get("mastered"))
        chapter = meta.get("chapter")
        topic = meta.get("topic") or "General"
        key = (chapter, topic)
        bucket = buckets.setdefault(key, {
            "topic": topic,
            "chapter": chapter,
            "chapter_title": meta.get("chapter_title") or (
                f"Chapter {chapter}" if chapter else "General"
            ),
            "set_id": meta.get("set_id"),
            "seen": 0,
            "correct": 0,
            "missed": 0,
            "ease_total": 0.0,
            "ease_count": 0,
            "due_count": 0,
            "mastered": 0,
            "attempted": 0,
        })
        bucket["seen"] += seen
        bucket["correct"] += correct
        bucket["missed"] += missed
        bucket["ease_total"] += sm2["ease_factor"]
        bucket["ease_count"] += 1
        bucket["attempted"] += 1
        if due:
            bucket["due_count"] += 1
        if mastered:
            bucket["mastered"] += 1
        attempted_qids += 1

    ranked = []
    for key, bucket in buckets.items():
        seen = bucket["seen"]
        accuracy = (bucket["correct"] / seen) if seen else 0.0
        avg_ease = (
            round(bucket["ease_total"] / bucket["ease_count"], 2)
            if bucket["ease_count"] else spaced_repetition.DEFAULT_EASE_FACTOR
        )
        due_count = bucket["due_count"]
        if not _is_weak_topic(accuracy, avg_ease, due_count, seen):
            continue
        status, status_label = _topic_status(accuracy, avg_ease, due_count)
        total = topic_totals.get(key, bucket["attempted"])
        mastered = bucket["mastered"]
        weakness_score = (
            (1.0 - accuracy) * 100.0
            + max(0.0, spaced_repetition.DEFAULT_EASE_FACTOR - avg_ease) * 25.0
            + due_count * 10.0
            + bucket["missed"] * 2.0
        )
        ranked.append({
            "topic": bucket["topic"],
            "chapter": bucket["chapter"],
            "chapter_title": bucket["chapter_title"],
            "set_id": bucket["set_id"],
            "seen": seen,
            "correct": bucket["correct"],
            "missed": bucket["missed"],
            "accuracy": accuracy,
            "acc_pct": int(accuracy * 100),
            "avg_ease": avg_ease,
            "due_count": due_count,
            "mastered": mastered,
            "total": total,
            "mastery_pct": int(mastered / total * 100) if total else 0,
            "status": status,
            "status_label": status_label,
            "weakness_score": round(weakness_score, 2),
        })

    ranked.sort(key=lambda row: (
        -row["weakness_score"],
        row["acc_pct"],
        row["avg_ease"],
        -(row["due_count"]),
        row["chapter"] if row["chapter"] is not None else 99,
        row["topic"],
    ))
    total_weak_count = len(ranked)
    if limit is not None:
        ranked = ranked[: max(0, int(limit))]

    has_enough_data = attempted_qids >= MIN_ATTEMPTS_FOR_WEAK_TOPICS
    if not has_enough_data:
        empty_reason = "insufficient"
    elif not ranked:
        empty_reason = "strong"
    else:
        empty_reason = None

    return {
        "topics": ranked,
        "total_weak_count": total_weak_count,
        "attempted_count": attempted_qids,
        "has_enough_data": has_enough_data,
        "empty_reason": empty_reason,
        "today": today.isoformat() if hasattr(today, "isoformat") else str(today),
    }


def record_answer(user, qid, first_attempt_correct, set_id="set1"):

    st   = _q_state(user, qid, set_id)

    threshold = MASTERY_THRESHOLD.get(set_id, 3)

    st["times_seen"] = int(st.get("times_seen", 0)) + 1

    if first_attempt_correct:

        st["times_correct"]  = int(st.get("times_correct", 0)) + 1

        st["correct_count"]  = int(st.get("correct_count", 0)) + 1

        if st["correct_count"] >= threshold:

            st["mastered"] = True

    else:

        st["correct_count"] = 0  # reset streak on wrong answer

    # SM-2 schedule updates on every recorded quiz/review answer.
    # Existing mastery fields stay intact; missing SM-2 keys are filled with defaults.
    spaced_repetition.apply_review(st, bool(first_attempt_correct))
    sync_sm2_fields(user, qid, st)


SM2_SYNC_FIELDS = (
    "ease_factor",
    "interval",
    "repetitions",
    "next_review_date",
    "last_reviewed_at",
)


def sync_sm2_fields(user, qid, source_state):
    """Copy SM-2 schedule fields to every progress bucket that stores this qid."""
    if not isinstance(source_state, dict):
        return
    for other_qid, _set_id, st in iter_existing_question_states(user):
        if other_qid != qid or st is source_state:
            continue
        for field in SM2_SYNC_FIELDS:
            if field in source_state:
                st[field] = source_state[field]





def record_second_attempt(user, qid, correct, set_id="set1"):

    # Second-attempt corrections are shown for learning purposes but intentionally
    # do NOT count toward mastery — only first-attempt correct answers do.
    pass





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ MASTERY / STATS â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



def mastered_questions(user, questions, set_id="set1"):

    return [q for q in questions if _q_state(user, q["id"], set_id)["mastered"]]





def get_stats(user, questions, set_id="set1"):

    stats = {}

    for q in questions:

        t  = q.get("topic", "General")

        st = _q_state(user, q["id"], set_id)

        if t not in stats:

            stats[t] = {"seen": 0, "correct": 0, "mastered": 0, "total": 0}

        stats[t]["total"]   += 1

        stats[t]["seen"]    += int(st.get("times_seen", 0))

        stats[t]["correct"] += int(st.get("times_correct", 0))

        if st.get("mastered"):

            stats[t]["mastered"] += 1

    return stats





def get_set_summary(user):

    summary = {}

    for sid in ("set1", "set2", "set3"):

        qs    = load_questions(sid)

        total = len(qs)

        sd    = _set_data(user, sid)

        qmap  = sd.get("questions", {})

        mastered = sum(1 for q in qs if qmap.get(q["id"], {}).get("mastered", False))

        badges   = len(sd.get("badges_earned", []))

        streak   = sd.get("streak", 0)

        trophy   = sd.get("trophy_earned", False)

        summary[sid] = {

            "total":    total,

            "mastered": mastered,

            "badges":   badges,

            "streak":   streak,

            "trophy":   trophy,

        }

    return summary





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ BADGES â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



BADGE_MILESTONES = {

    5:  ("CELL BADGE",        "#a3e635", "5 Questions Mastered! Cells are your foundation!"),

    10: ("TISSUE BADGE",      "#34d399", "10 Questions Mastered! Building your knowledge layer by layer!"),

    15: ("ORGAN BADGE",       "#60a5fa", "15 Questions Mastered! The organs are coming alive!"),

    20: ("SYSTEM BADGE",      "#c084fc", "20 Questions Mastered! Systems-level understanding achieved!"),

    25: ("GOLD STETHOSCOPE",  "#fbbf24", "25 Questions Mastered! Clinical-quality knowledge!"),

}





def check_new_badges(user, total_questions, set_id="set1"):

    sd = _set_data(user, set_id)

    qs = sd.get("questions", {})

    mastered_count = sum(1 for st in qs.values() if st.get("mastered"))

    earned = sd.get("badges_earned", [])

    new_badges = []



    for milestone, (title, color, msg) in BADGE_MILESTONES.items():

        if mastered_count >= milestone and milestone not in earned:

            sd["badges_earned"] = earned + [milestone]

            earned = sd["badges_earned"]

            new_badges.append(milestone)



    # Trophy: all questions mastered

    if (not sd.get("trophy_earned")) and mastered_count >= total_questions and total_questions > 0:

        sd["trophy_earned"] = True

        new_badges.append("trophy")



    return new_badges, mastered_count





# ------------------- CHAPTER BODY BADGES ------------------------------------

# Each of the 28 chapters unlocks a body part when the student reaches 80%.

# Collecting all 28 completes the Human Body.



# Each chapter unlocks a real anatomical part visible in the skeleton/muscle diagrams.
# Part names match the labels in skeleton_front.svg (OCR-extracted).
# Alignment: content of chapter → most relevant bone shown in the diagram.
CHAPTER_BADGES = {
    # (part_name, emoji, unlock_message, chapter_topic)
    1:  ("Mandible",            "🦷", "Ch 1 mastered — the jaw: where anatomy begins!",              "Levels of Organization"),
    2:  ("Carpals",             "🤝", "Ch 2 mastered — 8 carpal bones, like atoms in a molecule!",   "Chemical Level"),
    3:  ("Metacarpals",         "✋", "Ch 3 mastered — 5 metacarpals, 5 types of cells!",            "Cellular Level"),
    4:  ("Phalanges (Hand)",    "☝️", "Ch 4 mastered — 14 finger bones, tissues bonded together!",   "Tissue Level"),
    5:  ("Spinal Column",       "🏛️", "Ch 5 mastered — the central axis of the human form!",         "Body Plan"),
    6:  ("Femur",               "🦴", "Ch 6 mastered — the femur: the mightiest long bone!",          "Bone Tissue"),
    7:  ("Skull",               "💀", "Ch 7 mastered — the skull: rigid guardian of the brain!",      "Axial Skeleton"),
    8:  ("Humerus",             "💪", "Ch 8 mastered — the humerus: reach and stride!",               "Appendicular Skeleton"),
    9:  ("Patella",             "🦵", "Ch 9 mastered — the patella: born where bones meet!",          "Joints"),
    10: ("Scapula",             "🔱", "Ch 10 mastered — scapula: anchor for 17 muscles!",             "Muscle Tissue"),
    11: ("Clavicle",            "🌉", "Ch 11 mastered — clavicle: bridge linking power and posture!", "Muscular System"),
    12: ("Cervical Vertebrae",  "🧠", "Ch 12 mastered — 7 cervical vertebrae carry spinal commands!", "Neural Control"),
    13: ("Cranium",             "🔮", "Ch 13 mastered — the cranium: fortress of your 86B neurons!",  "Brain Anatomy"),
    14: ("Thoracic Vertebrae",  "⚡", "Ch 14 mastered — thoracic vertebrae power your torso nerves!", "Somatic NS"),
    15: ("Lumbar Vertebrae",    "🌿", "Ch 15 mastered — lumbar vertebrae: autonomic fibers branch!",  "Autonomic NS"),
    16: ("Manubrium",           "👁️", "Ch 16 mastered — manubrium: feel your heartbeat here!",        "Sensory Organs"),
    17: ("Radius",              "⚗️", "Ch 17 mastered — the radius rotates with every hormone!",      "Endocrine System"),
    18: ("Ulna",                "🩸", "Ch 18 mastered — the ulna traces the arm's inner river!",      "Cardiovascular Blood"),
    19: ("Sternum",             "❤️", "Ch 19 mastered — sternum: shield over 100,000 heartbeats!",   "The Heart"),
    20: ("Tibia",               "🩹", "Ch 20 mastered — tibia red marrow fills your blood vessels!",  "Blood Vessels"),
    21: ("Fibula",              "🛡️", "Ch 21 mastered — fibula: slender sentinel of immunity!",       "Lymph & Immune"),
    22: ("Ribs",                "🫁", "Ch 22 mastered — 12 pairs of ribs: the cage that breathes!",   "Respiratory System"),
    23: ("Tarsals",             "🍽️", "Ch 23 mastered — 7 tarsals, 7 sections of the GI tract!",    "Digestive Tract"),
    24: ("Metatarsals",         "⚡", "Ch 24 mastered — metatarsals: fueling every forward step!",    "Metabolism"),
    25: ("Sacrum",              "🫘", "Ch 25 mastered — sacrum anchors the pelvis near your kidneys!","Urinary System"),
    26: ("Pelvic Girdle",       "⚖️", "Ch 26 mastered — pelvic girdle: where fluid systems meet!",   "Fluid Balance"),
    27: ("Coccyx",              "🧬", "Ch 27 mastered — coccyx: evolution's signature bone!",         "Reproduction"),
    28: ("Phalanges (Foot)",    "👣", "Ch 28 mastered — 14 toe bones: the final blueprint of life!",  "Development & Genetics"),
}

CHAPTER_BADGE_THRESHOLD = 80  # percent mastered needed to earn body part badge

# Chapters that have a 3-D model quiz (book_num / ch_num mapping is 1:1)
CHAPTER_3D_CONTENT = {1, 7, 8, 11}

# Milestone rewards: every 5 correct answers in a chapter unlocks an anatomical structure.
# Format: (threshold_correct, part_name, emoji, short_message)
CHAPTER_MILESTONES = {
    1: [  # Levels of Organization — 22 Qs
        (5,  "Cell",               "🔬", "5 correct — the basic unit of life!"),
        (10, "Tissue",             "🧫", "10 correct — cells organise into tissues!"),
        (15, "Organ",              "🫀", "15 correct — tissues form organs!"),
        (20, "Organ System",       "🩺", "20 correct — organs unite into systems!"),
    ],
    2: [  # Chemical Level — 29 Qs
        (5,  "Hydrogen Bond",      "💧", "5 correct — water's sticky secret!"),
        (10, "Amino Acid",         "🧪", "10 correct — protein building block!"),
        (15, "ATP Molecule",       "⚡", "15 correct — cellular energy currency!"),
        (20, "DNA Helix",          "🧬", "20 correct — the molecule of life!"),
        (25, "Enzyme",             "⚗️", "25 correct — biological catalyst mastered!"),
    ],
    3: [  # Cellular Level — 24 Qs
        (5,  "Cell Membrane",      "🫧", "5 correct — the phospholipid bilayer!"),
        (10, "Mitochondria",       "🔋", "10 correct — powerhouse of the cell!"),
        (15, "Nucleus",            "🔵", "15 correct — command center cracked!"),
        (20, "Ribosome",           "⚙️", "20 correct — protein factory online!"),
    ],
    4: [  # Tissue Level — 24 Qs
        (5,  "Epithelial Tissue",  "🏗️", "5 correct — surfaces and linings unlocked!"),
        (10, "Connective Tissue",  "🕸️", "10 correct — the body's scaffolding!"),
        (15, "Muscle Tissue",      "💪", "15 correct — contraction unlocked!"),
        (20, "Nervous Tissue",     "⚡", "20 correct — all 4 tissue types mastered!"),
    ],
    5: [  # Body Plan — 20 Qs
        (5,  "Sagittal Plane",     "↕️", "5 correct — left-right division!"),
        (10, "Frontal Plane",      "↔️", "10 correct — front-back division!"),
        (15, "Transverse Plane",   "➕", "15 correct — superior-inferior division!"),
        (20, "Body Cavities",      "🫁", "20 correct — all planes and cavities mastered!"),
    ],
    6: [  # Bone Tissue — 39 Qs
        (5,  "Periosteum",         "🟤", "5 correct — outer bone membrane!"),
        (10, "Compact Bone",       "🦷", "10 correct — dense cortical bone mastered!"),
        (15, "Spongy Bone",        "🦴", "15 correct — trabecular architecture decoded!"),
        (20, "Osteoblast",         "🔨", "20 correct — bone builder cell unlocked!"),
        (25, "Osteoclast",         "🗝️", "25 correct — bone resorption cell mastered!"),
        (30, "Red Bone Marrow",    "🩸", "30 correct — hematopoiesis center unlocked!"),
        (35, "Osteon",             "🌀", "35 correct — the Haversian system conquered!"),
    ],
    7: [  # Axial Skeleton — 20 Qs
        (5,  "Mandible",           "🦷", "5 correct — the jaw bone!"),
        (10, "Hyoid",              "🎵", "10 correct — the only unjointed bone!"),
        (15, "Cranium",            "💀", "15 correct — the brain case!"),
        (20, "Vertebral Column",   "🏛️", "20 correct — the axial pillar mastered!"),
    ],
    8: [  # Appendicular Skeleton — 23 Qs
        (5,  "Clavicle",           "🌉", "5 correct — the collarbone bridge!"),
        (10, "Scapula",            "🔱", "10 correct — the shoulder blade!"),
        (15, "Humerus",            "💪", "15 correct — the upper arm bone!"),
        (20, "Radius",             "🌀", "20 correct — the lateral forearm bone!"),
    ],
    9: [  # Joints — 33 Qs
        (5,  "Cartilage",          "🔘", "5 correct — the smooth joint surface!"),
        (10, "Synovial Fluid",     "💧", "10 correct — joint lubricant unlocked!"),
        (15, "Ligament",           "🔗", "15 correct — bone-to-bone connection!"),
        (20, "Tendon",             "🪢", "20 correct — muscle-to-bone connection!"),
        (25, "Meniscus",           "🟠", "25 correct — knee stabilizer unlocked!"),
        (30, "Patella",            "🦵", "30 correct — the sesamoid kneecap!"),
    ],
    10: [  # Muscle Tissue — 26 Qs
        (5,  "Sarcomere",          "⚡", "5 correct — the contractile unit!"),
        (10, "Myosin",             "🪝", "10 correct — thick filament motor protein!"),
        (15, "Actin",              "🧵", "15 correct — the thin filament!"),
        (20, "Motor Unit",         "💡", "20 correct — neuromuscular junction mastered!"),
    ],
    11: [  # Muscular System — 27 Qs
        (5,  "Deltoid",            "🏈", "5 correct — the shoulder cap muscle!"),
        (10, "Bicep Brachii",      "💪", "10 correct — the flexor of the arm!"),
        (15, "Trapezius",          "🧗", "15 correct — the neck and shoulder muscle!"),
        (20, "Quadriceps",         "🦵", "20 correct — the four-headed thigh muscle!"),
        (25, "Gluteus Maximus",    "🪑", "25 correct — largest muscle in the body!"),
    ],
    12: [  # Neural Control — 25 Qs
        (5,  "Neuron",             "⚡", "5 correct — the nerve cell!"),
        (10, "Axon",               "🔌", "10 correct — the signal conductor!"),
        (15, "Myelin Sheath",      "🛡️", "15 correct — the insulation layer!"),
        (20, "Synapse",            "🔗", "20 correct — neurotransmission mastered!"),
    ],
    13: [  # Brain Anatomy — 20 Qs
        (5,  "Cerebrum",           "🧠", "5 correct — the thinking brain!"),
        (10, "Cerebellum",         "🎯", "10 correct — the coordination center!"),
        (15, "Brainstem",          "🌿", "15 correct — the survival control center!"),
        (20, "Limbic System",      "❤️", "20 correct — the emotional brain unlocked!"),
    ],
    14: [  # Somatic NS — 15 Qs
        (5,  "Spinal Nerve",       "⚡", "5 correct — spinal nerve pathway!"),
        (10, "Dermatome",          "🗺️", "10 correct — skin sensory maps mastered!"),
        (15, "Reflex Arc",         "🏹", "15 correct — full somatic NS mastered!"),
    ],
    15: [  # Autonomic NS — 20 Qs
        (5,  "Sympathetic NS",     "🏃", "5 correct — fight-or-flight unlocked!"),
        (10, "Parasympathetic NS", "😴", "10 correct — rest-and-digest mastered!"),
        (15, "Ganglia",            "🔵", "15 correct — autonomic relay stations!"),
        (20, "Vagus Nerve",        "🌊", "20 correct — the wandering nerve mastered!"),
    ],
    16: [  # Sensory Organs — 25 Qs
        (5,  "Cornea",             "👁️", "5 correct — the eye's window!"),
        (10, "Cochlea",            "👂", "10 correct — the spiral hearing organ!"),
        (15, "Olfactory Bulb",     "👃", "15 correct — smell center unlocked!"),
        (20, "Taste Bud",          "👅", "20 correct — gustatory receptor mastered!"),
        (25, "Proprioceptor",      "🎯", "25 correct — all five senses decoded!"),
    ],
    17: [  # Endocrine System — 32 Qs
        (5,  "Pituitary Gland",    "👑", "5 correct — the master gland!"),
        (10, "Thyroid Gland",      "🦋", "10 correct — butterfly gland of metabolism!"),
        (15, "Adrenal Gland",      "⚡", "15 correct — stress hormone factory!"),
        (20, "Pancreas",           "🫘", "20 correct — glucose regulation unlocked!"),
        (25, "Pineal Gland",       "🌙", "25 correct — the circadian clockmaker!"),
        (30, "Parathyroid",        "🪨", "30 correct — calcium regulator mastered!"),
    ],
    18: [  # Cardiovascular Blood — 22 Qs
        (5,  "Red Blood Cell",     "🔴", "5 correct — oxygen carrier unlocked!"),
        (10, "White Blood Cell",   "🤍", "10 correct — the immune soldier!"),
        (15, "Platelet",           "🟠", "15 correct — clotting agent unlocked!"),
        (20, "Plasma",             "💛", "20 correct — liquid matrix of blood mastered!"),
    ],
    19: [  # The Heart — 25 Qs
        (5,  "Right Atrium",       "🫀", "5 correct — receiving chamber!"),
        (10, "Left Ventricle",     "❤️", "10 correct — the power pumping chamber!"),
        (15, "Tricuspid Valve",    "🔺", "15 correct — right AV valve unlocked!"),
        (20, "Aortic Valve",       "💎", "20 correct — great artery gatekeeper!"),
        (25, "Pericardium",        "🛡️", "25 correct — the heart's protective sac!"),
    ],
    20: [  # Blood Vessels — 25 Qs
        (5,  "Aorta",              "🔴", "5 correct — the great artery!"),
        (10, "Capillary",          "🟡", "10 correct — exchange vessel unlocked!"),
        (15, "Vena Cava",          "🔵", "15 correct — the great vein!"),
        (20, "Arteriole",          "🔸", "20 correct — resistance vessel mastered!"),
        (25, "Venule",             "🟣", "25 correct — full vascular tree decoded!"),
    ],
    21: [  # Lymph & Immune — 34 Qs
        (5,  "Lymph Node",         "🟢", "5 correct — the immune checkpoint!"),
        (10, "Spleen",             "🫘", "10 correct — the blood filter!"),
        (15, "Thymus",             "🫧", "15 correct — T-cell school!"),
        (20, "Tonsil",             "🔴", "20 correct — first-line immune defense!"),
        (25, "Lymphocyte",         "⚡", "25 correct — adaptive immune cell!"),
        (30, "Macrophage",         "🦁", "30 correct — the great devourer of the immune system!"),
    ],
    22: [  # Respiratory System — 32 Qs
        (5,  "Trachea",            "🚇", "5 correct — the main airway!"),
        (10, "Bronchiole",         "🌿", "10 correct — small airway unlocked!"),
        (15, "Alveolus",           "🫧", "15 correct — gas exchange sac!"),
        (20, "Diaphragm",          "💨", "20 correct — the breathing muscle!"),
        (25, "Pleura",             "🛡️", "25 correct — lung covering unlocked!"),
        (30, "Lung",               "🫁", "30 correct — full respiratory system mastered!"),
    ],
    23: [  # Digestive Tract — 25 Qs
        (5,  "Esophagus",          "⬇️", "5 correct — the food tube!"),
        (10, "Stomach",            "🫙", "10 correct — acid chamber unlocked!"),
        (15, "Small Intestine",    "🌀", "15 correct — nutrient absorption mastered!"),
        (20, "Large Intestine",    "🔄", "20 correct — water recovery mastered!"),
        (25, "Liver",              "🟤", "25 correct — the metabolic powerhouse organ!"),
    ],
    24: [  # Metabolism — 29 Qs
        (5,  "Glycolysis",         "⚡", "5 correct — glucose breakdown!"),
        (10, "Krebs Cycle",        "🔄", "10 correct — the citric acid cycle!"),
        (15, "Electron Transport", "⚙️", "15 correct — ATP factory maxed out!"),
        (20, "Fatty Acid",         "🧈", "20 correct — lipid metabolism unlocked!"),
        (25, "Amino Group",        "🧪", "25 correct — protein catabolism mastered!"),
    ],
    25: [  # Urinary System — 24 Qs
        (5,  "Nephron",            "🌀", "5 correct — kidney's functional unit!"),
        (10, "Glomerulus",         "🔵", "10 correct — filtration knot unlocked!"),
        (15, "Loop of Henle",      "🔁", "15 correct — concentration mechanism mastered!"),
        (20, "Ureter",             "🚰", "20 correct — drainage channel unlocked!"),
    ],
    26: [  # Fluid Balance — 26 Qs
        (5,  "Intracellular Fluid","💧", "5 correct — fluid inside the cell!"),
        (10, "Extracellular Fluid","🌊", "10 correct — fluid outside cells!"),
        (15, "Aldosterone",        "⚖️", "15 correct — sodium balance hormone!"),
        (20, "ADH",                "🫧", "20 correct — water retention hormone!"),
        (25, "Renin-Angiotensin",  "🔑", "25 correct — blood pressure master key!"),
    ],
    27: [  # Reproduction — 14 Qs
        (5,  "Ovary",              "🌸", "5 correct — the female gonad!"),
        (10, "Testes",             "⚡", "10 correct — sperm and testosterone factory!"),
    ],
    28: [  # Development & Genetics — 28 Qs
        (5,  "Zygote",             "🥚", "5 correct — single cell, full blueprint!"),
        (10, "Embryo",             "🧫", "10 correct — 8 weeks of rapid change!"),
        (15, "Chromosome",         "🧬", "15 correct — 46 stories of you!"),
        (20, "Gene Expression",    "📖", "20 correct — the genome speaks!"),
        (25, "Mitosis",            "🔀", "25 correct — cell division mastered!"),
    ],
}





def check_chapter_badge(user, ch_num):

    """Award the body-part badge for ch_num when mastery reaches 80%.

    Returns a dict {ch_num, part, emoji, msg} if newly awarded, else None.

    """

    ch_key   = f"ch{int(ch_num):02d}"

    sd       = _set_data(user, ch_key)

    qs       = sd.get("questions", {})

    if not qs:

        return None

    total    = len(qs)

    mastered = sum(1 for st in qs.values() if st.get("mastered"))

    pct      = int(mastered / total * 100) if total else 0

    earned   = user.setdefault("chapter_badges", [])

    if ch_num in earned or pct < CHAPTER_BADGE_THRESHOLD:
        return None

    # Chapters with a 3-D model also require the 3-D anatomy quiz to be completed
    if ch_num in CHAPTER_3D_CONTENT and ch_num not in user.get("quiz3d_stars", []):
        return None

    # All anatomy chapters also require the 2-D diagram quiz to be completed
    if ch_num not in user.get("quiz2d_stars", []):
        return None

    earned.append(ch_num)

    info = CHAPTER_BADGES.get(ch_num)

    if not info:

        return None

    part, emoji, msg, topic = info

    return {"ch_num": ch_num, "part": part, "emoji": emoji, "msg": msg, "topic": topic}


def check_quiz3d_star(user, ch_num, score, total):
    """Record a completed 3-D anatomy quiz for ch_num.

    Awards a quiz3d star the first time the user finishes any 10-question round
    for this chapter.  Returns a result dict if newly earned, else None.
    """
    stars = user.setdefault("quiz3d_stars", [])
    if ch_num in stars:
        return None            # already earned

    stars.append(ch_num)
    pct = round(score / total * 100) if total else 0
    return {
        "ch_num": ch_num,
        "title":  f"🧠 3D Anatomy Star — Chapter {ch_num}!",
        "msg":    f"Completed the 3-D anatomy quiz: {score}/{total} ({pct}%).",
        "score":  score,
        "total":  total,
    }


def check_quiz2d_star(user, ch_num, score, total):
    """Record a completed 2-D diagram quiz for ch_num.

    Awards a quiz2d star the first time the user finishes a round.
    Returns a result dict if newly earned, else None.
    """
    stars = user.setdefault("quiz2d_stars", [])
    if ch_num in stars:
        return None
    stars.append(ch_num)
    pct = round(score / total * 100) if total else 0
    return {
        "ch_num": ch_num,
        "title":  f"🖼 Diagram Quiz Star — Chapter {ch_num}!",
        "msg":    f"Completed the diagram quiz: {score}/{total} ({pct}%).",
        "score":  score,
        "total":  total,
    }




def check_clinical3d_star(user, region, score, total):
    """Record a completed Clinical Scenario 3D quiz for a body region.

    Awards a clinical3d star the first time the user finishes a region.
    Returns a result dict if newly earned, else None.
    """
    stars = user.setdefault("clinical3d_stars", [])
    if region in stars:
        return None
    stars.append(region)
    pct = round(score / total * 100) if total else 0
    region_name = region.replace("-", " ").title()
    return {
        "region": region,
        "title":  f"🩺 Clinical Scenarios Star — {region_name}!",
        "msg":    f"Completed the clinical scenario quiz: {score}/{total} ({pct}%).",
        "score":  score,
        "total":  total,
    }


def check_chapter_milestones(user, ch_num):

    """Award milestone badges for ch_num based on cumulative correct answers.

    A milestone unlocks every 5 correct first-attempt answers within the chapter.
    Returns list of dicts [{ch_num, part, emoji, msg, threshold, milestone:True}]
    for any milestones newly earned this call.

    """

    ch_key    = f"ch{int(ch_num):02d}"
    milestones = CHAPTER_MILESTONES.get(int(ch_num), [])

    if not milestones:
        return []

    # Sum all lifetime first-attempt correct answers for questions in this chapter
    sd           = _set_data(user, ch_key)
    qs           = sd.get("questions", {})
    total_correct = sum(int(st.get("times_correct", 0)) for st in qs.values())

    # Track which thresholds have already been awarded
    ch_milestones = user.setdefault("milestone_badges", {})
    ch_earned     = ch_milestones.setdefault(ch_key, [])

    newly_earned = []
    for threshold, part, emoji, msg in milestones:
        if threshold not in ch_earned and total_correct >= threshold:
            ch_earned.append(threshold)
            newly_earned.append({
                "ch_num":    ch_num,
                "part":      part,
                "emoji":     emoji,
                "msg":       msg,
                "threshold": threshold,
                "milestone": True,
            })

    return newly_earned





def get_body_progress(user):

    """Return human-body badge completion data for display."""

    earned = user.get("chapter_badges", [])

    total  = 28

    badges = [

        {

            "ch_num": ch,

            "part":   CHAPTER_BADGES[ch][0],

            "emoji":  CHAPTER_BADGES[ch][1],

            "msg":    CHAPTER_BADGES[ch][2],

            "topic":  CHAPTER_BADGES[ch][3],

            "earned": ch in earned,

        }

        for ch in range(1, 29)

    ]

    return {

        "earned_count": len(earned),

        "total":        total,

        "pct":          int(len(earned) / total * 100),

        "complete":     len(earned) >= total,

        "badges":       badges,

        "earned_list":  earned,

        "milestone_earned": sum(len(v) for v in user.get("milestone_badges", {}).values()),

        "milestone_total":  sum(len(v) for v in CHAPTER_MILESTONES.values()),

    }





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ STREAK â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



def update_streak(user, set_id="set1"):

    sd   = _set_data(user, set_id)

    today = spaced_repetition.app_today().isoformat()

    last  = sd.get("last_session_date")

    streak = int(sd.get("streak", 0))

    if last == today:

        pass  # already updated today

    elif last is None:

        streak = 1

    else:

        last_dt  = datetime.fromisoformat(last)

        today_dt = datetime.fromisoformat(today)

        diff = (today_dt - last_dt).days

        if diff == 1:

            streak += 1

        elif diff > 1:

            streak = 1

    sd["streak"]            = streak

    sd["last_session_date"] = today


def update_global_streak(user):
    """Track a single daily study streak across all sets/chapters."""
    today    = spaced_repetition.app_today().isoformat()
    last     = user.get("daily_last_date")
    streak   = int(user.get("daily_streak", 0))

    if last == today:
        pass  # already counted today
    elif last is None:
        streak = 1
    else:
        last_dt  = datetime.fromisoformat(last)
        today_dt = datetime.fromisoformat(today)
        diff     = (today_dt - last_dt).days
        if diff == 1:
            streak += 1
        else:
            streak = 1

    user["daily_streak"]    = streak
    user["daily_last_date"] = today


STUDY_DATES_CAP = 800
EXAM_QUESTION_COUNTS = (10, 20, 30)
EXAM_TIME_LIMITS_MINUTES = (10, 20, 30)

# Body-system groups used by timed exam mode and score breakdowns.
EXAM_BODY_SYSTEMS = (
    {"id": "foundation", "name": "Foundation", "chapters": (1, 2, 3, 4)},
    {"id": "skeletal", "name": "Skeletal", "chapters": (5, 6, 7, 8, 9)},
    {"id": "muscular", "name": "Muscular", "chapters": (10, 11)},
    {"id": "nervous", "name": "Nervous", "chapters": (12, 13, 14, 15, 16)},
    {"id": "endocrine", "name": "Endocrine", "chapters": (17,)},
    {"id": "cardiovascular", "name": "Cardiovascular", "chapters": (18, 19, 20)},
    {"id": "immune", "name": "Lymph and Immune", "chapters": (21,)},
    {"id": "respiratory", "name": "Respiratory", "chapters": (22,)},
    {"id": "digestive", "name": "Digestive", "chapters": (23, 24)},
    {"id": "urinary", "name": "Urinary and Fluid", "chapters": (25, 26)},
    {"id": "reproductive", "name": "Reproductive and Development", "chapters": (27, 28)},
)


def _normalize_study_dates(raw_dates):
    """Return unique YYYY-MM-DD study dates in America/New_York calendar order."""
    dates = []
    seen = set()
    if not isinstance(raw_dates, (list, tuple)):
        return dates
    for value in raw_dates:
        parsed = spaced_repetition.parse_iso_date(value)
        if parsed is None:
            continue
        iso = parsed.isoformat()
        if iso in seen:
            continue
        seen.add(iso)
        dates.append(iso)
    dates.sort()
    if len(dates) > STUDY_DATES_CAP:
        dates = dates[-STUDY_DATES_CAP:]
    return dates


def _study_date_objects(user, today=None):
    dates = []
    for iso in _normalize_study_dates((user or {}).get("study_dates")):
        parsed = spaced_repetition.parse_iso_date(iso)
        if parsed is not None:
            dates.append(parsed)
    last = spaced_repetition.parse_iso_date((user or {}).get("daily_last_date"))
    if last is not None and last not in dates:
        dates.append(last)
        dates.sort()
    return dates


def record_study_activity(user, today=None, review=False):
    """Record a study day after a quiz or SM-2 review answer.

    Dates are stored as YYYY-MM-DD strings in the app timezone (America/New_York).
    Existing daily_streak fields stay in sync for older dashboard chips.
    """
    if not isinstance(user, dict):
        return user
    today = today or spaced_repetition.app_today()
    today_iso = today.isoformat() if hasattr(today, "isoformat") else str(today)
    dates = _normalize_study_dates(user.get("study_dates"))
    if today_iso not in dates:
        dates.append(today_iso)
        dates.sort()
        if len(dates) > STUDY_DATES_CAP:
            dates = dates[-STUDY_DATES_CAP:]
    user["study_dates"] = dates
    update_global_streak(user)

    if review:
        if user.get("sm2_reviewed_date") != today_iso:
            user["sm2_reviewed_today"] = 0
            user["sm2_reviewed_date"] = today_iso
        user["sm2_reviewed_today"] = _safe_count(user.get("sm2_reviewed_today"), 0) + 1
    return user


def compute_study_streaks(user, today=None):
    """Return current and longest consecutive-day study streaks.

    A streak stays alive when the student studied today or yesterday.
    A gap of two or more days resets the current streak to 0.
    """
    today = today or spaced_repetition.app_today()
    dates = [day for day in _study_date_objects(user, today=today) if day <= today]
    longest = 0
    run = 0
    previous = None
    for day in dates:
        if previous is not None and (day - previous).days == 1:
            run += 1
        else:
            run = 1
        if run > longest:
            longest = run
        previous = day

    current = 0
    if dates:
        last = dates[-1]
        gap = (today - last).days
        if 0 <= gap <= 1:
            current = 1
            for index in range(len(dates) - 2, -1, -1):
                if (dates[index + 1] - dates[index]).days == 1:
                    current += 1
                else:
                    break
    return {
        "current_streak_days": int(current),
        "longest_streak_days": int(longest),
        "studied_today": bool(dates and dates[-1] == today),
        "last_study_date": dates[-1].isoformat() if dates else None,
    }


def reviewed_today_count(user, today=None):
    """Return how many SM-2 review answers were completed today."""
    today = today or spaced_repetition.app_today()
    today_iso = today.isoformat() if hasattr(today, "isoformat") else str(today)
    if not isinstance(user, dict):
        return 0
    if user.get("sm2_reviewed_date") != today_iso:
        return 0
    return _safe_count(user.get("sm2_reviewed_today"), 0)


def today_review_summary(user, today=None):
    """Today's SM-2 review progress for the home dashboard."""
    today = today or spaced_repetition.app_today()
    due = get_due_reviews(user, today=today)
    reviewed_today = reviewed_today_count(user, today=today)
    due_remaining = int(due.get("due_count") or 0)
    total_today = reviewed_today + due_remaining
    pct = int(round((reviewed_today / total_today) * 100)) if total_today else 0
    return {
        "reviewed_today": reviewed_today,
        "due_remaining": due_remaining,
        "total_today": total_today,
        "pct": pct,
        "today": today.isoformat() if hasattr(today, "isoformat") else str(today),
    }


def study_dashboard_summary(user, today=None):
    """Combined streak + today's review payload for the home card."""
    today = today or spaced_repetition.app_today()
    streaks = compute_study_streaks(user, today=today)
    review = today_review_summary(user, today=today)
    summary = {}
    summary.update(streaks)
    summary.update(review)
    return summary


def chapter_body_system(ch_num):
    """Return the exam body-system dict for a chapter number."""
    try:
        chapter = int(ch_num)
    except (TypeError, ValueError):
        return {"id": "other", "name": "Other", "chapters": ()}
    for system in EXAM_BODY_SYSTEMS:
        if chapter in system["chapters"]:
            return system
    return {"id": "other", "name": "Other", "chapters": ()}


def _chapter_question_states(user, ch_num):
    ch_key = f"ch{int(ch_num):02d}"
    chapters = (user or {}).get("chapters") if isinstance(user, dict) else {}
    bucket = chapters.get(ch_key, {}) if isinstance(chapters, dict) else {}
    questions = bucket.get("questions", {}) if isinstance(bucket, dict) else {}
    return questions if isinstance(questions, dict) else {}


def chapter_mastery_rows(user, today=None):
    """Per-chapter mastery using progress, SM-2 accuracy, and overdue counts.

    Mastery counts come from the chapter buckets (`user["chapters"]["chNN"]`),
    which is the same source the Chapters view already uses. Legacy `sets` and
    `final_exam` buckets stay separate study paths and are not mixed into these
    chapter mastery percentages. Due/overdue counts still use `get_due_reviews()`,
    which resolves SM-2 cards across buckets by question id.
    """
    today = today or spaced_repetition.app_today()
    due = get_due_reviews(user, today=today)
    overdue_by_chapter = {}
    due_by_chapter = {}
    for item in due.get("items") or []:
        chapter = item.get("chapter")
        if not chapter:
            continue
        due_by_chapter[chapter] = due_by_chapter.get(chapter, 0) + 1
        if item.get("overdue"):
            overdue_by_chapter[chapter] = overdue_by_chapter.get(chapter, 0) + 1

    rows = []
    for ch in load_chapters_index():
        ch_num = int(ch["chapter"])
        available = int(ch.get("count") or 0)
        questions = load_chapter_questions(ch_num)
        if questions:
            available = len(questions)
        states = _chapter_question_states(user, ch_num)
        mastered = 0
        attempted = 0
        seen_total = 0
        correct_total = 0
        accurate_cards = 0
        for question in questions:
            state = states.get(question["id"]) if isinstance(states.get(question["id"]), dict) else {}
            times_seen = _safe_count(state.get("times_seen"), 0)
            times_correct = _safe_count(state.get("times_correct"), 0)
            if state.get("mastered"):
                mastered += 1
            if times_seen > 0 or spaced_repetition.has_been_reviewed(state):
                attempted += 1
                seen_total += times_seen
                correct_total += times_correct
                if times_seen > 0 and (times_correct / times_seen) >= 0.7:
                    accurate_cards += 1
        mastered_ratio = (mastered / available) if available else 0.0
        accuracy_ratio = (correct_total / seen_total) if seen_total else 0.0
        accurate_ratio = (accurate_cards / attempted) if attempted else 0.0
        if attempted == 0:
            mastery_pct = 0
        else:
            mastery_pct = int(round(100 * (
                (0.55 * mastered_ratio) + (0.25 * accuracy_ratio) + (0.20 * accurate_ratio)
            )))
            mastery_pct = max(0, min(100, mastery_pct))
        overdue_count = int(overdue_by_chapter.get(ch_num, 0))
        due_count = int(due_by_chapter.get(ch_num, 0))
        system = chapter_body_system(ch_num)
        rows.append({
            "chapter": ch_num,
            "title": ch.get("title") or f"Chapter {ch_num}",
            "available": available,
            "attempted": attempted,
            "mastered": mastered,
            "accurate_cards": accurate_cards,
            "accuracy_pct": int(round(accuracy_ratio * 100)) if seen_total else 0,
            "mastery_pct": mastery_pct,
            "overdue_count": overdue_count,
            "due_count": due_count,
            "system_id": system["id"],
            "system_name": system["name"],
            "has_progress": attempted > 0,
        })
    return rows


def pick_weakest_chapter(user, today=None):
    """Pick the weakest attempted chapter, then the next untouched chapter.

    When any chapter has progress, rank attempted chapters that are below 100%
    mastery or still have due/overdue reviews. Fall back to the lowest
    unattempted chapter only when every attempted chapter is fully mastered
    with nothing due. Fall back to Chapter 1 when no chapter has progress yet.
    """
    rows = chapter_mastery_rows(user, today=today)
    if not rows:
        return 1
    if not any(row.get("has_progress") for row in rows):
        return 1

    def _rank(row):
        return (
            int(row.get("mastery_pct") or 0),
            -int(row.get("overdue_count") or 0),
            -int(row.get("due_count") or 0),
            int(row.get("chapter") or 99),
        )

    weak_attempted = [
        row for row in rows
        if row.get("has_progress") and (
            int(row.get("mastery_pct") or 0) < 100
            or int(row.get("overdue_count") or 0) > 0
            or int(row.get("due_count") or 0) > 0
        )
    ]
    if weak_attempted:
        return int(min(weak_attempted, key=_rank).get("chapter") or 1)

    unattempted = [row for row in rows if not row.get("has_progress")]
    if unattempted:
        return int(min(unattempted, key=lambda row: int(row.get("chapter") or 99)).get("chapter") or 1)
    return int(min(rows, key=_rank).get("chapter") or 1)


def resolve_exam_chapters(scope="all", chapters=None, systems=None):
    """Return a sorted unique chapter list for an exam scope."""
    valid = {int(ch["chapter"]) for ch in load_chapters_index()}
    selected = set()
    scope = (scope or "all").strip().lower()
    if scope == "all" and not chapters and not systems:
        return sorted(valid)
    for value in chapters or []:
        try:
            ch_num = int(value)
        except (TypeError, ValueError):
            continue
        if ch_num in valid:
            selected.add(ch_num)
    system_ids = {(system.get("id") or "") for system in EXAM_BODY_SYSTEMS}
    for value in systems or []:
        system_id = str(value or "").strip().lower()
        if system_id not in system_ids:
            continue
        for system in EXAM_BODY_SYSTEMS:
            if system["id"] == system_id:
                selected.update(system["chapters"])
    if not selected and scope == "all":
        return sorted(valid)
    return sorted(ch for ch in selected if ch in valid)


def build_exam_quiz(user, chapter_nums, count):
    """Build a mixed-chapter exam question list and qid→chapter map."""
    chapters = resolve_exam_chapters(scope="selected", chapters=chapter_nums)
    try:
        wanted = int(count)
    except (TypeError, ValueError):
        wanted = 10
    if wanted not in EXAM_QUESTION_COUNTS:
        wanted = 10
    questions, qid_setid = build_custom_quiz(
        user, chapters, wanted, topics=None, include_mastered=True
    )
    qid_chapter = {}
    for qid, set_id in qid_setid.items():
        if isinstance(set_id, str) and set_id.startswith("ch") and set_id[2:].isdigit():
            qid_chapter[qid] = int(set_id[2:])
    return questions, qid_setid, qid_chapter


def exam_score_breakdown(answer_log, qid_chapter):
    """Score an exam by chapter and body system from {qid: correct_bool}."""
    chapter_titles = {
        int(ch["chapter"]): ch.get("title") or f"Chapter {int(ch['chapter'])}"
        for ch in load_chapters_index()
    }
    by_chapter = {}
    by_system = {}
    correct = 0
    total = 0
    for qid, is_correct in (answer_log or {}).items():
        total += 1
        chapter = qid_chapter.get(qid)
        try:
            chapter = int(chapter)
        except (TypeError, ValueError):
            chapter = None
        hit = 1 if is_correct else 0
        correct += hit
        if chapter:
            bucket = by_chapter.setdefault(chapter, {
                "chapter": chapter,
                "title": chapter_titles.get(chapter, f"Chapter {chapter}"),
                "correct": 0,
                "total": 0,
            })
            bucket["total"] += 1
            bucket["correct"] += hit
            system = chapter_body_system(chapter)
            sys_bucket = by_system.setdefault(system["id"], {
                "id": system["id"],
                "name": system["name"],
                "correct": 0,
                "total": 0,
            })
            sys_bucket["total"] += 1
            sys_bucket["correct"] += hit

    def _with_pct(row):
        row = dict(row)
        row["pct"] = int(round((row["correct"] / row["total"]) * 100)) if row["total"] else 0
        return row

    chapters = [_with_pct(by_chapter[key]) for key in sorted(by_chapter)]
    systems = [_with_pct(by_system[system["id"]]) for system in EXAM_BODY_SYSTEMS if system["id"] in by_system]
    if "other" in by_system:
        systems.append(_with_pct(by_system["other"]))
    return {
        "correct": correct,
        "total": total,
        "pct": int(round((correct / total) * 100)) if total else 0,
        "chapters": chapters,
        "systems": systems,
    }



# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ RANK â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



def _count_mastered_sets(user):

    count = 0

    for sid in ("set1", "set2", "set3"):

        sd = _set_data(user, sid)

        if sd.get("trophy_earned"):

            count += 1

    return count





def check_rank_up(user):

    current_idx = RANKS.index(user.get("current_rank", "Pre-Physical Therapist Assistant"))

    new_ranks = []

    mastered_sets = _count_mastered_sets(user)



    for rank, reqs in RANK_REQUIREMENTS.items():

        idx = RANKS.index(rank)

        if idx <= current_idx:

            continue

        if reqs.get("belt") and not user.get("belt_earned"):

            continue

        if reqs.get("sets_mastered", 0) > mastered_sets:

            continue

        user["current_rank"] = rank

        if rank not in user.get("ranks_earned", []):

            user["ranks_earned"].append(rank)

        new_ranks.append(rank)

        current_idx = idx



    return new_ranks





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ FINAL EXAM â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



def check_final_exam_unlock(user):

    mastered_sets = _count_mastered_sets(user)

    if mastered_sets >= 3 and not user["final_exam"].get("unlocked"):

        user["final_exam"]["unlocked"] = True

        return True

    return False





def build_final_exam(user, all_q):

    """Pick the 30 most-failed (or least-mastered) questions from all sets."""

    candidates = []

    for sid, qs in all_q.items():

        sd  = _set_data(user, sid)

        qmap = sd.get("questions", {})

        for q in qs:

            st = qmap.get(q["id"], {})

            seen    = int(st.get("times_seen",    0))

            correct = int(st.get("times_correct", 0))

            mastered = st.get("mastered", False)

            # score: prefer wrong/unseen questions

            wrong = seen - correct if seen > 0 else 0

            score = wrong * 2 + (1 if not mastered else 0)

            candidates.append((score, q["id"]))



    candidates.sort(key=lambda x: -x[0])

    ids = [qid for _, qid in candidates[:30]]

    if len(ids) < 30:

        # Backfill with random ones

        all_ids = [q["id"] for qs in all_q.values() for q in qs]

        random.shuffle(all_ids)

        for qid in all_ids:

            if qid not in ids:

                ids.append(qid)

            if len(ids) >= 30:

                break

    user["final_exam"]["question_ids"] = ids

    return ids





def check_final_exam_complete(user):

    fe = user.get("final_exam", {})

    if not fe.get("unlocked") or fe.get("completed"):

        return fe.get("completed", False)

    q_ids = fe.get("question_ids", [])

    if not q_ids:

        return False

    qmap = fe.get("questions", {})

    mastered_all = all(qmap.get(qid, {}).get("mastered", False) for qid in q_ids)

    if mastered_all:

        fe["completed"] = True

        return True

    return False





# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€ QUOTES â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€



def get_quote(user, category="general"):

    try:

        with open(QUOTES_FILE, "r", encoding="utf-8-sig") as f:

            all_quotes = json.load(f)

    except Exception:

        return ("The human body is the best picture of the human soul.", "Ludwig Wittgenstein")



    pool = all_quotes.get(category, all_quotes.get("general", []))

    if not pool:

        pool = all_quotes.get("general", [])

    if not pool:

        return ("Study hard. The body rewards the curious.", "A&P Practice App")



    seen = user.get("seen_quotes", [])

    unseen = [q for q in pool if q["text"] not in seen]

    if not unseen:

        user["seen_quotes"] = []

        unseen = pool



    chosen = random.choice(unseen)

    user.setdefault("seen_quotes", []).append(chosen["text"])

    return chosen["text"], chosen["source"]





# ─────────────────────────────────────────────────────────────────────────────
# ALGEBRA CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

ALGEBRA_RANKS = [
    "Algebra Apprentice",
    "Equation Explorer",
    "Function Finder",
    "Polynomial Pro",
    "Calculus-Ready Scholar",
]

ALGEBRA_RANK_ICONS = {
    "Algebra Apprentice":     "\U0001f4d0",  # 📐
    "Equation Explorer":      "\u2696\ufe0f",  # ⚖️
    "Function Finder":        "\U0001f4c8",  # 📈
    "Polynomial Pro":         "\U0001f9ee",  # 🧮
    "Calculus-Ready Scholar": "\U0001f393",  # 🎓
}

ALGEBRA_RANK_REQUIREMENTS = {
    "Equation Explorer":      {"alg_chapter_badges": 1},
    "Function Finder":        {"alg_chapter_badges": 3},
    "Polynomial Pro":         {"alg_chapter_badges": 6},
    "Calculus-Ready Scholar": {"alg_chapter_badges": 9},
}

ALGEBRA_MASTERY_THRESHOLD = 3

# Chapter badges for College Algebra 2e (9 chapters)
# (part_name, emoji, unlock_message, chapter_topic)
ALGEBRA_CHAPTER_BADGES = {
    1: ("Real Numbers",          "\U0001f522", "Ch 1 mastered — foundations of algebra!",              "Prerequisites"),
    2: ("Equation Solver",       "\u2696\ufe0f", "Ch 2 mastered — equations in balance!",             "Equations & Inequalities"),
    3: ("Function Explorer",     "\U0001f4c8", "Ch 3 mastered — functions visualized!",               "Functions"),
    4: ("Linear Master",         "\U0001f4cf", "Ch 4 mastered — linear thinking achieved!",           "Linear Functions"),
    5: ("Polynomial Pro",        "\U0001f9ee", "Ch 5 mastered — polynomials conquered!",              "Polynomial & Rational Functions"),
    6: ("Exponential Climber",   "\U0001f4ca", "Ch 6 mastered — growth and decay unlocked!",          "Exponential & Logarithmic Functions"),
    7: ("Systems Analyst",       "\U0001f517", "Ch 7 mastered — systems solved!",                     "Systems of Equations & Inequalities"),
    8: ("Conic Cartographer",    "\U0001f300", "Ch 8 mastered — conics mapped!",                      "Analytic Geometry"),
    9: ("Sequence Seeker",       "\U0001f501", "Ch 9 mastered — sequences complete!",                 "Sequences, Probability & Counting"),
}

ALGEBRA_CHAPTER_BADGE_THRESHOLD = 80  # percent mastered to earn chapter badge

ALGEBRA_CHAPTER_MILESTONES = {
    1: [
        (5,  "Integer",        "\U0001f522", "5 correct — integers mastered!"),
        (10, "Fraction",       "\U0001f9ee", "10 correct — fractions unlocked!"),
        (15, "Radical",        "\u221a",     "15 correct — radicals simplified!"),
        (20, "Polynomial",     "\U0001f4d0", "20 correct — polynomials introduced!"),
    ],
    2: [
        (5,  "Linear Eq.",     "\u2212",     "5 correct — linear equations solved!"),
        (10, "Quadratic",      "\U0001f4c8", "10 correct — quadratics tackled!"),
        (15, "Inequality",     "\u2265",     "15 correct — inequalities mastered!"),
        (20, "Abs. Value",     "|x|",         "20 correct — absolute value solved!"),
    ],
    3: [
        (5,  "Relation",       "\U0001f517", "5 correct — relations defined!"),
        (10, "Function",       "f(x)",        "10 correct — function notation mastered!"),
        (15, "Domain/Range",   "\U0001f4d0", "15 correct — domain & range unlocked!"),
        (20, "Transformation", "\U0001f4ca", "20 correct — transformations applied!"),
    ],
    4: [
        (5,  "Slope",          "m",           "5 correct — slope calculated!"),
        (10, "y-intercept",    "b",           "10 correct — intercepts found!"),
        (15, "Linear Model",   "\U0001f4c8", "15 correct — linear models built!"),
        (20, "Parallel Lines", "\u2225",     "20 correct — parallel & perpendicular mastered!"),
    ],
    5: [
        (5,  "Monomial",       "\U0001f9ee", "5 correct — monomials mastered!"),
        (10, "Binomial",       "\U0001f4d0", "10 correct — binomials factored!"),
        (15, "Rational Fn.",   "\u00f7",     "15 correct — rational functions unlocked!"),
        (20, "Asymptote",      "\u21e5",     "20 correct — asymptotes identified!"),
        (25, "End Behavior",   "\u2192\u221e", "25 correct — end behavior mastered!"),
    ],
    6: [
        (5,  "Exp. Base",      "a^x",        "5 correct — exponential base mastered!"),
        (10, "Log. Rule",      "log",        "10 correct — logarithm rules applied!"),
        (15, "Natural Log",    "ln",         "15 correct — natural log unlocked!"),
        (20, "Growth/Decay",   "\U0001f4c9", "20 correct — growth & decay modelled!"),
    ],
    7: [
        (5,  "2-Var System",   "\U0001f4d0", "5 correct — 2-variable systems solved!"),
        (10, "Substitution",   "\u21d2",     "10 correct — substitution mastered!"),
        (15, "Elimination",    "\u2212",     "15 correct — elimination applied!"),
        (20, "Matrix",         "\U0001f9ee", "20 correct — matrices introduced!"),
    ],
    8: [
        (5,  "Parabola",       "\U0001f300", "5 correct — parabola graphed!"),
        (10, "Circle",         "\u25cb",     "10 correct — circle equations mastered!"),
        (15, "Ellipse",        "\u2022",     "15 correct — ellipses plotted!"),
        (20, "Hyperbola",      "\u221e",     "20 correct — hyperbolas charted!"),
    ],
    9: [
        (5,  "Sequence",       "\U0001f501", "5 correct — sequences introduced!"),
        (10, "Arithmetic",     "a+d",        "10 correct — arithmetic series mastered!"),
        (15, "Geometric",      "ar^n",       "15 correct — geometric series unlocked!"),
        (20, "Binomial Thm.",  "\U0001f393", "20 correct — binomial theorem applied!"),
    ],
}


@lru_cache(maxsize=1)
def load_algebra_chapters_index():
    """Load algebra_chapters_index.json."""
    path = os.path.join(BASE_DIR, "algebra_chapters_index.json")
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


@lru_cache(maxsize=None)
def load_algebra_chapter_questions(ch_num):
    """Load algebra chapter questions, normalising option keys to uppercase."""
    path = os.path.join(BASE_DIR, f"algebra_questions_ch{int(ch_num):02d}.json")
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    chapter_info = next((item for item in load_algebra_chapters_index() if int(item["chapter"]) == int(ch_num)), {})
    for q in data:
        q.setdefault("type", "mcq_single")
        q.setdefault("chapter", int(ch_num))
        q.setdefault("chapter_title", chapter_info.get("title", f"Chapter {int(ch_num)}"))
        q.setdefault("topic", chapter_info.get("topic") or q.get("chapter_title") or "General")
        opts = q.get("options", {})
        if opts and any(k.islower() for k in opts):
            q["options"] = {k.upper(): v for k, v in opts.items()}
        ans = q.get("answer", "")
        if ans and ans.islower():
            q["answer"] = ans.upper()
    return data


def load_all_algebra_questions():
    """Return all algebra chapter questions flattened into a single list."""
    all_q = []
    for ch in load_algebra_chapters_index():
        all_q.extend(load_algebra_chapter_questions(int(ch["chapter"])))
    return all_q


def _empty_algebra_data():
    """Return a fresh algebra user namespace."""
    return {
        "chapters": {},
        "current_rank":   "Algebra Apprentice",
        "ranks_earned":   ["Algebra Apprentice"],
        "belt_earned":    False,
        "chapter_badges": [],
        "daily_streak":   0,
        "daily_last_date": None,
        "total_correct":  0,
        "total_answered": 0,
        "seen_quotes":    [],
    }


def check_algebra_rank_up(alg_data):
    """Award algebra rank advancements. Returns list of new rank names earned."""
    current = alg_data.get("current_rank", "Algebra Apprentice")
    earned  = alg_data.setdefault("ranks_earned", ["Algebra Apprentice"])
    badges  = len(alg_data.get("chapter_badges", []))
    new_ranks = []
    if badges >= len(ALGEBRA_CHAPTER_BADGES):
        alg_data["belt_earned"] = True
    for rank in ALGEBRA_RANKS:
        if rank in earned:
            continue
        req = ALGEBRA_RANK_REQUIREMENTS.get(rank, {})
        if req.get("alg_chapter_badges", 0) <= badges:
            earned.append(rank)
            alg_data["current_rank"] = rank
            new_ranks.append(rank)
    return new_ranks


def check_algebra_chapter_badge(alg_data, ch_num, ch_questions):
    """Award algebra chapter badge at ALGEBRA_CHAPTER_BADGE_THRESHOLD% mastery."""
    earned = alg_data.setdefault("chapter_badges", [])
    if ch_num in earned:
        return None
    ch_key = f"ch{int(ch_num):02d}"
    sd = alg_data.get("chapters", {}).get(ch_key, {})
    q_states = sd.get("questions", {})
    total = len(ch_questions) if ch_questions else 0
    if total == 0:
        return None
    mastered = sum(1 for s in q_states.values() if s.get("mastered"))
    pct = int(mastered / total * 100)
    if pct >= ALGEBRA_CHAPTER_BADGE_THRESHOLD:
        earned.append(ch_num)
        info = ALGEBRA_CHAPTER_BADGES.get(ch_num)
        if info:
            return {"type": "chapter_badge", "ch": ch_num,
                    "part": info[0], "emoji": info[1], "msg": info[2]}
    return None


def get_algebra_body_progress(alg_data):
    """Return algebra chapter completion summary (mirrors get_body_progress)."""
    earned = alg_data.get("chapter_badges", [])
    total  = len(ALGEBRA_CHAPTER_BADGES)
    return {
        "earned_count": len(earned),
        "total":        total,
        "pct":          int(len(earned) / total * 100) if total else 0,
        "complete":     len(earned) >= total,
        "milestone_earned": len(earned),
        "milestone_total":  total,
    }


# ─────────────────────────────── VIDEO PROGRESS ───────────────────────────────

CHAPTER_REVIEWS_DIR = os.path.join(BASE_DIR, "chapter_reviews")
_video_count_cache: dict[int, int] = {}


def get_chapter_video_count(ch_num: int) -> int:
    """Return total number of videos for a chapter (cached after first read)."""
    if ch_num in _video_count_cache:
        return _video_count_cache[ch_num]
    path = os.path.join(CHAPTER_REVIEWS_DIR, f"review_ch{int(ch_num):02d}.json")
    if not os.path.exists(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        count = len(data.get("videos", []))
    except Exception:
        count = 0
    _video_count_cache[ch_num] = count
    return count


def load_chapter_review_videos(ch_num):
    """Load extracted Chapter Review + video data for ch_num, or None if not built yet."""
    if ch_num is None:
        return None
    path = os.path.join(CHAPTER_REVIEWS_DIR, f"review_ch{int(ch_num):02d}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def record_video_watched(user, ch_num, video_id):
    """Mark a video as watched — idempotent (set semantics)."""
    ch_key  = f"ch{int(ch_num):02d}"
    watched = user.setdefault("chapter_videos", {}).setdefault(ch_key, [])
    if video_id not in watched:
        watched.append(video_id)


def get_video_progress(user, ch_num, total_videos):
    """Return video progress dict for a chapter."""
    ch_key  = f"ch{int(ch_num):02d}"
    watched = user.get("chapter_videos", {}).get(ch_key, [])
    n       = len(watched)
    total   = int(total_videos or 0)
    return {
        "watched":     n,
        "total":       total,
        "pct":         int(n / total * 100) if total else 0,
        "all_done":    total > 0 and n >= total,
        "watched_ids": list(watched),
    }


VIDEO_STAR_MILESTONES = {
    1:  ("🌟 First Video Star!",    "You watched all the videos in your first chapter!"),
    5:  ("⭐ 5 Video Stars!",       "You've completed 5 full chapter video sets!"),
    10: ("💫 10 Video Stars!",      "Ten chapters done — you're a video champion!"),
    20: ("🏅 20 Video Stars!",      "20 chapter video sets complete — incredible!"),
    28: ("🎖 Video Master!",        "Every OpenStax A&P video watched. Legendary!"),
}


def check_chapter_video_star(user, ch_num, total_videos):
    """
    Award a 📺 Video Star for ch_num when all videos have been watched.

    Returns a dict {ch_num, title, msg, …} if newly awarded, else None.
    Also awards cross-chapter VIDEO_STAR_MILESTONES when thresholds are reached.
    """
    prog = get_video_progress(user, ch_num, total_videos)
    if not prog["all_done"]:
        return None

    stars = user.setdefault("video_stars", [])
    if ch_num in stars:
        return None  # already earned

    stars.append(ch_num)
    n_stars = len(stars)

    # Cross-chapter milestone check
    milestone_key = None
    earned_ms     = user.setdefault("video_star_milestones", [])
    for threshold in sorted(VIDEO_STAR_MILESTONES):
        if n_stars >= threshold and threshold not in earned_ms:
            earned_ms.append(threshold)
            milestone_key = threshold  # keep the highest newly-earned milestone

    result = {
        "ch_num": ch_num,
        "emoji":  "📺",
        "title":  f"📺 VIDEO STAR — Chapter {ch_num}!",
        "msg":    f"All videos watched! {n_stars} chapter star(s) total.",
    }
    if milestone_key:
        ms_title, ms_msg = VIDEO_STAR_MILESTONES[milestone_key]
        result["milestone_title"] = ms_title
        result["milestone_msg"]   = ms_msg

    return result


# ─────────────────────────── BOOK READER ──────────────────────────────────────

import xml.etree.ElementTree as _ET
import html as _html

_NS_CNXML = "http://cnx.rice.edu/cnxml"
_NS_COL   = "http://cnx.rice.edu/collxml"
_NS_MD    = "http://cnx.rice.edu/mdml"

# Sections whose class attribute marks them as back-matter — skip in reader
_SKIP_CLASSES = {"multiple-choice", "review-questions", "critical-thinking",
                 "references", "glossary", "free-response", "short-answer",
                 "conceptual-questions", "problems"}

_book_index_cache = None  # list of {chapter, title, sections:[{module_id,title,label}]}


def _cnxml_inline_to_html(el):
    """Convert the *children* of a block element to safe inner HTML."""
    parts = [_html.escape(el.text or "")]
    for child in el:
        tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        inner = _cnxml_inline_to_html(child)
        if tag == "term":
            parts.append(f'<strong class="term">{inner}</strong>')
        elif tag == "emphasis":
            effect = child.get("effect", "bold")
            parts.append(f"<em>{inner}</em>" if effect == "italics" else f"<strong>{inner}</strong>")
        elif tag in ("link", "foreign"):
            parts.append(inner)
        elif tag == "sub":
            parts.append(f"<sub>{inner}</sub>")
        elif tag == "sup":
            parts.append(f"<sup>{inner}</sup>")
        elif tag == "newline":
            parts.append("<br>")
        else:
            parts.append(inner)
        parts.append(_html.escape(child.tail or ""))
    return "".join(parts)


def _cnxml_list_to_html(el):
    """Convert a <list> element to <ul>/<ol> HTML."""
    list_type = el.get("list-type", "bulleted")
    tag = "ol" if list_type == "enumerated" else "ul"
    items = []
    for child in el:
        ctag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        if ctag == "item":
            items.append(f"<li>{_cnxml_inline_to_html(child)}</li>")
    return f"<{tag}>{''.join(items)}</{tag}>"


def _cnxml_note_to_html(el):
    """Convert a <note> element to a styled callout div."""
    note_class = el.get("class", el.get("type", "note"))
    label_map = {
        "anatomy": "🔬 Anatomy Insight", "physiology": "⚡ Physiology",
        "homeostatic": "⚖️ Homeostatic Imbalances", "career": "💼 Career Connection",
        "everyday": "🌍 Everyday Connection", "interactive": "🔗 Interactive Link",
        "aging": "👴 Aging and the…", "diseases": "🏥 Diseases & Disorders",
    }
    label = label_map.get(note_class, "📌 Note")
    inner = _cnxml_content_to_html(el)
    return f'<div class="book-note book-note-{_html.escape(note_class)}">' \
           f'<div class="book-note-label">{label}</div>{inner}</div>'


_OPENSTAX_MEDIA_BASE = (
    "https://raw.githubusercontent.com/openstax/osbooks-anatomy-physiology/main/media/"
)


def _figure_img_src(el):
    """Return the resolved image URL from a <figure>'s <media><image> element, or ''."""
    img_el = el.find(f".//{{{_NS_CNXML}}}image")
    if img_el is None:
        return ""
    src = (img_el.get("src") or "").strip()
    if not src:
        return ""
    # src is like '../../media/01_01ab_Gross_and_Microscopic_Anatomy.jpg'
    # strip the leading relative path components and build the GitHub raw URL
    filename = src.split("/")[-1]
    if not filename:
        return ""
    return _OPENSTAX_MEDIA_BASE + filename


def _cnxml_figure_to_html(el):
    """Convert a <figure> element to an image + caption block."""
    caption_el = el.find(f".//{{{_NS_CNXML}}}caption")
    title_el   = el.find(f"{{{_NS_CNXML}}}title")
    media_el   = el.find(f"{{{_NS_CNXML}}}media")
    title_text = _html.escape((title_el.text or "").strip()) if title_el is not None else ""
    caption    = _cnxml_inline_to_html(caption_el) if caption_el is not None else ""
    img_src    = _figure_img_src(el)
    alt_text   = _html.escape((media_el.get("alt") or title_text or "Figure").strip()) if media_el is not None else (title_text or "Figure")

    parts = ['<figure class="book-figure">']
    if img_src:
        parts.append(
            f'<img class="book-figure-img" src="{_html.escape(img_src)}" '
            f'alt="{alt_text}" loading="lazy" '
            f'onerror="this.style.display=\'none\';">'
        )
    if title_text:
        parts.append(f'<figcaption class="book-figure-title">{title_text}</figcaption>')
    if caption:
        parts.append(f'<figcaption class="book-figure-caption">{caption}</figcaption>')
    parts.append("</figure>")
    return "".join(parts)


def _cnxml_content_to_html(parent_el):
    """Recursively render children of a block-level element."""
    parts = []
    for el in parent_el:
        tag = el.tag.split("}")[-1] if "}" in el.tag else el.tag
        if tag == "para":
            parts.append(f"<p>{_cnxml_inline_to_html(el)}</p>")
        elif tag == "list":
            parts.append(_cnxml_list_to_html(el))
        elif tag == "table":
            parts.append(_cnxml_table_to_html(el))
        elif tag == "figure":
            parts.append(_cnxml_figure_to_html(el))
        elif tag == "note":
            parts.append(_cnxml_note_to_html(el))
        elif tag == "section":
            sec_class = el.get("class", "")
            if sec_class in _SKIP_CLASSES:
                continue
            stitle_el = el.find(f"{{{_NS_CNXML}}}title")
            stitle    = _html.escape((stitle_el.text or "").strip()) if stitle_el is not None else ""
            inner     = _cnxml_content_to_html(el)
            if stitle:
                cls = "book-subsec-summary" if sec_class == "summary" else "book-subsec"
                parts.append(f'<div class="{cls}"><h4>{stitle}</h4>{inner}</div>')
            else:
                parts.append(inner)
        elif tag == "title":
            pass  # module-level title handled as section heading
        elif tag in ("metadata", "glossary"):
            pass
        # inline para text directly in content (no section wrapper)
    return "".join(parts)


def _cnxml_table_to_html(el):
    """Convert a <table> element to a basic HTML table."""
    rows = []
    for tbody in el.iter(f"{{{_NS_CNXML}}}tbody"):
        for row in tbody:
            rtag = row.tag.split("}")[-1] if "}" in row.tag else row.tag
            if rtag != "row":
                continue
            cells = []
            for entry in row:
                etag = entry.tag.split("}")[-1] if "}" in entry.tag else entry.tag
                if etag == "entry":
                    cells.append(f"<td>{_cnxml_inline_to_html(entry)}</td>")
            if cells:
                rows.append(f"<tr>{''.join(cells)}</tr>")
    if not rows:
        return ""
    return f'<table class="book-table">{"".join(rows)}</table>'


def cnxml_module_to_html(module_id: str) -> dict:
    """
    Parse a CNXML module from cnxml_cache/ and return:
        {"title": str, "html": str}
    Returns empty dict if module not found.
    """
    cache_path = os.path.join(BASE_DIR, "cnxml_cache", f"{module_id}.xml")
    if not os.path.exists(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            xml_text = f.read()
        root = _ET.fromstring(xml_text)
    except Exception:
        return {}

    title_el = root.find(f"{{{_NS_CNXML}}}title")
    if title_el is None:
        title_el = root.find("title")
    title = (title_el.text or "").strip() if title_el is not None else module_id

    content = root.find(f"{{{_NS_CNXML}}}content")
    if content is None:
        content = root.find("content")
    if content is None:
        return {"title": title, "html": ""}

    html_body = _cnxml_content_to_html(content)
    return {"title": title, "html": html_body}


def get_book_index() -> list:
    """
    Return the book's chapter/section index. Cached after first call.
    Format: [{chapter, title, sections:[{module_id, title, label}]}, ...]
    """
    global _book_index_cache
    if _book_index_cache is not None:
        return _book_index_cache

    collection_path = os.path.join(BASE_DIR, "cnxml_cache", "collection.xml")
    if not os.path.exists(collection_path):
        return []

    try:
        tree = _ET.parse(collection_path)
        root = tree.getroot()
    except Exception:
        return []

    result = []
    ch_num = 0
    root_content = root.find(f"{{{_NS_COL}}}content")
    if root_content is None:
        return []

    for unit in root_content:
        if unit.tag != f"{{{_NS_COL}}}subcollection":
            continue
        unit_content = unit.find(f"{{{_NS_COL}}}content")
        if unit_content is None:
            continue
        for chapter_el in unit_content:
            if chapter_el.tag != f"{{{_NS_COL}}}subcollection":
                continue
            ch_num += 1
            title_el = chapter_el.find(f"{{{_NS_MD}}}title")
            ch_title = (title_el.text or f"Chapter {ch_num}").strip() if title_el is not None else f"Chapter {ch_num}"
            ch_content = chapter_el.find(f"{{{_NS_COL}}}content")
            if ch_content is None:
                continue
            mods = [m.get("document") for m in ch_content
                    if m.tag == f"{{{_NS_COL}}}module" and m.get("document")]

            sections = []
            sec_num  = 0
            for mod_id in mods:
                # Read the module title from cached XML
                mod_path = os.path.join(BASE_DIR, "cnxml_cache", f"{mod_id}.xml")
                mod_title = mod_id
                if os.path.exists(mod_path):
                    try:
                        t = _ET.parse(mod_path).getroot()
                        # NOTE: must use 'is not None' — Element truth value is
                        # based on children, not text, so 'or' gives wrong result
                        te = t.find(f"{{{_NS_CNXML}}}title")
                        if te is None:
                            te = t.find("title")
                        if te is not None and te.text:
                            mod_title = te.text.strip()
                    except Exception:
                        pass
                is_intro = mod_title.lower().strip() in ("introduction", "")
                if is_intro:
                    label = f"{ch_num}.0"
                else:
                    sec_num += 1
                    label = f"{ch_num}.{sec_num}"
                sections.append({"module_id": mod_id, "title": mod_title, "label": label})

            result.append({"chapter": ch_num, "title": ch_title, "sections": sections})

    _book_index_cache = result
    return result


# ─────────────────────────────────────────────────────────────────────────────
# FEATURE 1 — OIAN MUSCLE DATABASE
# Origin · Insertion · Action · Nerve for key PTA muscles
# ─────────────────────────────────────────────────────────────────────────────

OIAN_MUSCLES = {
    # ── SHOULDER / ROTATOR CUFF ──────────────────────────────────────────────
    "Deltoid — Anterior": {
        "origin": "Lateral third of clavicle",
        "insertion": "Deltoid tuberosity of humerus",
        "action": "Shoulder flexion, medial (internal) rotation",
        "nerve": "Axillary nerve (C5, C6)",
        "region": "upper-limb",
    },
    "Deltoid — Middle": {
        "origin": "Acromion process of scapula",
        "insertion": "Deltoid tuberosity of humerus",
        "action": "Shoulder abduction (primary)",
        "nerve": "Axillary nerve (C5, C6)",
        "region": "upper-limb",
    },
    "Deltoid — Posterior": {
        "origin": "Spine of scapula",
        "insertion": "Deltoid tuberosity of humerus",
        "action": "Shoulder extension, lateral (external) rotation",
        "nerve": "Axillary nerve (C5, C6)",
        "region": "upper-limb",
    },
    "Supraspinatus": {
        "origin": "Supraspinous fossa of scapula",
        "insertion": "Greater tubercle of humerus — superior facet",
        "action": "Shoulder abduction (initiates 0–15°); stabilizes glenohumeral joint",
        "nerve": "Suprascapular nerve (C5, C6)",
        "region": "upper-limb",
    },
    "Infraspinatus": {
        "origin": "Infraspinous fossa of scapula",
        "insertion": "Greater tubercle of humerus — middle facet",
        "action": "Shoulder lateral (external) rotation",
        "nerve": "Suprascapular nerve (C5, C6)",
        "region": "upper-limb",
    },
    "Teres Minor": {
        "origin": "Lateral border of scapula (upper two-thirds)",
        "insertion": "Greater tubercle of humerus — inferior facet",
        "action": "Shoulder lateral (external) rotation; adduction (weak)",
        "nerve": "Axillary nerve (C5, C6)",
        "region": "upper-limb",
    },
    "Subscapularis": {
        "origin": "Subscapular fossa of scapula",
        "insertion": "Lesser tubercle of humerus",
        "action": "Shoulder medial (internal) rotation (primary); adduction",
        "nerve": "Upper and lower subscapular nerves (C5, C6)",
        "region": "upper-limb",
    },
    # ── ELBOW ────────────────────────────────────────────────────────────────
    "Biceps Brachii": {
        "origin": "Short head: coracoid process of scapula; Long head: supraglenoid tubercle",
        "insertion": "Radial tuberosity; bicipital aponeurosis",
        "action": "Elbow flexion (primary); forearm supination; weak shoulder flexion",
        "nerve": "Musculocutaneous nerve (C5, C6)",
        "region": "upper-limb",
    },
    "Brachialis": {
        "origin": "Distal half of anterior humerus",
        "insertion": "Coronoid process and tuberosity of ulna",
        "action": "Elbow flexion (pure — not position-dependent)",
        "nerve": "Musculocutaneous nerve (C5, C6); radial nerve (small lateral portion)",
        "region": "upper-limb",
    },
    "Triceps Brachii": {
        "origin": "Long head: infraglenoid tubercle; Lateral head: posterior humerus (proximal); Medial head: posterior humerus (distal)",
        "insertion": "Olecranon process of ulna",
        "action": "Elbow extension; shoulder extension (long head)",
        "nerve": "Radial nerve (C6, C7, C8)",
        "region": "upper-limb",
    },
    # ── WRIST / FOREARM ──────────────────────────────────────────────────────
    "Flexor Carpi Radialis": {
        "origin": "Medial epicondyle of humerus (common flexor tendon)",
        "insertion": "Anterior base of 2nd and 3rd metacarpals",
        "action": "Wrist flexion; radial deviation (abduction)",
        "nerve": "Median nerve (C6, C7)",
        "region": "upper-limb",
    },
    "Flexor Carpi Ulnaris": {
        "origin": "Medial epicondyle; posterior border of ulna",
        "insertion": "Pisiform, hook of hamate, base of 5th metacarpal",
        "action": "Wrist flexion; ulnar deviation (adduction)",
        "nerve": "Ulnar nerve (C7, C8)",
        "region": "upper-limb",
    },
    "Extensor Carpi Radialis Longus": {
        "origin": "Lateral supracondylar ridge of humerus",
        "insertion": "Dorsal base of 2nd metacarpal",
        "action": "Wrist extension; radial deviation",
        "nerve": "Radial nerve (C6, C7)",
        "region": "upper-limb",
    },
    "Extensor Carpi Ulnaris": {
        "origin": "Lateral epicondyle (common extensor tendon); posterior border of ulna",
        "insertion": "Dorsal base of 5th metacarpal",
        "action": "Wrist extension; ulnar deviation",
        "nerve": "Posterior interosseous nerve — branch of radial nerve (C7, C8)",
        "region": "upper-limb",
    },
    # ── HIP / PELVIS ─────────────────────────────────────────────────────────
    "Gluteus Maximus": {
        "origin": "Posterior ilium (behind posterior gluteal line); sacrum; coccyx; sacrotuberous ligament",
        "insertion": "Gluteal tuberosity of femur; iliotibial (IT) band",
        "action": "Hip extension (primary); lateral (external) rotation",
        "nerve": "Inferior gluteal nerve (L5, S1, S2)",
        "region": "lower-limb",
    },
    "Gluteus Medius": {
        "origin": "Outer ilium between anterior and posterior gluteal lines",
        "insertion": "Greater trochanter of femur — lateral surface",
        "action": "Hip abduction; medial (internal) rotation; maintains pelvic level in single-leg stance",
        "nerve": "Superior gluteal nerve (L4, L5, S1)",
        "region": "lower-limb",
    },
    "Gluteus Minimus": {
        "origin": "Outer ilium between anterior and inferior gluteal lines",
        "insertion": "Greater trochanter of femur — anterior surface",
        "action": "Hip abduction; medial (internal) rotation",
        "nerve": "Superior gluteal nerve (L4, L5, S1)",
        "region": "lower-limb",
    },
    "Iliopsoas": {
        "origin": "Iliacus: iliac fossa and sacral ala; Psoas major: T12–L5 vertebral bodies and transverse processes",
        "insertion": "Lesser trochanter of femur",
        "action": "Hip flexion (primary); trunk flexion on fixed femur",
        "nerve": "Femoral nerve (L2, L3, L4); direct branches of lumbar plexus (psoas)",
        "region": "lower-limb",
    },
    "Tensor Fasciae Latae (TFL)": {
        "origin": "Anterior superior iliac spine (ASIS); anterior iliac crest",
        "insertion": "Iliotibial (IT) band → lateral condyle of tibia",
        "action": "Hip flexion; abduction; medial rotation; tenses IT band",
        "nerve": "Superior gluteal nerve (L4, L5)",
        "region": "lower-limb",
    },
    # ── KNEE / THIGH ─────────────────────────────────────────────────────────
    "Rectus Femoris": {
        "origin": "Anterior inferior iliac spine (AIIS); reflected head from acetabular rim",
        "insertion": "Quadriceps tendon → patella → patellar ligament → tibial tuberosity",
        "action": "Knee extension; hip flexion (only quadriceps head that crosses hip)",
        "nerve": "Femoral nerve (L2, L3, L4)",
        "region": "lower-limb",
    },
    "Vastus Lateralis": {
        "origin": "Greater trochanter; lateral linea aspera of femur",
        "insertion": "Quadriceps tendon → patella → patellar ligament → tibial tuberosity",
        "action": "Knee extension; stabilizes patella laterally",
        "nerve": "Femoral nerve (L2, L3, L4)",
        "region": "lower-limb",
    },
    "Vastus Medialis": {
        "origin": "Medial linea aspera; medial supracondylar line of femur",
        "insertion": "Quadriceps tendon → patella → patellar ligament → tibial tuberosity",
        "action": "Knee extension; Vastus Medialis Oblique (VMO) stabilizes patella medially",
        "nerve": "Femoral nerve (L2, L3, L4)",
        "region": "lower-limb",
    },
    "Biceps Femoris": {
        "origin": "Long head: ischial tuberosity; Short head: lateral linea aspera of femur",
        "insertion": "Head of fibula; lateral condyle of tibia",
        "action": "Knee flexion; hip extension (long head); lateral rotation of tibia at knee",
        "nerve": "Long head: tibial division of sciatic (L5, S1, S2); Short head: common fibular division (L5, S1, S2)",
        "region": "lower-limb",
    },
    "Semitendinosus": {
        "origin": "Ischial tuberosity",
        "insertion": "Medial surface of proximal tibia — pes anserine",
        "action": "Knee flexion; hip extension; medial rotation of tibia",
        "nerve": "Tibial division of sciatic nerve (L5, S1, S2)",
        "region": "lower-limb",
    },
    "Semimembranosus": {
        "origin": "Ischial tuberosity",
        "insertion": "Medial condyle of tibia (posterior aspect); contributes to oblique popliteal ligament",
        "action": "Knee flexion; hip extension; medial rotation of tibia",
        "nerve": "Tibial division of sciatic nerve (L5, S1, S2)",
        "region": "lower-limb",
    },
    "Adductor Magnus": {
        "origin": "Ischiopubic ramus (adductor part); ischial tuberosity (hamstring/extensor part)",
        "insertion": "Medial lip of linea aspera (adductor part); adductor tubercle of femur (hamstring part)",
        "action": "Hip adduction (primary); flexion (adductor part); extension (hamstring part)",
        "nerve": "Obturator nerve (L2, L3, L4); tibial division of sciatic (L4 — hamstring part)",
        "region": "lower-limb",
    },
    # ── ANKLE / LEG ──────────────────────────────────────────────────────────
    "Gastrocnemius": {
        "origin": "Medial condyle of femur (medial head); lateral condyle of femur (lateral head)",
        "insertion": "Calcaneus via Achilles (calcaneal) tendon",
        "action": "Plantarflexion (primary); knee flexion (minor role)",
        "nerve": "Tibial nerve (S1, S2)",
        "region": "lower-limb",
    },
    "Soleus": {
        "origin": "Posterior head and upper shaft of fibula; soleal line of tibia",
        "insertion": "Calcaneus via Achilles tendon",
        "action": "Plantarflexion (postural — dominant in quiet standing)",
        "nerve": "Tibial nerve (S1, S2)",
        "region": "lower-limb",
    },
    "Tibialis Anterior": {
        "origin": "Lateral condyle and proximal 2/3 of tibia; interosseous membrane",
        "insertion": "Medial cuneiform and base of 1st metatarsal",
        "action": "Dorsiflexion (primary); foot inversion (supination)",
        "nerve": "Deep fibular (peroneal) nerve (L4, L5)",
        "region": "lower-limb",
    },
    "Extensor Hallucis Longus": {
        "origin": "Middle anterior shaft of fibula; interosseous membrane",
        "insertion": "Dorsal base of distal phalanx of hallux (great toe)",
        "action": "Extension of great toe (hallux); dorsiflexion; weak foot inversion",
        "nerve": "Deep fibular (peroneal) nerve (L5, S1)",
        "region": "lower-limb",
    },
    "Fibularis (Peroneus) Longus": {
        "origin": "Head and upper two-thirds of fibula",
        "insertion": "Plantar surface — medial cuneiform and base of 1st metatarsal",
        "action": "Plantarflexion; foot eversion (pronation); supports transverse arch",
        "nerve": "Superficial fibular (peroneal) nerve (L5, S1)",
        "region": "lower-limb",
    },
    # ── TRUNK / CORE ─────────────────────────────────────────────────────────
    "Rectus Abdominis": {
        "origin": "Pubic symphysis; pubic crest",
        "insertion": "Xiphoid process; costal cartilages of ribs 5–7",
        "action": "Trunk flexion; compresses abdomen; posterior pelvic tilt",
        "nerve": "Intercostal nerves T5–T12",
        "region": "trunk",
    },
    "External Oblique": {
        "origin": "External surfaces of ribs 5–12 (by slips)",
        "insertion": "Iliac crest; inguinal ligament; linea alba (via aponeurosis)",
        "action": "Trunk flexion; ipsilateral lateral flexion; contralateral rotation; compresses abdomen",
        "nerve": "Intercostal nerves T5–T12; iliohypogastric and ilioinguinal nerves",
        "region": "trunk",
    },
    "Transversus Abdominis": {
        "origin": "Iliac crest; inguinal ligament; lower 6 costal cartilages; thoracolumbar fascia",
        "insertion": "Linea alba; pubic crest",
        "action": "Compresses abdominal contents; increases intra-abdominal pressure; lumbar spine stabilizer (deep core)",
        "nerve": "Intercostal nerves T7–T12; iliohypogastric and ilioinguinal nerves",
        "region": "trunk",
    },
    "Erector Spinae": {
        "origin": "Sacrum; iliac crest; spinous and transverse processes of vertebrae; ribs",
        "insertion": "Ribs; transverse and spinous processes of superior vertebrae; occipital bone",
        "action": "Bilateral: trunk extension, posterior pelvic tilt; Unilateral: ipsilateral lateral flexion",
        "nerve": "Posterior rami of spinal nerves (C1–S3)",
        "region": "trunk",
    },
    # ── HEAD / NECK ──────────────────────────────────────────────────────────
    "Sternocleidomastoid (SCM)": {
        "origin": "Manubrium of sternum (sternal head); medial clavicle (clavicular head)",
        "insertion": "Mastoid process of temporal bone; superior nuchal line of occipital bone",
        "action": "Bilateral: neck flexion; Unilateral: ipsilateral lateral flexion + contralateral rotation",
        "nerve": "Accessory nerve (CN XI); C2–C3 proprioception",
        "region": "head-neck",
    },
    "Trapezius — Upper": {
        "origin": "Occipital bone; ligamentum nuchae; spinous process of C7",
        "insertion": "Lateral third of clavicle; acromion process",
        "action": "Scapular elevation; upward rotation; bilateral neck extension",
        "nerve": "Accessory nerve (CN XI); C3–C4 (sensory)",
        "region": "upper-limb",
    },
    "Trapezius — Middle": {
        "origin": "Spinous processes T1–T4",
        "insertion": "Medial border of acromion; superior lip of scapular spine",
        "action": "Scapular retraction (adduction)",
        "nerve": "Accessory nerve (CN XI); C3–C4",
        "region": "trunk",
    },
    "Trapezius — Lower": {
        "origin": "Spinous processes T5–T12",
        "insertion": "Root of scapular spine",
        "action": "Scapular depression; upward rotation",
        "nerve": "Accessory nerve (CN XI); C3–C4",
        "region": "trunk",
    },
}

_OIAN_PROPERTIES = ("origin", "insertion", "action", "nerve")
_OIAN_LABELS = {
    "origin":    "Origin",
    "insertion": "Insertion",
    "action":    "Action / Function",
    "nerve":     "Innervation (Nerve)",
}


def generate_oian_question(muscle_name=None, prop=None, exclude_muscles=None):
    """Return one OIAN quiz question as a dict.

    Keys: muscle, prop, prop_label, correct, options {A..D}, answer ('A'|'B'|'C'|'D')
    If muscle_name / prop are None they are chosen randomly.
    exclude_muscles is an optional set of names to skip when picking randomly.
    """
    exclude_muscles = set(exclude_muscles or [])
    pool = [n for n in OIAN_MUSCLES if n not in exclude_muscles]
    if not pool:
        pool = list(OIAN_MUSCLES.keys())

    if muscle_name is None:
        muscle_name = random.choice(pool)
    muscle = OIAN_MUSCLES[muscle_name]

    if prop is None:
        prop = random.choice(_OIAN_PROPERTIES)

    correct_text = muscle[prop]

    # Build 3 distractors from other muscles (same property)
    others = [n for n in OIAN_MUSCLES if n != muscle_name]
    random.shuffle(others)
    distractors = []
    seen_texts = {correct_text}
    for name in others:
        text = OIAN_MUSCLES[name][prop]
        if text not in seen_texts:
            seen_texts.add(text)
            distractors.append(text)
        if len(distractors) == 3:
            break

    choices = [correct_text] + distractors
    random.shuffle(choices)
    letters = ["A", "B", "C", "D"]
    options = {letters[i]: choices[i] for i in range(4)}
    answer  = next(k for k, v in options.items() if v == correct_text)

    return {
        "muscle":     muscle_name,
        "prop":       prop,
        "prop_label": _OIAN_LABELS[prop],
        "correct":    correct_text,
        "options":    options,
        "answer":     answer,
        "region":     muscle.get("region", ""),
    }


# ─────────────────────────────────────────────────────────────────────────────
# FEATURE 2 — MYOTOME / DERMATOME MAP
# ─────────────────────────────────────────────────────────────────────────────

MYOTOME_MAP = {
    "C3":  {"movements": "Neck lateral flexion",                     "muscles": ["Cervical paraspinals", "Scalenes"]},
    "C4":  {"movements": "Shoulder elevation (scapular shrug)",       "muscles": ["Trapezius — Upper"]},
    "C5":  {"movements": "Shoulder abduction; elbow flexion",         "muscles": ["Deltoid — Middle", "Biceps Brachii"]},
    "C6":  {"movements": "Wrist extension; elbow flexion (supinated)", "muscles": ["Extensor Carpi Radialis Longus", "Biceps Brachii", "Brachialis"]},
    "C7":  {"movements": "Elbow extension; wrist flexion",            "muscles": ["Triceps Brachii", "Flexor Carpi Radialis"]},
    "C8":  {"movements": "Finger flexion; ulnar deviation",           "muscles": ["Flexor Carpi Ulnaris", "Flexor Digitorum Profundus"]},
    "T1":  {"movements": "Finger abduction / adduction",              "muscles": ["Dorsal Interossei", "Palmar Interossei"]},
    "L2":  {"movements": "Hip flexion",                               "muscles": ["Iliopsoas"]},
    "L3":  {"movements": "Knee extension; hip adduction",             "muscles": ["Rectus Femoris", "Vastus Medialis", "Adductor Magnus"]},
    "L4":  {"movements": "Ankle dorsiflexion; foot inversion",        "muscles": ["Tibialis Anterior"]},
    "L5":  {"movements": "Great toe extension; hip abduction",        "muscles": ["Extensor Hallucis Longus", "Gluteus Medius", "Gluteus Minimus"]},
    "S1":  {"movements": "Plantarflexion; hip extension",             "muscles": ["Gastrocnemius", "Soleus", "Gluteus Maximus", "Fibularis (Peroneus) Longus"]},
    "S2":  {"movements": "Knee flexion; toe plantarflexion",          "muscles": ["Biceps Femoris", "Semitendinosus", "Semimembranosus"]},
}

DERMATOME_MAP = {
    "C4":  "Neck and top of shoulder",
    "C5":  "Lateral arm (deltoid patch)",
    "C6":  "Lateral forearm, thumb and index finger",
    "C7":  "Middle finger, mid-forearm dorsum",
    "C8":  "Ring and little finger, medial forearm",
    "T1":  "Medial forearm and elbow",
    "T4":  "Nipple line",
    "T10": "Umbilicus",
    "L1":  "Inguinal (groin) region",
    "L2":  "Anterior and medial thigh",
    "L3":  "Medial knee and distal anterior thigh",
    "L4":  "Medial leg and medial foot",
    "L5":  "Lateral leg, dorsum of foot, great toe",
    "S1":  "Lateral foot and heel",
    "S2":  "Posterior thigh and leg",
    "S3":  "Perineum (inner thigh / saddle area)",
}

# Regions used in the Clinical 3D quiz → associated spinal roots
MYOTOME_REGION_MAP = {
    "head-neck":  ["C3", "C4"],
    "upper-limb": ["C5", "C6", "C7", "C8", "T1"],
    "trunk":      ["T1", "T4", "T10", "L1"],
    "lower-limb": ["L2", "L3", "L4", "L5", "S1", "S2"],
}


def get_regions_for_root(spinal_root):
    """Return list of region slugs that involve the given spinal root."""
    return [region for region, roots in MYOTOME_REGION_MAP.items()
            if spinal_root in roots]


# ─────────────────────────────────────────────────────────────────────────────
# FEATURE 3 — MOI (MECHANISM OF INJURY) PASSAGE LIBRARY
# ─────────────────────────────────────────────────────────────────────────────

MOI_PASSAGES = {
    "rotator_cuff_tear": {
        "label": "🩺 Rotator Cuff Tear",
        "passage": (
            "The rotator cuff is a group of four muscles (supraspinatus, infraspinatus, teres minor, "
            "subscapularis) that stabilize the glenohumeral joint. The supraspinatus is the most "
            "commonly torn tendon, typically injured by repetitive overhead activity or a fall on an "
            "outstretched hand (FOOSH). A partial or full-thickness tear causes pain with abduction "
            "and weakness of external rotation. The empty-can (Jobe) test and painful arc (60–120°) "
            "are key clinical signs. MRI confirms tear extent."
        ),
        "keywords": ["rotator cuff", "supraspinatus", "infraspinatus", "teres minor", "subscapularis",
                     "glenohumeral", "overhead", "FOOSH"],
    },
    "nerve_compression": {
        "label": "🩺 Nerve Compression / Entrapment",
        "passage": (
            "Peripheral nerve compression occurs when a nerve is mechanically irritated within a "
            "confined anatomical tunnel or channel. Common examples include carpal tunnel syndrome "
            "(median nerve at the wrist), cubital tunnel syndrome (ulnar nerve at the elbow), and "
            "lumbar disc herniation compressing nerve roots (e.g., L4–L5 disc compresses the L5 root). "
            "Clinical signs follow the nerve's dermatome (sensory loss/paraesthesia) and myotome "
            "(weakness). Electromyography (EMG) and nerve conduction studies confirm the diagnosis. "
            "Conservative treatment includes splinting, nerve gliding, and activity modification."
        ),
        "keywords": ["carpal tunnel", "median nerve", "ulnar nerve", "disc herniation", "nerve root",
                     "dermatome", "myotome", "compression", "entrapment", "paraesthesia", "tingling"],
    },
    "muscle_strain": {
        "label": "🩺 Muscle / Tendon Strain",
        "passage": (
            "A muscle strain is an overstretching or tearing of muscle fibres, graded I (mild), "
            "II (moderate partial tear), or III (complete rupture). Hamstring strains most often "
            "occur at the myotendinous junction during rapid eccentric loading (e.g., sprinting). "
            "Clinical features include sudden posterior thigh pain, local tenderness, and reduced "
            "strength. RICE (Rest, Ice, Compression, Elevation) is the immediate management. "
            "Rehabilitation progresses through pain-free range of motion, eccentric strengthening, "
            "and sport-specific exercises before return to activity."
        ),
        "keywords": ["strain", "hamstring", "myotendinous", "eccentric", "tear", "rupture",
                     "quadriceps", "calf", "Achilles", "muscle tear"],
    },
    "ligament_sprain": {
        "label": "🩺 Ligament Sprain",
        "passage": (
            "A ligament sprain involves stretching or tearing of collagenous ligament fibres, "
            "graded I–III by severity. The anterior cruciate ligament (ACL) is commonly injured "
            "during non-contact deceleration and valgus-twist mechanisms. Patients report a 'pop', "
            "haemarthrosis (joint swelling within 2 hours), and pivot-shift instability. "
            "The lateral ankle (ATFL, CFL) is the most frequently sprained ligament in the body, "
            "typically from an inversion injury. Ottawa rules guide plain X-ray to exclude fracture. "
            "Functional rehabilitation restores proprioception and neuromuscular control."
        ),
        "keywords": ["sprain", "ACL", "ligament", "anterior cruciate", "ankle", "ATFL", "inversion",
                     "valgus", "haemarthrosis", "joint", "cruciate"],
    },
    "fracture": {
        "label": "🩺 Fracture",
        "passage": (
            "A fracture is a break in cortical or cancellous bone continuity. Stress fractures result "
            "from repetitive submaximal loading exceeding the bone's remodelling capacity — common in "
            "the metatarsals (march fracture) and tibial shaft. Osteoporotic fragility fractures occur "
            "with minimal trauma due to reduced bone mineral density (BMD T-score ≤ −2.5). Colles' "
            "fracture (distal radius) is classic in a FOOSH from osteoporosis. Management depends on "
            "fracture type, stability, and patient factors; ranges from immobilisation to open reduction "
            "and internal fixation (ORIF). Weight-bearing status guides rehabilitation."
        ),
        "keywords": ["fracture", "stress fracture", "osteoporosis", "bone density", "FOOSH", "cortical",
                     "Colles", "metatarsal", "tibia", "femur", "humerus", "ORIF"],
    },
    "disc_herniation": {
        "label": "🩺 Intervertebral Disc Herniation",
        "passage": (
            "Intervertebral disc herniation occurs when the nucleus pulposus is extruded through a "
            "weakened annulus fibrosus, most commonly at L4–L5 or L5–S1 in the lumbar spine, and "
            "C5–C6 or C6–C7 cervically. The extruded material compresses the adjacent nerve root, "
            "producing radicular pain (sciatica at the lower limb, brachialgia at the upper limb) "
            "following the affected dermatome. Assessment includes straight leg raise (SLR ≤ 60° "
            "positive), neurological examination of key myotomes, reflexes, and sensation. MRI is "
            "the gold standard. Most cases resolve conservatively within 12 weeks; red flags "
            "(cauda equina syndrome) require urgent surgical referral."
        ),
        "keywords": ["disc herniation", "disc", "nucleus pulposus", "annulus fibrosus", "radiculopathy",
                     "sciatica", "L4", "L5", "S1", "straight leg raise", "cauda equina", "nerve root"],
    },
    "tendinopathy": {
        "label": "🩺 Tendinopathy",
        "passage": (
            "Tendinopathy (formerly tendinitis) is a degenerative condition of tendon tissue often "
            "from repetitive overload rather than acute inflammation. Histologically there is loss of "
            "collagen fibre alignment (tendinosis), neovascularisation, and failed healing. Common "
            "sites include the Achilles tendon (L–S1), patellar tendon (jumper's knee), supraspinatus "
            "tendon (rotator cuff), and lateral epicondyle tendons (tennis elbow — ECRB). "
            "Pain is typically load-dependent, reproducible with specific provocation tests "
            "(e.g., Royal London Hospital test for Achilles). First-line treatment is progressive "
            "tendon loading (heavy slow resistance / eccentric exercises) guided by pain monitoring."
        ),
        "keywords": ["tendinopathy", "tendinitis", "tendinosis", "Achilles", "patellar", "jumper's knee",
                     "tennis elbow", "epicondyle", "eccentric", "loading", "overuse"],
    },
    "compartment_syndrome": {
        "label": "🩺 Compartment Syndrome",
        "passage": (
            "Acute compartment syndrome (ACS) is a limb-threatening emergency in which raised "
            "intra-compartmental pressure compromises perfusion. It most commonly follows tibial "
            "fracture, crush injury, or prolonged limb compression. The classic 5 P's are Pain "
            "(disproportionate, worsened by passive stretch), Pressure (tense compartment), "
            "Paraesthesia, Paralysis, and Pallor/Pulselessness (late signs). Diagnosis is clinical; "
            "compartment pressure > 30 mmHg or within 30 mmHg of diastolic BP warrants emergency "
            "fasciotomy. Chronic exertional compartment syndrome (CECS) presents with activity-related "
            "lower leg tightness that resolves with rest."
        ),
        "keywords": ["compartment syndrome", "fasciotomy", "tibial", "pressure", "ischaemia",
                     "perfusion", "5 Ps", "crush", "exertional"],
    },
}

_MOI_KEYWORD_INDEX = {
    kw.lower(): category
    for category, v in MOI_PASSAGES.items()
    for kw in v["keywords"]
}


def detect_moi_category(text):
    """Scan text for MOI keyword matches; return the best-matching category or None."""
    if not text:
        return None
    text_lower = text.lower()
    counts: dict[str, int] = {}
    for kw, category in _MOI_KEYWORD_INDEX.items():
        if kw in text_lower:
            counts[category] = counts.get(category, 0) + 1
    if not counts:
        return None
    return max(counts, key=lambda c: counts[c])


def get_moi_passage(text):
    """Return MOI passage dict (label + passage) for text, or None if no match."""
    cat = detect_moi_category(text)
    return MOI_PASSAGES.get(cat) if cat else None


# ─────────────────────────────────────────────────────────────────────────────
# FEATURE 1b — NERVE-DAMAGE CLINICAL SCENARIO GENERATOR
# Static curated Level-2 nerve-damage clinical scenario questions.
# Each question is compatible with clinical3d_quiz.html.
# hotspot_key → the Sketchfab preset title used for camera/marker position.
# If omitted, defaults to title.
# ─────────────────────────────────────────────────────────────────────────────

NERVE_DAMAGE_QUESTIONS = [
    {
        "id": "nerve_semitendinosus",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Semitendinosus",
        "label": "ST",
        "question": "During a high-speed sprint on the track, an athlete sustains a violent traction injury to the lower extremity, tearing the tibial division of the sciatic nerve. Which muscle's action will be most severely compromised?",
        "options": {"A": "Semitendinosus", "B": "Extensor Hallucis Longus", "C": "Vastus Lateralis", "D": "Soleus"},
        "answer": "A",
        "explanation": "The Semitendinosus is innervated by the Tibial division of sciatic nerve (L5, S1, S2). Damage to this nerve impairs its ability to perform: knee flexion; hip extension; medial rotation of tibia.",
        "target_muscle": "Semitendinosus",
    },
    {
        "id": "nerve_transversus_abdominis",
        "topic": "Clinical Neurology",
        "region": "trunk",
        "title": "Transversus Abdominis",
        "label": "TA",
        "question": "Following a surgical complication in the trunk and axial skeleton, nerve conduction studies reveal an axonotmesis of the intercostal (T7\u2013T12), iliohypogastric, and ilioinguinal nerves. Which muscle's primary action will be directly impaired?",
        "options": {"A": "Rectus Abdominis", "B": "External Oblique", "C": "Transversus Abdominis", "D": "Erector Spinae"},
        "answer": "C",
        "explanation": "The Transversus Abdominis is innervated by the Intercostal nerves T7\u2013T12; iliohypogastric and ilioinguinal nerves. Damage impairs: compresses abdominal contents; increases intra-abdominal pressure; lumbar spine stabilizer (deep core).",
        "target_muscle": "Transversus Abdominis",
    },
    {
        "id": "nerve_supraspinatus",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Supraspinatus",
        "label": "SS",
        "question": "An action movie stunt goes wrong, resulting in high-velocity blunt force trauma to the upper extremity that completely crushes the suprascapular nerve. Which of the following muscles would exhibit the most profound weakness?",
        "options": {"A": "Supraspinatus", "B": "Triceps Brachii", "C": "Subscapularis", "D": "Anterior Deltoid"},
        "answer": "A",
        "explanation": "The Supraspinatus is innervated by the Suprascapular nerve (C5, C6). Damage to this nerve impairs its ability to perform: shoulder abduction (initiates 0\u201315\u00b0); stabilizes glenohumeral joint.",
        "target_muscle": "Supraspinatus",
    },
    {
        "id": "nerve_flexor_carpi_ulnaris",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Flexor Carpi Ulnaris",
        "label": "FCU",
        "question": "During a PTA evaluation, a patient with a suspected ulnar nerve entrapment in the upper extremity is being assessed. Which muscle should you test first to confirm nerve involvement?",
        "options": {"A": "Extensor Carpi Ulnaris", "B": "Flexor Carpi Ulnaris", "C": "Triceps Brachii", "D": "Posterior Deltoid"},
        "answer": "B",
        "explanation": "The Flexor Carpi Ulnaris is innervated by the Ulnar nerve (C7, C8). Damage to this nerve impairs its ability to perform: wrist flexion; ulnar deviation (adduction).",
        "target_muscle": "Flexor Carpi Ulnaris",
    },
    {
        "id": "nerve_flexor_carpi_radialis",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Flexor Carpi Radialis",
        "label": "FCR",
        "question": "A gymnast lands awkwardly on their hands after an explosive vault, suffering a catastrophic dislocation in the upper extremity that traps and severs the median nerve. Which muscle should you expect to be paralyzed?",
        "options": {"A": "Flexor Carpi Ulnaris", "B": "Flexor Carpi Radialis", "C": "Subscapularis", "D": "Infraspinatus"},
        "answer": "B",
        "explanation": "The Flexor Carpi Radialis is innervated by the Median nerve (C6, C7). Damage to this nerve impairs its ability to perform: wrist flexion; radial deviation (abduction).",
        "target_muscle": "Flexor Carpi Radialis",
    },
    {
        "id": "nerve_sternocleidomastoid",
        "topic": "Clinical Neurology",
        "region": "head-neck",
        "title": "Sternocleidomastoid",
        "label": "SCM",
        "question": "A patient is rushed to the ER after a motorcycle accident. They suffered a severe laceration to the head and neck region, severing the accessory nerve (CN XI). Which muscle has lost its power source?",
        "options": {"A": "Biceps Femoris", "B": "Sternocleidomastoid", "C": "Gluteus Medius", "D": "Infraspinatus"},
        "answer": "B",
        "explanation": "The Sternocleidomastoid (SCM) is innervated by the Accessory nerve (CN XI). Damage impairs its ability to perform: bilateral: neck flexion; unilateral: ipsilateral lateral flexion + contralateral rotation.",
        "target_muscle": "Sternocleidomastoid (SCM)",
    },
    {
        "id": "nerve_tibialis_anterior",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Tibialis Anterior",
        "label": "TA",
        "question": "During a high-impact collision on the soccer field, an athlete sustains a violent traction injury to the lower extremity, tearing the deep fibular (peroneal) nerve. Which muscle's action will be most severely compromised?",
        "options": {"A": "Tibialis Anterior", "B": "Iliopsoas", "C": "Semimembranosus", "D": "Gluteus Minimus"},
        "answer": "A",
        "explanation": "The Tibialis Anterior is innervated by the Deep fibular (peroneal) nerve (L4, L5). Damage to this nerve impairs its ability to perform: dorsiflexion (primary); foot inversion (supination).",
        "target_muscle": "Tibialis Anterior",
    },
    {
        "id": "nerve_peroneus_longus",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Peroneus Longus",
        "label": "FL",
        "question": "Electrodiagnostic studies confirm a complete lesion of the superficial fibular (peroneal) nerve at the level of the lower extremity. Which of the following muscles is innervated by this nerve and will be affected?",
        "options": {"A": "Iliopsoas", "B": "Gluteus Minimus", "C": "Peroneus Longus", "D": "Semitendinosus"},
        "answer": "C",
        "explanation": "The Fibularis (Peroneus) Longus is innervated by the Superficial fibular (peroneal) nerve (L5, S1). Damage to this nerve impairs its ability to perform: plantarflexion; foot eversion (pronation); supports transverse arch.",
        "target_muscle": "Fibularis (Peroneus) Longus",
    },
    {
        "id": "nerve_rectus_abdominis",
        "topic": "Clinical Neurology",
        "region": "trunk",
        "title": "Rectus Abdominis",
        "label": "RA",
        "question": "Following a high-speed collision, a patient sustains penetrating trauma to the trunk and axial skeleton that severs the intercostal nerves (T5\u2013T12). On manual muscle testing, which structure will completely fail?",
        "options": {"A": "Rectus Abdominis", "B": "Lower Trapezius", "C": "Middle Trapezius", "D": "External Oblique"},
        "answer": "A",
        "explanation": "The Rectus Abdominis is innervated by the Intercostal nerves T5\u2013T12. Damage to this nerve impairs its ability to perform: trunk flexion; compresses abdomen; posterior pelvic tilt.",
        "target_muscle": "Rectus Abdominis",
    },
    {
        "id": "nerve_biceps_femoris",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Biceps Femoris",
        "label": "BF",
        "question": "A hurdler clips a barrier at top speed, suffering a catastrophic dislocation in the lower extremity that traps and severs both the tibial division of the sciatic nerve and the common fibular nerve. Which muscle should you expect to be paralyzed?",
        "options": {"A": "Gluteus Minimus", "B": "Biceps Femoris", "C": "Gluteus Maximus", "D": "Soleus"},
        "answer": "B",
        "explanation": "The Biceps Femoris is innervated by the Long head: tibial division of sciatic (L5, S1, S2); Short head: common fibular division (L5, S1, S2). Damage impairs: knee flexion; hip extension (long head); lateral rotation of tibia at knee.",
        "target_muscle": "Biceps Femoris",
    },
    {
        "id": "nerve_gastrocnemius",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Gastrocnemius",
        "label": "GAS",
        "question": "Electrodiagnostic studies confirm a complete lesion of the tibial nerve at the level of the lower extremity. Which of the following muscles is innervated by this nerve and will be affected?",
        "options": {"A": "Gastrocnemius", "B": "Iliopsoas", "C": "Adductor Magnus", "D": "Vastus Medialis"},
        "answer": "A",
        "explanation": "The Gastrocnemius is innervated by the Tibial nerve (S1, S2). Damage to this nerve impairs its ability to perform: plantarflexion (primary); knee flexion (minor role).",
        "target_muscle": "Gastrocnemius",
    },
    {
        "id": "nerve_vastus_medialis",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Vastus Medialis",
        "label": "VM",
        "question": "During a PTA evaluation, a patient with a suspected femoral nerve entrapment in the lower extremity is being assessed. Which muscle should you test first to confirm nerve involvement?",
        "options": {"A": "Vastus Medialis", "B": "Gluteus Maximus", "C": "Rectus Femoris", "D": "Semimembranosus"},
        "answer": "A",
        "explanation": "The Vastus Medialis is innervated by the Femoral nerve (L2, L3, L4). Damage to this nerve impairs its ability to perform: knee extension; VMO stabilizes patella medially.",
        "target_muscle": "Vastus Medialis",
    },
    {
        "id": "nerve_extensor_carpi_radialis_longus",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Extensor Carpi Radialis Longus",
        "label": "ECRL",
        "question": "An action movie stunt goes wrong, resulting in high-velocity blunt force trauma to the upper extremity that completely crushes the radial nerve. Which of the following muscles would exhibit the most profound weakness?",
        "options": {"A": "Biceps Brachii", "B": "Extensor Carpi Radialis Longus", "C": "Triceps Brachii", "D": "Posterior Deltoid"},
        "answer": "B",
        "explanation": "The Extensor Carpi Radialis Longus is innervated by the Radial nerve (C6, C7). Damage to this nerve impairs its ability to perform: wrist extension; radial deviation.",
        "target_muscle": "Extensor Carpi Radialis Longus",
    },
    {
        "id": "nerve_infraspinatus",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Infraspinatus",
        "label": "ISP",
        "question": "An athlete lands awkwardly after an explosive jump, suffering a catastrophic dislocation in the upper extremity that traps and severs the suprascapular nerve. Which muscle should you expect to be paralyzed?",
        "options": {"A": "Infraspinatus", "B": "Anterior Deltoid", "C": "Posterior Deltoid", "D": "Upper Trapezius"},
        "answer": "A",
        "explanation": "The Infraspinatus is innervated by the Suprascapular nerve (C5, C6). Damage to this nerve impairs its ability to perform: shoulder lateral (external) rotation.",
        "target_muscle": "Infraspinatus",
    },
    {
        "id": "nerve_triceps_brachii",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Triceps Brachii",
        "label": "TB",
        "question": "A patient is rushed to the ER after a motorcycle accident. They suffered a severe laceration to the upper extremity, severing the radial nerve. Which muscle has lost its power source?",
        "options": {"A": "Flexor Carpi Ulnaris", "B": "Infraspinatus", "C": "Posterior Deltoid", "D": "Triceps Brachii"},
        "answer": "D",
        "explanation": "The Triceps Brachii is innervated by the Radial nerve (C6, C7, C8). Damage to this nerve impairs its ability to perform: elbow extension; shoulder extension (long head).",
        "target_muscle": "Triceps Brachii",
    },
    {
        "id": "nerve_erector_spinae",
        "topic": "Clinical Neurology",
        "region": "trunk",
        "title": "Erector Spinae",
        "label": "ES",
        "question": "Following a high-speed collision, a patient sustains penetrating trauma to the trunk and axial skeleton that severs the posterior rami of the spinal nerves. On manual muscle testing, which structure will completely fail?",
        "options": {"A": "Rectus Abdominis", "B": "Transversus Abdominis", "C": "Lower Trapezius", "D": "Erector Spinae"},
        "answer": "D",
        "explanation": "The Erector Spinae is innervated by the Posterior rami of spinal nerves (C1\u2013S3). Damage impairs: bilateral: trunk extension, posterior pelvic tilt; unilateral: ipsilateral lateral flexion.",
        "target_muscle": "Erector Spinae",
    },
    {
        "id": "nerve_semimembranosus",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Semimembranosus",
        "label": "SM",
        "question": "During a PTA evaluation, a patient with a suspected entrapment of the tibial division of the sciatic nerve in the lower extremity is being assessed. Which muscle should you test first to confirm nerve involvement?",
        "options": {"A": "Biceps Femoris", "B": "Peroneus Longus", "C": "Iliopsoas", "D": "Semimembranosus"},
        "answer": "D",
        "explanation": "The Semimembranosus is innervated by the Tibial division of sciatic nerve (L5, S1, S2). Damage to this nerve impairs its ability to perform: knee flexion; hip extension; medial rotation of tibia.",
        "target_muscle": "Semimembranosus",
    },
    {
        "id": "nerve_extensor_hallucis_longus",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Extensor Digitorum Longus",
        "label": "EHL",
        "hotspot_key": "Extensor Digitorum Longus",
        "question": "During a high-impact collision on the field, an athlete sustains a violent traction injury to the lower extremity, tearing the deep fibular (peroneal) nerve. Which muscle's action will be most severely compromised?",
        "options": {"A": "Extensor Digitorum Longus", "B": "Gluteus Medius", "C": "Rectus Femoris", "D": "Gluteus Maximus"},
        "answer": "A",
        "explanation": "The Extensor Hallucis Longus is innervated by the Deep fibular (peroneal) nerve (L5, S1). Damage impairs: extension of great toe (hallux); dorsiflexion; weak foot inversion.",
        "target_muscle": "Extensor Hallucis Longus",
    },
    {
        "id": "nerve_vastus_lateralis",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Vastus Lateralis",
        "label": "VL",
        "question": "Electrodiagnostic studies confirm a complete lesion of the femoral nerve at the level of the lower extremity. Which of the following muscles is innervated by this nerve and will be affected?",
        "options": {"A": "Vastus Lateralis", "B": "Rectus Femoris", "C": "Tensor Fasciae Latae", "D": "Vastus Medialis"},
        "answer": "A",
        "explanation": "The Vastus Lateralis is innervated by the Femoral nerve (L2, L3, L4). Damage to this nerve impairs its ability to perform: knee extension; stabilizes patella laterally.",
        "target_muscle": "Vastus Lateralis",
    },
    {
        "id": "nerve_adductor_magnus",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Adductor Magnus",
        "label": "AM",
        "question": "A patient suffers a complex pelvic trauma during a high-speed chase that severs both the obturator nerve and the tibial division of the sciatic nerve. Which muscle will lose its entire dual nerve supply?",
        "options": {"A": "Gluteus Maximus", "B": "Vastus Medialis", "C": "Semimembranosus", "D": "Adductor Magnus"},
        "answer": "D",
        "explanation": "The Adductor Magnus relies on dual innervation from the Obturator nerve (L2, L3, L4) and the tibial division of the sciatic nerve (L4 \u2014 hamstring part). Damage impairs: hip adduction (primary); flexion (adductor part); extension (hamstring part).",
        "target_muscle": "Adductor Magnus",
    },
    {
        "id": "nerve_trapezius_upper",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Trapezius",
        "label": "TU",
        "question": "Electrodiagnostic studies confirm a complete lesion of the accessory nerve (CN XI) affecting scapular elevation and upward rotation. Which of the following muscles is primarily responsible for these actions?",
        "options": {"A": "Trapezius", "B": "Supraspinatus", "C": "Extensor Carpi Radialis Longus", "D": "Teres Minor"},
        "answer": "A",
        "explanation": "The Upper Trapezius is innervated by the Accessory nerve (CN XI); C3\u2013C4 (sensory). Damage impairs: scapular elevation; upward rotation; bilateral neck extension.",
        "target_muscle": "Trapezius \u2014 Upper",
    },
    {
        "id": "nerve_soleus",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Soleus",
        "label": "SOL",
        "question": "During a PTA evaluation, a patient with a suspected tibial nerve entrapment in the lower extremity is being assessed. Which muscle should you test first to confirm nerve involvement?",
        "options": {"A": "Gastrocnemius", "B": "Biceps Femoris", "C": "Semimembranosus", "D": "Soleus"},
        "answer": "D",
        "explanation": "The Soleus is innervated by the Tibial nerve (S1, S2). Damage to this nerve impairs its ability to perform: plantarflexion (postural \u2014 dominant in quiet standing).",
        "target_muscle": "Soleus",
    },
    {
        "id": "nerve_rectus_femoris",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Rectus Femoris",
        "label": "RF",
        "question": "An action movie stunt goes wrong, resulting in high-velocity blunt force trauma to the lower extremity that completely crushes the femoral nerve. Which of the following muscles would exhibit the most profound weakness?",
        "options": {"A": "Tibialis Anterior", "B": "Iliopsoas", "C": "Rectus Femoris", "D": "Adductor Magnus"},
        "answer": "C",
        "explanation": "The Rectus Femoris is innervated by the Femoral nerve (L2, L3, L4). Damage to this nerve impairs its ability to perform: knee extension; hip flexion (only quadriceps head that crosses hip).",
        "target_muscle": "Rectus Femoris",
    },
    {
        "id": "nerve_gluteus_minimus",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Gluteus Medius",
        "label": "GM",
        "question": "Electrodiagnostic studies confirm a complete lesion of the superior gluteal nerve at the level of the lower extremity, affecting hip abduction and internal rotation. Which of the following muscles provides these actions?",
        "options": {"A": "Extensor Digitorum Longus", "B": "Semimembranosus", "C": "Gluteus Medius", "D": "Gastrocnemius"},
        "answer": "C",
        "explanation": "The Gluteus Minimus is innervated by the Superior gluteal nerve (L4, L5, S1). Damage to this nerve impairs its ability to perform: hip abduction; medial (internal) rotation.",
        "target_muscle": "Gluteus Minimus",
    },
    {
        "id": "nerve_trapezius_lower",
        "topic": "Clinical Neurology",
        "region": "trunk",
        "title": "Lower Trapezius",
        "label": "TL",
        "hotspot_key": "Trapezius",
        "question": "An athlete lands awkwardly on their back after an explosive jump, suffering a catastrophic dislocation in the trunk and axial skeleton that traps and severs the accessory nerve (CN XI). Which muscle responsible for scapular depression should you expect to be paralyzed?",
        "options": {"A": "Lower Trapezius", "B": "Middle Trapezius", "C": "External Oblique", "D": "Erector Spinae"},
        "answer": "A",
        "explanation": "The Lower Trapezius is innervated by the Accessory nerve (CN XI); C3\u2013C4. Damage to this nerve impairs its ability to perform: scapular depression; upward rotation.",
        "target_muscle": "Trapezius \u2014 Lower",
    },
    {
        "id": "nerve_external_oblique",
        "topic": "Clinical Neurology",
        "region": "trunk",
        "title": "External Oblique",
        "label": "EO",
        "question": "During a PTA evaluation, a patient with a suspected entrapment of the intercostal (T5\u2013T12), iliohypogastric, and ilioinguinal nerves in the trunk and axial skeleton is being assessed. Which muscle should you test first to confirm nerve involvement?",
        "options": {"A": "External Oblique", "B": "Transversus Abdominis", "C": "Rectus Abdominis", "D": "Erector Spinae"},
        "answer": "A",
        "explanation": "The External Oblique is innervated by the Intercostal nerves T5\u2013T12; iliohypogastric and ilioinguinal nerves. Damage impairs: trunk flexion; ipsilateral lateral flexion; contralateral rotation; compresses abdomen.",
        "target_muscle": "External Oblique",
    },
    {
        "id": "nerve_deltoid_posterior",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Posterior Deltoid",
        "label": "DP",
        "hotspot_key": "Deltoid",
        "question": "During a high-impact collision on the football field, an athlete sustains a violent traction injury to the upper extremity, tearing the axillary nerve. Which muscle responsible for shoulder extension will be most severely compromised?",
        "options": {"A": "Teres Minor", "B": "Anterior Deltoid", "C": "Posterior Deltoid", "D": "Triceps Brachii"},
        "answer": "C",
        "explanation": "The Posterior Deltoid is innervated by the Axillary nerve (C5, C6). Damage to this nerve impairs its ability to perform: shoulder extension; lateral (external) rotation.",
        "target_muscle": "Deltoid \u2014 Posterior",
    },
    {
        "id": "nerve_deltoid_anterior",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Anterior Deltoid",
        "label": "DA",
        "hotspot_key": "Deltoid",
        "question": "A patient is rushed to the ER after a motorcycle accident. They suffered a severe laceration to the upper extremity, severing the axillary nerve. Which muscle responsible for shoulder flexion has lost its power source?",
        "options": {"A": "Triceps Brachii", "B": "Flexor Carpi Radialis", "C": "Anterior Deltoid", "D": "Middle Deltoid"},
        "answer": "C",
        "explanation": "The Anterior Deltoid is innervated by the Axillary nerve (C5, C6). Damage to this nerve impairs its ability to perform: shoulder flexion; medial (internal) rotation.",
        "target_muscle": "Deltoid \u2014 Anterior",
    },
    {
        "id": "nerve_trapezius_middle",
        "topic": "Clinical Neurology",
        "region": "trunk",
        "title": "Middle Trapezius",
        "label": "TM",
        "hotspot_key": "Trapezius",
        "question": "Following a high-speed collision, a patient sustains penetrating trauma to the trunk that severs the accessory nerve (CN XI). Which muscle responsible for scapular retraction will completely fail?",
        "options": {"A": "Middle Trapezius", "B": "Lower Trapezius", "C": "External Oblique", "D": "Rectus Abdominis"},
        "answer": "A",
        "explanation": "The Middle Trapezius is innervated by the Accessory nerve (CN XI); C3\u2013C4. Damage to this nerve impairs its ability to perform: scapular retraction (adduction).",
        "target_muscle": "Trapezius \u2014 Middle",
    },
    {
        "id": "nerve_extensor_carpi_ulnaris",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Extensor Carpi Ulnaris",
        "label": "ECU",
        "question": "During a PTA evaluation, a patient with a suspected posterior interosseous nerve entrapment in the upper extremity is being assessed. Which muscle should you test first to confirm nerve involvement?",
        "options": {"A": "Anterior Deltoid", "B": "Supraspinatus", "C": "Triceps Brachii", "D": "Extensor Carpi Ulnaris"},
        "answer": "D",
        "explanation": "The Extensor Carpi Ulnaris is innervated by the Posterior interosseous nerve \u2014 branch of radial nerve (C7, C8). Damage to this nerve impairs its ability to perform: wrist extension; ulnar deviation.",
        "target_muscle": "Extensor Carpi Ulnaris",
    },
    {
        "id": "nerve_tensor_fasciae_latae",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Tensor Fasciae Latae",
        "label": "TFL",
        "question": "During a PTA evaluation, a patient with a suspected superior gluteal nerve entrapment in the lower extremity is being assessed. Which muscle should you test first to confirm nerve involvement?",
        "options": {"A": "Semitendinosus", "B": "Semimembranosus", "C": "Peroneus Longus", "D": "Tensor Fasciae Latae"},
        "answer": "D",
        "explanation": "The Tensor Fasciae Latae (TFL) is innervated by the Superior gluteal nerve (L4, L5). Damage to this nerve impairs its ability to perform: hip flexion; abduction; medial rotation; tenses the IT band.",
        "target_muscle": "Tensor Fasciae Latae (TFL)",
    },
    {
        "id": "nerve_teres_minor",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Teres Minor",
        "label": "TMin",
        "question": "An action movie stunt goes wrong, resulting in high-velocity blunt force trauma to the upper extremity that completely crushes the axillary nerve. Which rotator cuff muscle would exhibit the most profound weakness?",
        "options": {"A": "Trapezius", "B": "Teres Minor", "C": "Extensor Carpi Radialis Longus", "D": "Extensor Carpi Ulnaris"},
        "answer": "B",
        "explanation": "The Teres Minor is innervated by the Axillary nerve (C5, C6). Damage to this nerve impairs its ability to perform: shoulder lateral (external) rotation; adduction (weak).",
        "target_muscle": "Teres Minor",
    },
    {
        "id": "nerve_subscapularis",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Subscapularis",
        "label": "SSC",
        "question": "A basketball player goes up for a slam dunk and is undercut, landing awkwardly and suffering a catastrophic dislocation in the upper extremity that traps and severs the upper and lower subscapular nerves. Which muscle should you expect to be paralyzed?",
        "options": {"A": "Subscapularis", "B": "Extensor Carpi Ulnaris", "C": "Triceps Brachii", "D": "Brachialis"},
        "answer": "A",
        "explanation": "The Subscapularis is innervated by the Upper and lower subscapular nerves (C5, C6). Damage to this nerve impairs its ability to perform: shoulder medial (internal) rotation (primary); adduction.",
        "target_muscle": "Subscapularis",
    },
    {
        "id": "nerve_brachialis",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Brachialis",
        "label": "BR",
        "question": "Electrodiagnostic studies confirm a complete lesion of the musculocutaneous and radial nerves at the level of the upper extremity. Which of the following muscles is innervated by these nerves and will be affected?",
        "options": {"A": "Posterior Deltoid", "B": "Infraspinatus", "C": "Brachialis", "D": "Trapezius"},
        "answer": "C",
        "explanation": "The Brachialis is innervated by the Musculocutaneous nerve (C5, C6); radial nerve (small lateral portion). Damage impairs: elbow flexion (pure \u2014 not position-dependent).",
        "target_muscle": "Brachialis",
    },
    {
        "id": "nerve_gluteus_maximus",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Gluteus Maximus",
        "label": "GMax",
        "question": "A patient is rushed to the ER after a motorcycle accident. They suffered a severe laceration to the lower extremity, severing the inferior gluteal nerve. Which muscle has lost its power source?",
        "options": {"A": "Adductor Magnus", "B": "Gluteus Maximus", "C": "Semitendinosus", "D": "Iliopsoas"},
        "answer": "B",
        "explanation": "The Gluteus Maximus is innervated by the Inferior gluteal nerve (L5, S1, S2). Damage to this nerve impairs its ability to perform: hip extension (primary); lateral (external) rotation.",
        "target_muscle": "Gluteus Maximus",
    },
    {
        "id": "nerve_gluteus_medius",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Gluteus Medius",
        "label": "GMed",
        "question": "During a high-impact collision on the rugby field, an athlete sustains a violent traction injury to the lower extremity, tearing the superior gluteal nerve. Which muscle's action — maintaining pelvic level in single-leg stance — will be most severely compromised?",
        "options": {"A": "Soleus", "B": "Iliopsoas", "C": "Adductor Magnus", "D": "Gluteus Medius"},
        "answer": "D",
        "explanation": "The Gluteus Medius is innervated by the Superior gluteal nerve (L4, L5, S1). Damage to this nerve impairs: hip abduction; medial (internal) rotation; maintains pelvic level in single-leg stance.",
        "target_muscle": "Gluteus Medius",
    },
    {
        "id": "nerve_iliopsoas",
        "topic": "Clinical Neurology",
        "region": "lower-limb",
        "title": "Iliopsoas",
        "label": "IP",
        "question": "Following a high-speed collision, a patient sustains penetrating trauma to the lower extremity that severs the femoral nerve and direct branches of the lumbar plexus. On manual muscle testing, which structure will completely fail?",
        "options": {"A": "Gluteus Medius", "B": "Tensor Fasciae Latae", "C": "Iliopsoas", "D": "Soleus"},
        "answer": "C",
        "explanation": "The Iliopsoas is innervated by the Femoral nerve (L2, L3, L4); direct branches of lumbar plexus (psoas). Damage to this nerve impairs: hip flexion (primary); trunk flexion on fixed femur.",
        "target_muscle": "Iliopsoas",
    },
    {
        "id": "nerve_deltoid_middle",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Middle Deltoid",
        "label": "DM",
        "hotspot_key": "Deltoid",
        "question": "During a PTA evaluation, a patient with a suspected axillary nerve entrapment in the upper extremity is being assessed. Which muscle — the primary abductor of the shoulder — should you test first to confirm nerve involvement?",
        "options": {"A": "Posterior Deltoid", "B": "Flexor Carpi Radialis", "C": "Subscapularis", "D": "Middle Deltoid"},
        "answer": "D",
        "explanation": "The Middle Deltoid is innervated by the Axillary nerve (C5, C6). Damage to this nerve impairs its ability to perform: shoulder abduction (primary).",
        "target_muscle": "Deltoid \u2014 Middle",
    },
    {
        "id": "nerve_biceps_brachii",
        "topic": "Clinical Neurology",
        "region": "upper-limb",
        "title": "Biceps Brachii",
        "label": "BB",
        "question": "An action movie stunt goes wrong, resulting in high-velocity blunt force trauma to the upper extremity that completely crushes the musculocutaneous nerve. Which of the following muscles would exhibit the most profound weakness?",
        "options": {"A": "Infraspinatus", "B": "Biceps Brachii", "C": "Triceps Brachii", "D": "Extensor Carpi Radialis Longus"},
        "answer": "B",
        "explanation": "The Biceps Brachii is innervated by the Musculocutaneous nerve (C5, C6). Damage to this nerve impairs: elbow flexion (primary); forearm supination; weak shoulder flexion.",
        "target_muscle": "Biceps Brachii",
    },
]


def generate_clinical_scenario_question(target_muscle_name, exclude=None):
    """Generate one nerve-damage clinical scenario question.

    Returns a dict compatible with clinical3d_quiz.html:
      id, topic, region, title (= correct muscle = hotspot title),
      label, question, options {A..D}, answer, explanation, target_muscle
    Returns None if muscle not found.
    """
    if target_muscle_name not in OIAN_MUSCLES:
        return None

    muscle   = OIAN_MUSCLES[target_muscle_name]
    nerve    = muscle["nerve"]
    region   = muscle["region"]   # slug like "upper-limb"
    action   = muscle["action"]
    exclude  = set(exclude or [])

    prompt = random.choice(_NERVE_SCENARIO_TEMPLATES).format(
        nerve=nerve,
        region=region.replace("-", " "),
    )

    # Distractors: prefer same-region muscles, fall back to any
    same_region = [n for n in OIAN_MUSCLES
                   if n != target_muscle_name and n not in exclude
                   and OIAN_MUSCLES[n]["region"] == region]
    other_region = [n for n in OIAN_MUSCLES
                    if n != target_muscle_name and n not in exclude
                    and OIAN_MUSCLES[n]["region"] != region]

    random.shuffle(same_region)
    random.shuffle(other_region)

    needed     = 3
    distractors = same_region[:needed]
    if len(distractors) < needed:
        distractors += other_region[:needed - len(distractors)]

    choices = distractors + [target_muscle_name]
    random.shuffle(choices)

    letter_keys = ["A", "B", "C", "D"]
    options     = {letter_keys[i]: choices[i] for i in range(4)}
    answer      = next(k for k, v in options.items() if v == target_muscle_name)

    # Short abbreviation label (first letter of each word, max 4 chars)
    label = "".join(w[0].upper() for w in target_muscle_name.replace("—", "").split() if w)[:4]

    return {
        "id":            f"nerve_{target_muscle_name.lower().replace(' ', '_').replace('—', '').replace('/', '')}",
        "topic":         "Clinical Neurology",
        "region":        region,
        "title":         target_muscle_name,   # matches Sketchfab hotspot title
        "label":         label,
        "question":      prompt,
        "options":       options,
        "answer":        answer,
        "explanation":   (
            f"The {target_muscle_name} is innervated by the {nerve}. "
            f"Damage to this nerve impairs its ability to perform: {action.lower()}."
        ),
        "target_muscle": target_muscle_name,
    }


def generate_nerve_quiz_batch(region=None, count=None):
    """Return nerve-damage questions from the static curated list.

    If region is given (e.g. 'upper-limb'), only questions for that region are included.
    count limits the output; None = all questions in the region.
    Questions are shuffled each call.
    """
    pool = [q for q in NERVE_DAMAGE_QUESTIONS
            if region is None or q["region"] == region]
    random.shuffle(pool)
    if count:
        pool = pool[:count]
    return pool


# Regions that have OIAN muscles — used for the nerve-quiz selector UI
NERVE_QUIZ_REGIONS = {
    "upper-limb": {"name": "Upper Limb & Shoulder",  "emoji": "💪"},
    "lower-limb": {"name": "Lower Limb & Hip",        "emoji": "🦵"},
    "trunk":      {"name": "Core & Trunk",             "emoji": "🫁"},
    "head-neck":  {"name": "Head & Neck",              "emoji": "🗣️"},
}


def nerve_quiz_region_counts():
    """Return {region_slug: count} of questions per region from the static list."""
    counts: dict[str, int] = {}
    for q in NERVE_DAMAGE_QUESTIONS:
        r = q["region"]
        counts[r] = counts.get(r, 0) + 1
    return counts
