"""CollegeConnect contextual recommendations and public sample questions.

Rule 10 visitor copy lives here so templates render the approved strings
verbatim. Outbound program links never include email, username, or other PII.
"""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlencode

import logic

PROGRAMS_BASE_URL = "https://collegeconnect.biz/health-programs/"
PUBLIC_CANONICAL_URL = "https://ap.collegeconnect.biz/"
UTM_PARAMS = {
    "utm_source": "ap_app",
    "utm_medium": "contextual_cta",
    "utm_campaign": "apa31",
}

# Exact approved Rule 10 copy. Keep these strings identical to the templates.
RECOMMENDATION_COPY = {
    "PT": "Studying for a PT program? Compare local Physical Therapy programs in NY, NJ, and CT on CollegeConnect.",
    "PTA": "Looking at PTA school? Browse accredited Physical Therapist Assistant programs near you on CollegeConnect.",
    "Nursing": "Getting ready for nursing school? Compare local Nursing programs in NY, NJ, and CT on CollegeConnect.",
    "Radiology": "Interested in medical imaging? Explore local Radiology and Radiologic Tech programs on CollegeConnect.",
    "Medical Assistant": "Planning a Medical Assistant path? Compare local Medical Assistant programs near you on CollegeConnect.",
}
FALLBACK_COPY = "Exploring healthcare careers? Compare local NY, NJ, and CT health programs on CollegeConnect."

LANDING_HEADLINE = "Free Anatomy & Physiology Practice Quizzes"
LANDING_SUBHEAD = (
    "Test yourself with interactive A&P practice questions, spaced review, "
    "and timed exams built for future healthcare students."
)
LANDING_SAMPLE_PROMPT = "Try 4 sample questions right now — no sign-up needed."
LANDING_GATE_CTA = (
    "Want all 28 chapters, spaced review, and timed practice exams? "
    "Enter your email for free access."
)
LANDING_META_DESCRIPTION = LANDING_SUBHEAD

# Diagram-optional A&P items from four different body systems / chapters.
SAMPLE_QUESTION_REFS = (
    (1, "ch01_q003"),
    (6, "ch06_q001"),
    (10, "ch10_q002"),
    (19, "ch19_q002"),
)

CTA_QUIZ_RESULTS = "cta_quiz_results"
CTA_EXAM_RESULTS = "cta_exam_results"
CTA_PROGRESS = "cta_progress"
CONTEXTUAL_CTA_IDS = (CTA_QUIZ_RESULTS, CTA_EXAM_RESULTS, CTA_PROGRESS)


def programs_url():
    """Return the CollegeConnect programs URL with non-PII UTM parameters."""
    return PROGRAMS_BASE_URL + "?" + urlencode(UTM_PARAMS)


def recommendation_copy(career_interest):
    """Return the approved copy for a career interest, or the fallback."""
    key = str(career_interest or "").strip()
    return RECOMMENDATION_COPY.get(key, FALLBACK_COPY)


def build_cta(career_interest, context_id):
    """Return a template-ready CTA payload with no PII."""
    return {
        "copy_text": recommendation_copy(career_interest),
        "href": programs_url(),
        "context_id": context_id,
        "career_interest": str(career_interest or "").strip(),
    }


def _first_sentence(text):
    blob = " ".join(str(text or "").split())
    if not blob:
        return ""
    for sep in (". ", "? ", "! "):
        if sep in blob:
            sentence = blob.split(sep, 1)[0].strip()
            if sentence and not sentence.endswith((".", "?", "!")):
                sentence += sep.strip()
            return sentence
    return blob


def _sample_explanation(question):
    explanation = str(question.get("explanation") or "").strip()
    if explanation:
        return explanation
    definition = str(question.get("definition") or "").strip()
    if definition:
        return definition
    answer_key = str(question.get("answer") or "").strip().upper()
    options = question.get("options") or {}
    correct = str(options.get(answer_key) or "").strip()
    passage = _first_sentence(question.get("passage") or "")
    if passage and "(" not in passage[-3:]:
        if correct:
            return f"The correct answer is {correct}. {passage}"
        return passage
    if correct:
        return f"The correct answer is {correct}."
    return "Review the chapter notes for the supporting anatomy concept."


@lru_cache(maxsize=1)
def load_sample_questions():
    """Load four real A&P multiple-choice questions for the public landing page."""
    samples = []
    for chapter, qid in SAMPLE_QUESTION_REFS:
        questions = logic.load_chapter_questions(chapter)
        match = next((item for item in questions if item.get("id") == qid), None)
        if not match:
            continue
        options = match.get("options") or {}
        samples.append(
            {
                "id": match.get("id"),
                "chapter": int(match.get("chapter") or chapter),
                "chapter_title": match.get("chapter_title") or "",
                "topic": match.get("topic") or "",
                "question": match.get("question") or "",
                "options": {str(key).upper(): value for key, value in options.items()},
                "answer": str(match.get("answer") or "").strip().upper(),
                "explanation": _sample_explanation(match),
            }
        )
    return tuple(samples)
