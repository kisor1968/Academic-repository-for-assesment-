"""Departmental portal - faculty profile page."""
import streamlit as st
from portal.i18n import tr, trf
from portal.storage_backends import slugify
from portal.auth import _load, full_name_of
from portal.ui import banner


try:                                   # Faculty Profile lives in its own file (faculty_profile.py)
    import faculty_profile as _fp
except Exception as _e:                # missing package/file: only the Faculty Profile page is affected
    _fp = None
    _fp_import_error = str(_e)


def render_faculty_profile(user, dept):
    """Faculty Profile page (publications, seminars, projects, CV). As with Attendance, the portal's login is the
    only login: we hand the signed-in teacher/admin and the department's faculty list to faculty_profile.py."""
    banner(tr("👤 Faculty Profile"), tr("Publications, seminars attended, projects and more"))
    if _fp is None:
        st.error(trf("Faculty Profile is not available: {0}", _fp_import_error))
        st.info(tr("Add faculty_profile.py next to this file and psycopg2-binary, openpyxl and reportlab to requirements.txt."))
        return
    teachers = _load()["teachers"].get(slugify(dept), {})
    is_adm = user["role"] == "admin"
    _fp.render_embedded({
        "username": user["username"],
        "role": "admin" if is_adm else "teacher",
        "dept": dept,
        "dept_key": slugify(dept),
        "full_name": full_name_of(None if is_adm else dept, user["username"]),
        "roster": [(un, rec.get("full_name", "")) for un, rec in teachers.items()],
        "lang": st.session_state.get("lang"),     # the module has its own Bengali labels, so no "tr" is passed
    })
