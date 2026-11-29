"""Rubric & References (TASKS 8.2, Phase 10 R6).

For one of the teacher's own assignments: create or update its marking rubric (quick form: one
full/partial/none criterion per question, D-06; or JSON import, validated) and upload reference documents
for RAG. The assignment id is always the selected assignment's, so a rubric can never land on someone
else's assignment. New assignments are created on **Classes & Assignments** (the ➕ button links there).
"""
import json
import re

import streamlit as st

from sentineledu.schemas.rubric import Rubric
from sentineledu.services.access import AccessDenied
from sentineledu.services.courses import CourseError
from sentineledu.services.rag import RagError
from sentineledu.services.rubric import RubricError, from_simple_model_answer, rubric_summary, validate_rubric
from sentineledu.ui import auth as auth_ui
from sentineledu.ui import state

portal = auth_ui.teacher_portal()  # stops the page unless a teacher is logged in (D-30)
st.title("Rubric & References")

top_left, top_right = st.columns([4, 1])
if top_right.button("➕ New assignment", key="to_new", type="primary", use_container_width=True):
    st.session_state["show_new_assignment"] = True
    state.go("teacher_home")
with top_left:
    assignment = state.pick_assignment(portal.assignments(), "Assignment")
if not assignment:
    st.stop()

if msg := st.session_state.pop("rubric_saved", None):
    st.success(msg)

a = portal.assignment(assignment)
rubric = portal.rubric(assignment)


def save(new_rubric: Rubric | dict | str) -> None:
    try:
        saved = portal.save_rubric(assignment, new_rubric)
    except (RubricError, CourseError, AccessDenied) as e:
        st.error(str(e))
        return
    st.session_state["rubric_saved"] = (f"Saved rubric version {saved.version} for **{assignment}**: "
                                        f"{len(saved.questions)} question(s), {saved.max_total:g} marks.")
    st.rerun()


def quick_form(prefix: str, title: str) -> None:
    st.caption("Each question gets one criterion with three levels: full, partial (about half) and none. "
               "For several criteria per question, use **Import JSON**.")
    n = st.number_input("Number of questions", min_value=1, max_value=15, value=3, step=1, key=f"{prefix}_n")
    with st.form(f"{prefix}_form"):
        questions = []
        for i in range(int(n)):
            st.markdown(f"**Question {i + 1}**")
            cols = st.columns([1, 4, 1])
            qid = cols[0].text_input("Id", value=f"Q{i + 1}", key=f"{prefix}_qid_{i}")
            prompt = cols[1].text_input("Question", key=f"{prefix}_prompt_{i}")
            marks = cols[2].number_input("Marks", min_value=0.5, value=2.0, step=0.5, key=f"{prefix}_marks_{i}")
            model = st.text_area("Model answer", key=f"{prefix}_model_{i}", height=80)
            questions.append((qid.strip(), prompt.strip(), float(marks), model.strip()))
        submitted = st.form_submit_button("Save rubric", type="primary")
    if not submitted:
        return
    problems = [f"Question {i + 1}: the question text and model answer are required."
                for i, (_, p, _, m) in enumerate(questions) if not p or not m]
    problems += [f"Question {i + 1}: the id may only contain letters, digits, '_', '.' and '-'."
                 for i, (q, _, _, _) in enumerate(questions) if not re.fullmatch(r"[A-Za-z0-9_.-]+", q)]
    if problems:
        for p in problems:
            st.error(p)
        return
    try:
        parts = [from_simple_model_answer(m, mk, assignment_id=assignment, question_id=q, prompt=p).questions[0]
                 for q, p, mk, m in questions]
        save({"assignment_id": assignment, "title": title or a.title,
              "questions": [json.loads(q.model_dump_json()) for q in parts]})
    except RubricError as e:
        st.error(str(e))


def json_import(prefix: str) -> None:
    st.caption(f"`assignment_id` in the JSON must be `{assignment}`.")
    up = st.file_uploader("Rubric JSON file", type=["json"], key=f"{prefix}_json_file")
    text = st.text_area("…or paste the JSON", height=200, key=f"{prefix}_json_text")
    if st.button("Validate and save", key=f"{prefix}_json_save"):
        raw = up.getvalue().decode("utf-8") if up else text
        if not raw.strip():
            st.error("Upload a file or paste the rubric JSON first.")
            return
        try:
            parsed = validate_rubric(raw)
        except RubricError as e:
            st.error(str(e))
            return
        if parsed.assignment_id != assignment:
            st.error(f"This JSON is for assignment **{parsed.assignment_id}**, not **{assignment}**. "
                     "To create a different assignment, use **➕ New assignment**.")
            return
        save(parsed)


# --- current rubric ----------------------------------------------------------------------------
if rubric:
    c1, c2, c3 = st.columns(3)
    c1.metric("Questions", len(rubric.questions))
    c2.metric("Total marks", f"{rubric.max_total:g}")
    c3.metric("Rubric version", rubric.version)
    with st.expander("Rubric", expanded=False):
        st.code(rubric_summary(rubric), language=None)
        st.download_button("Download rubric JSON", rubric.model_dump_json(indent=2), file_name=f"{assignment}_rubric.json",
                           mime="application/json")
else:
    st.warning("This assignment has no rubric yet. Students cannot see it until it has one and is published.")

# --- reference documents -----------------------------------------------------------------------
st.subheader("Reference documents")
sources, chunks = portal.reference_documents(assignment)
if sources:
    st.write(f"**{chunks} chunks** indexed from {len(sources)} document(s): " + ", ".join(sources))
else:
    st.caption("No reference documents yet. Grading then relies on the rubric and model answers alone.")
refs = st.file_uploader("Add reference PDF or TXT", type=["pdf", "txt", "md"], accept_multiple_files=True, key="ref_upload")
if refs and st.button("Index reference documents"):
    try:
        n = portal.add_reference_documents(assignment, [(f.name, f.getvalue()) for f in refs])
        st.success(f"Indexed: the assignment now has {n} chunks.")
    except RagError as e:
        st.error(str(e))

# --- create or update --------------------------------------------------------------------------
st.divider()
if rubric:
    st.subheader(f"Update the rubric of {a.title}")
    st.caption(f"Saving creates rubric version {rubric.version + 1}; earlier versions are kept. Submissions already "
               "graded keep their marks. Send them back for re-evaluation from Teacher Review to grade them "
               "against the new version.")
else:
    st.subheader(f"Create the rubric of {a.title}")
form_tab, json_tab = st.tabs(["Quick form", "Import JSON"])
prefix = f"rub_{assignment}"
with form_tab:
    r_title = st.text_input("Rubric title", value=rubric.title if rubric else a.title, key=f"{prefix}_title")
    quick_form(prefix, r_title.strip())
with json_tab:
    json_import(prefix)
