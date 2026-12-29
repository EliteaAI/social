from datetime import datetime

from pydantic.v1 import ValidationError
from sqlalchemy import and_, asc, desc, func, or_

from tools import auth, db
from pylon.core.tools import web, log

from ..models.surveys import Survey, SurveyQuestion, SurveyAnswer
from ..models.pd.surveys import SurveyModel, SurveyUpdateModel


def _serialize_survey(survey: Survey, questions: list) -> dict:
    data = survey.to_json()
    data['questions'] = [q.to_json() for q in sorted(questions, key=lambda q: q.position)]
    return data


def _resolve_user_email(user_id: int) -> str:
    try:
        user = auth.get_user(user_id=user_id)
        return user.get('email') if user else None
    except Exception:  # pylint: disable=W0703
        return None


def _row_cursor(row) -> str:
    """Position of an answer row in the report order. Full precision, so rows of one second still tell apart."""
    return f"{row.created_at.isoformat()}|{row.id}"


def _parse_cursor(cursor):
    try:
        stamp, row_id = str(cursor).rsplit("|", 1)
        moment = datetime.fromisoformat(stamp)
        if moment.tzinfo is not None:
            return None
        return moment, int(row_id)
    except (TypeError, ValueError):
        return None


def _upsert_answer_row(session, survey, question, user_id, user_email=None):
    row = session.query(SurveyAnswer).filter(
        SurveyAnswer.question_id == question.id,
        SurveyAnswer.user_id == user_id,
    ).first()
    if not row:
        if user_email is None:
            user_email = _resolve_user_email(user_id)
        row = SurveyAnswer(
            question_id=question.id,
            survey_id=survey.id,
            survey_name=survey.name,
            question_title=question.title,
            user_id=user_id,
            user_email=user_email,
        )
        session.add(row)
    else:
        row.survey_name = survey.name
        row.question_title = question.title
        if not row.user_email:
            row.user_email = user_email or _resolve_user_email(user_id)
        # A repeated identical answer or dismissal changes no column, so `onupdate` never fires and a
        # restarted survey would come back on every page load. A SQL expression always forces the UPDATE (#8122)
        row.updated_at = func.now()
    return row


