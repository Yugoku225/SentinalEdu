"""R6: teacher assignment editor and rubric page (SENTINELEDU_TASKS.md Phase 10)."""
import json
from datetime import datetime, timezone

import pytest
from streamlit.testing.v1 import AppTest

from sentineledu.config import PROJECT_ROOT
from sentineledu.services.auth import AuthService
from sentineledu.services.courses import CourseService
from sentineledu.services.rubric import from_simple_model_answer
from sentineledu.ui import state
from wf_helpers import RUBRIC, make_deps

PAGES = PROJECT_ROOT / "sentineledu" / "ui" / "pages"
ANSWERS_2Q = [("Q1", "Define osmosis.", 3.0, "Osmosis is the movement of water across a partially permeable membrane."),
              ("Q2", "Name the site of respiration.", 2.0, "Respiration happens in the mitochondria.")]


@pytest.fixture
def env(tmp_path):
    deps = make_deps(tmp_path, store_rubric=False)
    state.DEPS_FACTORY = lambda: deps
    auth = AuthService(deps.storage)
    t = auth.create_user("t@school.org", "teacher pass", "Ms Rao", "teacher")
    other = auth.create_user("o@school.org", "teacher pass", "Mr Other", "teacher")
    yield dict(deps=deps, auth=auth, courses=CourseService(deps.storage), t=t, other=other,
               token=auth.start_session(t), other_token=auth.start_session(other))
    state.DEPS_FACTORY = None


def page(name, token, **query):
    at = AppTest.from_file(str(PAGES / f"{name}.py"), default_timeout=120)
    at.session_state["auth_token"] = token
    for k, v in query.items():
        at.query_params[k] = v
    return at.run()


def button(at, label):
    return next(b for b in at.button if b.label == label)


def ok(at):
    assert not at.exception, [e.value for e in at.exception]


def test_create_class_shows_join_code(env):
    at = page("teacher_home", env["token"])
    ok(at)
    assert any("Create a class first" in i.value for i in at.info)
    form_input = next(t for t in at.text_input if t.label == "New class name")
    form_input.set_value("Biology 9A")
    button(at, "Create class").click().run()
    ok(at)
    k = env["courses"].classes_owned_by(env["t"].user_id)[0]
    assert any(k.join_code in s.value for s in at.success)
    assert at.dataframe[0].value.iloc[0]["join code"] == k.join_code


def test_new_assignment_warns_on_duplicate_and_creates_a_draft(env):
    env["courses"].create_class(env["t"].user_id, "Bio")
    at = page("teacher_home", env["token"])
    assert any("New assignment" in m.value for m in at.markdown)  # no assignments yet: form open
    at.text_input(key="na_id").set_value("bio unit 2").run()
    assert any("may only contain" in w.value for w in at.warning)
    assert button(at, "Create").disabled
    at.text_input(key="na_id").set_value("bio_unit2")
    at.text_input(key="na_title").set_value("Unit 2 quiz")
    at.text_area(key="na_instructions").set_value("Answer in full sentences.").run()
    button(at, "Create").click().run()
    ok(at)
    a = env["courses"].get_assignment("bio_unit2")
    assert (a.status, a.title, a.instructions, a.owner_teacher_id) == ("draft", "Unit 2 quiz", "Answer in full sentences.", env["t"].user_id)
    at = page("teacher_home", env["token"])  # fresh page, as after navigating back
    assert "bio_unit2" in at.dataframe[-1].value["id"].tolist()
    button(at, "➕ New assignment").click().run()
    at.text_input(key="na_id").set_value("bio_unit2").run()
    assert any("already exists" in w.value for w in at.warning)  # shown while typing
    assert button(at, "Create").disabled


def test_rubric_page_creates_the_rubric_for_the_selected_assignment(env):
    env["courses"].create_assignment(env["t"].user_id, "bio_unit2", "Unit 2 quiz")
    at = page("assignments", env["token"])
    ok(at)
    assert any("no rubric yet" in w.value for w in at.warning)
    prefix = "rub_bio_unit2"
    at.number_input(key=f"{prefix}_n").set_value(2).run()
    for i, (qid, prompt, marks, model) in enumerate(ANSWERS_2Q):
        at.text_input(key=f"{prefix}_qid_{i}").set_value(qid)
        at.text_input(key=f"{prefix}_prompt_{i}").set_value(prompt)
        at.number_input(key=f"{prefix}_marks_{i}").set_value(marks)
        at.text_area(key=f"{prefix}_model_{i}").set_value(model)
    button(at, "Save rubric").click().run()
    ok(at)
    saved = env["deps"].storage.get_rubric("bio_unit2")
    expected = [from_simple_model_answer(m, mk, assignment_id="bio_unit2", question_id=q, prompt=p).questions[0]
                for q, p, mk, m in ANSWERS_2Q]
    assert saved.questions == expected and saved.version == 1 and saved.title == "Unit 2 quiz"
    assert any("Saved rubric version 1" in s.value for s in at.success)


