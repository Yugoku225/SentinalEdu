"""Shared state for the dashboard pages (TASKS 8.8).

Pages keep no work in memory: everything is read from SQLite by id, and the current assignment /
submission is mirrored into the URL query string (`?assignment=...&submission=...`), so a browser
refresh or a shared link reopens the same item. `st.session_state` only carries the selection across
page switches (Streamlit 1.50's `switch_page` cannot pass query parameters).
"""
from typing import Callable, Sequence

import streamlit as st

from sentineledu.config import Settings
from sentineledu.schemas.submission import Submission
from sentineledu.services.rag import RagStore
from sentineledu.services.storage import Storage
from sentineledu.workflow.steps import WorkflowDeps

# Tests replace this with a factory that returns WorkflowDeps wired to fake agents and a temp storage.
DEPS_FACTORY: Callable[[], WorkflowDeps] | None = None

PAGES = {
    "teacher_home": "sentineledu/ui/pages/teacher_home.py",
    "rubric": "sentineledu/ui/pages/assignments.py",
    "assignments": "sentineledu/ui/pages/assignments.py",
    "submit": "sentineledu/ui/pages/submit.py",
    "extraction_review": "sentineledu/ui/pages/extraction_review.py",
    "teacher_review": "sentineledu/ui/pages/teacher_review.py",
    "integrity": "sentineledu/ui/pages/integrity.py",
    "results": "sentineledu/ui/pages/results.py",
}


@st.cache_resource(show_spinner=False)
def _default_deps() -> WorkflowDeps:
    settings = Settings()
    return WorkflowDeps(storage=Storage(settings), settings=settings, rag=RagStore(settings))


def deps() -> WorkflowDeps:
    """WorkflowDeps for this session; stops the page with a readable error if settings are invalid."""
    if DEPS_FACTORY is not None:
        return DEPS_FACTORY()
    try:
        return _default_deps()
    except ValueError as e:  # e.g. GEMINI_API_KEY missing
        st.error(f"SentinelEdu is not configured: {e}")
        st.stop()


def storage() -> Storage:
    return deps().storage


# --- selection that survives refresh --------------------------------------------------------

def _remember(key: str, value: str | None) -> None:
    if value:
        st.query_params[key] = value
        st.session_state[f"selected_{key}"] = value
    elif key in st.query_params:
        del st.query_params[key]


def remembered(key: str) -> str | None:
    return st.query_params.get(key) or st.session_state.get(f"selected_{key}")


def pick_assignment(choices: Sequence, label: str = "Assignment", *, container=st) -> str | None:
    """Select one of `choices` (the assignments the logged-in teacher manages, from the portal)."""
    titles = {a.assignment_id: a.title for a in choices}
    ids = list(titles)
    if not ids:
        container.info("You have no assignments yet. Create one on **Classes & Assignments**.")
        return None
    wanted = remembered("assignment")
    index = ids.index(wanted) if wanted in ids else 0
    choice = container.selectbox(label, ids, index=index, key="pick_assignment",
                                 format_func=lambda i: f"{titles[i]} ({i})" if titles[i] != i else i)
    _remember("assignment", choice)
    return choice


def submission_label(sub: Submission) -> str:
    who = sub.student_ref or "no student ref"
    return f"{who} · {sub.submission_id} · {sub.status.value}"


def pick_submission(submissions: Sequence[Submission], label: str = "Submission", *, container=st,
                    label_for: Callable[[Submission], str] | None = None) -> Submission | None:
    if not submissions:
        return None
    by_id = {s.submission_id: s for s in submissions}
    ids = list(by_id)
    wanted = remembered("submission")
    index = ids.index(wanted) if wanted in ids else 0

    def fmt(i: str) -> str:
        sub = by_id[i]
        if label_for is None:
            return submission_label(sub)
        return f"{label_for(sub)} · attempt {sub.attempt} · {sub.status.value}"
    choice = container.selectbox(label, ids, index=index, format_func=fmt, key="pick_submission")
    _remember("submission", choice)
    return by_id[choice]


def go(page: str, *, submission_id: str | None = None, assignment_id: str | None = None) -> None:
    """Switch page, carrying the selection through session state."""
    if submission_id:
        st.session_state["selected_submission"] = submission_id
    if assignment_id:
        st.session_state["selected_assignment"] = assignment_id
    st.switch_page(PAGES[page])


def require_rubric(portal, assignment_id: str) -> None:
    """Stop the page with a clear note when the assignment has no rubric yet (nothing can be graded)."""
    if portal.rubric(assignment_id) is None:
        st.info("This assignment has no rubric yet. Add one on **Rubric & References**; until then nothing "
                "can be graded or published.")
        st.stop()
