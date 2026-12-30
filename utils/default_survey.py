"""Default "NPS Elitea" survey definition and the rule for upgrading an untouched old copy (#8122).

Pure logic with no database imports, so it can be unit tested. The same definition exists in admin_ui
(restore default and the NPS template); the two copies must stay identical.
"""
import copy

DEFAULT_SURVEY_NAME = "NPS Elitea"
DEFAULT_SURVEY_MARKER = "nps"

# The only question of the old seed (before #8122). An old seed is recognised by it, so a question that an
# admin replaced or trimmed from the new default is never taken for the old seed
LEGACY_SCORE_TITLE = "How likely are you to recommend Elitea to a friend or colleague?"

# Key of the Postgres advisory lock that makes the start-up seed run one process at a time
DEFAULT_SURVEY_SEED_LOCK_KEY = 81220001

_REASON_HELPER_TEXT = (
    "Tell us about how ELITEA works for you, or what we should add next. "
    "Your words go straight to the product team."
)

_DEFAULT_SURVEY = {
    "name": DEFAULT_SURVEY_NAME,
    "description": "Net Promoter Score survey for Elitea (internal note for POs/Admins).",
    "enabled": False,
    "dismissible": True,
    "questions": [
        {
            "position": 0,
            "title": "How likely are you to recommend ELITEA to a friend or colleague?",
            "question_type": "slider",
            "options": {
                "min": 0,
                "max": 10,
                "min_label": "Not at all likely",
                "max_label": "Extremely likely",
                "layout": "nps",
                "default_key": "score",
                "default_survey": DEFAULT_SURVEY_MARKER,
                "placement": "bottom_right",
            },
        },
        {
            "position": 1,
            "title": "What is the main reason for your score?",
            "question_type": "open",
            "options": {
                "default_key": "reason",
                "description": _REASON_HELPER_TEXT,
                "placeholder": "Example: I would like to see token usage per pipeline run...",
                "max_length": 600,
                "score_titles": {
                    "low": "We are sorry it has not been great. What went wrong or what is frustrating?",
                    "mid": "What would make ELITEA a 9 or 10 for you?",
                    "high": "Great to hear. What do you like most, and what should we add next?",
                },
            },
        },
        {
            "position": 2,
            "title": "What kind of feedback is it?",
            "question_type": "radio",
            "options": {
                "default_key": "type",
                "choices": ["Feature idea", "Something is not working", "What I like"],
            },
        },
        {
            "position": 3,
            "title": "Which area is it about?",
            "question_type": "checkbox",
            "options": {
                "default_key": "area",
                "choices": [
                    "Agents",
                    "Pipelines",
                    "Toolkits and MCP",
                    "Models",
                    "Usage and limits",
                    "Docs and onboarding",
                    "Other",
                ],
            },
        },
    ],
}


def build_default_survey() -> dict:
    """Return a fresh copy of the default survey definition (safe to mutate)."""
    return copy.deepcopy(_DEFAULT_SURVEY)


def is_default_survey_marker(options) -> bool:
    """True when a question's options carry the default-survey marker."""
    return isinstance(options, dict) and options.get("default_survey") == DEFAULT_SURVEY_MARKER


def has_legacy_score_question(questions: list) -> bool:
    """True when a survey still has the score question of the old seed and no default key on any question.

    This is the rule of the seed only, and it is the narrower one: a survey of an admin's own that merely
    carries the name of the default one does not match, so the seed never marks it. admin_ui
    (`extractSurveySettings`) is deliberately broader: it treats any survey with this name and no default key
    as the default survey, and writes the marker when an admin saves it.
    """
    if any("default_key" in (q.get("options") or {}) for q in questions):
        return False
    return any(
        q.get("question_type") == "slider" and q.get("title") == LEGACY_SCORE_TITLE for q in questions
    )


def should_replace_legacy_default(
    survey_enabled: bool,
    survey_created_at,
    survey_updated_at,
    answer_count: int,
    questions: list,
) -> bool:
    """Decide whether an existing default survey is still the untouched old seed and can be upgraded.

    All of these must hold (AC-26); anything else is left exactly as the admin has it (AC-27, AC-28):
    - it is disabled;
    - it has no answer rows at all (shown and dismissed rows count too);
    - the survey was never edited (created_at == updated_at);
    - it has exactly one question, that question was never edited, and it is the question of the old seed:
      created together with the survey, with the old title and without a default-survey marker or key.

    `questions` is a list of dicts with `title`, `options`, `created_at` and `updated_at`.
    """
    if survey_enabled or answer_count:
        return False
    if survey_created_at is None or survey_created_at != survey_updated_at:
        return False
    if len(questions) != 1:
        return False
    question = questions[0]
    created_at = question.get("created_at")
    if created_at is None or created_at != question.get("updated_at") or created_at != survey_created_at:
        return False
    options = question.get("options") or {}
    if is_default_survey_marker(options) or "default_key" in options:
        return False
    return question.get("title") == LEGACY_SCORE_TITLE
