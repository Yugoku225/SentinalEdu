"""Shared pieces of the access layer (Phase 10 R4, DECISIONS D-30): the access error and the
student-facing views.

Student views are separate models on purpose. They are built field by field from internal records,
so evaluator or Judge reasoning, integrity flags, extraction internals and unpublished marks cannot
leak through by accident when an internal model gains a field.
"""
from datetime import datetime

from pydantic import BaseModel

from sentineledu.schemas.submission import Submission, SubmissionStatus as S

NOT_FOUND_OR_DENIED = "Not found, or you do not have access to it."


class AccessDenied(LookupError):
    """Raised for both "does not exist" and "not yours", so ids cannot be probed."""

    def __init__(self, message: str = NOT_FOUND_OR_DENIED):
        super().__init__(message)


# --- student-facing status ---------------------------------------------------------------------

STAGE_SUBMITTED = "Submitted"
STAGE_ASSESSING = "Being assessed"
STAGE_TEACHER = "With your teacher"
STAGE_RESULTS = "Results available"
STAGE_PROBLEM = "Could not be read — your teacher will check it"
STAGE_REPLACED = "Replaced by a later upload"


def student_stage(sub: Submission, published: bool) -> str:
    if not sub.is_current and not published:
        return STAGE_REPLACED
    if sub.status == S.FINALIZED:
        return STAGE_RESULTS if published else STAGE_TEACHER
    if sub.status in (S.NEEDS_EXTRACTION_REVIEW, S.PENDING_TEACHER_REVIEW):
        return STAGE_TEACHER
    if sub.status == S.FAILED:
        return STAGE_PROBLEM
    if sub.status == S.UPLOADED:
        return STAGE_SUBMITTED
    return STAGE_ASSESSING  # EXTRACTED, EVALUATED


# --- views ---------------------------------------------------------------------------------------

class StudentAssignmentView(BaseModel):
    assignment_id: str
    class_name: str
    title: str
    instructions: str
    due_at: datetime | None
    allow_late: bool
    is_open: bool  # uploads accepted now (possibly late)
    upload_note: str  # why not, or "will be marked late"
    questions: list[tuple[str, str, float]]  # (question_id, prompt, max marks): no model answers, no rubric levels
    max_total: float
    my_attempts: int
    my_stage: str | None  # stage of the current attempt, None if never submitted


class StudentSubmissionView(BaseModel):
    submission_id: str
    assignment_id: str
    assignment_title: str
    attempt: int
    is_current: bool
    is_late: bool
    submitted_at: datetime
    pages: int
    stage: str
    has_result: bool


class CriterionResult(BaseModel):
    description: str
    marks: float
    max_marks: float


class QuestionResult(BaseModel):
    question_id: str
    prompt: str
    marks: float
    max_marks: float
    criteria: list[CriterionResult]
    strengths: list[str] = []
    improvements: list[str] = []
    next_steps: list[str] = []


class StudentResultView(BaseModel):
    submission_id: str
    assignment_id: str
    assignment_title: str
    attempt: int
    total: float
    max_total: float
    questions: list[QuestionResult]
    summary_feedback: str
    teacher_comment: str
    published_at: datetime
