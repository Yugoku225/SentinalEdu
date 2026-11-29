"""Teacher home — Classes & Assignments (Phase 10 R6).

Classes and their join codes; assignments with instructions, deadline, late policy, publishing, co-teachers
and model-answer files. Everything goes through the TeacherPortal, so a teacher only ever sees and edits
their own classes and the assignments they manage.
"""
import re
import tempfile
from datetime import datetime, time
from pathlib import Path

import pandas as pd
import streamlit as st

from sentineledu.services.access import AccessDenied
from sentineledu.services.courses import ID_PATTERN, CourseError
from sentineledu.ui import auth as auth_ui
from sentineledu.ui import state

portal = auth_ui.teacher_portal()
st.title("Classes & Assignments")
LOCAL_TZ = datetime.now().astimezone().tzinfo


def fmt(dt) -> str:
    return dt.astimezone(LOCAL_TZ).strftime("%d %b %Y, %H:%M") if dt else "—"


def deadline_inputs(prefix: str, current=None):
    """Due date and time in the server's local time zone; stored as UTC."""
    local = current.astimezone(LOCAL_TZ) if current else None
    c1, c2, c3 = st.columns([2, 2, 1])
    d = c1.date_input("Due date", value=local.date() if local else None, key=f"{prefix}_due_date")
    t = c2.time_input("Due time", value=local.time() if local else time(23, 59), key=f"{prefix}_due_time")
    none = c3.checkbox("No deadline", value=current is None, key=f"{prefix}_no_due")
    return None if none or d is None else datetime.combine(d, t, tzinfo=LOCAL_TZ)


if msg := st.session_state.pop("home_msg", None):
    st.success(msg)

# --- classes -----------------------------------------------------------------------------------
st.subheader("Classes")
classes = portal.classes()
if classes:
    st.dataframe(pd.DataFrame([{"class": k.name, "join code": k.join_code, "students": len(portal.class_students(k.class_id))}
                               for k in classes]), hide_index=True, use_container_width=True)
    with st.expander("Students and join codes"):
        kid = st.selectbox("Class", [k.class_id for k in classes], key="roster_class",
                           format_func=lambda i: next(k.name for k in classes if k.class_id == i))
        students = portal.class_students(kid)
        st.write(", ".join(f"{u.display_name} ({u.email})" for u in students) or "No students have joined yet.")
        if st.button("Issue a new join code", key="regen_code",
                     help="The old code stops working. Students who already joined stay in the class."):
            new = portal.regenerate_join_code(kid)
            st.session_state["home_msg"] = f"New join code: {new}"
            st.rerun()
else:
    st.info("Create a class first. Students join it with its join code when they register.")
with st.form("new_class", clear_on_submit=True):
    cname = st.text_input("New class name", placeholder="e.g. Biology 9A")
    if st.form_submit_button("Create class") and cname.strip():
        try:
            k = portal.create_class(cname)
            st.session_state["home_msg"] = f"Created class {k.name}. Join code: {k.join_code}"
            st.rerun()
        except CourseError as e:
            st.error(str(e))

st.divider()

# --- assignments -------------------------------------------------------------------------------
assignments = portal.assignments()
class_names = {k.class_id: k.name for k in classes}
head, btn = st.columns([4, 1])
head.subheader("Assignments")
if btn.button("➕ New assignment", key="to_new_assignment", type="primary", use_container_width=True):
    st.session_state["show_new_assignment"] = True
if not assignments:
    st.session_state["show_new_assignment"] = True

if assignments:
    rows = []
    for a in assignments:
        subs = portal.submissions(a.assignment_id, current_only=True)
        rows.append({"assignment": a.title, "id": a.assignment_id, "class": class_names.get(a.class_id or "", "—"),
                     "status": a.status, "due": fmt(a.due_at), "submissions": len(subs),
                     "rubric": "✅" if portal.rubric(a.assignment_id) else "missing"})
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)

if st.session_state.get("show_new_assignment"):
    with st.container(border=True):
        st.markdown("**➕ New assignment**")
        existing_ids = {a.assignment_id for a in assignments}
        new_id = st.text_input("Assignment id (letters, digits, _ . -)", key="na_id", placeholder="e.g. bio_unit2")
        clash = None
        if new_id.strip():
            if not ID_PATTERN.fullmatch(new_id.strip()):
                clash = "The assignment id may only contain letters, digits, '_', '.' and '-'."
            elif new_id.strip() in existing_ids:
                clash = f"An assignment called **{new_id.strip()}** already exists. Choose another id."
            if clash:
                st.warning(clash)
        title = st.text_input("Title", key="na_title", placeholder="e.g. Unit 2 quiz")
        kopts = [None] + [k.class_id for k in classes]
        klass = st.selectbox("Class", kopts, key="na_class",
                             format_func=lambda i: "Choose later" if i is None else class_names[i])
        instructions = st.text_area("Instructions for students", key="na_instructions", height=100)
        due = deadline_inputs("na")
        late = st.checkbox("Accept late uploads (they are marked late)", key="na_late")
        c1, c2 = st.columns([1, 4])
        if c1.button("Create", type="primary", key="na_create", disabled=bool(clash) or not new_id.strip()):
            try:
                a = portal.create_assignment(new_id.strip(), title, class_id=klass, instructions=instructions,
                                             due_at=due, allow_late=late)
            except (CourseError, AccessDenied) as e:
                st.error(str(e))
            else:
                st.session_state["show_new_assignment"] = False
                state._remember("assignment", a.assignment_id)
                st.session_state["home_msg"] = (f"Created {a.title} as a draft. Add its rubric on **Rubric & References**, "
                                                "then publish it.")
                st.rerun()
        if assignments and c2.button("Cancel", key="na_cancel"):
            st.session_state["show_new_assignment"] = False
            st.rerun()

