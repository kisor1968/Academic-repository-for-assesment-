"""Departmental portal - notice board: faculty post, everyone in the department reads."""
from html import escape

import streamlit as st

from portal.i18n import tr
from portal.storage_backends import _LOCK, backend, now, now_str
from portal.auth import audit, can_manage
from portal.ui import STRETCH, banner


def _key(store):
    return f"departments/{store.slug}/notices"


def load_notices(store):
    return backend().get(_key(store), []) or []


def add_notice(store, title, body, pinned, expires, user):
    with _LOCK:
        rows = load_notices(store)
        rows.append({"id": max((r["id"] for r in rows), default=0) + 1, "title": title.strip()[:150],
                     "body": body.strip()[:3000], "pinned": bool(pinned),
                     "expires": expires.isoformat() if expires else "",
                     "posted_at": now_str(), "posted_by": user["username"]})
        backend().put(_key(store), rows)
    audit("notice_add", user["username"], f"{store.slug}: {title.strip()[:60]}")


def delete_notice(store, notice_id, user):
    with _LOCK:
        backend().put(_key(store), [r for r in load_notices(store) if r["id"] != notice_id])
    audit("notice_delete", user["username"], f"{store.slug}: {notice_id}")


def _post_form(store, user):
    with st.expander(tr("➕ Post a notice")):
        with st.form("notice_form", clear_on_submit=True):
            title = st.text_input(tr("Title"), max_chars=150)
            body = st.text_area(tr("Notice"), max_chars=3000, height=150)
            expires = st.date_input(tr("Show until (optional)"), value=None, min_value=now().date())
            pinned = st.checkbox(tr("Pin to the top"))
            if st.form_submit_button(tr("Post notice"), **STRETCH):
                if not title.strip() or not body.strip():
                    st.error(tr("Enter both a title and the notice."))
                else:
                    add_notice(store, title, body, pinned, expires, user)
                    st.success(tr("Notice posted."))


def render_notices(store, user):
    banner(tr("📌 Notice Board"), tr("Announcements, exam dates and deadlines"))
    manage = bool(user) and can_manage(user, store.dept)
    if manage:
        _post_form(store, user)

    today = now().date().isoformat()
    rows = load_notices(store)
    if not manage:                                  # expired notices are hidden from students
        rows = [r for r in rows if not r["expires"] or r["expires"] >= today]
    if not rows:
        st.info(tr("No notices at present."))
        return
    rows.sort(key=lambda r: (r["pinned"], r["posted_at"], r["id"]), reverse=True)

    for r in rows:
        with st.container(border=True):
            pin = "📌 " if r["pinned"] else ""
            st.markdown(f"<h4>{pin}{escape(r['title'])}</h4>"
                        f"<div style='white-space:pre-wrap'>{escape(r['body']).replace(chr(10), '<br>')}</div>",
                        unsafe_allow_html=True)
            info = f"{tr('Posted')}: {r['posted_at'][:16]}"
            if r["expires"]:
                info += f" · {tr('Show until')}: {r['expires']}"
                if r["expires"] < today:
                    info += f" · {tr('Expired')}"
            st.caption(info)
            if manage:
                sure = st.checkbox(tr("Confirm deletion"), key=f"notice_sure_{r['id']}")
                if st.button(tr("🗑️ Delete"), key=f"notice_del_{r['id']}", disabled=not sure):
                    delete_notice(store, r["id"], user)
                    st.rerun()
