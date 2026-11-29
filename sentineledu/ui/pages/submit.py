"""Submissions & Agents (TASKS 8.3, Phase 10 R9): every submission of the teacher's assignment and the
AI agents' work on it.

- Counts per stage, and how many uploads are queued for the background worker.
- One row per current submission: student, attempt, late, status, marks at each stage, published, flags.
- Agent monitor: every workflow run of a submission, step by step (status, model, prompt version,
  duration, error), with a Run / retry button.
- Upload a paper copy on a student's behalf (for students without an account).

All data comes through the TeacherPortal: only assignments this teacher manages.
"""
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

from sentineledu.schemas.submission import SubmissionStatus as S
from sentineledu.ui import auth as auth_ui
from sentineledu.ui import components, state
from sentineledu.ui import worker as worker_mod

st.title("Submissions & Agents")
portal = auth_ui.teacher_portal()  # stops the page unless a teacher is logged in (D-30)
deps = state.deps()
storage = deps.storage

assignment = state.pick_assignment(portal.assignments())
if not assignment:
    st.stop()

if msg := st.session_state.pop("subs_msg", None):
    st.success(msg)

subs = portal.submissions(assignment, current_only=True)
queued = worker_mod.get_worker(deps).pending
counts = {s: sum(x.status == s for x in subs) for s in S}
published = {s.submission_id for s in subs if (storage.decision_meta(s.submission_id) or {}).get("published_at")}
c = st.columns(5)
c[0].metric("Submissions", len(subs))
c[1].metric("Being assessed", counts[S.UPLOADED] + counts[S.EXTRACTED] + counts[S.EVALUATED],
            help=f"{queued} upload(s) waiting in the background queue")
c[2].metric("Need a transcription check", counts[S.NEEDS_EXTRACTION_REVIEW])
c[3].metric("Waiting for your approval", counts[S.PENDING_TEACHER_REVIEW])
c[4].metric("Finalised / published", f"{counts[S.FINALIZED]} / {len(published)}")
if counts[S.FAILED]:
    st.error(f"{counts[S.FAILED]} submission(s) could not be read. Open them below to see why and retry.")

if subs:
    rows = []
    for s in subs:
        ev = storage.latest_evaluation(s.submission_id)
        rep = storage.latest_judge_report(s.submission_id)
        dec = storage.get_decision(s.submission_id)
        trail = storage.audit_log(s.submission_id)
        rows.append({"student": portal.student_name(s), "attempt": s.attempt, "late": "yes" if s.is_late else "",
                     "status": s.status.value, "AI marks": ev.total if ev else None,
                     "recommended": rep.recommended_total if rep else None, "final": dec.total if dec else None,
                     "published": "yes" if s.submission_id in published else "",
                     "flags": len(storage.integrity_flags(s.submission_id)),
                     "last step": f"{trail[-1]['step']}: {trail[-1]['status']}" if trail else "queued",
                     "uploaded": s.created_at.strftime("%Y-%m-%d %H:%M"), "submission": s.submission_id})
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    st.button("Refresh", key="refresh_subs")
else:
    st.caption("No submissions yet.")

# --- agent monitor -------------------------------------------------------------------------------
if subs:
    st.divider()
    st.subheader("Agent monitor")
    sub = state.pick_submission(subs, label_for=portal.student_name)
    trail = portal.audit_trail(sub.submission_id)
    if not trail:
        st.info("Not assessed yet. It is queued for the background worker, or you can run it now.")
    else:
        runs = list(dict.fromkeys(r["run_id"] for r in trail if r["run_id"]))
        for i, run_id in enumerate(reversed(runs)):
            steps = [r for r in trail if r["run_id"] == run_id]
            with st.expander(f"Run {len(runs) - i}: {steps[0]['created_at'][:16].replace('T', ' ')} UTC — "
                             f"{steps[-1]['step']} {steps[-1]['status']}", expanded=i == 0):
                st.dataframe(pd.DataFrame([{
                    "step": components.STEP_LABEL.get(r["step"], r["step"]), "status": r["status"],
                    "model": r["model_id"] or "", "prompt": r["prompt_version"] or "",
                    "seconds": round((r["duration_ms"] or 0) / 1000, 1), "detail": r["error"] or r["detail"] or "",
                } for r in steps]), hide_index=True, use_container_width=True)
        for r in (r for r in trail if not r["run_id"]):
            st.caption(f"{r['step']}: {r['status']} — {r['error'] or r['detail'] or ''}")
    retryable = sub.status in (S.UPLOADED, S.FAILED, S.EXTRACTED, S.EVALUATED)
    if st.button("Run assessment now" if sub.status == S.UPLOADED else "Retry assessment", key="run_one",
                 disabled=not retryable,
                 help=None if retryable else "Use Extraction Review or Teacher Review for this submission."):
        portal.submission(sub.submission_id)  # access check
        run = components.run_with_progress(sub.submission_id, deps)
        components.show_run_outcome(run)
    if sub.status == S.NEEDS_EXTRACTION_REVIEW and st.button("Open Extraction Review", key="to_extraction"):
        state.go("extraction_review", submission_id=sub.submission_id)
    if sub.status == S.PENDING_TEACHER_REVIEW and st.button("Open Teacher Review", key="to_review"):
        state.go("teacher_review", submission_id=sub.submission_id)

# --- paper copies ----------------------------------------------------------------------------------
st.divider()
with st.expander("Upload a paper copy for a student without an account"):
    with st.form("submit_form", clear_on_submit=True):
        student = st.text_input("Student reference (anonymised, e.g. S01)")
        files = st.file_uploader("Pages, in order (photos or scans; PDF, JPG, PNG, TIFF)",
                                 type=["pdf", "jpg", "jpeg", "png", "tif", "tiff", "webp"], accept_multiple_files=True)
        go = st.form_submit_button("Upload and assess", type="primary")
    if go:
        if not files:
            st.error("Add at least one page.")
        else:
            portal.assignment(assignment)  # access check before writing anything
            with tempfile.TemporaryDirectory() as tmp:
                paths = []
                for i, f in enumerate(files, start=1):
                    p = Path(tmp) / f"{i:02d}{Path(f.name).suffix.lower()[:6]}"
                    p.write_bytes(f.getvalue())
                    paths.append(p)
                sub = storage.create_submission(assignment, paths, student_ref=student.strip() or None)
            run = components.run_with_progress(sub.submission_id, deps)
            components.show_run_outcome(run)
