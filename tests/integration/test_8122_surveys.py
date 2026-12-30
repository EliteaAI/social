"""Issue #8122 - survey answers and the default survey, against the real RPC and seeding code.

Run via:
    python3 tests/run_tests.py integration/test_8122_surveys.py -v
"""
import contextlib
from datetime import datetime, timedelta

import pytest
from sqlalchemy import update

from stubs.survey_env import get_survey_env

OLD = datetime(2020, 1, 1, 12, 0, 0)
LEGACY_TITLE = 'How likely are you to recommend Elitea to a friend or colleague?'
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


class TestSubmitResolvesTheEmailOutsideTheTransaction:
    """`created_at` is the transaction start time. The auth call must not run inside that transaction, or the
    gap between the stamp and the commit grows and a report page can miss a late-committing submit."""

    @staticmethod
    def _record_events(surveys, monkeypatch):
        import sys
        module = sys.modules[surveys.rpc.__class__.__module__]
        events = []
        original_resolve = module._resolve_user_email
        original_session = module.db.with_project_schema_session

        def recording_resolve(user_id):
            events.append('resolve_email')
            return original_resolve(user_id)

        @contextlib.contextmanager
        def recording_session(*args, **kwargs):
            events.append('open_session')
            with original_session(*args, **kwargs) as session:
                yield session
            events.append('close_session')

        monkeypatch.setattr(module, '_resolve_user_email', recording_resolve)
        monkeypatch.setattr(module.db, 'with_project_schema_session', recording_session)
        return events

    def test_the_email_is_resolved_before_the_session_opens(self, surveys, monkeypatch):
        survey_id, (question_id,) = _seed_survey(surveys)
        events = self._record_events(surveys, monkeypatch)

        surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': question_id, 'answer': 8}]}, USER)

        assert events == ['resolve_email', 'open_session', 'close_session']

    def test_the_email_is_resolved_once_for_all_answers_of_a_submit(self, surveys, monkeypatch):
        survey_id, question_ids = _seed_survey(surveys, question_count=3)
        events = self._record_events(surveys, monkeypatch)

        surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': q, 'answer': 5} for q in question_ids]}, USER)

        assert events.count('resolve_email') == 1

    def test_the_resolved_email_is_stored_on_every_answer_row(self, surveys):
        survey_id, question_ids = _seed_survey(surveys, question_count=2)
        surveys.emails[USER] = 'user7@example.com'

        surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': q, 'answer': 5} for q in question_ids]}, USER)

        assert {a['user_email'] for a in _answers(surveys, survey_id)} == {'user7@example.com'}

    def test_a_failing_email_lookup_does_not_block_the_submit(self, surveys, monkeypatch):
        import sys
        survey_id, (question_id,) = _seed_survey(surveys)
        module = sys.modules[surveys.rpc.__class__.__module__]

        def broken_get_user(**_kwargs):
            raise RuntimeError('auth is down')

        monkeypatch.setattr(module.auth, 'get_user', broken_get_user)

        result = surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': question_id, 'answer': 8}]}, USER)

        assert result == {'ok': True, 'result': 'submitted'}
        row = _answers(surveys, survey_id)[0]
        assert row['answer'] == {'value': 8}
        assert row['user_email'] is None

    def test_a_missing_survey_is_still_refused(self, surveys):
        result = surveys.rpc.submit_survey_response(
            99999, {'answers': [{'question_id': 1, 'answer': 8}]}, USER)

        assert result['ok'] is False
        assert '99999' in result['error']

    def test_an_empty_submit_does_not_look_up_the_email(self, surveys, monkeypatch):
        survey_id, _ = _seed_survey(surveys)
        events = self._record_events(surveys, monkeypatch)

        result = surveys.rpc.submit_survey_response(survey_id, {'answers': []}, USER)

        assert result['ok'] is False
        assert events == []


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

    def test_a_cursor_pages_down_without_repeating_or_skipping(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 7)

        seen, cursor = [], None
        while True:
            args = {'limit': 3}
            if cursor:
                args['cursor'] = cursor
            result = surveys.rpc.list_survey_answers(survey_id, args)['result']
            seen.extend(r['id'] for r in result['rows'])
            cursor = result['next_cursor']
            if not cursor:
                break

        assert len(seen) == 7
        assert seen == sorted(seen, reverse=True)

    def test_the_last_page_has_no_next_cursor_and_the_first_has_a_head_cursor(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 3)

        result = surveys.rpc.list_survey_answers(survey_id, {'limit': 3})['result']

        assert result['next_cursor'] is None
        assert result['head_cursor']

    def test_an_empty_list_has_no_cursors(self, surveys):
        survey_id, _ = _seed_survey(surveys)

        result = surveys.rpc.list_survey_answers(survey_id, {})['result']

        assert result['head_cursor'] is None
        assert result['next_cursor'] is None

    def test_a_cursor_does_not_move_when_answers_arrive(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 6)
        first = surveys.rpc.list_survey_answers(survey_id, {'limit': 3})['result']
        # three newer answers arrive after the first page was read
        with surveys.session() as session:
            for user_id in (50, 51, 52):
                session.add(surveys.models.SurveyAnswer(
                    question_id=question_id, survey_id=survey_id, user_id=user_id,
                    answer={'value': 1}, created_at=OLD + timedelta(days=1), updated_at=OLD))

        second = surveys.rpc.list_survey_answers(
            survey_id, {'limit': 3, 'cursor': first['next_cursor']})['result']

        assert {r['id'] for r in first['rows']}.isdisjoint({r['id'] for r in second['rows']})
        assert all(r['user_id'] <= 6 for r in second['rows'])
        assert second['next_cursor'] is None

    def test_newer_returns_what_arrived_after_the_cursor_oldest_first(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 3)
        head = surveys.rpc.list_survey_answers(survey_id, {'limit': 3})['result']['head_cursor']
        with surveys.session() as session:
            for day, user_id in ((1, 50), (2, 51)):
                session.add(surveys.models.SurveyAnswer(
                    question_id=question_id, survey_id=survey_id, user_id=user_id,
                    answer={'value': 1}, created_at=OLD + timedelta(days=day), updated_at=OLD))

        result = surveys.rpc.list_survey_answers(
            survey_id, {'cursor': head, 'direction': 'newer'})['result']

        assert [r['user_id'] for r in result['rows']] == [50, 51]

    def test_a_row_submitted_again_after_the_first_page_is_found_by_the_newer_pass(self, surveys):
        """The case an offset cannot cover: an unloaded old row jumps to the top while the report loads."""
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 4)
        first = surveys.rpc.list_survey_answers(survey_id, {'limit': 2})['result']
        oldest_user = 1
        surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': question_id, 'answer': 10}]}, oldest_user)

        older = surveys.rpc.list_survey_answers(
            survey_id, {'limit': 2, 'cursor': first['next_cursor']})['result']
        newer = surveys.rpc.list_survey_answers(
            survey_id, {'limit': 10, 'cursor': first['head_cursor'], 'direction': 'newer'})['result']

        loaded = {r['user_id'] for r in first['rows']} | {r['user_id'] for r in older['rows']} | {
            r['user_id'] for r in newer['rows']}
        assert loaded == {1, 2, 3, 4}

    def test_head_cursor_is_the_newest_row_of_the_page_in_both_directions(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 3)
        head = surveys.rpc.list_survey_answers(survey_id, {'limit': 3})['result']['head_cursor']
        with surveys.session() as session:
            for day, user_id in ((1, 50), (2, 51), (3, 52)):
                session.add(surveys.models.SurveyAnswer(
                    question_id=question_id, survey_id=survey_id, user_id=user_id,
                    answer={'value': 1}, created_at=OLD + timedelta(days=day), updated_at=OLD))

        newer = surveys.rpc.list_survey_answers(
            survey_id, {'limit': 2, 'cursor': head, 'direction': 'newer'})['result']
        newest_of_all = surveys.rpc.list_survey_answers(survey_id, {'limit': 1})['result']

        assert [r['user_id'] for r in newer['rows']] == [50, 51]
        # the page ends at user 51, so its newest row is 51, not the oldest row of the page (50)
        assert newer['head_cursor'] == newer['next_cursor']
        assert newer['head_cursor'] != newest_of_all['head_cursor']

    def test_an_offset_together_with_a_cursor_is_refused(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 4)
        cursor = surveys.rpc.list_survey_answers(survey_id, {'limit': 2})['result']['next_cursor']

        result = surveys.rpc.list_survey_answers(survey_id, {'limit': 2, 'cursor': cursor, 'offset': 1})

        assert result == {'ok': False, 'status': 400, 'error': 'offset cannot be combined with cursor'}

    def test_a_limit_of_zero_returns_the_total_and_no_rows(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 3)

        result = surveys.rpc.list_survey_answers(survey_id, {'limit': 0})['result']

        assert result['total'] == 3
        assert result['rows'] == []
        assert result['next_cursor'] is None

    def test_an_offset_without_a_cursor_still_works(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 4)

        result = surveys.rpc.list_survey_answers(survey_id, {'limit': 2, 'offset': 2})['result']

        assert len(result['rows']) == 2

    @pytest.mark.parametrize('cursor', ['garbage', '2020-01-01T00:00:00|x', '2020-01-01T00:00:00+02:00|1', ''])
    def test_a_broken_cursor_is_refused_or_ignored(self, surveys, cursor):
        survey_id, (question_id,) = _seed_survey(surveys)
        self._seed_answers(surveys, survey_id, question_id, 2)

        result = surveys.rpc.list_survey_answers(survey_id, {'cursor': cursor})

        if cursor:
            assert result == {'ok': False, 'status': 400, 'error': 'Invalid cursor'}
        else:
            assert result['ok'] is True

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


