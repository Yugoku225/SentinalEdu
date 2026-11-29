"""SQLite + local-file persistence (ARCHITECTURE §8, DECISIONS D-12).

Phase 3: submissions and versioned extractions. Phase 4: rubric versions and evaluation runs. Phase 5: judge reports. Phase 6: status guards, teacher decisions, audit log. Phase 7: integrity flags.
Uploaded originals and earlier extraction versions are never overwritten.
"""
import hashlib
import json
import re
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Sequence

from sentineledu.config import Settings, get_settings
from sentineledu.schemas.evaluation import EvaluationResult
from sentineledu.schemas.extraction import ExtractedSubmission
from sentineledu.schemas.integrity import IntegrityFlag
from sentineledu.schemas.judge import JudgeReport
from sentineledu.schemas.review import TeacherDecision
from sentineledu.schemas.rubric import Rubric
from sentineledu.schemas.submission import Submission, SubmissionStatus

_SCHEMA = """
CREATE TABLE IF NOT EXISTS submissions (
    submission_id TEXT PRIMARY KEY,
    assignment_id TEXT NOT NULL,
    student_ref   TEXT,
    files         TEXT NOT NULL,          -- JSON list of paths relative to storage_dir
    file_sha256   TEXT NOT NULL,
    status        TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_submissions_assignment ON submissions(assignment_id);
CREATE INDEX IF NOT EXISTS idx_submissions_sha ON submissions(assignment_id, file_sha256);

CREATE TABLE IF NOT EXISTS extractions (
    submission_id TEXT NOT NULL REFERENCES submissions(submission_id),
    version       INTEGER NOT NULL,
    engine        TEXT NOT NULL,
    corrected_by  TEXT,
    payload       TEXT NOT NULL,          -- ExtractedSubmission JSON
    created_at    TEXT NOT NULL,
    PRIMARY KEY (submission_id, version)
);

CREATE TABLE IF NOT EXISTS rubrics (
    assignment_id TEXT NOT NULL,
    version       INTEGER NOT NULL,
    title         TEXT NOT NULL,
    payload       TEXT NOT NULL,          -- Rubric JSON
    created_at    TEXT NOT NULL,
    PRIMARY KEY (assignment_id, version)
);

CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id      TEXT PRIMARY KEY,
    submission_id      TEXT NOT NULL REFERENCES submissions(submission_id),
    extraction_version INTEGER NOT NULL,
    model_id           TEXT NOT NULL,
    prompt_version     TEXT NOT NULL,
    total              REAL NOT NULL,
    payload            TEXT NOT NULL,     -- EvaluationResult JSON
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evaluations_submission ON evaluations(submission_id, created_at);

CREATE TABLE IF NOT EXISTS judge_reports (
    judge_id       TEXT PRIMARY KEY,
    submission_id  TEXT NOT NULL REFERENCES submissions(submission_id),
    evaluation_id  TEXT,
    model_id       TEXT NOT NULL,
    recommended_total REAL NOT NULL,
    payload        TEXT NOT NULL,         -- JudgeReport JSON
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_judge_submission ON judge_reports(submission_id, created_at);

CREATE TABLE IF NOT EXISTS teacher_decisions (
    submission_id TEXT PRIMARY KEY REFERENCES submissions(submission_id),
    reviewer      TEXT NOT NULL,
    total         REAL NOT NULL,
    judge_id      TEXT,
    evaluation_id TEXT,
    payload       TEXT NOT NULL,          -- TeacherDecision JSON
    approved_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id  TEXT NOT NULL,
    run_id         TEXT,
    step           TEXT NOT NULL,
    status         TEXT NOT NULL,         -- ok | skipped | stopped | error | fallback
    model_id       TEXT,
    prompt_version TEXT,
    duration_ms    INTEGER,
    detail         TEXT,
    error          TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_submission ON audit_log(submission_id, id);

CREATE TABLE IF NOT EXISTS integrity_flags (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id       TEXT NOT NULL,
    submission_id       TEXT NOT NULL,
    other_submission_id TEXT NOT NULL,
    code                TEXT NOT NULL,
    question_id         TEXT,
    payload             TEXT NOT NULL,     -- IntegrityFlag JSON
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_integrity_submission ON integrity_flags(submission_id);
CREATE INDEX IF NOT EXISTS idx_integrity_other ON integrity_flags(other_submission_id);

-- Phase 10: accounts, classes and assignments (DECISIONS D-30)
CREATE TABLE IF NOT EXISTS users (
    user_id       TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('teacher', 'student')),
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    is_active     INTEGER NOT NULL DEFAULT 1,
    failed_logins INTEGER NOT NULL DEFAULT 0,
    locked_until  TEXT
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,           -- SHA-256 of the token; the token itself is never stored
    user_id    TEXT NOT NULL REFERENCES users(user_id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON auth_sessions(user_id);

CREATE TABLE IF NOT EXISTS classes (
    class_id         TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    owner_teacher_id TEXT NOT NULL REFERENCES users(user_id),
    join_code        TEXT NOT NULL UNIQUE,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS class_members (
    class_id   TEXT NOT NULL REFERENCES classes(class_id),
    student_id TEXT NOT NULL REFERENCES users(user_id),
    joined_at  TEXT NOT NULL,
    PRIMARY KEY (class_id, student_id)
);

CREATE TABLE IF NOT EXISTS assignments (
    assignment_id        TEXT PRIMARY KEY,
    class_id             TEXT REFERENCES classes(class_id),
    owner_teacher_id     TEXT REFERENCES users(user_id),
    title                TEXT NOT NULL,
    instructions         TEXT NOT NULL DEFAULT '',
    due_at               TEXT,
    allow_late           INTEGER NOT NULL DEFAULT 0,
    status               TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published', 'closed')),
    published_at         TEXT,
    results_published_at TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assignment_staff (
    assignment_id TEXT NOT NULL REFERENCES assignments(assignment_id),
    teacher_id    TEXT NOT NULL REFERENCES users(user_id),
    PRIMARY KEY (assignment_id, teacher_id)
);

CREATE TABLE IF NOT EXISTS account_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT,                       -- NULL when the e-mail matched no account
    email      TEXT NOT NULL,
    event      TEXT NOT NULL,              -- registered | login_ok | login_failed | locked | logout | password_changed ...
    detail     TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_account_events_user ON account_events(user_id, id);

CREATE TABLE IF NOT EXISTS model_answer_files (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    assignment_id TEXT NOT NULL REFERENCES assignments(assignment_id),
    path          TEXT NOT NULL,           -- relative to storage_dir
    original_name TEXT NOT NULL,
    uploaded_by   TEXT REFERENCES users(user_id),
    uploaded_at   TEXT NOT NULL
);
"""


