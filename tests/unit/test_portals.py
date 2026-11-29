"""R4: role and ownership checks in the portals (SENTINELEDU_TASKS.md Phase 10, DECISIONS D-30).

Every test passes someone else's ids on purpose: the portals must refuse, with the same message as for
an id that does not exist.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from sentineledu.schemas.submission import SubmissionStatus as S
from sentineledu.services.access import (
    NOT_FOUND_OR_DENIED,
    STAGE_ASSESSING,
    STAGE_REPLACED,
    STAGE_RESULTS,
    STAGE_SUBMITTED,
    STAGE_TEACHER,
    AccessDenied,
)
from sentineledu.services.auth import AuthService
from sentineledu.services.courses import CourseError, CourseService
from sentineledu.services.extraction_review import AnswerEdit
from sentineledu.services.student_portal import MAX_FILES, StudentPortal, UploadRejected
from sentineledu.services.teacher_portal import TeacherPortal
from wf_helpers import PAGE, RUBRIC, doc_draft, eval_draft, judge_draft, make_deps

PAGE_BYTES = PAGE.read_bytes()
SECRET_RATIONALE = "INTERNAL-EVALUATOR-RATIONALE"
SECRET_JUSTIFICATION = "INTERNAL-JUDGE-JUSTIFICATION"


def marked_eval():
    d = eval_draft()
    for q in d["questions"]:
        for c in q["criteria"]:
            c["rationale"] = SECRET_RATIONALE
            c["missing_concepts"] = ["INTERNAL-MISSING-CONCEPT"]
    return d


def marked_judge():
    d = judge_draft()
    for q in d["questions"]:
        for v in q["verdicts"]:
            v["justification"] = SECRET_JUSTIFICATION
        q["overlooked_concepts"] = ["INTERNAL-OVERLOOKED"]
    d["flags"] = [{"code": "INTERNAL_JUDGE_FLAG", "severity": "review", "message": "INTERNAL-FLAG-MESSAGE"}]
    return d
AID = RUBRIC.assignment_id


@pytest.fixture
def world(tmp_path):
    deps = make_deps(tmp_path, doc=[doc_draft()] * 6, ev=[marked_eval() for _ in range(6)],
                     jd=[marked_judge() for _ in range(6)], store_rubric=False)
    auth = AuthService(deps.storage)
    courses = CourseService(deps.storage)
    ta = auth.create_user("a@school.org", "teacher pass", "Ms A", "teacher")
    tb = auth.create_user("b@school.org", "teacher pass", "Mr B", "teacher")
    A, B = TeacherPortal(deps, ta), TeacherPortal(deps, tb)
    ka, kb = A.create_class("Bio A"), B.create_class("Bio B")
    A.create_assignment(AID, "Photosynthesis", class_id=ka.class_id, instructions="Answer all three.",
                        due_at=datetime.now(timezone.utc) + timedelta(days=3))
    A.save_rubric(AID, RUBRIC)
    A.publish(AID)
    B.create_assignment("b_hw", "B's homework", class_id=kb.class_id)
    B.save_rubric("b_hw", RUBRIC.model_copy(update={"assignment_id": "b_hw"}))
    B.publish("b_hw")
    s1 = courses.register_student(auth, "s1@school.org", "student pass", "Asha", ka.join_code)
    s2 = courses.register_student(auth, "s2@school.org", "student pass", "Ben", ka.join_code)
    s3 = courses.register_student(auth, "s3@school.org", "student pass", "Cara", kb.join_code)
    queued = []
    P = {u.display_name: StudentPortal(deps.storage, u, on_submitted=queued.append) for u in (s1, s2, s3)}
    return dict(deps=deps, auth=auth, A=A, B=B, ka=ka, kb=kb, s1=P["Asha"], s2=P["Ben"], s3=P["Cara"], queued=queued,
                users=dict(ta=ta, tb=tb, s1=s1, s2=s2, s3=s3))


def denied(fn, *a, **kw):
    with pytest.raises(AccessDenied) as e:
        fn(*a, **kw)
    return str(e.value)


def finished_submission(w, portal):
    """s1 uploads, the (fake) workflow runs, teacher A approves."""
    v = portal.submit(AID, [("page.jpg", PAGE_BYTES)])
    run = w["A"].run(v.submission_id)
    assert run.status == S.PENDING_TEACHER_REVIEW
    return v.submission_id


# --- roles -----------------------------------------------------------------------------------------

def test_portals_check_roles(world):
    u = world["users"]
    denied(TeacherPortal, world["deps"], u["s1"])
    denied(StudentPortal, world["deps"].storage, u["ta"])
    world["auth"].set_active(u["s2"].user_id, False)
    denied(StudentPortal, world["deps"].storage, world["auth"].get_user(u["s2"].user_id))


# --- teachers --------------------------------------------------------------------------------------

def test_teacher_cannot_touch_another_teachers_assignment(world):
    A, B = world["A"], world["B"]
    sid = finished_submission(world, world["s1"])
    assert [a.assignment_id for a in A.assignments()] == [AID]
    assert [a.assignment_id for a in B.assignments()] == ["b_hw"]
    for fn, args in [(B.assignment, (AID,)), (B.submissions, (AID,)), (B.rubric, (AID,)), (B.publish, (AID,)),
                     (B.close, (AID,)), (B.update_assignment, (AID,)), (B.review_bundle, (sid,)), (B.run, (sid,)),
                     (B.audit_trail, (sid,)), (B.approve, (sid,)), (B.request_reevaluation, (sid,)),
                     (B.publish_results, (AID,)), (B.correct_extraction, (sid, [])), (B.model_answers, (AID,)),
                     (B.reference_documents, (AID,)), (B.save_rubric, (AID, RUBRIC))]:
        assert denied(fn, *args) == NOT_FOUND_OR_DENIED, fn.__name__
    assert denied(B.review_bundle, "doesnotexist") == NOT_FOUND_OR_DENIED  # same message: no probing
    denied(B.regenerate_join_code, world["ka"].class_id)
    denied(B.class_students, world["ka"].class_id)
    denied(B.create_assignment, "sneaky", "x", class_id=world["ka"].class_id)  # not into someone else's class
    denied(A.update_assignment, AID, class_id=world["kb"].class_id)
    assert world["deps"].storage.get_submission(sid).status == S.PENDING_TEACHER_REVIEW  # nothing changed


def test_co_teacher_gets_access_but_cannot_add_others(world):
    A, B = world["A"], world["B"]
    sid = finished_submission(world, world["s1"])
    A.add_co_teacher(AID, "b@school.org")
    assert B.review_bundle(sid).submission.submission_id == sid
    assert {a.assignment_id for a in B.assignments()} == {AID, "b_hw"}
    denied(B.add_co_teacher, AID, "a@school.org")
    with pytest.raises(CourseError):
        A.add_co_teacher(AID, "s1@school.org")  # students cannot be staff


def test_rubric_must_match_the_assignment(world):
    with pytest.raises(CourseError, match="not photosynthesis_basics"):
        world["A"].save_rubric(AID, RUBRIC.model_copy(update={"assignment_id": "b_hw"}))


def test_approve_uses_the_logged_in_teacher_and_seeds_student_feedback(world):
    A = world["A"]
    sid = finished_submission(world, world["s1"])
    d = A.approve(sid, changes={("Q3", "C1"): (1.0, "One reason only")})
    assert d.reviewer == "Ms A"
    fb = A.review_bundle(sid).student_feedback
    assert fb["summary"] == "Excellent work." and fb["questions"][0]["strengths"] == ["Clear and complete."]
    assert "overlooked_concepts" not in json.dumps(fb)


# --- students ----------------------------------------------------------------------------------------

def test_students_see_only_published_assignments_of_their_classes(world):
    A, s1, s3 = world["A"], world["s1"], world["s3"]
    A.create_assignment("draft_hw", "Not yet", class_id=world["ka"].class_id)
    assert [v.assignment_id for v in s1.assignments()] == [AID]
    assert [v.assignment_id for v in s3.assignments()] == ["b_hw"]
    denied(s3.assignment, AID)
    denied(s1.assignment, "draft_hw")
    denied(s1.submit, "draft_hw", [("p.jpg", PAGE_BYTES)])
    denied(s3.submit, AID, [("p.jpg", PAGE_BYTES)])
    view = s1.assignment(AID)
    assert view.instructions == "Answer all three." and view.class_name == "Bio A" and view.is_open
    assert [q[0] for q in view.questions] == ["Q1", "Q2", "Q3"] and view.max_total == 7
    assert "model_answer" not in view.model_dump_json()  # no model answers or rubric levels for students


def test_student_cannot_see_another_students_submission_or_result(world):
    A, s1, s2 = world["A"], world["s1"], world["s2"]
    sid = finished_submission(world, s1)
    A.approve(sid)
    A.publish_results(AID)
    assert s1.result(sid).total == 7
    for fn in (s2.submission, s2.result):
        assert denied(fn, sid) == NOT_FOUND_OR_DENIED
    assert denied(s2.result, "doesnotexist") == NOT_FOUND_OR_DENIED
    assert s2.submissions() == [] and s2.history() == []


def test_marks_hidden_until_published_and_no_internal_reasoning(world):
    A, s1 = world["A"], world["s1"]
    sid = finished_submission(world, s1)
    assert s1.submission(sid).stage == STAGE_TEACHER and not s1.submission(sid).has_result
    denied(s1.result, sid)
    A.approve(sid)
    assert s1.submission(sid).stage == STAGE_TEACHER  # approved, not yet published
    denied(s1.result, sid)
    assert A.publish_results(AID) == [sid]
    assert A.publish_results(AID) == []  # already published
    res = s1.result(sid)
    assert s1.submission(sid).stage == STAGE_RESULTS
    assert res.total == 7 and [q.marks for q in res.questions] == [3, 2, 2]
    assert res.summary_feedback == "Excellent work." and res.questions[0].strengths == ["Clear and complete."]
    dumped = res.model_dump_json()
    bundle = A.review_bundle(sid)
    for internal in ["rationale", "evidence", "verdict", "flag", "judge", "level", "model_answer", "overlooked",
                     SECRET_RATIONALE, SECRET_JUSTIFICATION, "INTERNAL"]:
        assert internal.lower() not in dumped.lower(), internal
    assert bundle.evaluation.questions[0].criteria[0].rationale == SECRET_RATIONALE  # the teacher still sees it
    assert any(f.code == "INTERNAL_JUDGE_FLAG" for f in bundle.report.flags)
    assert [h.submission_id for h in s1.history()] == [sid]


def test_feedback_editable_until_published(world):
    A, s1 = world["A"], world["s1"]
    sid = finished_submission(world, s1)
    A.approve(sid)
    A.edit_student_feedback(sid, {"summary": " Well done, Asha. ", "questions": [
        {"question_id": "Q1", "strengths": ["Good definition", " "], "improvements": [], "next_steps": []}]})
    A.publish_results(AID, [sid])
    res = s1.result(sid)
    assert res.summary_feedback == "Well done, Asha." and res.questions[0].strengths == ["Good definition"]
    from sentineledu.services.storage import FinalizationError
    with pytest.raises(FinalizationError, match="after the result is published"):
        A.edit_student_feedback(sid, {"summary": "changed later"})


def test_publish_results_skips_unfinalised(world):
    A, s1, s2 = world["A"], world["s1"], world["s2"]
    done = finished_submission(world, s1)
    pending = finished_submission(world, s2)
    A.approve(done)
    assert A.publish_results(AID) == [done]
    assert world["deps"].storage.decision_meta(pending) is None
    denied(s2.result, pending)


# --- uploads -----------------------------------------------------------------------------------------

def test_upload_rules(world, tmp_path):
    s1, queued = world["s1"], world["queued"]
    v1 = s1.submit(AID, [("first.jpg", PAGE_BYTES)])
    assert v1.stage == STAGE_SUBMITTED and v1.attempt == 1 and queued == [v1.submission_id]
    v2 = s1.submit(AID, [("again.jpg", PAGE_BYTES), ("p2.jpg", PAGE_BYTES)])
    assert v2.attempt == 2 and v2.pages == 2
    assert s1.submission(v1.submission_id).stage == STAGE_REPLACED
    stored = world["deps"].storage.get_submission(v2.submission_id)
    assert stored.student_user_id == world["users"]["s1"].user_id and stored.student_ref == "Asha"
    with pytest.raises(UploadRejected, match="not a photo"):
        s1.submit(AID, [("essay.jpg", b"definitely not an image")])
    with pytest.raises(UploadRejected, match="at most"):
        s1.submit(AID, [("p.jpg", PAGE_BYTES)] * (MAX_FILES + 1))
    with pytest.raises(UploadRejected, match="at least one"):
        s1.submit(AID, [])
    assert len(queued) == 2  # rejected uploads are never queued


def test_deadline_and_late_policy(world):
    A, s1 = world["A"], world["s1"]
    A.update_assignment(AID, due_at=datetime.now(timezone.utc) - timedelta(hours=1))
    with pytest.raises(UploadRejected, match="not accepted"):
        s1.submit(AID, [("p.jpg", PAGE_BYTES)])
    assert not s1.assignment(AID).is_open
    A.update_assignment(AID, allow_late=True)
    v = s1.submit(AID, [("p.jpg", PAGE_BYTES)])
    assert v.is_late
    A.close(AID)
    with pytest.raises(UploadRejected, match="closed"):
        s1.submit(AID, [("p.jpg", PAGE_BYTES)])
    assert s1.submission(v.submission_id).stage in (STAGE_SUBMITTED, STAGE_ASSESSING)  # still visible when closed


def test_teacher_correction_records_the_teacher(world):
    A, s1 = world["A"], world["s1"]
    sid = finished_submission(world, s1)
    ext = A.correct_extraction(sid, [AnswerEdit(question_id="Q2", answer_text="Chlorophyll in chloroplasts.")])
    assert ext.corrected_by == "Ms A" and world["deps"].storage.get_submission(sid).status == S.EXTRACTED