class TestDateFilterWithTheBoundTheReportSends:
    """admin_ui sends `toISOString()`: an aware UTC bound with a trailing Z, against a naive column.

    The column is written by the database clock (`func.now()`). Run these with SOCIAL_TEST_PG_DSN on a database
    whose time zone is not UTC to see the skew the review asked about: a bound that is read in another zone than
    the one the rows were written in puts a row hours outside a window that contains it.
    """

    @staticmethod
    def _bound(delta):
        from datetime import timezone
        return (datetime.now(timezone.utc) + delta).strftime('%Y-%m-%dT%H:%M:%S.000Z')

    def _submit_now(self, surveys):
        survey_id, (question_id,) = _seed_survey(surveys)
        surveys.rpc.submit_survey_response(
            survey_id, {'answers': [{'question_id': question_id, 'answer': 8}]}, USER)
        return survey_id

    def test_an_answer_given_now_is_inside_a_window_around_now(self, surveys):
        survey_id = self._submit_now(surveys)
        window = {'date_from': self._bound(timedelta(minutes=-5)), 'date_to': self._bound(timedelta(minutes=5))}

        assert surveys.rpc.list_survey_answers(survey_id, window)['result']['total'] == 1

    def test_an_answer_given_now_is_outside_a_window_that_ended_yesterday(self, surveys):
        survey_id = self._submit_now(surveys)
        window = {'date_from': self._bound(timedelta(days=-2)), 'date_to': self._bound(timedelta(days=-1))}

        assert surveys.rpc.list_survey_answers(survey_id, window)['result']['total'] == 0

    def test_an_answer_given_now_is_outside_a_window_that_starts_tomorrow(self, surveys):
        survey_id = self._submit_now(surveys)
        window = {'date_from': self._bound(timedelta(days=1)), 'date_to': self._bound(timedelta(days=2))}

        assert surveys.rpc.list_survey_answers(survey_id, window)['result']['total'] == 0


