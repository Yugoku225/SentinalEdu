"""Student — My Assignments (Phase 10 R7).

Published assignments of the student's classes: instructions, deadline, questions, upload (assessed in the
background, R8) and the status of each attempt. Everything comes from the StudentPortal, which only
returns this student's data and never any marks before the teacher publishes them.
"""
from datetime import datetime

import pandas as pd
import streamlit as st

from sentineledu.services.access import STAGE_RESULTS, AccessDenied
from sentineledu.services.courses import CourseError
from sentineledu.services.student_portal import MAX_FILES, UploadRejected
from sentineledu.ui import auth as auth_ui
from sentineledu.ui import state

portal = auth_ui.student_portal()
st.title("My Assignments")
LOCAL_TZ = datetime.now().astimezone().tzinfo
now = datetime.now(LOCAL_TZ)


def fmt(dt) -> str:
    return dt.astimezone(LOCAL_TZ).strftime("%a %d %b %Y, %H:%M") if dt else "no deadline"


if msg := st.session_state.pop("student_msg", None):
    st.success(msg)

classes = portal.classes()
with st.expander("Join another class" if classes else "Join a class", expanded=not classes):
    code = st.text_input("Class join code", key="join_code")
    if st.button("Join", key="join_btn") and code.strip():
        try:
            k = portal.join_class(code)
            st.session_state["student_msg"] = f"You joined {k.name}."
            st.rerun()
        except CourseError as e:
            st.error(str(e))
if classes:
    st.caption("Your classes: " + ", ".join(k.name for k in classes))

assignments = portal.assignments()
if not assignments:
    st.info("No assignments yet. They appear here when your teacher publishes them.")
    st.stop()

titles = {v.assignment_id: v for v in assignments}
st.dataframe(pd.DataFrame([{
    "assignment": v.title, "class": v.class_name, "due": fmt(v.due_at),
    "status": v.my_stage or ("Not submitted" if v.is_open else "Not submitted — closed"),
} for v in assignments]), hide_index=True, use_container_width=True)

ids = list(titles)
wanted = state.remembered("assignment")
aid = st.selectbox("Open assignment", ids, index=ids.index(wanted) if wanted in ids else 0, key="student_pick",
                   format_func=lambda i: f"{titles[i].title} ({titles[i].class_name})")
state._remember("assignment", aid)
try:
    view = portal.assignment(aid)
except AccessDenied as e:
    st.error(str(e))
    st.stop()

st.subheader(view.title)
due_line = f"**Due:** {fmt(view.due_at)}"
if view.due_at and view.due_at < now:
    due_line += " — :red[the deadline has passed]" + (" (late uploads are accepted and marked late)" if view.allow_late else "")
st.markdown(due_line)
if view.instructions:
    st.markdown(view.instructions)
if view.questions:
    st.markdown("**Questions** (" + f"{view.max_total:g} marks)")
    for qid, prompt, marks in view.questions:
        st.markdown(f"- **{qid}** ({marks:g} marks): {prompt}")

st.divider()
st.subheader("Upload your answers")
if not view.is_open:
    st.warning(view.upload_note or "Uploads are closed for this assignment.")
else:
    if view.upload_note:
        st.warning(view.upload_note)
    if view.my_attempts:
        st.caption(f"You have uploaded {view.my_attempts} time(s). A new upload replaces your previous one; "
                   "only the latest is marked.")
    files = st.file_uploader(f"Photos or scans of your pages, in order (up to {MAX_FILES}; JPG, PNG or PDF)",
                             type=["jpg", "jpeg", "png", "pdf", "tif", "tiff", "webp"], accept_multiple_files=True,
                             key=f"upload_{aid}")
    if st.button("Submit", type="primary", key="submit_btn", disabled=not files):
        try:
            sub = portal.submit(aid, [(f.name, f.getvalue()) for f in files])
        except UploadRejected as e:
            st.error(str(e))
        except AccessDenied as e:
            st.error(str(e))
        else:
            st.session_state["student_msg"] = (f"Uploaded {sub.pages} page(s) (attempt {sub.attempt})"
                                               + (", marked late" if sub.is_late else "")
                                               + ". It is being assessed; your teacher will review it.")
            st.rerun()

mine = portal.submissions(aid)
if mine:
    st.subheader("Your uploads")
    st.dataframe(pd.DataFrame([{
        "attempt": v.attempt, "uploaded": fmt(v.submitted_at), "pages": v.pages,
        "late": "yes" if v.is_late else "", "status": v.stage,
    } for v in mine]), hide_index=True, use_container_width=True)
    if any(v.stage == STAGE_RESULTS for v in mine):
        st.success("Your result is available on **My Results**.")
    st.button("Refresh status", key="refresh")
