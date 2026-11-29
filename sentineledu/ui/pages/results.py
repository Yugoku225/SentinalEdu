"""Results & Publishing (TASKS 8.7, Phase 10 R10).

Publish approved results to students, see the class-level summary (teacher-approved marks only), and
export. Students see nothing until a result is published; unapproved submissions are never published.
"""
import altair as alt
import pandas as pd
import streamlit as st

from sentineledu.services.export import results_csv, results_json, results_rows
from sentineledu.ui import auth as auth_ui
from sentineledu.ui import state

st.title("Results & Publishing")
portal = auth_ui.teacher_portal()  # stops the page unless a teacher is logged in (D-30)
deps = state.deps()
storage = deps.storage

assignment = state.pick_assignment(portal.assignments())
if not assignment:
    st.stop()
state.require_rubric(portal, assignment)
if msg := st.session_state.pop("results_msg", None):
    st.success(msg)

summary = portal.class_summary(assignment)
c = st.columns(5)
c[0].metric("Class size", summary.class_size)
c[1].metric("Submitted", summary.submitted, help=f"{summary.late} late")
c[2].metric("Finalised", summary.finalised)
c[3].metric("Published", summary.published)
c[4].metric("Average", f"{summary.average:.1f} / {summary.max_total:g}" if summary.average is not None else "–")

unpublished = summary.finalised - summary.published
if unpublished:
    st.info(f"{unpublished} approved result(s) are not visible to students yet.")
    if st.button(f"Publish {unpublished} approved result(s) to students", type="primary", key="publish_all"):
        done = portal.publish_results(assignment)
        st.session_state["results_msg"] = f"Published {len(done)} result(s). Students can now see their marks and feedback."
        st.rerun()
elif summary.finalised:
    st.caption("All approved results are published.")
waiting = summary.submitted - summary.finalised
if waiting:
    st.caption(f"{waiting} submission(s) are not approved yet; they will not be published.")
if summary.not_submitted:
    with st.expander(f"Not submitted ({len(summary.not_submitted)})"):
        st.write(", ".join(summary.not_submitted))

if not summary.finalised:
    st.info("No finalised results yet. Approve submissions on **Teacher Review** first.")
    st.stop()

# --- class summary ---------------------------------------------------------------------------------
st.subheader("Class summary")
st.caption("Teacher-approved marks only, one per student (the latest attempt).")
c = st.columns(3)
c[0].metric("Median", f"{summary.median:g}")
c[1].metric("Lowest", f"{summary.lowest:g}")
c[2].metric("Highest", f"{summary.highest:g}")
st.dataframe(pd.DataFrame([{"question": q.question_id, "prompt": q.prompt, "average": round(q.average, 2),
                            "out of": q.max_marks, "average %": round(100 * q.average / q.max_marks)}
                           for q in summary.per_question if q.average is not None]),
             hide_index=True, use_container_width=True)
dist = pd.DataFrame({"total": summary.totals})
st.altair_chart(alt.Chart(dist).mark_bar().encode(
    x=alt.X("total:Q", bin=alt.Bin(step=max(summary.max_total / 10, 0.5)), title="Final total",
            scale=alt.Scale(domain=[0, summary.max_total])),
    y=alt.Y("count():Q", title="Students")).properties(height=220), use_container_width=True)

# --- table and export ------------------------------------------------------------------------------
st.subheader("Finalised results")
rows = results_rows(storage, assignment)
for r in rows:
    meta = storage.decision_meta(r["submission_id"]) or {}
    r["student"] = portal.student_name(portal.submission(r["submission_id"]))
    r["published"] = "yes" if meta.get("published_at") else ""
df = pd.DataFrame(rows)
front = ["student", "total", "max_total", "published", "reviewer"]
st.dataframe(df[front + [c for c in df.columns if c not in front]], hide_index=True, use_container_width=True)
left, right = st.columns(2)
left.download_button("Download CSV", results_csv(storage, assignment), file_name=f"{assignment}_results.csv",
                     mime="text/csv")
right.download_button("Download JSON (with feedback and overrides)", results_json(storage, assignment),
                      file_name=f"{assignment}_results.json", mime="application/json")
