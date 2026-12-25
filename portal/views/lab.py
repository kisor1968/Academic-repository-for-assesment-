"""Departmental portal - lab."""
import streamlit as st
from portal.i18n import tr, trf
from portal.storage_backends import slugify
from portal.auth import _load, full_name_of
from portal.ui import banner


try:                                   # Lab attendance lives in its own file (lab_attendance.py)
    import lab_attendance as _lab
except Exception as _e:                # missing package/file: only the Lab page is affected
    _lab = None
    _lab_import_error = str(_e)


# ======================================================================
# APP — Departmental Assessment & Grading Portal - entry point.   Run:  streamlit run question.py
# ======================================================================
def render_lab(user, dept):
    """Attendance page (lab and theory classes). The portal's faculty login is the only login: we hand the signed-in
    teacher/admin and the department's faculty list to lab_attendance.py."""
    banner(tr("📋 Attendance"), tr("Lab and theory class attendance, experiment records and reports"))
    if _lab is None:
        st.error(trf("Attendance is not available: {0}", _lab_import_error))
        st.info(tr("Add lab_attendance.py next to this file and bcrypt, psycopg2-binary and qrcode[pil] to requirements.txt."))
        return
    teachers = _load()["teachers"].get(slugify(dept), {})
    is_adm = user["role"] == "admin"
    _lab.render_embedded({
        "username": user["username"],
        "role": "admin" if is_adm else "teacher",
        "dept": dept,
        "dept_key": slugify(dept),
        "full_name": full_name_of(None if is_adm else dept, user["username"]),
        "roster": [(un, rec.get("full_name", "")) for un, rec in teachers.items()],
    })
