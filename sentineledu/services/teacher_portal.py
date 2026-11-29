"""Everything a teacher can see or do (Phase 10 R4, DECISIONS D-30).

A teacher manages an assignment if they own it or were added as staff. Every method checks this on
the server side before touching data; ids from the URL or the page are never trusted. Approval uses
the logged-in teacher's name as the reviewer.

The assessment itself still goes through the unchanged workflow (`run_assessment`) and teacher
actions (`submit_correction`, `request_reevaluation`, `approve`).
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from sentineledu.schemas.evaluation import EvaluationResult
from sentineledu.schemas.extraction import ExtractedSubmission
from sentineledu.schemas.integrity import IntegrityFlag
from sentineledu.schemas.judge import JudgeReport
from sentineledu.schemas.review import TeacherDecision
from sentineledu.schemas.rubric import Rubric
from sentineledu.schemas.submission import Submission, SubmissionStatus as S
from sentineledu.services.access import AccessDenied
from sentineledu.services.auth import AuthService, User
from sentineledu.services.courses import Assignment, CourseError, CourseService, Klass
from sentineledu.services.extraction_review import AnswerEdit
from sentineledu.services.rubric import validate_rubric
from sentineledu.services.storage import NotFoundError
from sentineledu.workflow import actions
from sentineledu.workflow.assessment_workflow import AssessmentRun, run_assessment
from sentineledu.workflow.steps import WorkflowDeps


@dataclass
class ReviewBundle:
    """Everything the review page shows for one submission (teacher-only: includes agent reasoning)."""
    submission: Submission
    assignment: Assignment
    rubric: Rubric
    extraction: ExtractedSubmission | None
    evaluation: EvaluationResult | None
    report: JudgeReport | None
    integrity: list[IntegrityFlag]
    decision: TeacherDecision | None
    published_at: str | None
    student_feedback: dict | None
    student_name: str | None


def default_student_feedback(report: JudgeReport | None) -> dict:
    """The Judge's student-facing feedback, minus evaluator-internal fields (overlooked concepts)."""
    if report is None:
        return {"summary": "", "questions": []}
    return {"summary": report.summary_feedback,
            "questions": [{"question_id": f.question_id, "strengths": list(f.strengths),
                           "improvements": list(f.improvements), "next_steps": list(f.next_steps)}
                          for f in report.feedback]}