class TestAnswerListStatusCodes:
    """The HTTP status of the report endpoint: the caller's mistakes are 400, anything else is a server error."""

    @staticmethod
    def _call(monkeypatch, surveys, result):
        import importlib.util
        import pathlib
        import sys
        import types

        tools = sys.modules['tools']
        monkeypatch.setattr(tools, 'api_tools', types.SimpleNamespace(
            APIModeHandler=object, APIBase=object, with_modes=lambda urls: urls), raising=False)
        monkeypatch.setitem(sys.modules, 'flask', types.SimpleNamespace(
            request=types.SimpleNamespace(args={}), has_request_context=lambda: False))
        path = pathlib.Path(__file__).resolve().parents[2] / 'api' / 'v2' / 'survey_answers.py'
        spec = importlib.util.spec_from_file_location('survey_answers_api_under_test', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        handler = module.AdminAPI()
        handler.module = types.SimpleNamespace(list_survey_answers=lambda survey_id, args: result)
        return handler.get(1)

    def test_a_good_list_is_200(self, surveys, monkeypatch):
        assert self._call(monkeypatch, surveys, {'ok': True, 'result': {}})[1] == 200

    def test_a_failure_that_names_a_status_keeps_it(self, surveys, monkeypatch):
        failure = {'ok': False, 'status': 400, 'error': 'Invalid cursor'}

        assert self._call(monkeypatch, surveys, failure) == (failure, 400)

    def test_a_failure_without_a_status_is_a_server_error(self, surveys, monkeypatch):
        assert self._call(monkeypatch, surveys, {'ok': False, 'error': 'database is gone'})[1] == 500


class TestSavingWithoutChangesKeepsTheSurveyHidden:
    """A save that changes nothing must not show the survey again to people who answered it."""

    @pytest.fixture(autouse=True)
    def _admin_user(self, monkeypatch):
        # The `tools` stub is shared by every suite in the process, so the change is undone after each test
        import sys
        monkeypatch.setattr(sys.modules['tools'].auth, 'current_user', lambda: {'id': 1}, raising=False)

    def _save(self, surveys, survey_id, **fields):
        return surveys.rpc.update_survey.__func__(surveys.rpc, survey_id, fields)

    def _updated_at(self, surveys, survey_id):
        with surveys.session() as session:
            return session.query(surveys.models.Survey).get(survey_id).updated_at

    def _stamp(self, surveys, survey_id, description):
        with surveys.session() as session:
            session.query(surveys.models.Survey).filter_by(id=survey_id).update(
                {'updated_at': OLD, 'description': description})

    def test_the_same_values_do_not_move_updated_at(self, surveys):
        survey_id, _ = _seed_survey(surveys)
        self._stamp(surveys, survey_id, 'note')

        self._save(surveys, survey_id, name='NPS', description='note', enabled=True, dismissible=True)

        assert self._updated_at(surveys, survey_id) == OLD

    def test_a_null_description_over_an_empty_one_does_not_move_updated_at(self, surveys):
        """The form sends null for an empty description; an old empty string in the database stays as it is."""
        survey_id, _ = _seed_survey(surveys)
        self._stamp(surveys, survey_id, '')

        self._save(surveys, survey_id, name='NPS', description=None, enabled=True, dismissible=True)

        assert self._updated_at(surveys, survey_id) == OLD

    def test_a_real_change_moves_updated_at(self, surveys):
        survey_id, _ = _seed_survey(surveys)
        self._stamp(surveys, survey_id, 'note')

        self._save(surveys, survey_id, description='changed')

        assert self._updated_at(surveys, survey_id) > OLD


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
                survey_id=survey.id, title=LEGACY_TITLE, question_type='slider',
                options={'min': 0, 'max': 10}, position=0, created_at=OLD, updated_at=OLD))
            return survey.id

    def test_an_untouched_old_seed_is_upgraded(self, surveys):
        survey_id = self._seed_legacy(surveys)

        surveys.seed_module()

        questions = self._questions(surveys, survey_id)
        assert len(questions) == 4
        assert self._survey_names(surveys) == ['NPS Elitea']
        assert questions[0]['title'] != LEGACY_TITLE

    def test_an_old_seed_stamped_by_the_database_in_one_transaction_is_upgraded(self, surveys):
        """Like the old start-up code: no explicit times, survey and question written in one transaction."""
        with surveys.session() as session:
            survey = surveys.models.Survey(name='NPS Elitea', description='old', enabled=False, dismissible=True)
            session.add(survey)
            session.flush()
            session.add(surveys.models.SurveyQuestion(
                survey_id=survey.id, title=LEGACY_TITLE, question_type='slider',
                options={'min': 0, 'max': 10, 'min_label': 'Not likely', 'max_label': 'Very likely',
                         'style': 'buttons'}, position=0))
            survey_id = survey.id

        surveys.seed_module()

        assert len(self._questions(surveys, survey_id)) == 4

    def test_an_enabled_old_seed_is_left_alone(self, surveys):
        survey_id = self._seed_legacy(surveys, enabled=True)

        surveys.seed_module()

        questions = self._questions(surveys, survey_id)
        assert [q['title'] for q in questions] == [LEGACY_TITLE]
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

    def _marked(self, surveys, survey_id):
        return [q['options'].get('default_survey') for q in self._questions(surveys, survey_id)]

    def test_a_kept_old_seed_gets_the_marker_and_nothing_else_changes(self, surveys):
        survey_id = self._seed_legacy(surveys, enabled=True)

        surveys.seed_module()

        questions = self._questions(surveys, survey_id)
        assert [q['title'] for q in questions] == [LEGACY_TITLE]
        assert questions[0]['options'] == {'min': 0, 'max': 10, 'default_survey': 'nps'}
        assert self._only_survey(surveys)['enabled'] is True

    def test_a_kept_old_seed_with_an_edited_title_is_not_marked(self, surveys):
        survey_id = self._seed_legacy(surveys, enabled=True)
        with surveys.session() as session:
            session.query(surveys.models.SurveyQuestion).filter_by(survey_id=survey_id).update(
                {'title': 'Reworded'})

        surveys.seed_module()

        assert self._marked(surveys, survey_id) == [None]

    def test_a_kept_old_seed_that_was_renamed_is_found_again_and_not_seeded_twice(self, surveys):
        survey_id = self._seed_legacy(surveys, enabled=True)
        surveys.seed_module()
        with surveys.session() as session:
            session.query(surveys.models.Survey).filter_by(id=survey_id).update({'name': 'NPS 2027'})

        surveys.seed_module()

        assert self._survey_names(surveys) == ['NPS 2027']

    def test_a_survey_of_the_admin_with_the_default_name_is_not_marked(self, surveys):
        survey_id = self._seed_legacy(surveys, enabled=True)
        with surveys.session() as session:
            session.query(surveys.models.SurveyQuestion).filter_by(survey_id=survey_id).update(
                {'title': 'Own question'})

        surveys.seed_module()

        assert self._marked(surveys, survey_id) == [None]

    def test_a_trimmed_new_default_is_not_taken_for_the_old_seed(self, surveys):
        surveys.seed_module()
        survey_id = self._only_survey(surveys)['id']
        with surveys.session() as session:
            session.query(surveys.models.SurveyQuestion).filter(
                surveys.models.SurveyQuestion.survey_id == survey_id,
                surveys.models.SurveyQuestion.position != 0,
            ).delete()
            session.query(surveys.models.Survey).filter_by(id=survey_id).update(
                {'created_at': OLD, 'updated_at': OLD})
            session.query(surveys.models.SurveyQuestion).filter_by(survey_id=survey_id).update(
                {'created_at': OLD, 'updated_at': OLD})
        before = self._questions(surveys, survey_id)

        surveys.seed_module()

        after = self._questions(surveys, survey_id)
        assert [q['id'] for q in after] == [q['id'] for q in before] == [before[0]['id']]

    def test_a_question_that_replaced_the_old_one_is_not_taken_for_the_old_seed(self, surveys):
        survey_id = self._seed_legacy(surveys)
        with surveys.session() as session:
            session.query(surveys.models.SurveyQuestion).filter_by(survey_id=survey_id).delete()
            session.add(surveys.models.SurveyQuestion(
                survey_id=survey_id, title='New question', question_type='slider',
                options={'min': 0, 'max': 10}, position=0))
            session.query(surveys.models.SurveyQuestion).filter_by(survey_id=survey_id).update(
                {'created_at': OLD + timedelta(days=1), 'updated_at': OLD + timedelta(days=1)})

        surveys.seed_module()

        assert [q['title'] for q in self._questions(surveys, survey_id)] == ['New question']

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

    @staticmethod
    def _proxy_sessions(monkeypatch, dialect_name, recorded):
        """Wraps every session of the seed: reports `dialect_name` and records (and skips) lock statements."""
        import sys
        from contextlib import contextmanager
        from types import SimpleNamespace

        tools = sys.modules['tools']
        original = tools.db.with_project_schema_session

        class SessionProxy:
            def __init__(self, session):
                self._session = session

            def __getattr__(self, name):
                return getattr(self._session, name)

            def get_bind(self):
                return SimpleNamespace(dialect=SimpleNamespace(name=dialect_name))

            def execute(self, statement, params=None, *args, **kwargs):
                if 'pg_advisory' in str(statement):
                    recorded.append((str(statement), params))
                    return None
                return self._session.execute(statement, params, *args, **kwargs)

        @contextmanager
        def wrapped(_project_id=None):
            with original(_project_id) as session:
                yield SessionProxy(session)

        monkeypatch.setattr(tools.db, 'with_project_schema_session', wrapped)

    def test_postgres_takes_the_seed_lock_before_looking_for_the_survey(self, surveys, monkeypatch):
        """Two processes starting together must not both see "no survey" and each add one."""
        locks = []
        self._proxy_sessions(monkeypatch, 'postgresql', locks)

        surveys.seed_module()

        assert locks == [('SELECT pg_advisory_xact_lock(:key)', {'key': 81220001})]
        assert self._survey_names(surveys) == ['NPS Elitea']

    def test_sqlite_skips_the_seed_lock(self, surveys, monkeypatch):
        locks = []
        self._proxy_sessions(monkeypatch, 'sqlite', locks)

        surveys.seed_module()

        assert locks == []
        assert self._survey_names(surveys) == ['NPS Elitea']

    def test_a_failure_is_logged_and_never_raised(self, surveys, monkeypatch):
        import sys
        tools = sys.modules['tools']

        def broken(_project_id=None):
            raise RuntimeError('db down')

        monkeypatch.setattr(tools.db, 'with_project_schema_session', broken)

        surveys.seed_module()
