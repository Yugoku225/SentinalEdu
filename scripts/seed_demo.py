"""Seed the demo class (SENTINELEDU_TASKS.md 9.6, MASTER_PLAN §9).

Creates the assignment, its rubric and reference PDF, then uploads and assesses five submissions
through the real workflow (Gemini):

  S01  clean answers                              -> PENDING_TEACHER_REVIEW
  S02  smudged, one answer unreadable             -> NEEDS_EXTRACTION_REVIEW (correct it in the UI)
  S03  answer continues onto a second page        -> PENDING_TEACHER_REVIEW
  S04  original answers with unusual analogies    -> PENDING_TEACHER_REVIEW
  S05  reworded copy of S04                       -> PENDING_TEACHER_REVIEW, near-duplicate flag on both
  (--exact-duplicate adds S06: S01's file again   -> EXACT_DUPLICATE flag, no second OCR call)

Usage:
  python scripts/seed_demo.py --reset            # wipe the database first (keeps the Gemini response cache)
  python scripts/seed_demo.py --storage-dir /tmp/sentinel_demo --reset
Then: streamlit run streamlit_app.py  (see docs/demo_script.md)

The pages are synthetic (rendered from handwriting fonts); swap in real pages for a real demo.
"""
import argparse
import secrets
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sentineledu.config import Settings  # noqa: E402
from sentineledu.services.auth import AuthService  # noqa: E402
from sentineledu.services.courses import CourseService  # noqa: E402
from sentineledu.services.rag import RagStore  # noqa: E402
from sentineledu.services.student_portal import StudentPortal  # noqa: E402
from sentineledu.services.teacher_portal import TeacherPortal  # noqa: E402
from sentineledu.services.rubric import load_rubric  # noqa: E402
from sentineledu.services.storage import Storage  # noqa: E402
from sentineledu.workflow.assessment_workflow import run_assessment  # noqa: E402
from sentineledu.workflow.steps import WorkflowDeps  # noqa: E402

SYN = ROOT / "tests" / "fixtures" / "synthetic"
DEMO = ROOT / "data" / "demo"
RUBRIC = ROOT / "data" / "rubrics" / "sample_rubric.json"
REFERENCE = DEMO / "photosynthesis_notes.pdf"
SUBMISSIONS = [
    ("S01", [SYN / "syn_01_clean_p1.jpg"], "clean answers"),
    ("S02", [SYN / "syn_02_messy_illegible_p1.jpg"], "one answer smudged (correct it in Extraction Review)"),
    ("S03", [SYN / "syn_04_two_pages_p1.jpg", SYN / "syn_04_two_pages_p2.jpg"], "answer continues onto page 2"),
    ("S04", [DEMO / "demo_s04_original_p1.jpg"], "original wording"),
    ("S05", [DEMO / "demo_s05_copied_p1.jpg"], "reworded copy of S04"),
]
RESET_TARGETS = ["sentinel.db", "sentinel.db-wal", "sentinel.db-shm", "uploads", "indexes", "references", "model_answers"]  # never "cache": it saves Gemini quota


def reset(root: Path) -> None:
    for name in RESET_TARGETS:
        target = root / name
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    print(f"Reset {root}: removed {', '.join(RESET_TARGETS)} (kept cache/)")


DEMO_TEACHER = ("demo.teacher@example.com", "Ms Demo")
DEMO_STUDENTS = {"S01": "Asha", "S02": "Ben", "S03": "Cara", "S04": "Dev", "S05": "Esha"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--storage-dir", type=Path, help="defaults to STORAGE_DIR from .env (storage/)")
    ap.add_argument("--reset", action="store_true", help="delete the database, uploads, indexes and references first")
    ap.add_argument("--exact-duplicate", action="store_true", help="also upload S01's file again as S06")
    ap.add_argument("--teacher-password", help="password for the demo teacher (default: generated and printed)")
    ap.add_argument("--student-password", help="password for all demo students (default: generated and printed)")
    args = ap.parse_args()

    settings = Settings(**({"storage_dir": args.storage_dir} if args.storage_dir else {}))
    if args.reset:
        reset(settings.storage_dir)
    storage = Storage(settings)
    rubric = load_rubric(RUBRIC)
    auth = AuthService(storage)
    if (storage.list_submissions(rubric.assignment_id) or auth.find_by_email(DEMO_TEACHER[0])) and not args.reset:
        print(f"The demo already exists in {settings.storage_dir}. Re-run with --reset for a clean demo, "
              "or use --storage-dir.", file=sys.stderr)
        return 2

    start = time.monotonic()
    teacher_pw = args.teacher_password or secrets.token_urlsafe(9)
    student_pw = args.student_password or secrets.token_urlsafe(9)
    deps = WorkflowDeps(storage=storage, settings=settings, rag=RagStore(settings))
    t_user = auth.create_user(DEMO_TEACHER[0], teacher_pw, DEMO_TEACHER[1], "teacher")
    teacher = TeacherPortal(deps, t_user)
    klass = teacher.create_class("Demo class — Biology")
    teacher.create_assignment(rubric.assignment_id, rubric.title, class_id=klass.class_id,
                              instructions="Answer all three questions in full sentences. Photograph each page clearly.",
                              due_at=datetime.now(timezone.utc) + timedelta(days=7))
    teacher.save_rubric(rubric.assignment_id, rubric)
    chunks = teacher.add_reference_documents(rubric.assignment_id, [(REFERENCE.name, REFERENCE.read_bytes())])
    teacher.publish(rubric.assignment_id)
    print(f"Assignment {rubric.assignment_id}: published to '{klass.name}' (join code {klass.join_code}), "
          f"{rubric.max_total:g} marks, reference {REFERENCE.name} -> {chunks} chunks")

    courses = CourseService(storage)
    plan = list(SUBMISSIONS) + ([("S06", [SYN / "syn_01_clean_p1.jpg"], "same file as S01")] if args.exact_duplicate else [])
    print(f"\n{'student':8} {'status':26} {'marks':>11} {'secs':>6}  note")
    for ref, files, note in plan:
        name = DEMO_STUDENTS.get(ref, ref)
        user = courses.register_student(auth, f"{ref.lower()}@example.com", student_pw, name, klass.join_code)
        portal = StudentPortal(storage, user, on_submitted=None)  # assessed below, synchronously, for a predictable seed
        view = portal.submit(rubric.assignment_id, [(f.name, f.read_bytes()) for f in files])
        t = time.monotonic()
        run = run_assessment(view.submission_id, deps)
        marks = (f"{run.evaluation_total:g}->{run.recommended_total:g}/{run.max_total:g}"
                 if run.recommended_total is not None else "-")
        flags = sorted({f.code for f in storage.integrity_flags(view.submission_id)})
        print(f"{name:8} {run.status.value:26} {marks:>11} {time.monotonic() - t:6.1f}  {note}"
              + (f"  [{', '.join(flags)}]" if flags else "") + (f"  stopped: {run.reason}" if run.reason else ""))

    print(f"\nSeeded in {time.monotonic() - start:.0f} s.")
    print(f"Teacher login:  {DEMO_TEACHER[0]}  /  {teacher_pw}")
    print(f"Student logins: s01@example.com ... s0{len(plan)}@example.com  /  {student_pw}")
    print("Next: streamlit run streamlit_app.py  (talk track: docs/demo_script.md)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