class TeacherPortal:
    def __init__(self, deps: WorkflowDeps, user: User):
        if user is None or not user.is_teacher or not user.is_active:
            raise AccessDenied("Teachers only.")
        self.deps = deps
        self.storage = deps.storage
        self.user = user
        self.courses = CourseService(self.storage)
        self.auth = AuthService(self.storage)

    # --- access checks ---------------------------------------------------------------------------

    def _manages(self, a: Assignment) -> bool:
        return a.owner_teacher_id == self.user.user_id or self.user.user_id in self.courses.staff(a.assignment_id)

    def assignment(self, assignment_id: str) -> Assignment:
        try:
            a = self.courses.get_assignment(assignment_id)
        except NotFoundError:
            raise AccessDenied() from None
        if not self._manages(a):
            raise AccessDenied()
        return a

    def _class(self, class_id: str) -> Klass:
        try:
            k = self.courses.get_class(class_id)
        except NotFoundError:
            raise AccessDenied() from None
        if k.owner_teacher_id != self.user.user_id:
            raise AccessDenied()
        return k

    def submission(self, submission_id: str) -> Submission:
        try:
            sub = self.storage.get_submission(submission_id)
        except NotFoundError:
            raise AccessDenied() from None
        self.assignment(sub.assignment_id)  # raises unless this teacher manages the assignment
        return sub

    # --- classes -----------------------------------------------------------------------------------

    def classes(self) -> list[Klass]:
        return self.courses.classes_owned_by(self.user.user_id)

    def create_class(self, name: str) -> Klass:
        return self.courses.create_class(self.user.user_id, name)

    def regenerate_join_code(self, class_id: str) -> str:
        self._class(class_id)
        return self.courses.regenerate_join_code(class_id)

    def class_students(self, class_id: str) -> list[User]:
        self._class(class_id)
        return [u for u in (self.auth.get_user(i) for i in self.courses.members(class_id)) if u is not None]

    # --- assignments -------------------------------------------------------------------------------

    def assignments(self) -> list[Assignment]:
        return [a for a in self.courses.list_assignments() if self._manages(a)]

    def create_assignment(self, assignment_id: str, title: str, *, class_id: str | None = None, **fields) -> Assignment:
        if class_id:
            self._class(class_id)
        return self.courses.create_assignment(self.user.user_id, assignment_id, title, class_id=class_id, **fields)

    def update_assignment(self, assignment_id: str, **changes) -> Assignment:
        self.assignment(assignment_id)
        if changes.get("class_id"):
            self._class(changes["class_id"])
        return self.courses.update_assignment(assignment_id, **changes)

    def publish(self, assignment_id: str) -> Assignment:
        self.assignment(assignment_id)
        return self.courses.publish(assignment_id)

    def close(self, assignment_id: str) -> Assignment:
        self.assignment(assignment_id)
        return self.courses.close(assignment_id)

    def reopen(self, assignment_id: str) -> Assignment:
        self.assignment(assignment_id)
        return self.courses.reopen(assignment_id)

    def add_co_teacher(self, assignment_id: str, email: str) -> User:
        a = self.assignment(assignment_id)
        if a.owner_teacher_id != self.user.user_id:
            raise AccessDenied("Only the assignment's owner can add co-teachers.")
        other = self.auth.find_by_email(email)
        if other is None or not other.is_teacher:
            raise CourseError("No teacher account with that e-mail.")
        self.courses.add_staff(assignment_id, other.user_id)
        return other

    # rubric, reference documents, model answers -------------------------------------------------

    def rubric(self, assignment_id: str) -> Rubric | None:
        self.assignment(assignment_id)
        try:
            return self.storage.get_rubric(assignment_id)
        except NotFoundError:
            return None

    def save_rubric(self, assignment_id: str, rubric: Rubric | dict | str) -> Rubric:
        self.assignment(assignment_id)
        rubric = validate_rubric(rubric)
        if rubric.assignment_id != assignment_id:
            raise CourseError(f"This rubric is for assignment {rubric.assignment_id}, not {assignment_id}.")
        return self.storage.save_rubric(rubric)

    def add_reference_documents(self, assignment_id: str, files: Sequence[tuple[str, bytes]]) -> int:
        self.assignment(assignment_id)
        folder = self.storage.root / "references" / assignment_id
        folder.mkdir(parents=True, exist_ok=True)
        paths = []
        for name, data in files:
            dest = folder / Path(name).name
            dest.write_bytes(data)
            paths.append(dest)
        return self.deps.rag.ingest(assignment_id, paths)

    def reference_documents(self, assignment_id: str) -> tuple[list[str], int]:
        self.assignment(assignment_id)
        rag = self.deps.rag
        if not rag.has_index(assignment_id):
            return [], 0
        return [Path(s).name for s in rag.sources(assignment_id)], len(rag.chunks(assignment_id))

    def add_model_answer(self, assignment_id: str, src: Path, original_name: str):
        self.assignment(assignment_id)
        return self.courses.add_model_answer_file(assignment_id, src, original_name, self.user.user_id)

    def model_answers(self, assignment_id: str):
        self.assignment(assignment_id)
        return self.courses.model_answer_files(assignment_id)

    # --- submissions and review ----------------------------------------------------------------

    def submissions(self, assignment_id: str, *, current_only: bool = False) -> list[Submission]:
        self.assignment(assignment_id)
        subs = self.storage.list_submissions(assignment_id)
        return [s for s in subs if s.is_current] if current_only else subs

    def student_name(self, sub: Submission) -> str:
        if sub.student_user_id:
            u = self.auth.get_user(sub.student_user_id)
            if u:
                return u.display_name
        return sub.student_ref or "(no student)"

    def review_bundle(self, submission_id: str) -> ReviewBundle:
        sub = self.submission(submission_id)
        meta = self.storage.decision_meta(submission_id) or {}
        return ReviewBundle(
            submission=sub, assignment=self.assignment(sub.assignment_id),
            rubric=self.storage.get_rubric(sub.assignment_id),
            extraction=self.storage.latest_extraction(submission_id),
            evaluation=self.storage.latest_evaluation(submission_id),
            report=self.storage.latest_judge_report(submission_id),
            integrity=self.storage.integrity_flags(submission_id),
            decision=self.storage.get_decision(submission_id),
            published_at=meta.get("published_at"), student_feedback=meta.get("student_feedback"),
            student_name=self.student_name(sub),
        )

    def audit_trail(self, submission_id: str) -> list[dict]:
        self.submission(submission_id)
        return self.storage.audit_log(submission_id)

    def run(self, submission_id: str) -> AssessmentRun:
        """Run or retry the unchanged workflow for one submission."""
        self.submission(submission_id)
        return run_assessment(submission_id, self.deps)

    def correct_extraction(self, submission_id: str, edits: Sequence[AnswerEdit], *,
                           unmatched_text: str | None = None) -> ExtractedSubmission:
        self.submission(submission_id)
        return actions.submit_correction(self.storage, submission_id, edits, self.user.display_name,
                                         unmatched_text=unmatched_text)

    def request_reevaluation(self, submission_id: str) -> None:
        self.submission(submission_id)
        actions.request_reevaluation(self.storage, submission_id)

    def approve(self, submission_id: str, *, changes: Mapping[tuple[str, str], tuple[float, str]] | None = None,
                teacher_comment: str = "") -> TeacherDecision:
        """Finalise with the logged-in teacher as reviewer, and seed the student feedback from the Judge."""
        self.submission(submission_id)
        decision = actions.approve(self.storage, submission_id, self.user.display_name, changes=changes,
                                   teacher_comment=teacher_comment)
        self.storage.set_student_feedback(submission_id,
                                          default_student_feedback(self.storage.latest_judge_report(submission_id)))
        return decision

    def edit_student_feedback(self, submission_id: str, feedback: dict) -> None:
        self.submission(submission_id)
        clean = {"summary": str(feedback.get("summary", "")).strip(),
                 "questions": [{"question_id": str(q["question_id"]),
                                "strengths": [str(x).strip() for x in q.get("strengths", []) if str(x).strip()],
                                "improvements": [str(x).strip() for x in q.get("improvements", []) if str(x).strip()],
                                "next_steps": [str(x).strip() for x in q.get("next_steps", []) if str(x).strip()]}
                               for q in feedback.get("questions", [])]}
        self.storage.set_student_feedback(submission_id, clean)

    def publish_results(self, assignment_id: str, submission_ids: Sequence[str] | None = None) -> list[str]:
        """Release finalised results to students. Unfinalised submissions are skipped, never published."""
        self.assignment(assignment_id)
        targets = submission_ids if submission_ids is not None else [s.submission_id for s in self.storage.list_submissions(assignment_id)]
        published = []
        for sid in targets:
            sub = self.submission(sid)
            if sub.assignment_id != assignment_id or sub.status != S.FINALIZED:
                continue
            if self.storage.publish_decision(sid, self.user.display_name):
                published.append(sid)
        if published:
            from datetime import datetime, timezone
            with self.storage._conn() as c:
                c.execute("UPDATE assignments SET results_published_at = ? WHERE assignment_id = ?",
                          (datetime.now(timezone.utc).isoformat(), assignment_id))
        return published

    # --- class summary (R10) ---------------------------------------------------------------------

    def class_summary(self, assignment_id: str) -> "ClassSummary":
        """Finalised marks only (the teacher-approved ones), over each student's current attempt."""
        a = self.assignment(assignment_id)
        rubric = self.storage.get_rubric(assignment_id)
        current = self.submissions(assignment_id, current_only=True)
        finals = [(s, self.storage.get_decision(s.submission_id)) for s in current if s.status == S.FINALIZED]
        finals = [(s, d) for s, d in finals if d is not None]
        totals = sorted(d.total for _, d in finals)
        per_question = []
        for q in rubric.questions:
            marks = [sum(d.final_marks.get(q.question_id, {}).values()) for _, d in finals]
            per_question.append(QuestionSummary(question_id=q.question_id, prompt=q.prompt, max_marks=q.max_marks,
                                                average=sum(marks) / len(marks) if marks else None))
        members = self.courses.members(a.class_id) if a.class_id else []
        submitted = {s.student_user_id for s in current if s.student_user_id}
        missing = [u.display_name for u in (self.auth.get_user(m) for m in members if m not in submitted) if u]
        published = sum(1 for s, _ in finals if (self.storage.decision_meta(s.submission_id) or {}).get("published_at"))
        n = len(totals)
        return ClassSummary(
            assignment_id=assignment_id, max_total=rubric.max_total, submitted=len(current), finalised=n,
            published=published, late=sum(s.is_late for s in current), class_size=len(members),
            not_submitted=sorted(missing), totals=totals,
            average=sum(totals) / n if n else None,
            median=(totals[n // 2] if n % 2 else (totals[n // 2 - 1] + totals[n // 2]) / 2) if n else None,
            lowest=totals[0] if n else None, highest=totals[-1] if n else None, per_question=per_question)


from pydantic import BaseModel  # noqa: E402


class QuestionSummary(BaseModel):
    question_id: str
    prompt: str
    max_marks: float
    average: float | None


class ClassSummary(BaseModel):
    assignment_id: str
    max_total: float
    submitted: int
    finalised: int
    published: int
    late: int
    class_size: int
    not_submitted: list[str]
    totals: list[float]
    average: float | None
    median: float | None
    lowest: float | None
    highest: float | None
    per_question: list[QuestionSummary]