class RPC:
    @web.rpc("social_list_surveys", "list_surveys")
    def list_surveys(self, only_enabled: bool = False) -> dict:
        with db.with_project_schema_session(None) as session:
            query = session.query(Survey)
            if only_enabled:
                query = query.filter(Survey.enabled.is_(True))
            surveys = query.order_by(Survey.id).all()
            result = []
            for survey in surveys:
                questions = session.query(SurveyQuestion).filter(
                    SurveyQuestion.survey_id == survey.id).all()
                result.append(_serialize_survey(survey, questions))
            return {"ok": True, "result": result}

    @web.rpc("social_get_survey", "get_survey")
    def get_survey(self, survey_id: int) -> dict:
        with db.with_project_schema_session(None) as session:
            survey = session.query(Survey).get(survey_id)
            if not survey:
                return {"ok": False, "error": f"Survey with id '{survey_id}' not found"}
            questions = session.query(SurveyQuestion).filter(
                SurveyQuestion.survey_id == survey.id).all()
            return {"ok": True, "result": _serialize_survey(survey, questions)}

    @web.rpc("social_create_survey", "create_survey")
    def create_survey(self, data: dict) -> dict:
        try:
            payload = SurveyModel.parse_obj(data)
        except ValidationError as e:
            return {"ok": False, "error": str(e)}

        with db.with_project_schema_session(None) as session:
            survey = Survey(
                name=payload.name,
                description=payload.description,
                enabled=payload.enabled,
                dismissible=payload.dismissible,
            )
            session.add(survey)
            session.flush()
            for question in (payload.questions or []):
                session.add(SurveyQuestion(
                    survey_id=survey.id,
                    title=question.title,
                    question_type=question.question_type,
                    options=question.options,
                    position=question.position or 0,
                    created_by=auth.current_user().get("id"),
                ))
            session.commit()
            return self.get_survey(survey.id)

    @web.rpc("social_update_survey", "update_survey")
    def update_survey(self, survey_id: int, payload: dict) -> dict:
        try:
            data = SurveyUpdateModel.parse_obj(payload)
        except ValidationError as e:
            return {"ok": False, "error": str(e)}

        with db.with_project_schema_session(None) as session:
            survey = session.query(Survey).get(survey_id)
            if not survey:
                return {"ok": False, "error": f"Survey with id '{survey_id}' not found"}

            for field in ("name", "description", "enabled", "dismissible"):
                value = getattr(data, field)
                if value is not None:
                    setattr(survey, field, value)

            if data.questions is not None:
                current_user_id = auth.current_user().get("id")
                existing = {
                    q.id: q for q in session.query(SurveyQuestion).filter(
                        SurveyQuestion.survey_id == survey.id).all()
                }
                incoming_ids = {q.id for q in data.questions if q.id}
                # delete questions not present in the update payload
                for qid, qrow in existing.items():
                    if qid not in incoming_ids:
                        session.delete(qrow)
                for question in data.questions:
                    if question.id and question.id in existing:
                        qrow = existing[question.id]
                        qrow.title = question.title
                        qrow.question_type = question.question_type
                        qrow.options = question.options
                        qrow.position = question.position or 0
                    else:
                        session.add(SurveyQuestion(
                            survey_id=survey.id,
                            title=question.title,
                            question_type=question.question_type,
                            options=question.options,
                            position=question.position or 0,
                            created_by=current_user_id,
                        ))
            session.commit()
            return self.get_survey(survey.id)

    @web.rpc("social_delete_survey", "delete_survey")
    def delete_survey(self, survey_id: int) -> dict:
        with db.with_project_schema_session(None) as session:
            survey = session.query(Survey).get(survey_id)
            if not survey:
                return {"ok": False, "error": f"Survey with id '{survey_id}' not found"}
            session.delete(survey)
            session.commit()
            return {"ok": True, "result": "Successfully deleted"}

    @web.rpc("social_get_active_survey_for_user", "get_active_survey_for_user")
    def get_active_survey_for_user(self, user_id: int) -> dict:
        with db.with_project_schema_session(None) as session:
            surveys = session.query(Survey).filter(
                Survey.enabled.is_(True)).order_by(Survey.id).all()
            for survey in surveys:
                questions = session.query(SurveyQuestion).filter(
                    SurveyQuestion.survey_id == survey.id).all()
                if not questions:
                    continue
                question_ids = [q.id for q in questions]
                answers = session.query(SurveyAnswer).filter(
                    SurveyAnswer.survey_id == survey.id,
                    SurveyAnswer.user_id == user_id,
                    SurveyAnswer.question_id.in_(question_ids),
                ).all()
                # AC9: a state row older than the survey's updated_at is stale -> eligible again
                fresh = [a for a in answers if a.updated_at and a.updated_at >= survey.updated_at]
                if any(a.answer is not None for a in fresh):
                    continue  # already answered current version
                if any(a.dismissed for a in fresh):
                    continue  # dismissed current version
                return {"ok": True, "result": _serialize_survey(survey, questions)}
            return {"ok": True, "result": None}

    @web.rpc("social_list_current_surveys_for_user", "list_current_surveys_for_user")
    def list_current_surveys_for_user(self, user_id: int, args: dict = None) -> dict:
        args = args or {}
        name = args.get("name")
        limit = args.get("limit", 10)
        offset = args.get("offset", 0)

        with db.with_project_schema_session(None) as session:
            query = session.query(Survey).filter(Survey.enabled.is_(True))
            if name:
                query = query.filter(Survey.name.ilike(f"%{name}%"))
            surveys = query.order_by(desc(Survey.created_at)).all()
            eligible = []
            for survey in surveys:
                questions = session.query(SurveyQuestion).filter(
                    SurveyQuestion.survey_id == survey.id).all()
                if not questions:
                    continue
                question_ids = [q.id for q in questions]
                answers = session.query(SurveyAnswer).filter(
                    SurveyAnswer.survey_id == survey.id,
                    SurveyAnswer.user_id == user_id,
                    SurveyAnswer.question_id.in_(question_ids),
                ).all()
                fresh = [a for a in answers if a.updated_at and a.updated_at >= survey.updated_at]
                if any(a.answer is not None for a in fresh):
                    continue  # AC9: already answered current version
                if any(a.dismissed for a in fresh):
                    continue  # AC9: dismissed current version
                if any(a.shown for a in fresh):
                    continue  # already shown to the user
                eligible.append((survey, questions))
            total = len(eligible)
            page = eligible[offset:offset + limit] if limit else eligible[offset:]
            rows = [_serialize_survey(survey, questions) for survey, questions in page]
            return {"ok": True, "result": {"total": total, "rows": rows}}

    @web.rpc("social_mark_survey_shown", "mark_survey_shown")
    def mark_survey_shown(self, survey_id: int, user_id: int) -> dict:
        with db.with_project_schema_session(None) as session:
            survey = session.query(Survey).get(survey_id)
            if not survey:
                return {"ok": False, "error": f"Survey with id '{survey_id}' not found"}
            questions = session.query(SurveyQuestion).filter(
                SurveyQuestion.survey_id == survey_id).all()
            user_email = _resolve_user_email(user_id)
            for question in questions:
                row = _upsert_answer_row(session, survey, question, user_id, user_email)
                row.shown = True
            session.commit()
            return {"ok": True, "result": "shown"}

    @web.rpc("social_dismiss_survey", "dismiss_survey")
    def dismiss_survey(self, survey_id: int, user_id: int) -> dict:
        with db.with_project_schema_session(None) as session:
            survey = session.query(Survey).get(survey_id)
            if not survey:
                return {"ok": False, "error": f"Survey with id '{survey_id}' not found"}
            questions = session.query(SurveyQuestion).filter(
                SurveyQuestion.survey_id == survey_id).all()
            user_email = _resolve_user_email(user_id)
            for question in questions:
                row = _upsert_answer_row(session, survey, question, user_id, user_email)
                row.dismissed = True
            session.commit()
            return {"ok": True, "result": "dismissed"}

    @web.rpc("social_submit_survey_response", "submit_survey_response")
    def submit_survey_response(self, survey_id: int, data: dict, user_id: int = None) -> dict:
        if not user_id:
            user_id = auth.current_user().get("id")
        answers = data.get("answers") or []
        if not answers:
            return {"ok": False, "error": "No answers provided"}

        with db.with_project_schema_session(None) as session:
            survey = session.query(Survey).get(survey_id)
            if not survey:
                return {"ok": False, "error": f"Survey with id '{survey_id}' not found"}
            questions = {
                q.id: q for q in session.query(SurveyQuestion).filter(
                    SurveyQuestion.survey_id == survey_id).all()
            }
            user_email = _resolve_user_email(user_id)
            for item in answers:
                question = questions.get(item.get("question_id"))
                if not question:
                    continue
                row = _upsert_answer_row(session, survey, question, user_id, user_email)
                row.answer = {"value": item.get("answer")}
                row.shown = True
                # The report filters on created_at: it must be the submit time, not the time of an
                # earlier dismissal in a previous round (#8122, AC-24b)
                row.created_at = func.now()
            session.commit()
            return {"ok": True, "result": "submitted"}

    @web.rpc("social_list_survey_answers", "list_survey_answers")
    def list_survey_answers(self, survey_id: int, args: dict) -> dict:
        """Answers for the report, newest first.

        `cursor` continues after the position a previous page ended at (`direction` "older", the default) or
        picks up what arrived after a position (`direction` "newer", oldest of those first). A cursor does not
        move when answers are added or re-submitted, so paging with it never repeats or skips a row (#8122).

        `head_cursor` is the position of the newest row of the page, whichever the direction. `next_cursor` is
        the position to continue from in the same direction, or None on the last page. `offset` cannot be
        combined with a cursor: a cursor already says where the page starts.
        """
        date_from = args.get("date_from")
        date_to = args.get("date_to")
        limit = args.get("limit", 100)
        offset = args.get("offset", 0)
        newer = args.get("direction") == "newer"

        with db.with_project_schema_session(None) as session:
            query = session.query(SurveyAnswer).filter(
                SurveyAnswer.survey_id == survey_id,
                SurveyAnswer.answer.isnot(None),
            )
            if date_from:
                try:
                    query = query.filter(SurveyAnswer.created_at >= datetime.fromisoformat(date_from))
                except ValueError:
                    pass
            if date_to:
                try:
                    query = query.filter(SurveyAnswer.created_at <= datetime.fromisoformat(date_to))
                except ValueError:
                    pass

            total = query.count()

            cursor = args.get("cursor")
            if cursor and offset:
                return {"ok": False, "status": 400, "error": "offset cannot be combined with cursor"}
            if cursor:
                parsed = _parse_cursor(cursor)
                if parsed is None:
                    return {"ok": False, "status": 400, "error": "Invalid cursor"}
                moment, row_id = parsed
                if newer:
                    query = query.filter(or_(
                        SurveyAnswer.created_at > moment,
                        and_(SurveyAnswer.created_at == moment, SurveyAnswer.id > row_id),
                    ))
                else:
                    query = query.filter(or_(
                        SurveyAnswer.created_at < moment,
                        and_(SurveyAnswer.created_at == moment, SurveyAnswer.id < row_id),
                    ))

            # Answers of one submit share created_at; id makes the order total
            order = (asc(SurveyAnswer.created_at), asc(SurveyAnswer.id)) if newer else (
                desc(SurveyAnswer.created_at), desc(SurveyAnswer.id))
            rows = query.order_by(*order).limit(limit + 1).offset(offset).all()
            has_more = len(rows) > limit
            rows = rows[:limit]
            # "newer" lists oldest first, so the newest row of the page is the last one
            newest = (rows[-1] if newer else rows[0]) if rows else None
            return {
                "ok": True,
                "result": {
                    "total": total,
                    "rows": [r.to_json() for r in rows],
                    "head_cursor": _row_cursor(newest) if newest else None,
                    # limit=0 fetches one row only to learn has_more; there is no last row to continue from
                    "next_cursor": _row_cursor(rows[-1]) if has_more and rows else None,
                },
            }
