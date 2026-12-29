"""Survey test environment: the real survey RPCs and default-survey seeding on SQLite (#8122).

It reuses the process-wide environment of the folder suites (one `tools` stub, one declarative Base) and
adds only what the survey code needs on top of it.
"""
import contextlib
import sys
import types

from stubs.folder_env import TENANT_SCHEMA, get_env

PROJECT_ID = 1

_SURVEY_ENV = None


class SurveyEnv:
    def __init__(self, env, models, rpc, module_cls):
        self.env = env
        self.models = models
        self.rpc = rpc
        self.module_cls = module_cls
        self.emails = {}

    def session(self):
        return self.env.session(PROJECT_ID)

    def seed_module(self):
        """Runs the real `Module._seed_default_survey` on an object that has nothing else of the module."""
        self.module_cls._seed_default_survey(types.SimpleNamespace())

    def truncate(self):
        with self.session() as session:
            session.query(self.models.SurveyAnswer).delete()
            session.query(self.models.SurveyQuestion).delete()
            session.query(self.models.Survey).delete()
        self.emails.clear()


def get_survey_env():
    global _SURVEY_ENV  # pylint: disable=W0603
    if _SURVEY_ENV is not None:
        return _SURVEY_ENV

    env = get_env()
    tools_pkg = sys.modules['tools']
    survey_env = SurveyEnv(env, None, None, None)

    @contextlib.contextmanager
    def with_project_schema_session(_project_id=None):
        with env.session(PROJECT_ID) as session:
            yield session

    tools_pkg.db.with_project_schema_session = with_project_schema_session
    tools_pkg.config.POSTGRES_SCHEMA = TENANT_SCHEMA
    tools_pkg.auth.get_user = lambda user_id=None, **_kw: (
        {'email': survey_env.emails[user_id]} if user_id in survey_env.emails else None
    )
    # The module file only needs a base class to be imported
    sys.modules['pylon.core.tools'].module = types.SimpleNamespace(ModuleModel=object)

    from social.models.surveys import Survey, SurveyQuestion, SurveyAnswer  # noqa: E402  pylint: disable=C0415
    from social.rpc import surveys as surveys_rpc  # noqa: E402  pylint: disable=C0415
    from social import module as social_module  # noqa: E402  pylint: disable=C0415

    with env.engine.begin() as conn:
        for model in (Survey, SurveyQuestion, SurveyAnswer):
            model.__table__.create(
                conn.execution_options(schema_translate_map={TENANT_SCHEMA: f'p_{PROJECT_ID}'}),
                checkfirst=True,
            )

    survey_env.models = types.SimpleNamespace(
        Survey=Survey, SurveyQuestion=SurveyQuestion, SurveyAnswer=SurveyAnswer,
    )
    survey_env.rpc = surveys_rpc.RPC()
    survey_env.module_cls = social_module.Module
    _SURVEY_ENV = survey_env
    return survey_env
