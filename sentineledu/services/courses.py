"""Classes, join codes and assignments (Phase 10 R3, DECISIONS D-30).

This module keeps the data consistent (valid ids, status transitions, deadlines). It does NOT decide
who may do what: role and ownership checks live in the portals (services/teacher_portal.py and
services/student_portal.py), which are the only callers the UI uses.

An assignment's rubric stays in the existing `rubrics` table under the same assignment_id, so the
existing workflow, agents and scoring rules are unchanged.
"""
import re
import secrets
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel

from sentineledu.services.auth import AuthService, User
from sentineledu.services.storage import NotFoundError, SAFE_SUFFIX, Storage

AssignmentStatus = Literal["draft", "published", "closed"]
ID_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,64}")
JOIN_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no O/0, I/1/L
JOIN_CODE_LENGTH = 8
EDITABLE = {"title", "instructions", "due_at", "allow_late", "class_id"}


class CourseError(ValueError):
    """A readable reason the change was refused."""


class Klass(BaseModel):
    class_id: str
    name: str
    owner_teacher_id: str
    join_code: str
    created_at: datetime


class Assignment(BaseModel):
    assignment_id: str
    class_id: str | None = None
    owner_teacher_id: str | None = None
    title: str
    instructions: str = ""
    due_at: datetime | None = None
    allow_late: bool = False
    status: AssignmentStatus = "draft"
    published_at: datetime | None = None
    results_published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    def is_past_due(self, now: datetime) -> bool:
        return self.due_at is not None and now > self.due_at


class ModelAnswerFile(BaseModel):
    id: int
    assignment_id: str
    path: str
    original_name: str
    uploaded_by: str | None
    uploaded_at: datetime


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise CourseError("Deadlines must include a time zone.")
    return dt.astimezone(timezone.utc).isoformat()


