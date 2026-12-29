#!/usr/bin/python3
# coding=utf-8

#   Copyright 2026 EPAM Systems
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.

""" Module """
from pathlib import Path

from pylon.core.tools import log  # pylint: disable=E0611,E0401
from pylon.core.tools import module


class Module(module.ModuleModel):
    """ Task module """

    def __init__(self, context, descriptor):
        self.context = context
        self.descriptor = descriptor
        #
        if "avatar_path" in self.descriptor.config:
            self.avatar_path = Path(self.descriptor.config["avatar_path"])
        else:
            self.avatar_path = Path(__file__).parent.joinpath("data", "avatar")
        #
        self._register_openapi()

    def _register_openapi(self):
        """Register API endpoints with OpenAPI registry."""
        try:
            from tools import openapi_registry  # pylint: disable=E0401,C0415
            from .api import v2 as api_v2
            openapi_registry.register_plugin(
                plugin_name="social",
                version=self.descriptor.metadata.get("version", "1.0.0"),
                description="Social features — likes, pins, feedbacks, author profiles.",
                tags=[
                    {
                        "name": "social",
                        "description": "Social features — likes, pins, feedbacks, author profiles, and folders.",
                    },
                ],
                api_module=api_v2,
            )
        except Exception as e:  # pylint: disable=W0703
            log.warning("Failed to register OpenAPI for social plugin: %s", e)

    def init(self):
        """ Init module """
        log.info('Initializing Social Plugin')
        self.avatar_path.mkdir(parents=True, exist_ok=True)
        self.init_db()
        self._register_permissions()
        self.descriptor.init_all()
        self._seed_default_survey()

    def init_db(self):
        from sqlalchemy import inspect  # pylint: disable=C0415
        from tools import db, config as c  # pylint: disable=E0401,C0415
        # Legacy banner config is migrated only when the table is created, so deleting every
        # banner later doesn't bring the old one back on restart (#6971)
        self._banners_table_created = not inspect(db.engine).has_table(
            "social_banners", schema=c.POSTGRES_SCHEMA)
        from .models.likes import Like
        from .models.users import User
        from .models.feedbacks import Feedback
        from .models.surveys import Survey, SurveyQuestion, SurveyAnswer
        from .models.banners import Banner
        # Registers the per-project module-toggle table (#6285); provisioned into every project
        # schema by the shared plugin's ready() via get_tenant_specific_metadata().
        from .models.module_settings import UserProjectModuleSettings
        # Folder tables + per-user folder exceptions (#6524); tenant-scoped, provisioned
        # into every project schema by the shared plugin's ready().
        from .models.folders import EntityFolder
        from .models.folder_items import FolderItem
        from .models.folder_access import FolderAccessOverride
        db.get_shared_metadata().create_all(bind=db.engine)

    def _register_permissions(self):
        from tools import auth, config as c  # pylint: disable=E0401,C0415
        # Admin: manage survey configuration
        auth.register_permissions({
            "permissions": ["models.admin.surveys.manage"],
            "recommended_roles": {
                c.ADMINISTRATION_MODE: {"admin": True, "editor": False, "viewer": False},
            }})
        # Admin: view survey response reports (Reports menu)
        auth.register_permissions({
            "permissions": ["models.admin.surveys.reports.view"],
            "recommended_roles": {
                c.ADMINISTRATION_MODE: {"admin": True, "editor": False, "viewer": False},
            }})
        # Admin: manage platform banners (#6971)
        auth.register_permissions({
            "permissions": ["models.admin.banners.manage"],
            "recommended_roles": {
                c.ADMINISTRATION_MODE: {"admin": True, "editor": False, "viewer": False},
            }})
        # Folder permissions
        auth.register_permissions({
            "permissions": ["social.folders.list"],
            "recommended_roles": {
                c.ADMINISTRATION_MODE: {"admin": True, "editor": True, "viewer": False},
                c.DEFAULT_MODE: {"admin": True, "editor": True, "viewer": True},
            }})
        auth.register_permissions({
            "permissions": ["social.folders.create"],
            "recommended_roles": {
                c.ADMINISTRATION_MODE: {"admin": True, "editor": True, "viewer": False},
                c.DEFAULT_MODE: {"admin": True, "editor": True, "viewer": False},
            }})
        auth.register_permissions({
            "permissions": ["social.folders.update"],
            "recommended_roles": {
                c.ADMINISTRATION_MODE: {"admin": True, "editor": True, "viewer": False},
                c.DEFAULT_MODE: {"admin": True, "editor": True, "viewer": False},
            }})
        auth.register_permissions({
            "permissions": ["social.folders.delete"],
            "recommended_roles": {
                c.ADMINISTRATION_MODE: {"admin": True, "editor": True, "viewer": False},
                c.DEFAULT_MODE: {"admin": True, "editor": True, "viewer": False},
            }})
        # Managing folder-level exceptions is an admin-only capability (#6524)
        auth.register_permissions({
            "permissions": ["social.folders.permissions.manage"],
            "recommended_roles": {
                c.ADMINISTRATION_MODE: {"admin": True, "editor": False, "viewer": False},
                c.DEFAULT_MODE: {"admin": True, "editor": False, "viewer": False},
            }})
        # NOTE: end-user survey endpoints (active / response / shown / dismiss) are login-only
        # (authenticated via the forward-auth proxy, keyed by user_id) and are not project-scoped,
        # so they use @api_tools.endpoint_metrics without check_api — no extra permission needed.

    def _seed_default_survey(self):
        """Make sure the default 'NPS Elitea' survey exists, complete and disabled (#8122).

        Runs on every start. It never enables a survey and never overwrites changes an admin made:
        an existing survey is only upgraded when it is still the untouched old seed (AC-26 to AC-28).
        """
        from sqlalchemy import func, text  # pylint: disable=C0415
        from tools import db  # pylint: disable=E0401,C0415
        from .models.surveys import Survey, SurveyQuestion, SurveyAnswer  # pylint: disable=C0415
        from .utils.default_survey import (  # pylint: disable=C0415
            DEFAULT_SURVEY_MARKER, DEFAULT_SURVEY_NAME, DEFAULT_SURVEY_SEED_LOCK_KEY,
            build_default_survey, has_legacy_score_question, is_default_survey_marker,
            should_replace_legacy_default,
        )

        def add_questions(session, survey_id, definition):
            for question in definition["questions"]:
                session.add(SurveyQuestion(
                    survey_id=survey_id,
                    title=question["title"],
                    question_type=question["question_type"],
                    options=question["options"],
                    position=question["position"],
                ))

        try:
            with db.with_project_schema_session(None) as session:
                # Every pylon process runs this on start. The lock lasts until this transaction ends, so a
                # second process waits, then finds the survey the first one created instead of adding another
                if session.get_bind().dialect.name == "postgresql":
                    session.execute(
                        text("SELECT pg_advisory_xact_lock(:key)"), {"key": DEFAULT_SURVEY_SEED_LOCK_KEY})

                definition = build_default_survey()

                # A renamed default survey is found by the marker on its questions (AC-27b)
                survey = session.query(Survey).filter(Survey.name == DEFAULT_SURVEY_NAME).first()
                if survey is None:
                    marked = session.query(SurveyQuestion).filter(
                        SurveyQuestion.options["default_survey"].astext == DEFAULT_SURVEY_MARKER,
                    ).first()
                    if marked is not None:
                        survey = session.query(Survey).get(marked.survey_id)

                if survey is None:
                    survey = Survey(
                        name=definition["name"],
                        description=definition["description"],
                        enabled=False,
                        dismissible=definition["dismissible"],
                    )
                    session.add(survey)
                    session.flush()
                    add_questions(session, survey.id, definition)
                    session.commit()
                    log.info("Seeded default 'NPS Elitea' survey")
                    return

                questions = session.query(SurveyQuestion).filter(
                    SurveyQuestion.survey_id == survey.id).all()
                answer_count = session.query(func.count(SurveyAnswer.id)).filter(
                    SurveyAnswer.survey_id == survey.id).scalar() or 0
                question_facts = [
                    {"title": q.title, "question_type": q.question_type, "options": q.options,
                     "created_at": q.created_at, "updated_at": q.updated_at}
                    for q in questions
                ]
                if not should_replace_legacy_default(
                    survey_enabled=survey.enabled,
                    survey_created_at=survey.created_at,
                    survey_updated_at=survey.updated_at,
                    answer_count=answer_count,
                    questions=question_facts,
                ):
                    # A kept survey that is still the old seed's survey gets the marker, so it is found after
                    # a rename (AC-27b) and gets Restore default (AC-27). Nothing else of it is changed
                    if (has_legacy_score_question(question_facts)
                            and not any(is_default_survey_marker(q.options) for q in questions)):
                        first = min(questions, key=lambda q: (q.position or 0, q.id))
                        first.options = {**(first.options or {}), "default_survey": DEFAULT_SURVEY_MARKER}
                        session.commit()
                        log.info("Marked the kept default 'NPS Elitea' survey")
                    return

                survey.description = definition["description"]
                survey.dismissible = definition["dismissible"]
                for question in questions:
                    session.delete(question)
                session.flush()
                add_questions(session, survey.id, definition)
                session.commit()
                log.info("Upgraded untouched default 'NPS Elitea' survey to the full NPS survey")
        except Exception:  # pylint: disable=W0703
            # Starting must not fail because of the seed, but the traceback must stay in the log
            log.exception("Failed to seed default NPS survey")

    def _seed_banner_from_legacy_config(self):
        """Move the single config-based banner (elitea_core extra_ui_config) into social_banners once (#6971)."""
        from tools import db, this  # pylint: disable=E0401,C0415
        from .models.banners import Banner  # pylint: disable=C0415
        if not getattr(self, "_banners_table_created", False):
            return
        try:
            elitea_core_config = this.for_module("elitea_core").descriptor.config
            legacy = (elitea_core_config.get("extra_ui_config") or {}).get("vite_maintenance_banner")
            if not isinstance(legacy, dict) or not (legacy.get("message") or "").strip():
                return
            with db.with_project_schema_session(None) as session:
                if session.query(Banner).first():
                    return
                style = legacy.get("style") if legacy.get("style") in ("info", "warning") else "info"
                icon = legacy.get("icon") if legacy.get("icon") in ("info", "warning") else "info"
                session.add(Banner(
                    name="Banner",
                    message=legacy["message"],
                    enabled=bool(legacy.get("enabled", False)),
                    dismissible=bool(legacy.get("dismissible", True)),
                    persist_dismissal=True,
                    placement="top",
                    style=style,
                    icon=icon,
                    sort_order=0,
                ))
                session.commit()
                log.info("Seeded platform banner from legacy elitea_core config")
        except Exception as e:  # pylint: disable=W0703
            log.warning("Failed to seed banner from legacy config: %s", e)

    def ready(self):
        """ Ready callback """
        self._register_admin_tasks()
        self._seed_banner_from_legacy_config()

    def _register_admin_tasks(self):
        """Expose folder index reconciliation as an on-demand admin task (#6524)."""
        from tools import this  # pylint: disable=E0401,C0415
        from .utils.folder_migrations import migrate_folder_indexes  # pylint: disable=C0415
        #
        try:
            this.for_module("admin").module.register_admin_task(
                "migrate_folder_indexes", migrate_folder_indexes, group="R-2.0.6"
            )
        except Exception as e:  # pylint: disable=W0703
            log.warning("Failed to register social admin tasks: %s", e)

    def deinit(self):  # pylint: disable=R0201
        """ De-init module """
        log.info('De-initializing')
