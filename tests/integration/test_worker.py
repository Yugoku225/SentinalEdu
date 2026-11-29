"""R8: background assessment worker (SENTINELEDU_TASKS.md Phase 10). Offline, fake agents."""
from datetime import datetime, timedelta, timezone

import pytest

from sentineledu.schemas.submission import SubmissionStatus as S
from sentineledu.services.auth import AuthService
from sentineledu.services.courses import CourseService
from sentineledu.services.student_portal import StudentPortal
from sentineledu.services.teacher_portal import TeacherPortal
from sentineledu.ui.worker import AssessmentWorker
from fakes import ProviderError
from wf_helpers import PAGE, RUBRIC, doc_draft, eval_draft, judge_draft, make_deps

PAGE_BYTES = PAGE.read_bytes()
AID = RUBRIC.assignment_id


@pytest.fixture
def class_world(tmp_path):
    def build(doc=(), ev=(), jd=()):
        deps = make_deps(tmp_path, doc=doc, ev=ev, jd=jd, store_rubric=False)
        auth, courses = AuthService(deps.storage), CourseService(deps.storage)
        t = auth.create_user("t@school.org", "teacher pass", "Ms Rao", "teacher")
        teacher = TeacherPortal(deps, t)
        k = teacher.create_class("Bio")
        teacher.create_assignment(AID, "Photosynthesis", class_id=k.class_id,
                                  due_at=datetime.now(timezone.utc) + timedelta(days=1))
        teacher.save_rubric(AID, RUBRIC)
        teacher.publish(AID)
        s = courses.register_student(auth, "s@school.org", "student pass", "Asha", k.join_code)
        return deps, teacher, s
    return build


def test_upload_is_assessed_in_the_background(class_world):
    deps, teacher, s = class_world(doc=[doc_draft()], ev=[eval_draft()], jd=[judge_draft()])
    worker = AssessmentWorker(deps)
    student = StudentPortal(deps.storage, s, on_submitted=worker.enqueue)
    v = student.submit(AID, [("page.jpg", PAGE_BYTES)])  # returns at once
    assert worker.wait_idle(60)
    assert deps.storage.get_submission(v.submission_id).status == S.PENDING_TEACHER_REVIEW
    assert worker.processed == [(v.submission_id, "PENDING_TEACHER_REVIEW")]
    assert student.submission(v.submission_id).stage == "With your teacher"
    assert len(deps.storage.audit_log(v.submission_id)) == 7  # the unchanged 7-step workflow ran


def test_replaced_attempt_is_not_assessed(class_world):
    deps, teacher, s = class_world(doc=[doc_draft()], ev=[eval_draft()], jd=[judge_draft()])
    queued = []
    student = StudentPortal(deps.storage, s, on_submitted=queued.append)  # hold uploads back
    first = student.submit(AID, [("p.jpg", PAGE_BYTES)])
    second = student.submit(AID, [("p.jpg", PAGE_BYTES)])
    worker = AssessmentWorker(deps, recover=False)
    for sid in queued:
        worker.enqueue(sid)
    assert worker.wait_idle(60)
    assert dict(worker.processed) == {first.submission_id: "skipped", second.submission_id: "PENDING_TEACHER_REVIEW"}
    assert deps.storage.get_submission(first.submission_id).status == S.UPLOADED
    assert len(deps.document_agent.calls) == 1  # Gemini was asked once, for the current attempt only


def test_waiting_uploads_are_recovered_after_a_restart(class_world):
    deps, teacher, s = class_world(doc=[doc_draft()], ev=[eval_draft()], jd=[judge_draft()])
    student = StudentPortal(deps.storage, s, on_submitted=None)  # the app "crashed" before queueing
    v = student.submit(AID, [("p.jpg", PAGE_BYTES)])
    teacher_made = deps.storage.create_submission(AID, [PAGE], student_ref="paper copy")  # not a student upload
    worker = AssessmentWorker(deps)  # restart
    assert worker.wait_idle(60)
    assert [sid for sid, _ in worker.processed] == [v.submission_id]
    assert deps.storage.get_submission(teacher_made.submission_id).status == S.UPLOADED


def test_a_failure_does_not_stop_the_worker(class_world, tmp_path):
    from PIL import Image
    deps, teacher, s = class_world(doc=[ProviderError("400 bad request"), doc_draft()], ev=[eval_draft()], jd=[judge_draft()])
    worker = AssessmentWorker(deps, recover=False)
    student = StudentPortal(deps.storage, s, on_submitted=worker.enqueue)
    pdf = tmp_path / "scan.pdf"
    Image.new("RGB", (300, 400), "white").save(pdf, format="PDF")  # Gemini fails and TrOCR cannot read PDFs
    bad = student.submit(AID, [("scan.pdf", pdf.read_bytes())])
    assert worker.wait_idle(60)
    assert deps.storage.get_submission(bad.submission_id).status == S.FAILED
    assert student.submission(bad.submission_id).stage.startswith("Could not be read")
    good = student.submit(AID, [("page.jpg", PAGE_BYTES)])
    assert worker.wait_idle(60)
    assert deps.storage.get_submission(good.submission_id).status == S.PENDING_TEACHER_REVIEW
    assert worker.thread.is_alive()


def test_queueing_twice_never_assesses_twice(class_world):
    deps, teacher, s = class_world(doc=[doc_draft()], ev=[eval_draft()], jd=[judge_draft()])
    student = StudentPortal(deps.storage, s, on_submitted=None)
    v = student.submit(AID, [("p.jpg", PAGE_BYTES)])
    worker = AssessmentWorker(deps, recover=False)
    worker.enqueue(v.submission_id)
    assert worker.wait_idle(60)
    worker.enqueue(v.submission_id)  # e.g. a double click, or recovery racing a normal enqueue
    assert worker.wait_idle(60)
    assert [o for _, o in worker.processed] == ["PENDING_TEACHER_REVIEW", "already assessed"]
    assert [len(a.calls) for a in (deps.document_agent, deps.evaluation_agent, deps.judge_agent)] == [1, 1, 1]
