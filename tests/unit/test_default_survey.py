"""Unit tests for utils/default_survey.py: the default NPS survey and the upgrade rule (#8122)."""
import importlib.util
from datetime import datetime, timedelta

import pytest


@pytest.fixture(scope="module")
def default_survey(utils_path):
    spec = importlib.util.spec_from_file_location("default_survey_under_test", utils_path / "default_survey.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


NOW = datetime(2026, 12, 28, 12, 0, 0)


LEGACY_TITLE = "How likely are you to recommend Elitea to a friend or colleague?"


_DEFAULT_OPTIONS = object()


def _question(created_at=NOW, updated_at=NOW, title=LEGACY_TITLE, options=_DEFAULT_OPTIONS, question_type="slider"):
    """The old seed's question by default: created with the survey, never edited, no marker or key."""
    return {
        "created_at": created_at,
        "updated_at": updated_at,
        "title": title,
        "options": {"min": 0, "max": 10} if options is _DEFAULT_OPTIONS else options,
        "question_type": question_type,
    }


# The whole default definition. admin_ui has the same literal in its own tests (nps survey helpers); when
# the ticket text changes, change both. admin_ui keeps `placement` and `default_survey` outside the question.
GOLDEN_QUESTIONS = [
  {
    "options": {
      "default_key": "score",
      "default_survey": "nps",
      "layout": "nps",
      "max": 10,
      "max_label": "Extremely likely",
      "min": 0,
      "min_label": "Not at all likely",
      "placement": "bottom_right"
    },
    "position": 0,
    "question_type": "slider",
    "title": "How likely are you to recommend ELITEA to a friend or colleague?"
  },
  {
    "options": {
      "default_key": "reason",
      "description": "Tell us about how ELITEA works for you, or what we should add next. Your words go straight to the product team.",
      "max_length": 600,
      "placeholder": "Example: I would like to see token usage per pipeline run...",
      "score_titles": {
        "high": "Great to hear. What do you like most, and what should we add next?",
        "low": "We are sorry it has not been great. What went wrong or what is frustrating?",
        "mid": "What would make ELITEA a 9 or 10 for you?"
      }
    },
    "position": 1,
    "question_type": "open",
    "title": "What is the main reason for your score?"
  },
  {
    "options": {
      "choices": [
        "Feature idea",
        "Something is not working",
        "What I like"
      ],
      "default_key": "type"
    },
    "position": 2,
    "question_type": "radio",
    "title": "What kind of feedback is it?"
  },
  {
    "options": {
      "choices": [
        "Agents",
        "Pipelines",
        "Toolkits and MCP",
        "Models",
        "Usage and limits",
        "Docs and onboarding",
        "Other"
      ],
      "default_key": "area"
    },
    "position": 3,
    "question_type": "checkbox",
    "title": "Which area is it about?"
  }
]


class TestDefaultDefinition:
    def test_whole_definition_matches_the_shared_literal(self, default_survey):
        assert default_survey.build_default_survey()["questions"] == GOLDEN_QUESTIONS

    def test_survey_fields(self, default_survey):
        survey = default_survey.build_default_survey()

        assert survey["name"] == "NPS Elitea"
        assert survey["description"] == "Net Promoter Score survey for Elitea (internal note for POs/Admins)."
        assert survey["enabled"] is False
        assert survey["dismissible"] is True
        assert [q["position"] for q in survey["questions"]] == [0, 1, 2, 3]

    def test_score_question(self, default_survey):
        score = default_survey.build_default_survey()["questions"][0]

        assert score["title"] == "How likely are you to recommend ELITEA to a friend or colleague?"
        assert score["question_type"] == "slider"
        assert score["options"] == {
            "min": 0,
            "max": 10,
            "min_label": "Not at all likely",
            "max_label": "Extremely likely",
            "layout": "nps",
            "default_key": "score",
            "default_survey": "nps",
            "placement": "bottom_right",
        }

    def test_reason_question(self, default_survey):
        reason = default_survey.build_default_survey()["questions"][1]

        assert reason["title"] == "What is the main reason for your score?"
        assert reason["question_type"] == "open"
        options = reason["options"]
        assert options["default_key"] == "reason"
        assert options["max_length"] == 600
        assert options["placeholder"] == "Example: I would like to see token usage per pipeline run..."
        assert options["description"] == (
            "Tell us about how ELITEA works for you, or what we should add next. "
            "Your words go straight to the product team."
        )
        assert options["score_titles"] == {
            "low": "We are sorry it has not been great. What went wrong or what is frustrating?",
            "mid": "What would make ELITEA a 9 or 10 for you?",
            "high": "Great to hear. What do you like most, and what should we add next?",
        }

    def test_choice_questions_keep_the_order_of_the_ticket(self, default_survey):
        questions = default_survey.build_default_survey()["questions"]

        assert questions[2]["title"] == "What kind of feedback is it?"
        assert questions[2]["question_type"] == "radio"
        assert questions[2]["options"]["choices"] == [
            "Feature idea",
            "Something is not working",
            "What I like",
        ]
        assert questions[3]["title"] == "Which area is it about?"
        assert questions[3]["question_type"] == "checkbox"
        assert questions[3]["options"]["choices"] == [
            "Agents",
            "Pipelines",
            "Toolkits and MCP",
            "Models",
            "Usage and limits",
            "Docs and onboarding",
            "Other",
        ]

    def test_default_keys_are_unique_and_only_the_first_question_has_the_marker(self, default_survey):
        questions = default_survey.build_default_survey()["questions"]

        assert [q["options"]["default_key"] for q in questions] == ["score", "reason", "type", "area"]
        assert [default_survey.is_default_survey_marker(q["options"]) for q in questions] == [
            True, False, False, False,
        ]

    def test_each_call_returns_an_independent_copy(self, default_survey):
        first = default_survey.build_default_survey()
        first["questions"][0]["options"]["min_label"] = "changed"
        first["questions"].pop()

        second = default_survey.build_default_survey()

        assert second["questions"][0]["options"]["min_label"] == "Not at all likely"
        assert len(second["questions"]) == 4


class TestMarker:
    @pytest.mark.parametrize("options", [None, {}, {"default_survey": "other"}, "nps", ["nps"]])
    def test_not_a_marker(self, default_survey, options):
        assert default_survey.is_default_survey_marker(options) is False

    def test_marker(self, default_survey):
        assert default_survey.is_default_survey_marker({"default_survey": "nps"}) is True


class TestShouldReplaceLegacyDefault:
    def _rule(self, default_survey, **overrides):
        args = {
            "survey_enabled": False,
            "survey_created_at": NOW,
            "survey_updated_at": NOW,
            "answer_count": 0,
            "questions": [_question()],
        }
        args.update(overrides)
        return default_survey.should_replace_legacy_default(**args)

    def test_untouched_old_seed_is_upgraded(self, default_survey):
        assert self._rule(default_survey) is True

    def test_enabled_survey_is_left_alone(self, default_survey):
        assert self._rule(default_survey, survey_enabled=True) is False

    def test_survey_with_answer_rows_is_left_alone(self, default_survey):
        assert self._rule(default_survey, answer_count=1) is False

    def test_edited_survey_is_left_alone(self, default_survey):
        assert self._rule(default_survey, survey_updated_at=NOW + timedelta(seconds=1)) is False

    def test_edited_question_is_left_alone(self, default_survey):
        edited = _question(updated_at=NOW + timedelta(seconds=1))

        assert self._rule(default_survey, questions=[edited]) is False

    @pytest.mark.parametrize("count", [0, 2, 4])
    def test_survey_without_exactly_one_question_is_left_alone(self, default_survey, count):
        assert self._rule(default_survey, questions=[_question() for _ in range(count)]) is False

    def test_missing_timestamps_are_left_alone(self, default_survey):
        assert self._rule(default_survey, survey_created_at=None, survey_updated_at=None) is False
        assert self._rule(default_survey, questions=[_question(created_at=None, updated_at=None)]) is False

    def test_a_question_created_after_the_survey_is_not_the_old_seed(self, default_survey):
        later = _question(created_at=NOW + timedelta(seconds=5), updated_at=NOW + timedelta(seconds=5))

        assert self._rule(default_survey, questions=[later]) is False

    def test_a_question_with_another_title_is_not_the_old_seed(self, default_survey):
        assert self._rule(default_survey, questions=[_question(title="Something else")]) is False

    @pytest.mark.parametrize("options", [{"default_survey": "nps"}, {"default_key": "score"}])
    def test_a_question_of_the_new_default_is_not_the_old_seed(self, default_survey, options):
        assert self._rule(default_survey, questions=[_question(options=options)]) is False

    def test_a_question_without_options_can_still_be_the_old_seed(self, default_survey):
        assert self._rule(default_survey, questions=[_question(options=None)]) is True


class TestHasLegacyScoreQuestion:
    def test_the_old_seed_question_counts(self, default_survey):
        assert default_survey.has_legacy_score_question([_question()]) is True

    def test_another_title_does_not_count(self, default_survey):
        assert default_survey.has_legacy_score_question([_question(title="Own question")]) is False

    def test_a_question_that_is_not_a_slider_does_not_count(self, default_survey):
        assert default_survey.has_legacy_score_question([_question(question_type="open")]) is False

    def test_a_default_key_on_any_question_does_not_count(self, default_survey):
        keyed = _question(title="Reason", options={"default_key": "reason"})

        assert default_survey.has_legacy_score_question([_question(), keyed]) is False
