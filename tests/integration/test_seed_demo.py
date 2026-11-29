"""The demo seed (TASKS 9.6, updated for Phase 10 accounts). Offline: the agents are faked."""
import importlib.util
import re

from sentineledu.config import PROJECT_ROOT
from sentineledu.services.auth import AuthService
from sentineledu.services.storage import Storage
from sentineledu.services.student_portal import StudentPortal
from sentineledu.services.teacher_portal import TeacherPortal
from sentineledu.workflow.steps import WorkflowDeps
from fakes import FakeAgent
from wf_helpers import doc_draft, eval_draft, judge_draft


def load_seed():
    spec = importlib.util.spec_from_file_location("seed_demo", PROJECT_ROOT / "scripts" / "seed_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_seed_creates_a_demo_you_can_log_into(tmp_path, monkeypatch, capsys):
    seed = load_seed()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def fake_deps(**kw):
        return WorkflowDeps(**kw, document_agent=FakeAgent(*[doc_draft()] * 6), evaluation_agent=FakeAgent(*[eval_draft()] * 6),
                            judge_agent=FakeAgent(*[judge_draft()] * 6), use_cache=False)
    monkeypatch.setattr(seed, "WorkflowDeps", fake_deps)
    monkeypatch.setattr("sys.argv", ["seed_demo.py", "--storage-dir", str(tmp_path / "demo"), "--reset",
                                     "--teacher-password", "teacher pass 1", "--student-password", "student pass 1"])
    assert seed.main() == 0
    out = capsys.readouterr().out
    assert "demo.teacher@example.com  /  teacher pass 1" in out and "Seeded in" in out
    assert re.search(r"join code [A-Z0-9]{8}", out)

    storage = Storage(storage_dir=tmp_path / "demo")
    auth = AuthService(storage)
    teacher, _ = auth.login("demo.teacher@example.com", "teacher pass 1")
    tp = TeacherPortal(WorkflowDeps(storage=storage), teacher)
    [assignment] = tp.assignments()
    assert assignment.status == "published" and tp.rubric(assignment.assignment_id) is not None
    subs = tp.submissions(assignment.assignment_id)
    assert len(subs) == 5 and all(s.student_user_id for s in subs)
    student, _ = auth.login("s01@example.com", "student pass 1")
    mine = StudentPortal(storage, student).submissions()
    assert len(mine) == 1 and mine[0].stage == "With your teacher"
    assert seed.main() == 0  # --reset again: a clean re-seed works
