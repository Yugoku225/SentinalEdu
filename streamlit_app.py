"""SentinelEdu dashboard entry point (TASKS 8.1 and Phase 10 R5, ARCHITECTURE §10, DECISIONS D-13, D-30).

    streamlit run streamlit_app.py

Navigation depends on who is logged in. Logged out, only the login/registration page exists.
Teachers see the teaching pages and the unchanged legacy app; students see their own pages.
Each page also checks the role itself (sentineledu/ui/auth.py).
"""
import streamlit as st

from sentineledu.ui import auth as auth_ui

st.set_page_config(page_title="SentinelEdu", page_icon="🛡️", layout="wide")

TEACHER_PAGES = {
    "Teaching": [
        st.Page("sentineledu/ui/pages/teacher_home.py", title="Classes & Assignments", icon="🏫", default=True),
        st.Page("sentineledu/ui/pages/assignments.py", title="Rubric & References", icon="📚"),
        st.Page("sentineledu/ui/pages/submit.py", title="Submissions & Agents", icon="📤"),
        st.Page("sentineledu/ui/pages/extraction_review.py", title="Extraction Review", icon="✍️"),
        st.Page("sentineledu/ui/pages/teacher_review.py", title="Teacher Review", icon="✅"),
        st.Page("sentineledu/ui/pages/integrity.py", title="Integrity", icon="🔍"),
        st.Page("sentineledu/ui/pages/results.py", title="Results & Publishing", icon="📊"),
    ],
    "Original app": [
        st.Page("app.py", title="Legacy Evaluator", icon="📝"),
    ],
}
STUDENT_PAGES = {
    "My work": [
        st.Page("sentineledu/ui/pages/student_assignments.py", title="My Assignments", icon="📝", default=True),
        st.Page("sentineledu/ui/pages/student_results.py", title="My Results", icon="🎓"),
    ],
}

user = auth_ui.current_user()
if user is None:
    pages = [st.Page("sentineledu/ui/pages/login.py", title="Log in", icon="🔐", default=True)]
else:
    auth_ui.account_sidebar(user)
    pages = TEACHER_PAGES if user.is_teacher else STUDENT_PAGES

st.navigation(pages).run()
