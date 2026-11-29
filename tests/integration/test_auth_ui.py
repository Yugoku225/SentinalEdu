"""R5: login, registration and role-based navigation (SENTINELEDU_TASKS.md Phase 10)."""
import pytest
from streamlit.testing.v1 import AppTest

from sentineledu.config import PROJECT_ROOT
from sentineledu.services.auth import AuthService
from sentineledu.services.courses import CourseService
from sentineledu.ui import state
from wf_helpers import make_deps

APP = str(PROJECT_ROOT / "streamlit_app.py")
PAGES = PROJECT_ROOT / "sentineledu" / "ui" / "pages"
TEACHER_ONLY = ["teacher_home", "assignments", "submit", "extraction_review", "teacher_review", "integrity", "results"]
STUDENT_ONLY = ["student_assignments", "student_results"]


@pytest.fixture
def env(tmp_path):
    deps = make_deps(tmp_path)
    state.DEPS_FACTORY = lambda: deps
    auth = AuthService(deps.storage)
    courses = CourseService(deps.storage)
    teacher = auth.create_user("t@school.org", "teacher pass", "Ms Rao", "teacher")
    klass = courses.create_class(teacher.user_id, "Bio 9A")
    student = courses.register_student(auth, "s@school.org", "student pass", "Asha", klass.join_code)
    yield dict(deps=deps, auth=auth, teacher=teacher, student=student, klass=klass)
    state.DEPS_FACTORY = None


def app(token=None):
    at = AppTest.from_file(APP, default_timeout=120)
    if token:
        at.session_state["auth_token"] = token
    return at.run()


def page(name, token=None):
    at = AppTest.from_file(str(PAGES / f"{name}.py"), default_timeout=120)
    if token:
        at.session_state["auth_token"] = token
    return at.run()


def titles(at):
    return [t.value for t in at.title]


def test_logged_out_sees_only_the_login_page(env):
    at = app()
    assert not at.exception
    assert titles(at) == ["SentinelEdu"] and [t.label for t in at.tabs] == ["Log in", "I'm a new student"]
    assert not at.sidebar.button  # no logout button, no account box


@pytest.mark.parametrize("name", TEACHER_ONLY + STUDENT_ONLY)
def test_every_page_refuses_anonymous_visitors(env, name):
    at = page(name)
    assert not at.exception
    assert any("Please log in" in e.value for e in at.error)
    assert not at.dataframe and not at.metric


def test_login_with_wrong_then_right_password(env):
    at = app()
    at.text_input(key="login_email").set_value("t@school.org")
    at.text_input(key="login_password").set_value("wrong password")
    next(b for b in at.button if b.label == "Log in").click().run()
    assert any("Incorrect e-mail or password" in e.value for e in at.error)
    at.text_input(key="login_password").set_value("teacher pass")
    next(b for b in at.button if b.label == "Log in").click().run()
    assert not at.exception
    assert titles(at) == ["Classes & Assignments"]
    assert at.dataframe[0].value.iloc[0]["class"] == "Bio 9A"  # the teacher's own class
    assert any(b.label == "Log out" for b in at.sidebar.button)


def test_student_registers_with_join_code_and_lands_on_student_pages(env):
    at = app()
    at.text_input(key="reg_name").set_value("Ben")
    at.text_input(key="reg_email").set_value("ben@school.org")
    at.text_input(key="reg_pw").set_value("student pass")
    at.text_input(key="reg_pw2").set_value("student pass")
    at.text_input(key="reg_code").set_value("NOTACODE")
    next(b for b in at.button if b.label == "Create account").click().run()
    assert any("join code is not valid" in e.value for e in at.error)
    at.text_input(key="reg_code").set_value(env["klass"].join_code.lower())
    next(b for b in at.button if b.label == "Create account").click().run()
    assert not at.exception
    assert titles(at) == ["My Assignments"]
    ben = env["auth"].find_by_email("ben@school.org")
    assert ben.is_student and CourseService(env["deps"].storage).is_member(env["klass"].class_id, ben.user_id)


@pytest.mark.parametrize("name", TEACHER_ONLY)
def test_student_is_stopped_on_teacher_pages(env, name):
    token = env["auth"].start_session(env["student"])
    at = page(name, token)
    assert any("teacher account" in e.value for e in at.error)
    assert not at.dataframe and not at.metric


@pytest.mark.parametrize("name", STUDENT_ONLY)
def test_teacher_is_stopped_on_student_pages(env, name):
    token = env["auth"].start_session(env["teacher"])
    at = page(name, token)
    assert any("student account" in e.value for e in at.error)


def test_navigation_matches_the_role(env):
    t = app(env["auth"].start_session(env["teacher"]))
    assert titles(t) == ["Classes & Assignments"]
    s = app(env["auth"].start_session(env["student"]))
    assert titles(s) == ["My Assignments"]


def test_logout_revokes_the_session(env):
    token = env["auth"].start_session(env["teacher"])
    at = app(token)
    next(b for b in at.sidebar.button if b.label == "Log out").click().run()
    assert titles(at) == ["SentinelEdu"]
    assert env["auth"].user_for_token(token) is None  # revoked in the database, not just forgotten


def test_revoked_or_disabled_session_is_logged_out_on_next_run(env):
    token = env["auth"].start_session(env["teacher"])
    env["auth"].set_active(env["teacher"].user_id, False)
    at = app(token)
    assert titles(at) == ["SentinelEdu"]
    assert "auth_token" not in at.session_state
