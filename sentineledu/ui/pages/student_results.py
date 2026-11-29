"""Student — My Results (Phase 10 R11).

Published results only: total, marks per question and criterion, the feedback the teacher approved, and
the teacher's comment. Never the agents' reasoning, flags, or the teacher's private override reasons.
A submission id in the URL is used only if it is this student's own published result.
"""
from datetime import datetime

import pandas as pd
import streamlit as st

from sentineledu.ui import auth as auth_ui
from sentineledu.ui import state

portal = auth_ui.student_portal()
st.title("My Results")
LOCAL_TZ = datetime.now().astimezone().tzinfo

results = portal.history()
if not results:
    st.info("No results yet. They appear here after your teacher has marked and published them.")
    st.stop()

by_id = {r.submission_id: r for r in results}
ids = list(by_id)
wanted = state.remembered("submission")
sid = st.selectbox("Result", ids, index=ids.index(wanted) if wanted in ids else 0, key="result_pick",
                   format_func=lambda i: f"{by_id[i].assignment_title} (attempt {by_id[i].attempt})")
state._remember("submission", sid)
r = by_id[sid]

st.subheader(r.assignment_title)
c1, c2 = st.columns(2)
c1.metric("Your mark", f"{r.total:g} / {r.max_total:g}")
c2.metric("Percentage", f"{100 * r.total / r.max_total:.0f}%" if r.max_total else "–")
st.caption(f"Published {r.published_at.astimezone(LOCAL_TZ):%d %b %Y, %H:%M}")
if r.summary_feedback:
    st.info(r.summary_feedback)
if r.teacher_comment:
    st.markdown(f"**Your teacher's comment:** {r.teacher_comment}")

st.dataframe(pd.DataFrame([{"question": q.question_id, "prompt": q.prompt, "marks": q.marks, "out of": q.max_marks}
                           for q in r.questions]), hide_index=True, use_container_width=True)

for q in r.questions:
    with st.expander(f"{q.question_id} — {q.marks:g} / {q.max_marks:g}: {q.prompt}"):
        for c in q.criteria:
            st.markdown(f"- {c.description}: **{c.marks:g} / {c.max_marks:g}**")
        if q.strengths:
            st.markdown("**What went well**\n" + "\n".join(f"- {x}" for x in q.strengths))
        if q.improvements:
            st.markdown("**To improve**\n" + "\n".join(f"- {x}" for x in q.improvements))
        if q.next_steps:
            st.markdown("**Next steps**\n" + "\n".join(f"- {x}" for x in q.next_steps))

st.divider()
st.subheader("History")
st.dataframe(pd.DataFrame([{"assignment": h.assignment_title, "attempt": h.attempt,
                            "marks": f"{h.total:g} / {h.max_total:g}",
                            "published": h.published_at.astimezone(LOCAL_TZ).strftime("%d %b %Y")} for h in results]),
             hide_index=True, use_container_width=True)
