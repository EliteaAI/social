from typing import Optional, List, Any
from pydantic.v1 import BaseModel, root_validator, validator


QUESTION_TYPES = ("open", "radio", "checkbox", "slider")

# Stored in the `options` of a question. EliteaUI and admin_ui keep the same values: a value that is not
# listed here would make EliteaUI fall back to the corner without any error (#8122)
SURVEY_PLACEMENTS = ("top", "center", "bottom_right")
NPS_LAYOUT = "nps"
NPS_SCORE_MIN = 0
NPS_SCORE_MAX = 10


class SurveyQuestionModel(BaseModel):
    id: Optional[int]
    title: str
    question_type: str = "open"
    options: Optional[dict]
    position: Optional[int] = 0

    @validator("question_type")
    def validate_question_type(cls, v):
        if v not in QUESTION_TYPES:
            raise ValueError(f"question_type must be one of {list(QUESTION_TYPES)}, got '{v}'")
        return v

    @root_validator(skip_on_failure=True)
    def validate_survey_settings(cls, values):
        """Placement and the NPS layout live in the free-form options; the values they may take are fixed."""
        options = values.get("options") or {}
        placement = options.get("placement")
        if placement is not None and placement not in SURVEY_PLACEMENTS:
            raise ValueError(f"placement must be one of {list(SURVEY_PLACEMENTS)}, got '{placement}'")
        layout = options.get("layout")
        if layout is not None:
            if layout != NPS_LAYOUT:
                raise ValueError(f"layout must be '{NPS_LAYOUT}', got '{layout}'")
            if values.get("question_type") != "slider":
                raise ValueError(f"layout '{NPS_LAYOUT}' needs a slider question")
            if options.get("min") != NPS_SCORE_MIN or options.get("max") != NPS_SCORE_MAX:
                raise ValueError(f"layout '{NPS_LAYOUT}' needs a scale from {NPS_SCORE_MIN} to {NPS_SCORE_MAX}")
        return values

    class Config:
        schema_extra = {
            "examples": [
                {
                    "title": "How likely are you to recommend Elitea to a friend or colleague?",
                    "question_type": "slider",
                    "options": {"min": 0, "max": 10, "min_label": "Not likely", "max_label": "Very likely"},
                    "position": 0,
                }
            ]
        }


class SurveyModel(BaseModel):
    name: str
    description: Optional[str]
    enabled: bool = False
    dismissible: bool = False
    questions: Optional[List[SurveyQuestionModel]] = []

    class Config:
        schema_extra = {
            "examples": [
                {
                    "name": "NPS Elitea",
                    "description": "Net Promoter Score survey (internal note).",
                    "enabled": True,
                    "dismissible": True,
                    "questions": [
                        {
                            "title": "How likely are you to recommend Elitea to a friend or colleague?",
                            "question_type": "slider",
                            "options": {"min": 0, "max": 10, "min_label": "Not likely", "max_label": "Very likely"},
                            "position": 0,
                        }
                    ],
                }
            ]
        }


class SurveyUpdateModel(BaseModel):
    name: Optional[str]
    description: Optional[str]
    enabled: Optional[bool]
    dismissible: Optional[bool]
    questions: Optional[List[SurveyQuestionModel]]


class SurveyAnswerItem(BaseModel):
    question_id: int
    answer: Any


class SurveyResponseSubmitModel(BaseModel):
    answers: List[SurveyAnswerItem]

    class Config:
        schema_extra = {
            "examples": [
                {"answers": [{"question_id": 1, "answer": 9}]}
            ]
        }


class SurveyReportQueryModel(BaseModel):
    date_from: Optional[str]
    date_to: Optional[str]
    limit: Optional[int] = 100
    offset: Optional[int] = 0
