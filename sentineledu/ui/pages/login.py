"""Log in, or register as a student with a class join code (Phase 10 R5)."""
import streamlit as st

from sentineledu.services.auth import AuthError
from sentineledu.services.courses import CourseError, CourseService
from sentineledu.ui import auth as auth_ui
from sentineledu.ui import state

st.title("SentinelEdu")
st.caption("Handwritten assignments, marked with evidence and approved by your teacher.")

login_tab, register_tab = st.tabs(["Log in", "I'm a new student"])

with login_tab:
    with st.form("login_form"):
        email = st.text_input("E-mail", key="login_email")
        password = st.text_input("Password", type="password", key="login_password")
        go = st.form_submit_button("Log in", type="primary")
    if go:
        try:
            _, token = auth_ui.auth_service().login(email, password)
        except AuthError as e:
            st.error(str(e))
        else:
            auth_ui.sign_in(token)
            st.rerun()
    st.caption("Teachers: your account is created by the school administrator.")

with register_tab:
    st.caption("Ask your teacher for the class join code.")
    with st.form("register_form"):
        name = st.text_input("Your name", key="reg_name")
        r_email = st.text_input("E-mail", key="reg_email")
        r_pw = st.text_input("Password (at least 8 characters)", type="password", key="reg_pw")
        r_pw2 = st.text_input("Repeat password", type="password", key="reg_pw2")
        code = st.text_input("Class join code", key="reg_code")
        reg = st.form_submit_button("Create account", type="primary")
    if reg:
        if r_pw != r_pw2:
            st.error("The passwords do not match.")
        else:
            auth = auth_ui.auth_service()
            try:
                CourseService(state.storage()).register_student(auth, r_email, r_pw, name, code)
                _, token = auth.login(r_email, r_pw)
            except (AuthError, CourseError) as e:
                st.error(str(e))
            else:
                auth_ui.sign_in(token)
                st.rerun()
