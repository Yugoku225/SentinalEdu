"""R3: classes, join codes, assignments (SENTINELEDU_TASKS.md Phase 10)."""
from datetime import datetime, timedelta, timezone

import pytest

from sentineledu.services.auth import AuthError, AuthService
from sentineledu.services.courses import JOIN_ALPHABET, CourseError, CourseService
from sentineledu.services.storage import NotFoundError, Storage
from wf_helpers import PAGE, RUBRIC


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


@pytest.fixture
def env(tmp_path):
    storage = Storage(storage_dir=tmp_path / "s")
    clock = Clock()
    auth = AuthService(storage, clock=clock)
    courses = CourseService(storage, clock=clock)
    teacher = auth.create_user("t@school.org", "teacher pass", "Ms Rao", "teacher")
    return storage, auth, courses, teacher, clock


def test_class_join_code_and_registration(env):
    storage, auth, courses, teacher, _ = env
    k = courses.create_class(teacher.user_id, "Biology 9A")
    assert len(k.join_code) == 8 and set(k.join_code) <= set(JOIN_ALPHABET)
    with pytest.raises(CourseError, match="join code is not valid"):
        courses.register_student(auth, "s1@school.org", "student pass", "Asha", "WRONGCOD")
    assert auth.find_by_email("s1@school.org") is None  # no account without a valid code
    spaced = f" {k.join_code[:4].lower()}-{k.join_code[4:]} "
    s1 = courses.register_student(auth, "s1@school.org", "student pass", "Asha", spaced)
    assert s1.is_student and courses.members(k.class_id) == [s1.user_id]
    assert [c.class_id for c in courses.classes_of_student(s1.user_id)] == [k.class_id]
    courses.join_class(s1.user_id, k.join_code)  # joining twice is harmless
    assert courses.members(k.class_id) == [s1.user_id]
    old = k.join_code
    new = courses.regenerate_join_code(k.class_id)
    assert new != old and courses.class_for_code(old) is None and courses.is_member(k.class_id, s1.user_id)


def test_assignment_lifecycle(env):
    storage, auth, courses, teacher, clock = env
    k = courses.create_class(teacher.user_id, "Bio")
    a = courses.create_assignment(teacher.user_id, "hw1", "Homework 1", class_id=None, instructions=" Answer all. ")
    assert a.status == "draft" and a.instructions == "Answer all." and a.owner_teacher_id == teacher.user_id
    with pytest.raises(CourseError, match="already exists"):
        courses.create_assignment(teacher.user_id, "hw1", "dup")
    with pytest.raises(CourseError, match="letters, digits"):
        courses.create_assignment(teacher.user_id, "../etc", "bad")
    with pytest.raises(CourseError, match="class"):
        courses.publish("hw1")
    courses.update_assignment("hw1", class_id=k.class_id, due_at=clock.now + timedelta(days=7), allow_late=True)
    with pytest.raises(CourseError, match="rubric"):
        courses.publish("hw1")
    storage.save_rubric(RUBRIC.model_copy(update={"assignment_id": "hw1"}))
    p = courses.publish("hw1")
    assert p.status == "published" and p.published_at == clock.now
    assert courses.list_assignments(class_ids=[k.class_id], status="published")[0].assignment_id == "hw1"
    courses.close("hw1")
    with pytest.raises(CourseError, match="closed"):
        courses.update_assignment("hw1", title="x")
    with pytest.raises(CourseError):
        courses.close("hw1")
    assert courses.reopen("hw1").status == "published"
    with pytest.raises(CourseError, match="cannot be edited"):
        courses.update_assignment("hw1", status="published")
    with pytest.raises(CourseError, match="time zone"):
        courses.update_assignment("hw1", due_at=datetime(2026, 12, 1))