class CourseService:
    def __init__(self, storage: Storage, *, clock: Callable[[], datetime] = _now):
        self.storage = storage
        self.clock = clock

    # --- classes --------------------------------------------------------------------------------

    def _new_join_code(self, c) -> str:
        while True:
            code = "".join(secrets.choice(JOIN_ALPHABET) for _ in range(JOIN_CODE_LENGTH))
            if not c.execute("SELECT 1 FROM classes WHERE join_code = ?", (code,)).fetchone():
                return code

    def create_class(self, owner_teacher_id: str, name: str) -> Klass:
        name = (name or "").strip()
        if not 1 <= len(name) <= 80:
            raise CourseError("Enter a class name of 1 to 80 characters.")
        with self.storage._conn() as c:
            k = Klass(class_id=uuid.uuid4().hex[:12], name=name, owner_teacher_id=owner_teacher_id,
                      join_code=self._new_join_code(c), created_at=self.clock())
            c.execute("INSERT INTO classes (class_id, name, owner_teacher_id, join_code, created_at) VALUES (?, ?, ?, ?, ?)",
                      (k.class_id, k.name, k.owner_teacher_id, k.join_code, k.created_at.isoformat()))
        return k

    def regenerate_join_code(self, class_id: str) -> str:
        """Invalidates the old code (e.g. it was shared too widely). Existing members stay."""
        with self.storage._conn() as c:
            code = self._new_join_code(c)
            if c.execute("UPDATE classes SET join_code = ? WHERE class_id = ?", (code, class_id)).rowcount == 0:
                raise NotFoundError(f"class {class_id}")
        return code

    def get_class(self, class_id: str) -> Klass:
        with self.storage._conn() as c:
            row = c.execute("SELECT * FROM classes WHERE class_id = ?", (class_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"class {class_id}")
        return Klass(**dict(row))

    def class_for_code(self, code: str) -> Klass | None:
        code = re.sub(r"[\s-]", "", (code or "")).upper()
        with self.storage._conn() as c:
            row = c.execute("SELECT * FROM classes WHERE join_code = ?", (code,)).fetchone()
        return Klass(**dict(row)) if row else None

    def classes_owned_by(self, teacher_id: str) -> list[Klass]:
        with self.storage._conn() as c:
            rows = c.execute("SELECT * FROM classes WHERE owner_teacher_id = ? ORDER BY created_at", (teacher_id,)).fetchall()
        return [Klass(**dict(r)) for r in rows]

    def classes_of_student(self, student_id: str) -> list[Klass]:
        with self.storage._conn() as c:
            rows = c.execute("SELECT k.* FROM classes k JOIN class_members m ON m.class_id = k.class_id "
                             "WHERE m.student_id = ? ORDER BY k.name", (student_id,)).fetchall()
        return [Klass(**dict(r)) for r in rows]

    def join_class(self, student_id: str, code: str) -> Klass:
        k = self.class_for_code(code)
        if k is None:
            raise CourseError("That join code is not valid. Check it with your teacher.")
        with self.storage._conn() as c:
            c.execute("INSERT OR IGNORE INTO class_members (class_id, student_id, joined_at) VALUES (?, ?, ?)",
                      (k.class_id, student_id, self.clock().isoformat()))
        return k

    def members(self, class_id: str) -> list[str]:
        with self.storage._conn() as c:
            rows = c.execute("SELECT student_id FROM class_members WHERE class_id = ? ORDER BY joined_at", (class_id,)).fetchall()
        return [r["student_id"] for r in rows]

    def is_member(self, class_id: str | None, student_id: str) -> bool:
        if not class_id:
            return False
        with self.storage._conn() as c:
            return c.execute("SELECT 1 FROM class_members WHERE class_id = ? AND student_id = ?",
                             (class_id, student_id)).fetchone() is not None

    def register_student(self, auth: AuthService, email: str, password: str, display_name: str, join_code: str) -> User:
        """Students can only register with a valid class join code (D-30, decision 1)."""
        if self.class_for_code(join_code) is None:
            raise CourseError("That join code is not valid. Check it with your teacher.")
        user = auth.create_user(email, password, display_name, "student")
        self.join_class(user.user_id, join_code)
        return user

    # --- assignments ----------------------------------------------------------------------------

    @staticmethod
    def _assignment(row) -> Assignment:
        d = dict(row)
        d["allow_late"] = bool(d["allow_late"])
        return Assignment(**d)

    def create_assignment(self, owner_teacher_id: str, assignment_id: str, title: str, *, class_id: str | None = None,
                          instructions: str = "", due_at: datetime | None = None, allow_late: bool = False) -> Assignment:
        assignment_id = (assignment_id or "").strip()
        if not ID_PATTERN.fullmatch(assignment_id):
            raise CourseError("The assignment id may only contain letters, digits, '_', '.' and '-' (up to 64).")
        title = (title or "").strip() or assignment_id
        now = self.clock()
        with self.storage._conn() as c:
            taken = c.execute("SELECT 1 FROM assignments WHERE assignment_id = ? UNION "
                              "SELECT 1 FROM rubrics WHERE assignment_id = ?", (assignment_id, assignment_id)).fetchone()
            if taken:
                raise CourseError(f"An assignment called {assignment_id} already exists.")
            c.execute("INSERT INTO assignments (assignment_id, class_id, owner_teacher_id, title, instructions, due_at, "
                      "allow_late, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?)",
                      (assignment_id, class_id, owner_teacher_id, title, instructions.strip(), _iso(due_at),
                       int(allow_late), now.isoformat(), now.isoformat()))
        return self.get_assignment(assignment_id)

    def get_assignment(self, assignment_id: str) -> Assignment:
        with self.storage._conn() as c:
            row = c.execute("SELECT * FROM assignments WHERE assignment_id = ?", (assignment_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"assignment {assignment_id}")
        return self._assignment(row)

    def list_assignments(self, *, class_ids: list[str] | None = None, status: str | None = None) -> list[Assignment]:
        sql, args = "SELECT * FROM assignments WHERE 1 = 1", []
        if class_ids is not None:
            if not class_ids:
                return []
            sql += f" AND class_id IN ({','.join('?' * len(class_ids))})"
            args += class_ids
        if status:
            sql += " AND status = ?"
            args.append(status)
        with self.storage._conn() as c:
            rows = c.execute(sql + " ORDER BY COALESCE(due_at, created_at)", args).fetchall()
        return [self._assignment(r) for r in rows]

    def update_assignment(self, assignment_id: str, **changes) -> Assignment:
        unknown = set(changes) - EDITABLE
        if unknown:
            raise CourseError(f"These fields cannot be edited: {sorted(unknown)}")
        current = self.get_assignment(assignment_id)
        if current.status == "closed":
            raise CourseError("A closed assignment cannot be edited. Reopen it first.")
        values = {}
        for k, v in changes.items():
            if k == "due_at":
                v = _iso(v)
            elif k == "allow_late":
                v = int(bool(v))
            elif k in ("title", "instructions"):
                v = (v or "").strip()
                if k == "title" and not v:
                    raise CourseError("The title cannot be empty.")
            values[k] = v
        if not values:
            return current
        values["updated_at"] = self.clock().isoformat()
        with self.storage._conn() as c:
            c.execute(f"UPDATE assignments SET {', '.join(f'{k} = ?' for k in values)} WHERE assignment_id = ?",
                      (*values.values(), assignment_id))
        return self.get_assignment(assignment_id)

    def publish(self, assignment_id: str) -> Assignment:
        """Make the assignment visible to its class. Needs a class and a rubric."""
        a = self.get_assignment(assignment_id)
        if a.status == "published":
            return a
        if not a.class_id:
            raise CourseError("Choose the class this assignment is for before publishing it.")
        try:
            self.storage.get_rubric(assignment_id)
        except NotFoundError:
            raise CourseError("Add a marking rubric before publishing the assignment.") from None
        now = self.clock().isoformat()
        with self.storage._conn() as c:
            c.execute("UPDATE assignments SET status = 'published', published_at = COALESCE(published_at, ?), "
                      "updated_at = ? WHERE assignment_id = ?", (now, now, assignment_id))
        return self.get_assignment(assignment_id)

    def close(self, assignment_id: str) -> Assignment:
        """No more uploads. Students still see it, and their published results."""
        self._set_status(assignment_id, "closed", allowed_from={"published"})
        return self.get_assignment(assignment_id)

    def reopen(self, assignment_id: str) -> Assignment:
        self._set_status(assignment_id, "published", allowed_from={"closed"})
        return self.get_assignment(assignment_id)

    def _set_status(self, assignment_id: str, status: str, *, allowed_from: set[str]) -> None:
        a = self.get_assignment(assignment_id)
        if a.status not in allowed_from:
            raise CourseError(f"A {a.status} assignment cannot become {status}.")
        with self.storage._conn() as c:
            c.execute("UPDATE assignments SET status = ?, updated_at = ? WHERE assignment_id = ?",
                      (status, self.clock().isoformat(), assignment_id))

    def submission_window(self, assignment: Assignment) -> tuple[bool, bool, str]:
        """(accepting, late, reason) for an upload made now."""
        if assignment.status != "published":
            return False, False, ("This assignment is closed." if assignment.status == "closed"
                                  else "This assignment is not published.")
        if assignment.is_past_due(self.clock()):
            if assignment.allow_late:
                return True, True, "The deadline has passed; this upload will be marked late."
            return False, True, "The deadline has passed and late uploads are not accepted."
        return True, False, ""

    # --- staff and model answers ----------------------------------------------------------------

    def add_staff(self, assignment_id: str, teacher_id: str) -> None:
        self.get_assignment(assignment_id)
        with self.storage._conn() as c:
            c.execute("INSERT OR IGNORE INTO assignment_staff (assignment_id, teacher_id) VALUES (?, ?)",
                      (assignment_id, teacher_id))

    def remove_staff(self, assignment_id: str, teacher_id: str) -> None:
        with self.storage._conn() as c:
            c.execute("DELETE FROM assignment_staff WHERE assignment_id = ? AND teacher_id = ?", (assignment_id, teacher_id))

    def staff(self, assignment_id: str) -> list[str]:
        with self.storage._conn() as c:
            rows = c.execute("SELECT teacher_id FROM assignment_staff WHERE assignment_id = ?", (assignment_id,)).fetchall()
        return [r["teacher_id"] for r in rows]

    def add_model_answer_file(self, assignment_id: str, src: Path, original_name: str, uploaded_by: str | None) -> ModelAnswerFile:
        self.get_assignment(assignment_id)
        folder = self.storage.root / "model_answers" / assignment_id
        folder.mkdir(parents=True, exist_ok=True)
        suffix = Path(original_name).suffix.lower()
        dest = folder / f"{uuid.uuid4().hex[:12]}{suffix if SAFE_SUFFIX.fullmatch(suffix) else '.bin'}"
        shutil.copyfile(src, dest)
        with self.storage._conn() as c:
            cur = c.execute("INSERT INTO model_answer_files (assignment_id, path, original_name, uploaded_by, uploaded_at) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (assignment_id, str(dest.relative_to(self.storage.root)), Path(original_name).name[:200],
                             uploaded_by, self.clock().isoformat()))
            fid = cur.lastrowid
        return next(f for f in self.model_answer_files(assignment_id) if f.id == fid)

    def model_answer_files(self, assignment_id: str) -> list[ModelAnswerFile]:
        with self.storage._conn() as c:
            rows = c.execute("SELECT * FROM model_answer_files WHERE assignment_id = ? ORDER BY id", (assignment_id,)).fetchall()
        return [ModelAnswerFile(**dict(r)) for r in rows]

    # --- existing data ----------------------------------------------------------------------------

    def adopt_unowned_assignments(self, teacher_id: str) -> list[str]:
        """Give rubric-only assignments (created before Phase 10) an assignments row owned by `teacher_id`,
        as drafts without a class. Their existing submissions stay teacher-only."""
        now = self.clock().isoformat()
        with self.storage._conn() as c:
            ids = [r["assignment_id"] for r in c.execute(
                "SELECT DISTINCT r.assignment_id, r.title FROM rubrics r LEFT JOIN assignments a "
                "ON a.assignment_id = r.assignment_id WHERE a.assignment_id IS NULL").fetchall()]
            for aid in ids:
                title = c.execute("SELECT title FROM rubrics WHERE assignment_id = ? ORDER BY version DESC LIMIT 1",
                                  (aid,)).fetchone()["title"]
                c.execute("INSERT INTO assignments (assignment_id, owner_teacher_id, title, status, created_at, updated_at) "
                          "VALUES (?, ?, ?, 'draft', ?, ?)", (aid, teacher_id, title, now, now))
        return ids
