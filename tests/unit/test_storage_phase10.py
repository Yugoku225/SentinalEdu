"""R1: schema migration, WAL, safe upload names, resubmission tracking (SENTINELEDU_TASKS.md Phase 10)."""
import sqlite3
import threading

import pytest

from sentineledu.agents.document_agent import build_prompt
from sentineledu.services.documents import prepare_inputs
from sentineledu.services.storage import Storage
from wf_helpers import PAGE, RUBRIC

OLD_SCHEMA = """
CREATE TABLE submissions (submission_id TEXT PRIMARY KEY, assignment_id TEXT NOT NULL, student_ref TEXT,
    files TEXT NOT NULL, file_sha256 TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE teacher_decisions (submission_id TEXT PRIMARY KEY, reviewer TEXT NOT NULL, total REAL NOT NULL,
    judge_id TEXT, evaluation_id TEXT, payload TEXT NOT NULL, approved_at TEXT NOT NULL);
CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id TEXT NOT NULL, run_id TEXT,
    step TEXT NOT NULL, status TEXT NOT NULL, model_id TEXT, prompt_version TEXT, duration_ms INTEGER,
    detail TEXT, error TEXT, created_at TEXT NOT NULL);
INSERT INTO submissions VALUES ('old1', 'photosynthesis_basics', 'S01', '["uploads/old1/page01_x.jpg"]', 'abc',
    'PENDING_TEACHER_REVIEW', '2026-11-16T10:00:00+00:00');
INSERT INTO audit_log (submission_id, step, status, created_at) VALUES ('old1', 'evaluation', 'ok', '2026-11-16');
"""
NEW_TABLES = {"users", "auth_sessions", "classes", "class_members", "assignments", "assignment_staff",
              "model_answer_files"}


def users(store, *ids):
    with store._conn() as c:
        for uid in ids:
            c.execute("INSERT INTO users (user_id, email, display_name, role, password_hash, created_at) "
                      "VALUES (?, ?, ?, 'student', 'h', 'now')", (uid, f"{uid}@school.org", uid))


def columns(db, table):
    with sqlite3.connect(db) as c:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def test_migrates_a_pre_phase10_database_without_losing_rows(tmp_path):
    root = tmp_path / "storage"
    root.mkdir()
    with sqlite3.connect(root / "sentinel.db") as c:
        c.executescript(OLD_SCHEMA)
    store = Storage(storage_dir=root)
    sub = store.get_submission("old1")
    assert (sub.student_ref, sub.status.value, sub.student_user_id, sub.is_late, sub.attempt, sub.is_current) == \
           ("S01", "PENDING_TEACHER_REVIEW", None, False, 1, True)
    assert {"student_user_id", "is_late", "attempt", "is_current"} <= columns(root / "sentinel.db", "submissions")
    assert {"published_at", "published_by", "student_feedback"} <= columns(root / "sentinel.db", "teacher_decisions")
    assert "actor_user_id" in columns(root / "sentinel.db", "audit_log")
    with sqlite3.connect(root / "sentinel.db") as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert NEW_TABLES <= tables
    assert len(store.audit_log("old1")) == 1
    Storage(storage_dir=root)  # running the migration again is a no-op


def test_wal_mode_is_on(tmp_path):
    store = Storage(storage_dir=tmp_path / "s")
    with sqlite3.connect(store.db_path) as c:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_uploads_drop_the_original_file_name(tmp_path):
    store = Storage(storage_dir=tmp_path / "s")
    named = tmp_path / "Priya Sharma roll 23.JPG"
    named.write_bytes(PAGE.read_bytes())
    weird = tmp_path / "evil.ph p;rm -rf"
    weird.write_bytes(PAGE.read_bytes())
    sub = store.create_submission(RUBRIC.assignment_id, [named, weird])
    assert [f.rsplit("/", 1)[1] for f in sub.files] == ["page01.jpg", "page02.bin"]
    paths = store.submission_paths(sub)
    prompt = build_prompt(RUBRIC.questions, prepare_inputs(paths), [p.name for p in paths])
    assert "Priya" not in prompt and "page01.jpg" in prompt
    assert all(p.is_file() and p.parent.name == sub.submission_id for p in paths)


def test_resubmission_numbers_attempts_and_keeps_one_current(tmp_path):
    store = Storage(storage_dir=tmp_path / "s")
    users(store, "stu1", "stu2")
    a1 = store.create_submission("hw1", [PAGE], student_user_id="stu1")
    a2 = store.create_submission("hw1", [PAGE], student_user_id="stu1", is_late=True)
    other = store.create_submission("hw1", [PAGE], student_user_id="stu2")
    elsewhere = store.create_submission("hw2", [PAGE], student_user_id="stu1")
    anon = store.create_submission("hw1", [PAGE])
    got = {s.submission_id: s for s in store.list_submissions()}
    assert (got[a1.submission_id].attempt, got[a1.submission_id].is_current) == (1, False)
    assert (got[a2.submission_id].attempt, got[a2.submission_id].is_current, got[a2.submission_id].is_late) == (2, True, True)
    assert got[other.submission_id].is_current and got[elsewhere.submission_id].is_current
    assert got[anon.submission_id].student_user_id is None and got[anon.submission_id].is_current


def test_concurrent_writers_do_not_fail(tmp_path):
    store = Storage(storage_dir=tmp_path / "s")
    users(store, *[f"stu{n}" for n in range(8)])
    errors = []

    def work(n):
        try:
            for _ in range(5):
                sub = store.create_submission("hw1", [PAGE], student_user_id=f"stu{n}")
                store.log_step(sub.submission_id, "test", "ok")
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    subs = store.list_submissions("hw1")
    assert len(subs) == 40 and sum(s.is_current for s in subs) == 8


def test_submission_must_reference_a_real_student(tmp_path):
    store = Storage(storage_dir=tmp_path / "s")
    with pytest.raises(sqlite3.IntegrityError):
        store.create_submission("hw1", [PAGE], student_user_id="ghost")
    uploads = store.root / "uploads"
    assert not uploads.exists() or not any(uploads.iterdir())  # the copied files were removed again


def test_new_tables_enforce_their_constraints(tmp_path):
    store = Storage(storage_dir=tmp_path / "s")
    with store._conn() as c:
        c.execute("INSERT INTO users (user_id, email, display_name, role, password_hash, created_at) "
                  "VALUES ('u1', 'a@school.org', 'A', 'teacher', 'h', 'now')")
    with pytest.raises(sqlite3.IntegrityError):
        with store._conn() as c:  # e-mail is unique regardless of case
            c.execute("INSERT INTO users (user_id, email, display_name, role, password_hash, created_at) "
                      "VALUES ('u2', 'A@School.org', 'B', 'student', 'h', 'now')")
    with pytest.raises(sqlite3.IntegrityError):
        with store._conn() as c:
            c.execute("INSERT INTO users (user_id, email, display_name, role, password_hash, created_at) "
                      "VALUES ('u3', 'c@school.org', 'C', 'admin', 'h', 'now')")
    with pytest.raises(sqlite3.IntegrityError):
        with store._conn() as c:  # foreign keys are enforced
            c.execute("INSERT INTO classes (class_id, name, owner_teacher_id, join_code, created_at) "
                      "VALUES ('c1', 'X', 'nobody', 'CODE1', 'now')")
