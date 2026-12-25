"""Departmental portal - College ERP page: connects erp.py to the portal."""
import streamlit as st

from portal.config import DEPARTMENTS
from portal.i18n import tr, trf
from portal.storage_backends import _LOCK, backend, now_str, slugify
from portal.auth import audit, is_admin
from portal.report import _register_font
from portal.ui import STRETCH, banner
from portal import translations_erp  # noqa: F401  (adds the ERP wording)

try:                                   # a problem in erp.py affects only the ERP page
    from portal.views import erp as _erp
except Exception as _e:
    _erp = None
    _erp_import_error = str(_e)


def render_erp(user, dept):
    banner(tr("🏫 College ERP"), tr("UG/PG enrolment and CBCS/NEP results"))
    if _erp is None:
        st.error(trf("College ERP is not available: {0}", _erp_import_error))
        return
    _erp.render({
        "username": user["username"],
        "is_admin": is_admin(user),
        "dept": dept,
        "slug": slugify(dept),
        "departments": DEPARTMENTS,
        "slugify": slugify,
        "backend": backend(),
        "lock": _LOCK,
        "now": now_str,
        "audit": audit,
        "tr": tr,
        "stretch": STRETCH,
        "font": lambda: _register_font()[0],
    })