# Columns added after a table first shipped. Applied with ALTER TABLE on existing databases (D-30).
_ADDED_COLUMNS = {
    "submissions": {
        "student_user_id": "TEXT REFERENCES users(user_id)",
        "is_late": "INTEGER NOT NULL DEFAULT 0",
        "attempt": "INTEGER NOT NULL DEFAULT 1",
        "is_current": "INTEGER NOT NULL DEFAULT 1",
    },
    "teacher_decisions": {
        "published_at": "TEXT",
        "published_by": "TEXT",
        "student_feedback": "TEXT",  # JSON: teacher-edited feedback shown to the student
    },
    "audit_log": {
        "actor_user_id": "TEXT",
    },
}
_POST_MIGRATION_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_submissions_student ON submissions(student_user_id, assignment_id);
"""
SAFE_SUFFIX = re.compile(r"\.[a-z0-9]{1,5}")


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    conn.executescript(_POST_MIGRATION_INDEXES)


class NotFoundError(KeyError):
    pass


class IllegalTransitionError(ValueError):
    """A status change the lifecycle does not allow (ARCHITECTURE §3.1)."""


class FinalizationError(ValueError):
    """The teacher decision cannot finalise this submission (the message says why)."""


_S = SubmissionStatus
# FINALIZED is deliberately absent as a target: only Storage.finalize() can reach it.
ALLOWED_TRANSITIONS: dict[SubmissionStatus, frozenset[SubmissionStatus]] = {
    _S.UPLOADED: frozenset({_S.EXTRACTED, _S.FAILED}),
    _S.EXTRACTED: frozenset({_S.NEEDS_EXTRACTION_REVIEW, _S.EVALUATED}),
    _S.NEEDS_EXTRACTION_REVIEW: frozenset({_S.EXTRACTED}),
    _S.EVALUATED: frozenset({_S.PENDING_TEACHER_REVIEW, _S.EXTRACTED}),  # EXTRACTED: re-evaluate
    _S.PENDING_TEACHER_REVIEW: frozenset({_S.EXTRACTED}),  # teacher corrects the text or asks for re-evaluation
    _S.FAILED: frozenset({_S.UPLOADED}),  # retry
    _S.FINALIZED: frozenset(),
}


def sha256_files(paths: Sequence[Path]) -> str:
    """Hash of the files' bytes, in order. Same pages in the same order -> same hash."""
    outer = hashlib.sha256()
    for p in paths:
        outer.update(hashlib.sha256(Path(p).read_bytes()).digest())
    return outer.hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Storage:
    def __init__(self, settings: Settings | None = None, *, storage_dir: Path | None = None):
        self.root = Path(storage_dir or (settings or get_settings()).storage_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "sentinel.db"
        with self._conn() as c:
            c.execute("PRAGMA journal_mode = WAL")  # readers do not block the writer (several users, D-30)
            c.executescript(_SCHEMA)
            _migrate(c)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15)  # wait for a busy writer instead of failing
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def path(self, relative: str) -> Path:
        return self.root / relative

    # --- submissions -------------------------------------------------------

    def create_submission(self, assignment_id: str, files: Sequence[Path | str],
                          student_ref: str | None = None, *, student_user_id: str | None = None,
                          is_late: bool = False) -> Submission:
        """Copy the uploaded files into storage/uploads/<submission_id>/ and record the submission.

        Files are stored as pageNN.<ext>: the original file name is dropped, so it can never reach
        Gemini prompts or the file system unsanitised (D-30). When a student account resubmits to the
        same assignment, the earlier attempt stops being current, in the same transaction.
        """
        sources = [Path(f) for f in files]
        if not sources:
            raise ValueError("a submission needs at least one file")
        missing = [str(p) for p in sources if not p.is_file()]
        if missing:
            raise FileNotFoundError(f"missing upload(s): {missing}")

        submission_id = uuid.uuid4().hex[:12]
        upload_dir = self.root / "uploads" / submission_id
        upload_dir.mkdir(parents=True)
        stored = []
        for page, src in enumerate(sources, start=1):
            suffix = src.suffix.lower()
            dest = upload_dir / f"page{page:02d}{suffix if SAFE_SUFFIX.fullmatch(suffix) else '.bin'}"
            shutil.copyfile(src, dest)
            stored.append(str(dest.relative_to(self.root)))

        try:
            return self._insert_submission(submission_id, assignment_id, student_ref, stored, student_user_id, is_late)
        except Exception:
            shutil.rmtree(upload_dir, ignore_errors=True)  # no orphaned files when the database refuses the row
            raise

    def _insert_submission(self, submission_id: str, assignment_id: str, student_ref: str | None, stored: list[str],
                           student_user_id: str | None, is_late: bool) -> Submission:
        with self._conn() as c:
            attempt = 1
            if student_user_id:
                (prev,) = c.execute("SELECT COALESCE(MAX(attempt), 0) FROM submissions "
                                    "WHERE assignment_id = ? AND student_user_id = ?",
                                    (assignment_id, student_user_id)).fetchone()
                attempt = prev + 1
                c.execute("UPDATE submissions SET is_current = 0 WHERE assignment_id = ? AND student_user_id = ?",
                          (assignment_id, student_user_id))
            sub = Submission(submission_id=submission_id, assignment_id=assignment_id, student_ref=student_ref,
                             files=stored, file_sha256=sha256_files([self.path(f) for f in stored]),
                             student_user_id=student_user_id, is_late=is_late, attempt=attempt, is_current=True)
            c.execute(
                "INSERT INTO submissions (submission_id, assignment_id, student_ref, files, file_sha256, status, "
                "created_at, student_user_id, is_late, attempt, is_current) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sub.submission_id, sub.assignment_id, sub.student_ref, json.dumps(sub.files), sub.file_sha256,
                 sub.status.value, sub.created_at.isoformat(), sub.student_user_id, int(sub.is_late), sub.attempt,
                 int(sub.is_current)),
            )
        return sub

    def get_submission(self, submission_id: str) -> Submission:
        with self._conn() as c:
            row = c.execute("SELECT * FROM submissions WHERE submission_id = ?", (submission_id,)).fetchone()
        if row is None:
            raise NotFoundError(submission_id)
        return Submission(**{**dict(row), "files": json.loads(row["files"])})

    def submission_paths(self, submission: Submission) -> list[Path]:
        return [self.path(f) for f in submission.files]

    def set_status(self, submission_id: str, status: SubmissionStatus) -> SubmissionStatus:
        """Move a submission to `status` if the lifecycle allows it; setting the current status is a no-op.

        Returns the previous status. FINALIZED can only be reached through finalize().
        """
        status = SubmissionStatus(status)
        current = self.get_submission(submission_id).status  # raises NotFoundError
        if status == current:
            return current
        if status == SubmissionStatus.FINALIZED:
            raise IllegalTransitionError("FINALIZED can only be set by finalize() with a TeacherDecision")
        if status not in ALLOWED_TRANSITIONS[current]:
            raise IllegalTransitionError(f"{submission_id}: {current.value} -> {status.value} is not allowed")
        with self._conn() as c:
            cur = c.execute("UPDATE submissions SET status = ? WHERE submission_id = ? AND status = ?",
                            (status.value, submission_id, current.value))
        if cur.rowcount != 1:
            raise IllegalTransitionError(f"{submission_id} changed status concurrently; retry")
        return current

    def list_submissions(self, assignment_id: str | None = None) -> list[Submission]:
        with self._conn() as c:
            if assignment_id is None:
                rows = c.execute("SELECT * FROM submissions ORDER BY created_at").fetchall()
            else:
                rows = c.execute("SELECT * FROM submissions WHERE assignment_id = ? ORDER BY created_at",
                                 (assignment_id,)).fetchall()
        return [Submission(**{**dict(r), "files": json.loads(r["files"])}) for r in rows]

    # --- extractions -------------------------------------------------------

    def save_extraction(self, extraction: ExtractedSubmission) -> ExtractedSubmission:
        """Store as the next version for its submission and return it with that version number."""
        self.get_submission(extraction.submission_id)  # raises if unknown
        with self._conn() as c:
            (latest,) = c.execute("SELECT COALESCE(MAX(version), 0) FROM extractions WHERE submission_id = ?",
                                  (extraction.submission_id,)).fetchone()
            saved = extraction.model_copy(update={"version": latest + 1})
            c.execute(
                "INSERT INTO extractions (submission_id, version, engine, corrected_by, payload, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (saved.submission_id, saved.version, saved.engine, saved.corrected_by,
                 saved.model_dump_json(), _now()),
            )
        return saved

    def get_extraction(self, submission_id: str, version: int | None = None) -> ExtractedSubmission:
        """A specific version, or the latest one if `version` is None."""
        with self._conn() as c:
            if version is None:
                row = c.execute("SELECT payload FROM extractions WHERE submission_id = ? "
                                "ORDER BY version DESC LIMIT 1", (submission_id,)).fetchone()
            else:
                row = c.execute("SELECT payload FROM extractions WHERE submission_id = ? AND version = ?",
                                (submission_id, version)).fetchone()
        if row is None:
            raise NotFoundError(f"{submission_id} v{version or 'latest'}")
        return ExtractedSubmission.model_validate_json(row["payload"])

    def latest_extraction(self, submission_id: str) -> ExtractedSubmission | None:
        try:
            return self.get_extraction(submission_id)
        except NotFoundError:
            return None

    def list_extraction_versions(self, submission_id: str) -> list[int]:
        with self._conn() as c:
            rows = c.execute("SELECT version FROM extractions WHERE submission_id = ? ORDER BY version",
                             (submission_id,)).fetchall()
        return [r["version"] for r in rows]

    # --- rubrics -----------------------------------------------------------

    def save_rubric(self, rubric: Rubric) -> Rubric:
        """Store as the next version for its assignment and return it with that version number."""
        with self._conn() as c:
            (latest,) = c.execute("SELECT COALESCE(MAX(version), 0) FROM rubrics WHERE assignment_id = ?",
                                  (rubric.assignment_id,)).fetchone()
            saved = rubric.model_copy(update={"version": latest + 1})
            c.execute("INSERT INTO rubrics (assignment_id, version, title, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                      (saved.assignment_id, saved.version, saved.title, saved.model_dump_json(), _now()))
        return saved

    def get_rubric(self, assignment_id: str, version: int | None = None) -> Rubric:
        with self._conn() as c:
            if version is None:
                row = c.execute("SELECT payload FROM rubrics WHERE assignment_id = ? ORDER BY version DESC LIMIT 1",
                                (assignment_id,)).fetchone()
            else:
                row = c.execute("SELECT payload FROM rubrics WHERE assignment_id = ? AND version = ?",
                                (assignment_id, version)).fetchone()
        if row is None:
            raise NotFoundError(f"rubric {assignment_id} v{version or 'latest'}")
        return Rubric.model_validate_json(row["payload"])

    def list_assignments(self) -> list[str]:
        with self._conn() as c:
            rows = c.execute("SELECT DISTINCT assignment_id FROM rubrics ORDER BY assignment_id").fetchall()
        return [r["assignment_id"] for r in rows]

    # --- evaluations -------------------------------------------------------

    def save_evaluation(self, evaluation: EvaluationResult) -> EvaluationResult:
        """Append a grading run (never overwrites earlier runs) and return it with its evaluation_id."""
        self.get_submission(evaluation.submission_id)  # raises if unknown
        saved = evaluation.model_copy(update={"evaluation_id": uuid.uuid4().hex[:12]})
        with self._conn() as c:
            c.execute(
                "INSERT INTO evaluations (evaluation_id, submission_id, extraction_version, model_id, prompt_version, total, payload, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (saved.evaluation_id, saved.submission_id, saved.extraction_version, saved.model_id,
                 saved.prompt_version, saved.total, saved.model_dump_json(), _now()),
            )
        return saved

    def get_evaluation(self, evaluation_id: str) -> EvaluationResult:
        with self._conn() as c:
            row = c.execute("SELECT payload FROM evaluations WHERE evaluation_id = ?", (evaluation_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"evaluation {evaluation_id}")
        return EvaluationResult.model_validate_json(row["payload"])

    def latest_evaluation(self, submission_id: str) -> EvaluationResult | None:
        with self._conn() as c:
            row = c.execute("SELECT payload FROM evaluations WHERE submission_id = ? "
                            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (submission_id,)).fetchone()
        return EvaluationResult.model_validate_json(row["payload"]) if row else None

    def list_evaluations(self, submission_id: str) -> list[EvaluationResult]:
        with self._conn() as c:
            rows = c.execute("SELECT payload FROM evaluations WHERE submission_id = ? ORDER BY created_at, rowid",
                             (submission_id,)).fetchall()
        return [EvaluationResult.model_validate_json(r["payload"]) for r in rows]

    # --- judge reports -----------------------------------------------------

    def save_judge_report(self, report: JudgeReport) -> JudgeReport:
        self.get_submission(report.submission_id)  # raises if unknown
        saved = report.model_copy(update={"judge_id": uuid.uuid4().hex[:12]})
        with self._conn() as c:
            c.execute(
                "INSERT INTO judge_reports (judge_id, submission_id, evaluation_id, model_id, recommended_total, payload, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (saved.judge_id, saved.submission_id, saved.evaluation_id, saved.model_id,
                 saved.recommended_total, saved.model_dump_json(), _now()),
            )
        return saved

    def get_judge_report(self, judge_id: str) -> JudgeReport:
        with self._conn() as c:
            row = c.execute("SELECT payload FROM judge_reports WHERE judge_id = ?", (judge_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"judge report {judge_id}")
        return JudgeReport.model_validate_json(row["payload"])

    def latest_judge_report(self, submission_id: str, evaluation_id: str | None = None) -> JudgeReport | None:
        """Latest report for the submission (optionally only for a given evaluation run)."""
        with self._conn() as c:
            if evaluation_id is None:
                row = c.execute("SELECT payload FROM judge_reports WHERE submission_id = ? "
                                "ORDER BY created_at DESC, rowid DESC LIMIT 1", (submission_id,)).fetchone()
            else:
                row = c.execute("SELECT payload FROM judge_reports WHERE submission_id = ? AND evaluation_id = ? "
                                "ORDER BY created_at DESC, rowid DESC LIMIT 1", (submission_id, evaluation_id)).fetchone()
        return JudgeReport.model_validate_json(row["payload"]) if row else None

    # --- teacher decisions (the only way to FINALIZED) ----------------------

    def recommended_marks(self, submission_id: str) -> dict[str, dict[str, float]]:
        """The marks the teacher's form starts from: the Judge's recommendation, else Agent 2's marks."""
        report = self.latest_judge_report(submission_id)
        if report is not None:
            return report.recommended_marks()
        evaluation = self.latest_evaluation(submission_id)
        if evaluation is None:
            raise NotFoundError(f"{submission_id} has no evaluation")
        return {q.question_id: {c.criterion_id: c.marks for c in q.criteria} for q in evaluation.questions}

    def finalize(self, decision: TeacherDecision) -> TeacherDecision:
        """Record the teacher's decision and mark the submission FINALIZED.

        Refused (FinalizationError) unless: the submission is PENDING_TEACHER_REVIEW; final marks
        cover exactly the rubric's criteria and stay within each criterion's maximum; and every mark
        that differs from the recommendation has a matching override. TeacherDecision itself
        requires a reviewer name and a reason on every override.
        """
        sub = self.get_submission(decision.submission_id)
        if sub.status != SubmissionStatus.PENDING_TEACHER_REVIEW:
            raise FinalizationError(f"{sub.submission_id} is {sub.status.value}; only PENDING_TEACHER_REVIEW can be finalised")
        try:
            rubric = self.get_rubric(sub.assignment_id)
        except NotFoundError:
            raise FinalizationError(f"no rubric stored for assignment {sub.assignment_id}") from None

        expected = {(q.question_id, c.criterion_id): c.max_marks for q in rubric.questions for c in q.criteria}
        given = {(q, c): m for q, crits in decision.final_marks.items() for c, m in crits.items()}
        if set(given) != set(expected):
            missing = sorted(f"{q}/{c}" for q, c in set(expected) - set(given))
            extra = sorted(f"{q}/{c}" for q, c in set(given) - set(expected))
            raise FinalizationError(f"final marks must cover the rubric exactly (missing {missing}, unknown {extra})")
        over = sorted(f"{q}/{c}" for (q, c), m in given.items() if m > expected[(q, c)] + 1e-6)
        if over:
            raise FinalizationError(f"marks above the criterion maximum: {over}")

        try:
            recommended = self.recommended_marks(sub.submission_id)
        except NotFoundError:
            raise FinalizationError(f"{sub.submission_id} has no evaluation to review") from None
        overrides = {(o.question_id, o.criterion_id): o for o in decision.overrides}
        for (q, c), m in sorted(given.items()):
            rec = recommended.get(q, {}).get(c, 0.0)
            if abs(m - rec) <= 1e-6:
                continue
            o = overrides.get((q, c))
            if o is None:
                raise FinalizationError(f"{q}/{c}: {m:g} differs from the recommended {rec:g}; an override with a reason is required")
            if abs(o.to_marks - m) > 1e-6 or abs(o.from_marks - rec) > 1e-6:
                raise FinalizationError(f"{q}/{c}: the override says {o.from_marks:g} -> {o.to_marks:g} but the change is {rec:g} -> {m:g}")

        report = self.latest_judge_report(sub.submission_id)
        evaluation = self.latest_evaluation(sub.submission_id)
        with self._conn() as c:
            cur = c.execute("UPDATE submissions SET status = ? WHERE submission_id = ? AND status = ?",
                            (SubmissionStatus.FINALIZED.value, sub.submission_id, SubmissionStatus.PENDING_TEACHER_REVIEW.value))
            if cur.rowcount != 1:
                raise FinalizationError(f"{sub.submission_id} changed status while finalising")
            c.execute("INSERT INTO teacher_decisions (submission_id, reviewer, total, judge_id, evaluation_id, payload, "
                      "approved_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (sub.submission_id, decision.reviewer, decision.total,
                       report.judge_id if report else None, evaluation.evaluation_id if evaluation else None,
                       decision.model_dump_json(), decision.approved_at.isoformat()))
        return decision

    def get_decision(self, submission_id: str) -> TeacherDecision | None:
        with self._conn() as c:
            row = c.execute("SELECT payload FROM teacher_decisions WHERE submission_id = ?", (submission_id,)).fetchone()
        return TeacherDecision.model_validate_json(row["payload"]) if row else None

    # --- audit log -----------------------------------------------------------

    def log_step(self, submission_id: str, step: str, status: str, *, run_id: str | None = None,
                 model_id: str | None = None, prompt_version: str | None = None, duration_ms: int | None = None,
                 detail: str | None = None, error: str | None = None) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO audit_log (submission_id, run_id, step, status, model_id, prompt_version, "
                      "duration_ms, detail, error, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (submission_id, run_id, step, status, model_id, prompt_version, duration_ms,
                       detail, error[:2000] if error else None, _now()))

    def audit_log(self, submission_id: str, run_id: str | None = None) -> list[dict]:
        with self._conn() as c:
            if run_id is None:
                rows = c.execute("SELECT * FROM audit_log WHERE submission_id = ? ORDER BY id", (submission_id,)).fetchall()
            else:
                rows = c.execute("SELECT * FROM audit_log WHERE submission_id = ? AND run_id = ? ORDER BY id",
                                 (submission_id, run_id)).fetchall()
        return [dict(r) for r in rows]

    # --- integrity flags (Phase 7) --------------------------------------------

    def file_duplicates(self, submission: Submission) -> list[Submission]:
        """Other submissions in the same assignment whose files are byte-identical (oldest first)."""
        with self._conn() as c:
            rows = c.execute("SELECT * FROM submissions WHERE assignment_id = ? AND file_sha256 = ? AND submission_id != ? "
                             "ORDER BY created_at, rowid",
                             (submission.assignment_id, submission.file_sha256, submission.submission_id)).fetchall()
        return [Submission(**{**dict(r), "files": json.loads(r["files"])}) for r in rows]

    def replace_integrity_flags(self, submission_id: str, codes: set[str], flags: Sequence[IntegrityFlag]) -> None:
        """Delete this submission's flags with these codes (on either side of a pair) and store `flags`.

        Re-running a check therefore never duplicates rows, and a pair that is no longer similar
        (e.g. after a teacher correction) loses its flag on both sides.
        """
        codes = set(codes)
        marks = ",".join("?" * len(codes))
        with self._conn() as c:
            c.execute(f"DELETE FROM integrity_flags WHERE code IN ({marks}) AND (submission_id = ? OR other_submission_id = ?)",
                      (*codes, submission_id, submission_id))
            for f in flags:
                if f.code not in codes:
                    raise ValueError(f"flag code {f.code} is not among the codes being replaced {sorted(codes)}")
                c.execute("INSERT INTO integrity_flags (assignment_id, submission_id, other_submission_id, code, question_id, "
                          "payload, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (f.assignment_id, f.submission_id, f.other_submission_id, f.code, f.question_id,
                           f.model_dump_json(), f.created_at.isoformat()))

    def integrity_flags(self, submission_id: str) -> list[IntegrityFlag]:
        with self._conn() as c:
            rows = c.execute("SELECT payload FROM integrity_flags WHERE submission_id = ? ORDER BY id", (submission_id,)).fetchall()
        return [IntegrityFlag.model_validate_json(r["payload"]) for r in rows]

    def assignment_integrity_flags(self, assignment_id: str) -> list[IntegrityFlag]:
        with self._conn() as c:
            rows = c.execute("SELECT payload FROM integrity_flags WHERE assignment_id = ? ORDER BY id", (assignment_id,)).fetchall()
        return [IntegrityFlag.model_validate_json(r["payload"]) for r in rows]

    # --- publication of results (Phase 10) ------------------------------------

    def decision_meta(self, submission_id: str) -> dict | None:
        """published_at / published_by / student_feedback (parsed) for a finalised submission."""
        with self._conn() as c:
            row = c.execute("SELECT published_at, published_by, student_feedback FROM teacher_decisions "
                            "WHERE submission_id = ?", (submission_id,)).fetchone()
        if row is None:
            return None
        return {"published_at": row["published_at"], "published_by": row["published_by"],
                "student_feedback": json.loads(row["student_feedback"]) if row["student_feedback"] else None}

    def set_student_feedback(self, submission_id: str, feedback: dict) -> None:
        with self._conn() as c:
            row = c.execute("SELECT published_at FROM teacher_decisions WHERE submission_id = ?", (submission_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"decision for {submission_id}")
            if row["published_at"]:
                raise FinalizationError("Feedback cannot be changed after the result is published.")
            c.execute("UPDATE teacher_decisions SET student_feedback = ? WHERE submission_id = ?",
                      (json.dumps(feedback), submission_id))

    def publish_decision(self, submission_id: str, published_by: str) -> bool:
        """Make a finalised result visible to the student. Returns False if it was already published."""
        with self._conn() as c:
            cur = c.execute("UPDATE teacher_decisions SET published_at = ?, published_by = ? "
                            "WHERE submission_id = ? AND published_at IS NULL", (_now(), published_by, submission_id))
            if cur.rowcount == 0 and c.execute("SELECT 1 FROM teacher_decisions WHERE submission_id = ?",
                                               (submission_id,)).fetchone() is None:
                raise NotFoundError(f"decision for {submission_id}")
        return cur.rowcount == 1
