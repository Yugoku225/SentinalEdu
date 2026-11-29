"""R7 and R11: student pages (SENTINELEDU_TASKS.md Phase 10). Offline, fake agents.

AppTest cannot drive st.file_uploader, so uploads go through the StudentPortal (the same call the page
makes) and the page is checked for what the student then sees.
"""
from datetime import datetime, timedelta, timezone

import pytest
from streamlit.testing.v1 import AppTest

from sentineledu.config import PROJECT_ROOT
from sentineledu.services.auth import AuthService
from sentineledu.services.courses import CourseService
from sentineledu.services.student_portal import StudentPortal
from sentineledu.services.teacher_portal import TeacherPortal
from sentineledu.ui import state
from sentineledu.ui.worker import AssessmentWorker
from wf_helpers import PAGE, RUBRIC, doc_draft, eval_draft, judge_draft, make_deps

PAGES = PROJECT_ROOT / "sentineledu" / "ui" / "pages"
AID = RUBRIC.assignment_id
PAGE_BYTES = PAGE.read_bytes()


@pytest.fixture
def env(tmp_path):
    deps = make_deps(tmp_path, doc=[doc_draft()] * 3, ev=[eval_draft()] * 3, jd=[judge_draft()] * 3, store_rubric=False)
    state.DEPS_FACTORY = lambda: deps
    auth, courses = AuthService(deps.storage), CourseService(deps.storage)
    t = auth.create_user("t@school.org", "teacher pass", "Ms Rao", "teacher")
    teacher = TeacherPortal(deps, t)
    k = teacher.create_class("Bio 9A")
    teacher.create_assignment(AID, "Photosynthesis quiz", class_id=k.class_id, instructions="Answer **all** questions.",
                              due_at=datetime.now(timezone.utc) + timedelta(days=2))
    teacher.save_rubric(AID, RUBRIC)
    teacher.publish(AID)
    teacher.create_assignment("draft_hw", "Unpublished draft", class_id=k.class_id)
    s = courses.register_student(auth, "s@school.org", "student pass", "Asha", k.join_code)
    other = courses.register_student(auth, "o@school.org", "student pass", "Ben", k.join_code)
    yield dict(deps=deps, auth=auth, courses=courses, teacher=teacher, klass=k, s=s, other=other,
               token=auth.start_session(s), other_token=auth.start_session(other))
    state.DEPS_FACTORY = None


def page(name, token, **query):
    at = AppTest.from_file(str(PAGES / f"{name}.py"), default_timeout=120)
    at.session_state["auth_token"] = token
    for k, v in query.items():
        at.query_params[k] = v
    return at.run()


def ok(at):
    assert not at.exception, [e.value for e in at.exception]


def text(at):
    return " ".join(m.value for m in at.markdown)


def assessed_upload(env, who="s"):
    worker = AssessmentWorker(env["deps"], recover=False)
    portal = StudentPortal(env["deps"].storage, env[who], on_submitted=worker.enqueue)
    v = portal.submit(AID, [("page.jpg", PAGE_BYTES)])
    assert worker.wait_idle(60)
    return v.submission_id


# --- R7 ------------------------------------------------------------------------------------------

def test_student_sees_published_assignment_with_instructions_and_questions(env):
    at = page("student_assignments", env["token"])
    ok(at)
    table = at.dataframe[0].value
    assert table["assignment"].tolist() == ["Photosynthesis quiz"]  # the draft is not listed
    assert table["status"].tolist() == ["Not submitted"]
    assert "Answer **all** questions." in text(at) and "Define photosynthesis." in text(at)
    assert "model answer" not in text(at).lower()
    assert any(b.label == "Submit" and b.disabled for b in at.button)  # no files chosen yet


def test_upload_status_moves_from_assessing_to_teacher(env):
    sid = assessed_upload(env)
    at = page("student_assignments", env["token"])
    ok(at)
    uploads = at.dataframe[-1].value
    assert uploads["status"].tolist() == ["With your teacher"] and uploads["attempt"].tolist() == [1]
    assert at.dataframe[0].value["status"].tolist() == ["With your teacher"]
    assert env["deps"].storage.get_submission(sid).student_user_id == env["s"].user_id


def test_past_deadline_without_late_uploads_closes_the_upload_box(env):
    env["teacher"].update_assignment(AID, due_at=datetime.now(timezone.utc) - timedelta(hours=1))
    at = page("student_assignments", env["token"])
    ok(at)
    assert "the deadline has passed" in text(at)
    assert any("not accepted" in w.value for w in at.warning)
    assert not any(b.label == "Submit" for b in at.button)


def test_join_another_class(env):
    other_teacher = env["auth"].create_user("t2@school.org", "teacher pass", "Mr Das", "teacher")
    k2 = env["courses"].create_class(other_teacher.user_id, "Chemistry")
    at = page("student_assignments", env["token"])
    at.text_input(key="join_code").set_value("BADCODE1")
    next(b for b in at.button if b.label == "Join").click().run()
    assert any("not valid" in e.value for e in at.error)
    at.text_input(key="join_code").set_value(k2.join_code)
    next(b for b in at.button if b.label == "Join").click().run()
    ok(at)
    assert env["courses"].is_member(k2.class_id, env["s"].user_id)


