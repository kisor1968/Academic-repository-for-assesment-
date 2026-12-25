"""Departmental portal - notice board: faculty post, everyone in the department reads."""
import mimetypes
import re
import secrets
from html import escape
from urllib.parse import quote

import streamlit as st

from portal.i18n import tr, trf
from portal.translations_bn import BN
from portal.storage_backends import _LOCK, backend, now, now_str
from portal.auth import audit, can_manage
from portal.ui import STRETCH, banner


BN.setdefault("📲 Share on WhatsApp", "📲 হোয়াটসঅ্যাপে শেয়ার করুন")


MAX_FILES, MAX_MB = 3, 5
FILE_TYPES = {"pdf": b"%PDF", "png": b"\x89PNG", "jpg": b"\xff\xd8", "jpeg": b"\xff\xd8"}   # first bytes of each type

for _en, _bn in {
    "Attach files (PDF, JPEG, PNG)": "ফাইল যুক্ত করুন (PDF, JPEG, PNG)",
    "Attach no more than {0} files.": "{0}টির বেশি ফাইল যুক্ত করবেন না।",
    "{0} is larger than {1} MB.": "{0} ফাইলটি {1} MB-এর চেয়ে বড়।",
    "{0} is not a valid PDF, JPEG or PNG file.": "{0} সঠিক PDF, JPEG বা PNG ফাইল নয়।",
    "Enter a title, and a notice or a file.": "শিরোনাম এবং নোটিশ বা ফাইল দিন।",
    "Attachment not found: {0}": "সংযুক্ত ফাইল পাওয়া যায়নি: {0}",
}.items():
    BN.setdefault(_en, _bn)


def check_files(files):
    """Error message for the first unacceptable upload, or None. files: [(name, bytes)]."""
    if len(files) > MAX_FILES:
        return trf("Attach no more than {0} files.", MAX_FILES)
    for name, data in files:
        if len(data) > MAX_MB * 1024 * 1024:
            return trf("{0} is larger than {1} MB.", name, MAX_MB)
        magic = FILE_TYPES.get(name.rsplit(".", 1)[-1].lower())
        if not magic or not data.startswith(magic):
            return trf("{0} is not a valid PDF, JPEG or PNG file.", name)
    return None


def _save_files(store, files):
    saved = []
    for name, data in files:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[-80:]
        path = f"departments/{store.slug}/notice_files/{secrets.token_hex(6)}_{safe}"   # never reused
        backend().put_file(path, data, mimetypes.guess_type(safe)[0] or "application/octet-stream")
        saved.append({"name": name, "path": path})
    return saved


@st.cache_data(max_entries=30, ttl=900, show_spinner=False)
def _file_bytes(path):
    return backend().get_file(path)


def _show_files(notice):
    for i, f in enumerate(notice.get("files", [])):       # older notices have no files
        data = _file_bytes(f["path"])
        if data is None:
            st.warning(trf("Attachment not found: {0}", f["name"]))
            continue
        if not f["name"].lower().endswith(".pdf"):
            st.image(data)
        st.download_button(f"⬇️ {f['name']}", data, file_name=f["name"],
                           mime=mimetypes.guess_type(f["name"])[0], key=f"notice_file_{notice['id']}_{i}")


def whatsapp_link(dept, notice):
    """Opens WhatsApp with the notice typed in; the teacher picks the group and presses send."""
    body = notice["body"]
    if len(body) > 700:                  # very long links may fail to open
        body = body[:700].rstrip() + "…"
    parts = [f"📌 {dept}", f"*{notice['title']}*", body]
    if notice.get("files"):
        parts.append("📎 " + ", ".join(f["name"] for f in notice["files"]))
    parts = [part for part in parts if part]
    url = getattr(getattr(st, "context", None), "url", None)      # portal address, on newer Streamlit
    if url:
        parts.append(url)
    return "https://wa.me/?text=" + quote("\n\n".join(parts), safe="")


def _key(store):
    return f"departments/{store.slug}/notices"


def load_notices(store):
    return backend().get(_key(store), []) or []


def add_notice(store, title, body, pinned, expires, user, files=()):
    saved = _save_files(store, files)
    with _LOCK:
        rows = load_notices(store)
        rows.append({"id": max((r["id"] for r in rows), default=0) + 1, "title": title.strip()[:150],
                     "body": body.strip()[:3000], "files": saved, "pinned": bool(pinned),
                     "expires": expires.isoformat() if expires else "",
                     "posted_at": now_str(), "posted_by": user["username"]})
        backend().put(_key(store), rows)
    audit("notice_add", user["username"], f"{store.slug}: {title.strip()[:60]}")


def delete_notice(store, notice_id, user):
    with _LOCK:
        rows = load_notices(store)
        backend().put(_key(store), [r for r in rows if r["id"] != notice_id])
    for r in rows:
        if r["id"] == notice_id:
            for f in r.get("files", []):
                backend().delete_file(f["path"])
    audit("notice_delete", user["username"], f"{store.slug}: {notice_id}")


def _post_form(store, user):
    with st.expander(tr("➕ Post a notice")):
        if st.session_state.pop("notice_posted", False):
            st.success(tr("Notice posted."))
        # a new form number after each post gives empty boxes; after an error the typed text stays
        number = st.session_state.get("notice_form_no", 0)
        with st.form(f"notice_form_{number}"):
            title = st.text_input(tr("Title"), max_chars=150)
            body = st.text_area(tr("Notice"), max_chars=3000, height=150)
            uploads = st.file_uploader(tr("Attach files (PDF, JPEG, PNG)"), type=list(FILE_TYPES),
                                       accept_multiple_files=True)
            expires = st.date_input(tr("Show until (optional)"), value=None, min_value=now().date())
            pinned = st.checkbox(tr("Pin to the top"))
            if st.form_submit_button(tr("Post notice"), **STRETCH):
                files = [(u.name, u.getvalue()) for u in uploads or []]
                problem = check_files(files)
                if not title.strip() or not (body.strip() or files):
                    st.error(tr("Enter a title, and a notice or a file."))
                elif problem:
                    st.error(problem)
                else:
                    add_notice(store, title, body, pinned, expires, user, files)
                    st.session_state["notice_posted"] = True
                    st.session_state["notice_form_no"] = number + 1
                    st.rerun()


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
            _show_files(r)
            info = f"{tr('Posted')}: {r['posted_at'][:16]}"
            if r["expires"]:
                info += f" · {tr('Show until')}: {r['expires']}"
                if r["expires"] < today:
                    info += f" · {tr('Expired')}"
            st.caption(info)
            if manage:
                if not r["expires"] or r["expires"] >= today:
                    st.link_button(tr("📲 Share on WhatsApp"), whatsapp_link(store.dept, r))
                sure = st.checkbox(tr("Confirm deletion"), key=f"notice_sure_{r['id']}")
                if st.button(tr("🗑️ Delete"), key=f"notice_del_{r['id']}", disabled=not sure):
                    delete_notice(store, r["id"], user)
                    st.rerun()