def test_submission_window_and_late_policy(env):
    storage, auth, courses, teacher, clock = env
    k = courses.create_class(teacher.user_id, "Bio")
    courses.create_assignment(teacher.user_id, "hw1", "HW", class_id=k.class_id, due_at=clock.now + timedelta(hours=1))
    storage.save_rubric(RUBRIC.model_copy(update={"assignment_id": "hw1"}))
    assert courses.submission_window(courses.get_assignment("hw1"))[0] is False  # draft
    courses.publish("hw1")
    assert courses.submission_window(courses.get_assignment("hw1")) == (True, False, "")
    clock.now += timedelta(hours=2)
    ok, late, why = courses.submission_window(courses.get_assignment("hw1"))
    assert (ok, late) == (False, True) and "not accepted" in why
    courses.update_assignment("hw1", allow_late=True)
    ok, late, why = courses.submission_window(courses.get_assignment("hw1"))
    assert (ok, late) == (True, True) and "marked late" in why
    courses.close("hw1")
    assert courses.submission_window(courses.get_assignment("hw1"))[0] is False


def test_staff_and_model_answer_files(env, tmp_path):
    storage, auth, courses, teacher, _ = env
    other = auth.create_user("t2@school.org", "teacher pass", "Mr Das", "teacher")
    courses.create_assignment(teacher.user_id, "hw1", "HW")
    courses.add_staff("hw1", other.user_id)
    courses.add_staff("hw1", other.user_id)
    assert courses.staff("hw1") == [other.user_id]
    courses.remove_staff("hw1", other.user_id)
    assert courses.staff("hw1") == []
    f = courses.add_model_answer_file("hw1", PAGE, "Key - Priya's copy.PDF", teacher.user_id)
    assert f.path.startswith("model_answers/hw1/") and f.path.endswith(".pdf") and "Priya" not in f.path
    assert (storage.root / f.path).read_bytes() == PAGE.read_bytes()
    assert f.original_name == "Key - Priya's copy.PDF"
    with pytest.raises(NotFoundError):
        courses.add_model_answer_file("nope", PAGE, "x.pdf", teacher.user_id)


def test_existing_rubric_only_assignments_are_adopted(env):
    storage, auth, courses, teacher, _ = env
    storage.save_rubric(RUBRIC)
    assert courses.adopt_unowned_assignments(teacher.user_id) == [RUBRIC.assignment_id]
    a = courses.get_assignment(RUBRIC.assignment_id)
    assert a.owner_teacher_id == teacher.user_id and a.status == "draft" and a.title == RUBRIC.title
    assert courses.adopt_unowned_assignments(teacher.user_id) == []
    with pytest.raises(CourseError, match="already exists"):
        courses.create_assignment(teacher.user_id, RUBRIC.assignment_id, "again")


def test_rubric_only_id_cannot_be_reused_before_adoption(env):
    storage, auth, courses, teacher, _ = env
    storage.save_rubric(RUBRIC)
    with pytest.raises(CourseError, match="already exists"):
        courses.create_assignment(teacher.user_id, RUBRIC.assignment_id, "clash")


def test_first_teacher_from_cli_adopts_existing_assignments(tmp_path, monkeypatch, capsys):
    import io
    import json
    from sentineledu.cli import main
    root = tmp_path / "cli"
    Storage(storage_dir=root).save_rubric(RUBRIC)
    monkeypatch.setenv("STORAGE_DIR", str(root))
    monkeypatch.setenv("OFFLINE_MODE", "true")
    monkeypatch.setattr("sys.stdin", io.StringIO("teacher pass\n"))
    assert main(["create-teacher", "--email", "t@school.org", "--name", "T", "--password-stdin"]) == 0
    assert json.loads(capsys.readouterr().out)["adopted_assignments"] == [RUBRIC.assignment_id]
    monkeypatch.setattr("sys.stdin", io.StringIO("teacher pass\n"))
    assert main(["create-teacher", "--email", "t2@school.org", "--name", "T2", "--password-stdin"]) == 0
    assert json.loads(capsys.readouterr().out)["adopted_assignments"] == []
