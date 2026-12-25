"""Departmental portal - home."""
import streamlit as st
from portal.config import DEPARTMENTS, INSTITUTION_ADDRESS, INSTITUTION_NAME
from portal.i18n import dname, lang, tr
from portal.auth import can_manage, current_user
from portal.ui import (
    P_ANALYTICS,
    P_CREATOR,
    P_EVAL,
    P_ROSTER,
    P_TAKE,
    P_TESTS,
    P_UPLOAD,
    STRETCH,
    goto,
    render_hero,
)


# ======================================================================
# VIEWS/HOME — Landing page: department selection.
# ======================================================================
def _enter():
    choice = st.session_state.get(f"dept_choice_{lang()}")
    if choice != st.session_state.get("dept"):
        for k in ("stu_step", "stu_draft", "stu_primed", "stu_result"):
            st.session_state.pop(k, None)
    st.session_state["dept"] = choice
    goto(P_TAKE)


def render_home():
    render_hero(320)
    st.title(tr("Academia"))
    st.markdown("<div style='font-size:1.05rem;font-weight:600;color:#d6f6ff;margin-top:-6px;margin-bottom:10px;'>" + tr("Departmental Repository, Assessment & Grading Portal") + "</div>", unsafe_allow_html=True)
    st.markdown(f"<div style='font-size:1.55rem;font-weight:700;color:#ffd400;line-height:1.15;margin-bottom:2px;'>{tr(INSTITUTION_NAME)}</div><div style='font-size:0.95rem;color:#cfc4ff;line-height:1.25;margin-top:0;'>{tr(INSTITUTION_ADDRESS)}</div>", unsafe_allow_html=True)
    st.markdown("<div style='font-size:0.85rem;color:#cfc4ff;margin-top:14px;'>" + tr("Use the menu on the left (☰ on phones) to switch language.") + "</div>", unsafe_allow_html=True)
    st.markdown("---")

    st.markdown(tr("<div class='dept-card'><h3 style='margin:0'>🏛️ Select Your Department</h3>"
                "<div style='margin-top:6px'>Pick the department whose assessments and resources you need.</div></div>"),
                unsafe_allow_html=True)
    current = st.session_state.get("dept")
    idx = DEPARTMENTS.index(current) if current in DEPARTMENTS else None
    st.selectbox(
        tr("Choose the academic department whose resources you want to access"),
        DEPARTMENTS, index=idx, placeholder=tr("Select a department…"), key=f"dept_choice_{lang()}", format_func=dname,
    )

    chosen = st.session_state.get(f"dept_choice_{lang()}")
    st.button(tr("🚀 Enter Student Portal"), type="primary", disabled=not chosen,
              on_click=_enter, **STRETCH)

    def _role_card(col, text):
        # Heading gets a fixed height and the text always starts at the same level, so the three
        # columns stay aligned even when an emoji (e.g. 🛡️) renders with a taller line box.
        head, body = tr(text).split("\n", 1)
        head = head.lstrip("# ").strip()
        col.markdown(
            "<h5 style='margin:0 0 .5rem 0;padding:0;height:2.6rem;line-height:2.6rem;overflow:visible;"
            "white-space:nowrap;'>" + head + "</h5>"
            "<p style='margin:0;padding:0;line-height:1.6;'>" + body.strip() + "</p>",
            unsafe_allow_html=True,
        )

    c1, c2, c3 = st.columns(3)
    _role_card(c1, "##### 🎓 Students\nTake assessments, review and edit answers, then download your report card.")
    _role_card(c2, "##### 👨‍🏫 Faculty\nSign in from the sidebar to create questions, evaluate and view analytics.")
    _role_card(c3, "##### 🛡️ Administrators\nManage departmental faculty credentials and monitor all departments.")
    signed_in = current_user()
    if signed_in is None:
        st.info(tr("🔐 Faculty and administrators: open **Faculty Login** from the sidebar. "
                "Teacher pages are never shown to students."))
    elif current and can_manage(signed_in, current):
        st.markdown("---")
        st.subheader(tr("👨‍🏫 Faculty Quick Access"))
        quick_links = [
            (P_CREATOR, "✍️ Question Creator"),
            (P_TESTS, "🧪 Tests"),
            (P_ROSTER, "👥 Students"),
            (P_UPLOAD, "📤 Upload Materials"),
            (P_EVAL, "👨‍🏫 Evaluation"),
            (P_ANALYTICS, "📊 Analytics"),
        ]
        quick_cols = st.columns(3)
        for i, (target, label) in enumerate(quick_links):
            with quick_cols[i % 3]:
                if st.button(tr(label), key=f"home_quick_{i}", use_container_width=True):
                    goto(target)
                    st.rerun()