def test_rubric_json_must_be_for_the_selected_assignment_and_valid(env):
    env["courses"].create_assignment(env["t"].user_id, "bio_unit2", "Unit 2 quiz")
    at = page("assignments", env["token"])
    key = "rub_bio_unit2_json_text"
    at.text_area(key=key).set_value(RUBRIC.model_dump_json())  # assignment_id photosynthesis_basics
    button(at, "Validate and save").click().run()
    assert any("not **bio_unit2**" in e.value for e in at.error)
    bad = json.loads(RUBRIC.model_dump_json()) | {"assignment_id": "bio_unit2"}
    bad["questions"][0]["max_marks"] = 99
    at.text_area(key=key).set_value(json.dumps(bad))
    button(at, "Validate and save").click().run()
    assert any("add up to 3" in e.value for e in at.error)
    good = json.loads(RUBRIC.model_dump_json()) | {"assignment_id": "bio_unit2"}
    at.text_area(key=key).set_value(json.dumps(good))
    button(at, "Validate and save").click().run()
    ok(at)
    assert env["deps"].storage.get_rubric("bio_unit2").max_total == 7


def test_publish_needs_class_and_rubric_then_edit_and_close(env):
    k = env["courses"].create_class(env["t"].user_id, "Bio")
    env["courses"].create_assignment(env["t"].user_id, "hw", "Homework")
    at = page("teacher_home", env["token"])
    assert button(at, "Publish to students").disabled
    env["deps"].storage.save_rubric(RUBRIC.model_copy(update={"assignment_id": "hw"}))
    at = page("teacher_home", env["token"])
    assert button(at, "Publish to students").disabled  # still no class
    edit_class = next(sb for sb in at.selectbox if sb.label == "Class" and "No class yet" in sb.options)
    edit_class.set_value(k.class_id)
    next(t for t in at.text_area if t.label == "Instructions for students").set_value("Show your working.")
    next(c for c in at.checkbox if c.label == "No deadline").uncheck()
    next(d for d in at.date_input if d.label == "Due date").set_value(datetime(2030, 1, 15).date())
    next(c for c in at.checkbox if c.label.startswith("Accept late")).check()
    button(at, "Save changes").click().run()
    ok(at)
    a = env["courses"].get_assignment("hw")
    assert a.class_id == k.class_id and a.instructions == "Show your working." and a.allow_late
    assert a.due_at is not None and a.due_at.astimezone(timezone.utc).year == 2030
    button(at, "Publish to students").click().run()
    ok(at)
    assert env["courses"].get_assignment("hw").status == "published"
    button(at, "Close (stop uploads)").click().run()
    assert env["courses"].get_assignment("hw").status == "closed"


def test_co_teacher_by_email(env):
    env["courses"].create_assignment(env["t"].user_id, "hw", "Homework")
    at = page("teacher_home", env["token"])
    at.text_input(key="co_hw").set_value("o@school.org")
    button(at, "Add co-teacher").click().run()
    ok(at)
    assert env["courses"].staff("hw") == [env["other"].user_id]
    other_view = page("teacher_home", env["other_token"])
    assert "hw" in other_view.dataframe[0].value["id"].tolist()
    assert not any(b.label == "Add co-teacher" for b in other_view.button)  # only the owner adds co-teachers


def test_other_teachers_see_nothing_of_mine(env):
    env["courses"].create_class(env["t"].user_id, "Mine")
    env["courses"].create_assignment(env["t"].user_id, "hw", "Homework")
    at = page("teacher_home", env["other_token"])
    ok(at)
    assert not at.dataframe  # no classes, no assignments
    rub = page("assignments", env["other_token"], assignment="hw")  # even with the id in the URL
    assert any("no assignments yet" in i.value for i in rub.info)


@pytest.mark.parametrize("name", ["submit", "extraction_review", "teacher_review", "integrity", "results", "assignments"])
def test_another_teacher_gets_nothing_even_with_ids_in_the_url(env, name):
    """R9: the pages only list what the logged-in teacher manages; ids in the URL are not trusted."""
    from sentineledu.services.teacher_portal import TeacherPortal
    from wf_helpers import PAGE
    owner = TeacherPortal(env["deps"], env["t"])
    owner.create_assignment("hw", "Homework")
    owner.save_rubric("hw", RUBRIC.model_copy(update={"assignment_id": "hw"}))
    sid = env["deps"].storage.create_submission("hw", [PAGE], student_ref="paper copy").submission_id
    at = page(name, env["other_token"], assignment="hw", submission=sid)
    ok(at)
    shown = " ".join(str(df.value.to_dict()) for df in at.dataframe) + " ".join(m.value for m in at.markdown)
    assert sid not in shown and "Homework" not in shown
    assert any("no assignments yet" in i.value for i in at.info)