if not assignments:
    st.stop()

# --- edit one assignment -----------------------------------------------------------------------
st.divider()
aid = state.pick_assignment(assignments, "Edit assignment")
a = portal.assignment(aid)
rubric = portal.rubric(aid)
st.markdown(f"Status **{a.status}**" + (f" · published {fmt(a.published_at)}" if a.published_at else "")
            + (f" · results published {fmt(a.results_published_at)}" if a.results_published_at else ""))

editable = a.status != "closed"
with st.form(f"edit_{aid}"):
    e_title = st.text_input("Title", value=a.title, disabled=not editable)
    kopts = [None] + [k.class_id for k in classes]
    e_class = st.selectbox("Class", kopts, index=kopts.index(a.class_id) if a.class_id in kopts else 0,
                           format_func=lambda i: "No class yet" if i is None else class_names[i], disabled=not editable)
    e_instr = st.text_area("Instructions for students", value=a.instructions, height=120, disabled=not editable)
    e_due = deadline_inputs(f"edit_{aid}", a.due_at)
    e_late = st.checkbox("Accept late uploads (they are marked late)", value=a.allow_late, disabled=not editable)
    saved = st.form_submit_button("Save changes", disabled=not editable)
if saved:
    try:
        portal.update_assignment(aid, title=e_title, class_id=e_class, instructions=e_instr, allow_late=e_late,
                                 due_at=e_due)
        st.session_state["home_msg"] = "Saved."
        st.rerun()
    except (CourseError, AccessDenied) as e:
        st.error(str(e))

c1, c2, c3 = st.columns(3)
if a.status == "draft":
    if not rubric:
        c1.caption("Add a rubric before publishing.")
    if c1.button("Publish to students", type="primary", disabled=rubric is None or not a.class_id, key="publish"):
        try:
            portal.publish(aid)
            st.session_state["home_msg"] = "Published: students in the class can now see it and upload."
            st.rerun()
        except CourseError as e:
            st.error(str(e))
elif a.status == "published":
    if c1.button("Close (stop uploads)", key="close"):
        portal.close(aid)
        st.rerun()
else:
    if c1.button("Reopen", key="reopen"):
        portal.reopen(aid)
        st.rerun()
if c2.button("Rubric & reference documents →", key="to_rubric"):
    state.go("rubric", assignment_id=aid)
if c3.button("Submissions →", key="to_subs"):
    state.go("submit", assignment_id=aid)

with st.expander("Model answers (files for your reference; the grader uses the rubric's model answers)"):
    for f in portal.model_answers(aid):
        st.download_button(f"⬇ {f.original_name}", (portal.storage.root / f.path).read_bytes(),
                           file_name=f.original_name, key=f"ma_{f.id}")
    up = st.file_uploader("Add model answer files (PDF or image)", type=["pdf", "png", "jpg", "jpeg"],
                          accept_multiple_files=True, key=f"ma_up_{aid}")
    if up and st.button("Upload model answers", key=f"ma_btn_{aid}"):
        with tempfile.TemporaryDirectory() as tmp:
            for f in up:
                p = Path(tmp) / "upload"
                p.write_bytes(f.getvalue())
                portal.add_model_answer(aid, p, f.name)
        st.session_state["home_msg"] = f"Added {len(up)} model answer file(s)."
        st.rerun()

if a.owner_teacher_id == portal.user.user_id:
    with st.expander("Co-teachers"):
        staff = [portal.auth.get_user(t) for t in portal.courses.staff(aid)]
        st.write(", ".join(u.display_name for u in staff if u) or "Only you.")
        co = st.text_input("Add a co-teacher by e-mail", key=f"co_{aid}")
        if st.button("Add co-teacher", key=f"co_btn_{aid}") and co.strip():
            try:
                u = portal.add_co_teacher(aid, co)
                st.session_state["home_msg"] = f"{u.display_name} can now manage this assignment."
                st.rerun()
            except (CourseError, AccessDenied) as e:
                st.error(str(e))
