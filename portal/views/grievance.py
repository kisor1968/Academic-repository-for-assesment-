"""Departmental portal - grievance."""
import re
import secrets
import streamlit as st
from portal.i18n import tr, trf
from portal.grading import norm_roll
from portal.storage_backends import _LOCK, now, now_str
from portal.backups_reviews import _clean_text
from portal.auth import audit, can_manage, current_student
from portal.ui import STRETCH, banner
from portal.views.mentoring_common import GRIEVANCE_CATEGORIES, GRIEVANCE_STATUS


def _grievance_key(store):
    return f"departments/{store.slug}/grievances/{now():%Y%m%d%H%M%S%f}-{secrets.token_hex(3)}"


def _grievance_docs(store, roll_key=None):
    rows = sorted(store.b.docs(f"departments/{store.slug}/grievances/"), key=lambda kv: kv[0], reverse=True)
    if roll_key is None:
        return rows
    return [(k, d) for k, d in rows if d.get("roll_key") == roll_key]


def _grievance_put(store, key, doc):
    if not key.startswith(f"departments/{store.slug}/grievances/"):
        return
    with _LOCK:
        store.b.put(key, doc)


def render_grievance(store, user):
    banner(tr("📮 Grievance Box"),
           trf("{0} — submit, track and resolve departmental grievances", store.dept))
    if can_manage(user, store.dept):
        docs = _grievance_docs(store)
        c1, c2, c3 = st.columns([2, 1.4, 1.4])
        status = c1.selectbox(tr("Filter by status"), ["all"] + GRIEVANCE_STATUS, format_func=lambda x: tr("All statuses") if x == "all" else tr(x), key="grv_status")
        category = c2.selectbox(tr("Filter by category"), ["all"] + GRIEVANCE_CATEGORIES, format_func=lambda x: tr("All categories") if x == "all" else tr(x), key="grv_category")
        query = c3.text_input(tr("Search"), key="grv_search").strip().lower()
        shown = [(k, d) for k, d in docs
                 if (status == "all" or d.get("status") == status)
                 and (category == "all" or d.get("category") == category)
                 and (not query or query in (d.get("message", "") + " " + d.get("name", "") + " " + d.get("roll", "")).lower())]
        st.caption(trf("{0} grievance(s) shown.", len(shown)))
        if not shown:
            st.info(tr("No grievances match this filter."))
        for key, g in shown:
            with st.container(border=True):
                head = f"**{g.get('category', 'Other')}** · {g.get('created', '')[:10]} · {tr(g.get('status', 'New'))}"
                if g.get("name") or g.get("roll"):
                    head += f" · {g.get('name') or '—'} ({g.get('roll') or '—'})"
                else:
                    head += f" · {tr('Anonymous')}"
                st.markdown(head)
                st.markdown(g.get("message", ""))
                if g.get("reply"):
                    st.info(trf("**Department response:** {0}", g.get("reply")))
                col1, col2 = st.columns([1.2, 2])
                new_status = col1.selectbox(tr("Update status"), GRIEVANCE_STATUS,
                                            index=GRIEVANCE_STATUS.index(g.get("status", "New")) if g.get("status", "New") in GRIEVANCE_STATUS else 0,
                                            format_func=tr, key=f"grv_st_{key}")
                reply = col2.text_area(tr("Department response"), value=g.get("reply", ""), max_chars=1000, key=f"grv_rp_{key}")
                if st.button(tr("💾 Save response"), key=f"grv_save_{key}", **STRETCH):
                    g["status"] = new_status
                    g["reply"] = _clean_text(reply, 1000)
                    g["updated"] = now_str()
                    g["updated_by"] = user.get("username", "") if user else ""
                    _grievance_put(store, key, g)
                    audit("grievance_updated", user.get("username", "") if user else "", f"{store.slug}/{key}")
                    st.success(tr("Grievance updated."))
                    st.rerun()
        return

    stu = current_student(store.dept)
    ref_key = f"stu_grv_ref_{store.slug}"      # "stu_" keys are cleared on student logout
    with st.form("grievance_form", clear_on_submit=True):
        anonymous = st.checkbox(tr("Submit anonymously"), value=not bool(stu), key="grv_anon")
        name = "" if anonymous or not stu else stu.get("name", "")
        roll = "" if anonymous or not stu else stu.get("roll", "")
        if not anonymous and not stu:
            name = st.text_input(tr("Your name (optional)"), max_chars=80)
            roll = st.text_input(tr("Roll number (optional)"), max_chars=30)
        category = st.selectbox(tr("Grievance category"), GRIEVANCE_CATEGORIES, format_func=tr, key="grv_cat")
        message = st.text_area(tr("Describe your grievance"), max_chars=2000, height=180)
        send = st.form_submit_button(tr("📨 Submit grievance"), type="primary", **STRETCH)
    if send:
        if not message.strip():
            st.error(tr("Please describe your grievance first."))
        else:
            key = _grievance_key(store)
            doc = {"category": category, "message": _clean_text(message, 2000), "status": "New", "reply": "",
                   "name": _clean_text(name, 80), "roll": _clean_text(roll, 30),
                   "roll_key": norm_roll(roll) if roll else "", "created": now_str()}
            _grievance_put(store, key, doc)
            actor = "anonymous" if anonymous else user.get("username", "") if user else (stu.get("roll", "") if stu else "guest")
            audit("grievance_submitted", actor, f"{store.slug}/{key}")
            st.session_state[ref_key] = key.rsplit("/", 1)[-1]
            st.rerun()
    if st.session_state.get(ref_key):
        st.success(tr("Grievance submitted. Copy and keep this reference number:"))
        st.code(st.session_state[ref_key], language=None)
        if st.button(tr("I have saved it"), key="grv_ref_done"):
            del st.session_state[ref_key]
            st.rerun()
    with st.expander(tr("🔎 Track a grievance by reference number")):
        ref = st.text_input(tr("Reference number"), key="grv_lookup").strip().lower()
        if ref:
            found = None
            if re.fullmatch(r"\d{20}-[0-9a-f]{6}", ref):
                found = store.b.get(f"departments/{store.slug}/grievances/{ref}", None)
            if not found:
                st.error(tr("No grievance with this reference number in this department."))
            else:
                st.markdown(f"**{tr(found.get('category', 'Other'))}** · {found.get('created', '')[:10]} · {tr(found.get('status', 'New'))}")
                if found.get("reply"):
                    st.info(trf("**Department response:** {0}", found.get("reply")))
                else:
                    st.caption(tr("No response yet."))
    if stu:
        mine = _grievance_docs(store, norm_roll(stu.get("roll", "")))
        st.markdown(tr("### My grievances"))
        if not mine:
            st.info(tr("You have not submitted any grievance yet."))
        for key, g in mine:
            with st.container(border=True):
                st.markdown(f"**{g.get('category', 'Other')}** · {g.get('created', '')[:10]} · {tr(g.get('status', 'New'))}")
                st.markdown(g.get("message", ""))
                if g.get("reply"):
                    st.info(trf("**Department response:** {0}", g.get("reply")))
    else:
        st.caption(tr("Anonymous grievances cannot be linked to your student login. Save the reference number shown after submission."))
