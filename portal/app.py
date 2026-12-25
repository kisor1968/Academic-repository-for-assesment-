"""Departmental portal - app."""
import streamlit as st
from portal.config import (
    BASE_DIR,
    COPYRIGHT_YEAR,
    DEFAULT_LANGUAGE,
    DEPARTMENTS,
    INSTITUTION_NAME,
    LOGO_FILES,
)
from portal.i18n import LANGS, tr, trf
from portal.storage_backends import StorageError, slugify
from portal.department_store import DeptStore
from portal.backups_reviews import maybe_auto_backup
from portal.auth import (
    apply_admin_reset_secret,
    audit,
    can_manage,
    current_student,
    current_user,
    ensure_admin_bootstrap,
    is_admin,
    student_logout,
)
from portal.ui import (
    ADMIN_PAGES,
    P_ACCOUNT,
    P_ADMIN,
    P_ANALYTICS,
    P_CARD,
    P_CREATOR,
    P_ERP,
    P_EVAL,
    P_FACULTY,
    P_FAQ,
    P_HOME,
    P_LAB,
    P_LIBRARY,
    P_LOCKER,
    P_LOGIN,
    P_MATERIALS,
    P_NAAC,
    P_NOTICES,
    P_REVIEWS,
    P_ROSTER,
    P_SURVEY,
    P_TAKE,
    P_TESTS,
    P_UPLOAD,
    TEACHER_PAGES,
    apply_theme,
    render_footer,
)
from portal.views.home import render_home
from portal.views.login import render_login
from portal.views.account import render_account
from portal.views.admin import render_admin
from portal.views.student import render_assessment, render_report_card
from portal.views.materials import render_materials_manager, render_study_materials
from portal.views.tests import render_tests_manager
from portal.views.roster import render_roster_manager
from portal.views.guide import render_faq, render_reviews, sidebar_guide
from portal.views.creator import render_creator
from portal.views.evaluation import render_evaluation
from portal.views.library import P_STOCK, render_library
from portal.views.stock import render_stock
from portal.views.analytics import render_analytics
from portal.views.quality import render_naac_evidence, render_survey
from portal.views.evidence import render_locker
from portal.views.mentoring_common import P_EPORTFOLIO, P_EVENTS, P_GRIEVANCE, P_MENTOR
from portal.views.mentoring import render_mentoring
from portal.views.grievance import render_grievance
from portal.views.eportfolio import render_eportfolio
from portal.views.events import _ev_get_certificate, render_events
from portal.views.lab import _lab, render_lab
from portal.views.faculty_profile_page import render_faculty_profile
from portal.views.erp_page import render_erp
from portal.views.notices import render_notices


