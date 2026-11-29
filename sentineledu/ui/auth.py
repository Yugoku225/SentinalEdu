"""Who is logged in, and page guards (Phase 10 R5, DECISIONS D-30).

The session token lives in `st.session_state` (decision 3: a browser refresh asks you to log in again;
work is never lost because it is all in SQLite). It is re-validated against `auth_sessions` on every
script run, so logout, expiry, a password change or a disabled account take effect immediately.

Every page calls `teacher_portal()` or `student_portal()` first. Navigation only shows the pages for
the user's role, and each page also checks the role itself: a page reached any other way still stops.
"""
import streamlit as st

from sentineledu.services.auth import AuthService, User
from sentineledu.services.student_portal import StudentPortal
from sentineledu.services.teacher_portal import TeacherPortal
from sentineledu.ui import state

TOKEN_KEY = "auth_token"


def auth_service() -> AuthService:
    return AuthService(state.storage())


def current_user() -> User | None:
    token = st.session_state.get(TOKEN_KEY)
    if not token:
        return None
    user = auth_service().user_for_token(token)
    if user is None:  # expired, revoked, or the account was disabled
        st.session_state.pop(TOKEN_KEY, None)
    return user


def sign_in(token: str) -> None:
    for key in list(st.session_state.keys()):  # nothing from a previous user survives
        del st.session_state[key]
    st.session_state[TOKEN_KEY] = token


def sign_out() -> None:
    auth_service().logout(st.session_state.get(TOKEN_KEY))
    for key in list(st.session_state.keys()):
        del st.session_state[key]


def _require(role: str) -> User:
    user = current_user()
    if user is None or user.role != role:
        st.error("Please log in with a " + role + " account to see this page.")
        st.stop()
    return user


def teacher_portal() -> TeacherPortal:
    return TeacherPortal(state.deps(), _require("teacher"))


def student_portal() -> StudentPortal:
    from sentineledu.ui import worker
    deps = state.deps()
    return StudentPortal(deps.storage, _require("student"), on_submitted=worker.submit_callback(deps))


def account_sidebar(user: User) -> None:
    with st.sidebar:
        st.markdown(f"**{user.display_name}**  \n{user.email} · {user.role}")
        if st.button("Log out", key="logout", use_container_width=True):
            sign_out()
            st.rerun()
