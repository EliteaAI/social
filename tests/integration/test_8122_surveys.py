"""Issue #8122 - survey answers and the default survey, against the real RPC and seeding code.

Run via:
    python3 tests/run_tests.py integration/test_8122_surveys.py -v
"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import update

from stubs.survey_env import get_survey_env

OLD = datetime(2020, 1, 1, 12, 0, 0)
USER = 7


@pytest.fixture(scope='module')
def surveys():
    return get_survey_env()


@pytest.fixture(autouse=True)
def _clean_surveys(surveys):
    surveys.truncate()
    yield


def _seed_survey(surveys, question_count=1, enabled=True):
    with surveys.session() as session:
        survey = surveys.models.Survey(name='NPS', description='note', enabled=enabled, dismissible=True)
        session.add(survey)
        session.flush()
        question_ids = []
        for position in range(question_count):
            question = surveys.models.SurveyQuestion(
                survey_id=survey.id, title=f'Question {position}', question_type='slider',
                options={'min': 0, 'max': 10}, position=position,
            )
            session.add(question)
            session.flush()
            question_ids.append(question.id)
        return survey.id, question_ids


def _answers(surveys, survey_id):
    with surveys.session() as session:
        rows = session.query(surveys.models.SurveyAnswer).filter_by(survey_id=survey_id).order_by(
            surveys.models.SurveyAnswer.id).all()
        return [r.to_json() for r in rows]


def _age_answers(surveys, survey_id, when=OLD):
    """Pretend every answer row was written at `when`."""
    with surveys.session() as session:
        session.execute(update(surveys.models.SurveyAnswer).where(
            surveys.models.SurveyAnswer.survey_id == survey_id,
        ).values(created_at=when, updated_at=when))


class TestRepeatedAnswersRefreshTheRow:
    """A repeated identical answer or dismissal changes no column, so only an explicit updated_at moves it."""

    def test_dismissing_again_moves_updated_at(self, surveys):
        survey_id, _ = _seed_survey(surveys)
        surveys.rpc.dismiss_survey(survey_id, USER)
        _age_answers(surveys, survey_id)

        surveys.rpc.dismiss_survey(survey_id, USER)

        assert _answers(surveys, survey_id)[0]['updated_at'] > OLD

    def test_marking_shown_again_moves_updated_at(self, surveys):
        survey_id, _ = _seed_survey(surveys)
        surveys.rpc.mark_survey_shown(survey_id, USER)
        _age_answers(surveys, survey_id)

        surveys.rpc.mark_survey_shown(survey_id, USER)

        assert _answers(surveys, survey_id)[0]['updated_at'] > OLD

    def test_submitting_the_same_answer_again_moves_updated_at(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        payload = {'answers': [{'question_id': question_id, 'answer': 9}]}
        surveys.rpc.submit_survey_response(survey_id, payload, USER)
        _age_answers(surveys, survey_id)

        surveys.rpc.submit_survey_response(survey_id, payload, USER)

        assert _answers(surveys, survey_id)[0]['updated_at'] > OLD

    def test_a_restarted_survey_is_offered_again_after_a_repeated_dismissal(self, surveys):
        """The survey changed after the old dismissal. Dismissing again must count as the newer answer."""
        survey_id, _ = _seed_survey(surveys)
        surveys.rpc.dismiss_survey(survey_id, USER)
        _age_answers(surveys, survey_id)
        with surveys.session() as session:
            survey = session.query(surveys.models.Survey).get(survey_id)
            survey.updated_at = OLD + timedelta(days=1)

        assert len(surveys.rpc.list_current_surveys_for_user(USER)['result']['rows']) == 1

        surveys.rpc.dismiss_survey(survey_id, USER)

        assert surveys.rpc.list_current_surveys_for_user(USER)['result']['rows'] == []


class TestSubmitSetsTheSubmitTime:
    def test_created_at_moves_to_the_submit_time(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        surveys.rpc.dismiss_survey(survey_id, USER)
        _age_answers(surveys, survey_id)

        surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': question_id, 'answer': 8}]}, USER)

        row = _answers(surveys, survey_id)[0]
        assert row['created_at'] > OLD
        assert row['answer'] == {'value': 8}
        assert row['shown'] is True

    def test_unknown_questions_are_skipped(self, surveys):
        survey_id, _ = _seed_survey(surveys)

        result = surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': 99999, 'answer': 3}]}, USER)

        assert result['ok'] is True
        assert _answers(surveys, survey_id) == []


class TestEmailLookup:
    def test_email_is_resolved_once_for_all_questions(self, surveys, monkeypatch):
        survey_id, _ = _seed_survey(surveys, question_count=3)
        calls = []
        surveys.emails[USER] = 'user7@example.com'
        resolve = surveys.rpc.__class__.__module__
        import sys
        module = sys.modules[resolve]
        original = module._resolve_user_email

        def counting(user_id):
            calls.append(user_id)
            return original(user_id)

        monkeypatch.setattr(module, '_resolve_user_email', counting)

        surveys.rpc.dismiss_survey(survey_id, USER)

        assert calls == [USER]
        assert {a['user_email'] for a in _answers(surveys, survey_id)} == {'user7@example.com'}


class TestAnswerListOrder:
    def _seed_answers(self, surveys, survey_id, question_id, count):
        """`count` answers of different users written at the same instant, like one submit."""
        with surveys.session() as session:
            for user_id in range(1, count + 1):
                session.add(surveys.models.SurveyAnswer(
                    question_id=question_id, survey_id=survey_id, user_id=user_id,
                    answer={'value': user_id}, created_at=OLD, updated_at=OLD,
                ))

    def test_same_time_answers_are_newest_id_first(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 5)

        rows = surveys.rpc.list_survey_answers(survey_id, {})['result']['rows']

        ids = [r['id'] for r in rows]
        assert ids == sorted(ids, reverse=True)

    def test_pages_never_repeat_or_skip_a_row(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 7)

        seen = []
        for offset in range(0, 7, 3):
            result = surveys.rpc.list_survey_answers(survey_id, {'limit': 3, 'offset': offset})['result']
            assert result['total'] == 7
            seen.extend(r['id'] for r in result['rows'])

        assert len(seen) == 7
        assert len(set(seen)) == 7

    def test_newer_answers_come_first(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        with surveys.session() as session:
            session.add(surveys.models.SurveyAnswer(
                question_id=question_id, survey_id=survey_id, user_id=1, answer={'value': 1},
                created_at=OLD + timedelta(days=5), updated_at=OLD))
            session.add(surveys.models.SurveyAnswer(
                question_id=question_id, survey_id=survey_id, user_id=2, answer={'value': 2},
                created_at=OLD, updated_at=OLD))

        rows = surveys.rpc.list_survey_answers(survey_id, {})['result']['rows']

        assert [r['user_id'] for r in rows] == [1, 2]

    def test_rows_without_an_answer_are_left_out(self, surveys):
        survey_id, _ = _seed_survey(surveys)
        surveys.rpc.dismiss_survey(survey_id, USER)

        assert surveys.rpc.list_survey_answers(survey_id, {})['result']['total'] == 0

    def test_date_filter_uses_the_submit_time(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        surveys.rpc.dismiss_survey(survey_id, USER)
        _age_answers(surveys, survey_id)
        surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': question_id, 'answer': 6}]}, USER)

        window = {'date_from': (datetime.now() - timedelta(days=1)).isoformat()}

        assert surveys.rpc.list_survey_answers(survey_id, window)['result']['total'] == 1


class TestSeedDefaultSurvey:
    def _survey_names(self, surveys):
        with surveys.session() as session:
            return [s.name for s in session.query(surveys.models.Survey).all()]

    def _questions(self, surveys, survey_id):
        with surveys.session() as session:
            return [q.to_json() for q in session.query(surveys.models.SurveyQuestion).filter_by(
                survey_id=survey_id).order_by(surveys.models.SurveyQuestion.position).all()]

    def _only_survey(self, surveys):
        with surveys.session() as session:
            return session.query(surveys.models.Survey).one().to_json()

    def test_creates_the_full_survey_disabled(self, surveys):
        surveys.seed_module()

        survey = self._only_survey(surveys)
        questions = self._questions(surveys, survey['id'])
        assert survey['name'] == 'NPS Elitea'
        assert survey['enabled'] is False
        assert len(questions) == 4
        assert questions[0]['options']['default_survey'] == 'nps'
        assert questions[0]['options']['placement']

    def test_running_twice_creates_it_once(self, surveys):
        surveys.seed_module()
        surveys.seed_module()

        assert self._survey_names(surveys) == ['NPS Elitea']
        assert len(self._questions(surveys, self._only_survey(surveys)['id'])) == 4

    def _seed_legacy(self, surveys, enabled=False):
        """The old seed: one slider question, nothing else, never edited."""
        with surveys.session() as session:
            survey = surveys.models.Survey(
                name='NPS Elitea', description='old', enabled=enabled, dismissible=True,
                created_at=OLD, updated_at=OLD)
            session.add(survey)
            session.flush()
            session.add(surveys.models.SurveyQuestion(
                survey_id=survey.id, title='old', question_type='slider',
                options={'min': 0, 'max': 10}, position=0, created_at=OLD, updated_at=OLD))
            return survey.id

    def test_an_untouched_old_seed_is_upgraded(self, surveys):
        survey_id = self._seed_legacy(surveys)

        surveys.seed_module()

        questions = self._questions(surveys, survey_id)
        assert len(questions) == 4
        assert self._survey_names(surveys) == ['NPS Elitea']
        assert questions[0]['title'] != 'old'

    def test_an_enabled_old_seed_is_left_alone(self, surveys):
        survey_id = self._seed_legacy(surveys, enabled=True)

        surveys.seed_module()

        questions = self._questions(surveys, survey_id)
        assert [q['title'] for q in questions] == ['old']
        assert self._only_survey(surveys)['enabled'] is True

    def test_an_old_seed_with_answers_is_left_alone(self, surveys):
        survey_id = self._seed_legacy(surveys)
        surveys.rpc.dismiss_survey(survey_id, USER)

        surveys.seed_module()

        assert len(self._questions(surveys, survey_id)) == 1

    def test_an_edited_old_seed_is_left_alone(self, surveys):
        survey_id = self._seed_legacy(surveys)
        with surveys.session() as session:
            session.query(surveys.models.Survey).filter_by(id=survey_id).update(
                {'updated_at': OLD + timedelta(hours=1)})

        surveys.seed_module()

        assert len(self._questions(surveys, survey_id)) == 1

    def test_a_renamed_default_survey_is_found_by_its_marker(self, surveys):
        surveys.seed_module()
        survey = self._only_survey(surveys)
        with surveys.session() as session:
            session.query(surveys.models.Survey).filter_by(id=survey['id']).update({'name': 'Renamed'})

        surveys.seed_module()

        assert self._survey_names(surveys) == ['Renamed']

    def test_an_admin_survey_with_another_name_does_not_block_the_seed(self, surveys):
        _seed_survey(surveys)

        surveys.seed_module()

        assert sorted(self._survey_names(surveys)) == ['NPS', 'NPS Elitea']

    def test_a_failure_is_logged_and_never_raised(self, surveys, monkeypatch):
        import sys
        tools = sys.modules['tools']

        def broken(_project_id=None):
            raise RuntimeError('db down')

        monkeypatch.setattr(tools.db, 'with_project_schema_session', broken)

        surveys.seed_module()