def test_url_cannot_open_an_assignment_from_another_class(env):
    other_teacher = env["auth"].create_user("t2@school.org", "teacher pass", "Mr Das", "teacher")
    tp = TeacherPortal(env["deps"], other_teacher)
    k2 = tp.create_class("Chemistry")
    tp.create_assignment("chem1", "Chem quiz", class_id=k2.class_id)
    tp.save_rubric("chem1", RUBRIC.model_copy(update={"assignment_id": "chem1"}))
    tp.publish("chem1")
    at = page("student_assignments", env["token"], assignment="chem1")
    ok(at)
    assert at.selectbox(key="student_pick").value == AID  # falls back to the student's own assignment
    assert "Chem quiz" not in text(at)


# --- R11 -----------------------------------------------------------------------------------------

def test_results_page_shows_nothing_until_published(env):
    sid = assessed_upload(env)
    at = page("student_results", env["token"])
    ok(at)
    assert any("No results yet" in i.value for i in at.info)
    env["teacher"].approve(sid, changes={("Q3", "C1"): (1.0, "Only one valid reason")})
    at = page("student_results", env["token"])
    assert any("No results yet" in i.value for i in at.info)  # approved but not published
    assert not at.metric


def test_published_result_shows_marks_and_feedback_without_internals(env):
    sid = assessed_upload(env)
    env["teacher"].approve(sid, changes={("Q3", "C1"): (1.0, "Only one valid reason")}, teacher_comment="Good effort.")
    env["teacher"].publish_results(AID)
    at = page("student_results", env["token"])
    ok(at)
    assert [m.value for m in at.metric][:1] == ["6 / 7"]
    body = text(at) + " " + " ".join(i.value for i in at.info) + " " + " ".join(c.value for c in at.caption)
    assert "Excellent work." in body and "Good effort." in body and "Clear and complete." in body
    assert "Only one valid reason" not in body  # the override reason is the teacher's, not shown to students
    for internal in ("rationale", "verdict", "flag", "judge", "evidence", "level"):
        assert internal not in body.lower(), internal
    assert at.dataframe[0].value["marks"].tolist() == [3.0, 2.0, 1.0]


def test_other_students_results_are_not_shown(env):
    sid = assessed_upload(env)
    env["teacher"].approve(sid)
    env["teacher"].publish_results(AID)
    at = page("student_results", env["other_token"], submission=sid)  # the id in the URL is someone else's
    ok(at)
    assert any("No results yet" in i.value for i in at.info) and not at.metric


def test_history_lists_every_published_result(env):
    sid = assessed_upload(env)
    env["teacher"].approve(sid)
    env["teacher"].publish_results(AID)
    at = page("student_results", env["token"])
    history = at.dataframe[-1].value
    assert history["assignment"].tolist() == ["Photosynthesis quiz"] and history["marks"].tolist() == ["7 / 7"]


# --- R10: publishing and class summary (teacher side) ---------------------------------------------

def test_publish_all_and_class_summary(env):
    sid_a = assessed_upload(env, "s")
    sid_b = assessed_upload(env, "other")
    env["teacher"].approve(sid_a, changes={("Q3", "C1"): (1.0, "One reason only")})
    at = page("results", env["auth"].start_session(env["teacher"].user), assignment=AID)
    ok(at)
    metrics = {m.label: m.value for m in at.metric}
    assert (metrics["Class size"], metrics["Submitted"], metrics["Finalised"], metrics["Published"]) == ("2", "2", "1", "0")
    assert metrics["Average"] == "6.0 / 7"
    assert any("not approved yet" in c.value for c in at.caption)  # Ben's is pending: never published
    next(b for b in at.button if b.key == "publish_all").click().run()
    ok(at)
    assert {m.label: m.value for m in at.metric}["Published"] == "1"
    assert env["deps"].storage.decision_meta(sid_a)["published_at"]
    assert env["deps"].storage.decision_meta(sid_b) is None
    per_q = at.dataframe[0].value
    assert per_q["question"].tolist() == ["Q1", "Q2", "Q3"] and per_q["average"].tolist() == [3.0, 2.0, 1.0]
    assert len(at.get("arrow_vega_lite_chart")) == 1


def test_summary_lists_students_who_have_not_submitted(env):
    at = page("results", env["auth"].start_session(env["teacher"].user), assignment=AID)
    ok(at)
    assert {m.label: m.value for m in at.metric}["Submitted"] == "0"
    assert any("No finalised results yet" in i.value for i in at.info)
    shown = " ".join(m.value for m in at.markdown)
    assert "Asha" in shown and "Ben" in shown



@pytest.mark.parametrize("name", ["results", "integrity", "teacher_review", "extraction_review"])
def test_assignment_without_rubric_shows_a_note_instead_of_crashing(env, name):
    at = page(name, env["auth"].start_session(env["teacher"].user), assignment="draft_hw")
    ok(at)
    assert any("no rubric yet" in i.value for i in at.info)
