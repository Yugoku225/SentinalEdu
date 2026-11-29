"""Everything a student can see or do (Phase 10 R4, DECISIONS D-30).

A student sees only published (or closed) assignments of classes they joined, only their own
submissions, and marks only after the teacher has approved AND published them. Every method returns
a student view (services/access.py), never an internal record: no evaluator or Judge reasoning, no
integrity flags, no transcription internals, no model answers or rubric levels, no unpublished marks.
"""
import tempfile
from pathlib import Path
from typing import Callable, Sequence

from sentineledu.schemas.submission import Submission
from sentineledu.services.access import (
    AccessDenied,
    CriterionResult,
    QuestionResult,
    StudentAssignmentView,
    StudentResultView,
    StudentSubmissionView,
    student_stage,
)
from sentineledu.services.auth import User
from sentineledu.services.courses import Assignment, CourseError, CourseService, Klass
from sentineledu.services.documents import UnsupportedFileError, detect_kind
from sentineledu.services.storage import NotFoundError, Storage

MAX_FILES = 10
MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_TOTAL_BYTES = 60 * 1024 * 1024


class UploadRejected(ValueError):
    """The upload was refused; the message tells the student why."""


class StudentPortal:
    def __init__(self, storage: Storage, user: User, *, on_submitted: Callable[[str], None] | None = None):
        if user is None or not user.is_student or not user.is_active:
            raise AccessDenied("Students only.")
        self.storage = storage
        self.user = user
        self.courses = CourseService(storage)
        self.on_submitted = on_submitted  # e.g. queue the submission for the background worker (R8)

    # --- access checks ---------------------------------------------------------------------------

    def _visible(self, a: Assignment) -> bool:
        return a.status in ("published", "closed") and self.courses.is_member(a.class_id, self.user.user_id)

    def _assignment(self, assignment_id: str) -> Assignment:
        try:
            a = self.courses.get_assignment(assignment_id)
        except NotFoundError:
            raise AccessDenied() from None
        if not self._visible(a):
            raise AccessDenied()
        return a

    def _own(self, submission_id: str) -> Submission:
        try:
            sub = self.storage.get_submission(submission_id)
        except NotFoundError:
            raise AccessDenied() from None
        if sub.student_user_id != self.user.user_id:
            raise AccessDenied()
        self._assignment(sub.assignment_id)  # the assignment must still be visible to the student
        return sub

    def _published(self, submission_id: str) -> dict | None:
        meta = self.storage.decision_meta(submission_id)
        return meta if meta and meta.get("published_at") else None

    # --- classes -----------------------------------------------------------------------------------

    def classes(self) -> list[Klass]:
        return self.courses.classes_of_student(self.user.user_id)

    def join_class(self, code: str) -> Klass:
        return self.courses.join_class(self.user.user_id, code)

    # --- assignments -------------------------------------------------------------------------------

    def _mine(self, assignment_id: str) -> list[Submission]:
        return [s for s in self.storage.list_submissions(assignment_id) if s.student_user_id == self.user.user_id]

    def _view(self, a: Assignment, names: dict[str, str]) -> StudentAssignmentView:
        try:
            rubric = self.storage.get_rubric(a.assignment_id)
            questions = [(q.question_id, q.prompt, q.max_marks) for q in rubric.questions]
            max_total = rubric.max_total
        except NotFoundError:
            questions, max_total = [], 0.0
        open_, _, note = self.courses.submission_window(a)
        mine = self._mine(a.assignment_id)
        current = next((s for s in mine if s.is_current), None)
        return StudentAssignmentView(
            assignment_id=a.assignment_id, class_name=names.get(a.class_id or "", ""), title=a.title,
            instructions=a.instructions, due_at=a.due_at, allow_late=a.allow_late, is_open=open_, upload_note=note,
            questions=questions, max_total=max_total, my_attempts=len(mine),
            my_stage=student_stage(current, self._published(current.submission_id) is not None) if current else None)

    def assignments(self) -> list[StudentAssignmentView]:
        classes = self.classes()
        names = {k.class_id: k.name for k in classes}
        found = self.courses.list_assignments(class_ids=list(names))
        return [self._view(a, names) for a in found if self._visible(a)]

    def assignment(self, assignment_id: str) -> StudentAssignmentView:
        a = self._assignment(assignment_id)
        return self._view(a, {k.class_id: k.name for k in self.classes()})

    # --- uploads -----------------------------------------------------------------------------------

    def submit(self, assignment_id: str, files: Sequence[tuple[str, bytes]]) -> StudentSubmissionView:
        """Validate and store an upload (pages in order). The assessment runs afterwards (on_submitted)."""
        a = self._assignment(assignment_id)
        accepting, late, reason = self.courses.submission_window(a)
        if not accepting:
            raise UploadRejected(reason)
        if not files:
            raise UploadRejected("Add at least one page.")
        if len(files) > MAX_FILES:
            raise UploadRejected(f"Upload at most {MAX_FILES} pages.")
        if sum(len(d) for _, d in files) > MAX_TOTAL_BYTES:
            raise UploadRejected(f"The pages together must be under {MAX_TOTAL_BYTES // (1024 * 1024)} MB.")
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, (name, data) in enumerate(files, start=1):
                if len(data) > MAX_FILE_BYTES:
                    raise UploadRejected(f"Page {i} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
                p = Path(tmp) / f"upload{i:02d}{Path(name).suffix.lower()[:6]}"
                p.write_bytes(data)
                try:
                    detect_kind(p)  # by content, not by the file name
                except UnsupportedFileError:
                    raise UploadRejected(f"Page {i} is not a photo, scan or PDF.") from None
                paths.append(p)
            sub = self.storage.create_submission(assignment_id, paths, student_ref=self.user.display_name,
                                                 student_user_id=self.user.user_id, is_late=late)
        if self.on_submitted is not None:
            self.on_submitted(sub.submission_id)
        return self._submission_view(sub, a)

    # --- tracking and results --------------------------------------------------------------------

    def _submission_view(self, sub: Submission, a: Assignment) -> StudentSubmissionView:
        published = self._published(sub.submission_id) is not None
        return StudentSubmissionView(
            submission_id=sub.submission_id, assignment_id=sub.assignment_id, assignment_title=a.title,
            attempt=sub.attempt, is_current=sub.is_current, is_late=sub.is_late, submitted_at=sub.created_at,
            pages=len(sub.files), stage=student_stage(sub, published), has_result=published)

    def submissions(self, assignment_id: str | None = None) -> list[StudentSubmissionView]:
        if assignment_id is not None:
            assignments = [self._assignment(assignment_id)]
        else:
            names = {k.class_id for k in self.classes()}
            assignments = [a for a in self.courses.list_assignments(class_ids=list(names)) if self._visible(a)]
        out = []
        for a in assignments:
            out += [self._submission_view(s, a) for s in self._mine(a.assignment_id)]
        return sorted(out, key=lambda v: v.submitted_at, reverse=True)

    def submission(self, submission_id: str) -> StudentSubmissionView:
        sub = self._own(submission_id)
        return self._submission_view(sub, self.courses.get_assignment(sub.assignment_id))

    def result(self, submission_id: str) -> StudentResultView:
        """Marks and feedback, only once the teacher has approved and published them."""
        sub = self._own(submission_id)
        meta = self._published(submission_id)
        decision = self.storage.get_decision(submission_id)
        if meta is None or decision is None:
            raise AccessDenied("No published result for this submission yet.")
        a = self.courses.get_assignment(sub.assignment_id)
        rubric = self.storage.get_rubric(sub.assignment_id)
        fb = meta.get("student_feedback") or {"summary": "", "questions": []}
        fb_q = {q["question_id"]: q for q in fb.get("questions", [])}
        questions = []
        for q in rubric.questions:
            marks = decision.final_marks.get(q.question_id, {})
            f = fb_q.get(q.question_id, {})
            questions.append(QuestionResult(
                question_id=q.question_id, prompt=q.prompt, marks=sum(marks.values()), max_marks=q.max_marks,
                criteria=[CriterionResult(description=c.description, marks=marks.get(c.criterion_id, 0.0),
                                          max_marks=c.max_marks) for c in q.criteria],
                strengths=f.get("strengths", []), improvements=f.get("improvements", []),
                next_steps=f.get("next_steps", [])))
        return StudentResultView(
            submission_id=submission_id, assignment_id=sub.assignment_id, assignment_title=a.title,
            attempt=sub.attempt, total=decision.total, max_total=rubric.max_total, questions=questions,
            summary_feedback=fb.get("summary", ""), teacher_comment=decision.teacher_comment,
            published_at=meta["published_at"])

    def history(self) -> list[StudentResultView]:
        out = []
        for v in self.submissions():
            if v.has_result:
                out.append(self.result(v.submission_id))
        return out