def main():
    st.session_state.setdefault("lang", DEFAULT_LANGUAGE)
    apply_theme()
    # Students scanning the attendance QR (?s=<class>&t=<code>) or opening the class-code link (?lc=<department>)
    # land here: show only the student attendance page.
    if ("s" in st.query_params or "lc" in st.query_params) and _lab is not None:
        try:
            _lab.render_student()
        except StorageError as e:
            st.error(trf("💾 Storage problem: {0}", e))
        st.stop()
    apply_admin_reset_secret()
    ensure_admin_bootstrap()
    try:
        maybe_auto_backup()
    except Exception:
        pass            # a failed automatic backup must never stop the portal from opening

    user = current_user()
    dept = st.session_state.get("dept")
    if "flash" in st.session_state:
        st.warning(tr(st.session_state.pop("flash")))

    def allowed_pages():
        pages = [P_HOME, P_FAQ, P_REVIEWS]
        if dept:
            pages += [P_NOTICES, P_TAKE, P_MATERIALS, P_CARD, P_LIBRARY, P_SURVEY, P_MENTOR, P_GRIEVANCE, P_EPORTFOLIO, P_EVENTS]
        if user is None:
            pages.append(P_LOGIN)
        else:
            if can_manage(user, dept):
                pages += [P_CREATOR, P_TESTS, P_ROSTER, P_UPLOAD, P_EVAL, P_ANALYTICS, P_LOCKER, P_NAAC, P_LAB, P_FACULTY, P_STOCK, P_ERP]
            if is_admin(user):
                pages.append(P_ADMIN)
            pages.append(P_ACCOUNT)
        return pages

    # QR deep links: choose the department BEFORE the page list is built, and apply each link only once
    # (otherwise the visitor could never leave the Events page).
    qp = st.query_params
    link = tuple(qp.get(k, "") for k in ("goto", "dept", "event", "token", "verify"))
    new_link = link[0] == "events" and st.session_state.get("_qr_link") != link
    if new_link:
        wanted = link[1]
        if not wanted and link[4]:      # certificates printed earlier carry no department
            wanted = (_ev_get_certificate(link[4].strip().upper()) or {}).get("department", "")
        match = next((d for d in DEPARTMENTS if wanted in (d, slugify(d))), None)
        if match:
            st.session_state["dept"] = dept = match
    pages = allowed_pages()
    if new_link and P_EVENTS in pages:
        st.session_state["nav"] = P_EVENTS
        st.session_state["_qr_link"] = link
    if user and user.get("must_change"):
        pages = [P_ACCOUNT]

    if "_goto" in st.session_state:
        target = st.session_state.pop("_goto")
        if target in pages:
            st.session_state["nav"] = target
    if st.session_state.get("nav") not in pages:
        st.session_state["nav"] = pages[0]

    with st.sidebar:
        logo = next((p for p in (BASE_DIR / n for n in LOGO_FILES) if p.exists()), None)
        if logo:
            st.image(str(logo), width=110)
        st.radio("🌐 Language / ভাষা", list(LANGS), key="lang", format_func=LANGS.get, horizontal=True)
        st.markdown(tr("## 🎓 Portal"))
        stu = current_student(dept) if dept else None
        if user is not None:
            st.markdown(trf("<span class='role-chip'>{0} · {1}</span>", user['role'].upper(), user['username']), unsafe_allow_html=True)
        elif not stu:
            st.markdown(tr("<span class='role-chip student'>STUDENT / GUEST</span>"), unsafe_allow_html=True)
        st.markdown(trf("**Department:** {0}", dept or tr("— not selected —")))
        if stu:
            st.markdown(trf("<span class='role-chip student'>🎓 {0} · {1}</span>", stu["name"], stu["roll"]), unsafe_allow_html=True)
            if st.button(tr("🚪 Student logout"), key="stu_logout"):
                student_logout()
                for k in [k for k in st.session_state if k.startswith("w_") or k.startswith("stu_")]:
                    del st.session_state[k]
                st.rerun()
        # Compact, role-aware navigation. Page routing and RBAC remain unchanged.
        nav_groups = []
        if user is None:
            nav_groups.append((tr("🎓 Student Zone"), "student", [
                P_NOTICES, P_TAKE, P_CARD, P_MATERIALS, P_LIBRARY, P_SURVEY,
                P_MENTOR, P_GRIEVANCE, P_EPORTFOLIO, P_EVENTS,
            ]))
        if user is not None and can_manage(user, dept):
            nav_groups.append((tr("👨‍🏫 Faculty Workspace"), "faculty", [
                P_NOTICES, P_CREATOR, P_TESTS, P_ROSTER, P_UPLOAD, P_EVAL, P_ANALYTICS, P_LAB, P_FACULTY, P_ERP,
            ]))
            nav_groups.append((tr("🏢 Department Management"), "department", [
                P_LIBRARY, P_STOCK, P_MENTOR, P_GRIEVANCE, P_SURVEY, P_EPORTFOLIO, P_EVENTS,
                P_LOCKER, P_NAAC,
            ]))
        if user is not None and is_admin(user):
            nav_groups.append((tr("🛡️ Administration"), "admin", [P_ADMIN]))

        nav_groups.append((tr("ℹ️ Help & Information"), "help", [P_FAQ, P_REVIEWS]))
        access_pages = [P_LOGIN] if user is None else [P_ACCOUNT]
        nav_groups.append((tr("🔐 Account & Access"), "access", access_pages))

        visible_nav_pages = [P_HOME] if P_HOME in pages else []
        for _, _, group_pages in nav_groups:
            visible_nav_pages.extend(p for p in group_pages if p in pages)
        # Keep deep links and the account password-change flow valid.
        if user and user.get("must_change"):
            visible_nav_pages = [P_ACCOUNT] if P_ACCOUNT in pages else []
        if not visible_nav_pages:
            visible_nav_pages = pages[:1]
        if st.session_state.get("nav") not in visible_nav_pages:
            st.session_state["nav"] = visible_nav_pages[0]

        if P_HOME in visible_nav_pages:
            if st.button(
                tr(P_HOME), key="nav_home_button",
                type="primary" if st.session_state.get("nav") == P_HOME else "secondary",
                use_container_width=True,
            ):
                st.session_state["nav"] = P_HOME
                st.rerun()

        for group_label, group_key, group_pages in nav_groups:
            available = [p for p in group_pages if p in visible_nav_pages]
            if not available:
                continue
            active_in_group = st.session_state.get("nav") in available
            with st.expander(group_label, expanded=active_in_group):
                for i, target in enumerate(available):
                    if st.button(
                        tr(target), key=f"nav_{group_key}_{i}",
                        type="primary" if st.session_state.get("nav") == target else "secondary",
                        use_container_width=True,
                    ):
                        st.session_state["nav"] = target
                        st.rerun()

        page = st.session_state.get("nav", visible_nav_pages[0])
        sidebar_guide(user, dept)
        if user:
            st.caption(tr("Session auto-expires after 30 idle minutes."))
        st.caption(trf("© {0} {1}", COPYRIGHT_YEAR, INSTITUTION_NAME))

    if page in TEACHER_PAGES and not can_manage(user, dept):
        audit("access_denied", user["username"] if user else "student", f"{page} / {dept}")
        st.error(tr("⛔ Access denied. This page is restricted to faculty of the selected department."))
        render_footer()
        st.stop()
    if page in ADMIN_PAGES and not is_admin(user):
        audit("access_denied", user["username"] if user else "student", page)
        st.error(tr("⛔ Access denied. Administrators only."))
        render_footer()
        st.stop()

    try:
        if page == P_HOME:
            render_home()
        elif page == P_LOGIN:
            render_login(dept)
        elif page == P_ACCOUNT and user:
            render_account(user)
        elif page == P_ADMIN:
            render_admin(user)
        elif page == P_FAQ:
            render_faq()
        elif page == P_REVIEWS:
            render_reviews(user)
        elif dept is None:
            st.warning(tr("Please select a department on the Home page first."))
        else:
            store = DeptStore(dept)
            if page == P_TAKE:
                render_assessment(store)
            elif page == P_MATERIALS:
                render_study_materials(store)
            elif page == P_UPLOAD:
                render_materials_manager(store, user)
            elif page == P_TESTS:
                render_tests_manager(store, user)
            elif page == P_ROSTER:
                render_roster_manager(store, user)
            elif page == P_CARD:
                render_report_card(store)
            elif page == P_CREATOR:
                render_creator(store)
            elif page == P_EVAL:
                render_evaluation(store, user)
            elif page == P_ANALYTICS:
                render_analytics(store, user)
            elif page == P_LIBRARY:
                render_library(store, user)
            elif page == P_STOCK:
                render_stock(store, user)
            elif page == P_SURVEY:
                render_survey(store, user)
            elif page == P_NAAC:
                render_naac_evidence(store, user)
            elif page == P_LOCKER:
                render_locker(store, user)
            elif page == P_MENTOR:
                render_mentoring(store, user)   
            elif page == P_GRIEVANCE:
                render_grievance(store, user)
            elif page == P_EPORTFOLIO:
                render_eportfolio(store, user)
            elif page == P_EVENTS:
                render_events(store, user)
            elif page == P_LAB:
                render_lab(user, dept)
            elif page == P_FACULTY:
                render_faculty_profile(user, dept)
            elif page == P_NOTICES:
                render_notices(store, user)
            elif page == P_ERP:
                render_erp(user, dept)
    except StorageError as e:
        st.error(trf("💾 Storage problem: {0}", e))
        st.info(tr("Check the Supabase keys in Secrets and the setup SQL (Admin Console → Storage & Backup → Test connection)."))

    render_footer()
