"""Departmental portal - eportfolio."""
import pandas as pd
import streamlit as st
from datetime import datetime
from pathlib import Path
from portal.i18n import tr, trf
from portal.grading import norm_roll, totals
from portal.storage_backends import _LOCK, now, now_str, parse_dt
from portal.backups_reviews import _clean_text
from portal.auth import audit, can_manage, current_student
from portal.ui import STRETCH, banner, show_df
from portal.views.mentoring_common import EPORTFOLIO_PROGRAMMES
from portal.views.mentoring import _mt_student_login


def _ep_profile_key(store, rk):
    return f"departments/{store.slug}/eportfolio/profile/{rk}"


def _ep_photo_key(store, rk, ext="png"):
    return f"departments/{store.slug}/eportfolio/files/{rk}_photo.{ext}"


def _ep_get_profile(store, rk):
    return store.b.get(_ep_profile_key(store, rk), None) or {}


def _ep_save_profile(store, rk, profile):
    with _LOCK:
        store.b.put(_ep_profile_key(store, rk), profile)


def _ep_academic_rows(store, rk):
    """Academic record pulled from this department's assessment submissions."""
    rows = []
    for sub in store.submissions():
        if norm_roll(sub.get("roll_no", "")) != rk:
            continue
        finalised = sub.get("status") == "finalized"
        t = totals(sub) if finalised else {"obtained": None, "max": None, "percent": None, "grade": "", "passed": None}
        rows.append({
            "Assessment": sub.get("test_title") or "General assessment",
            "Submitted": (sub.get("timestamp") or "")[:10],
            "Status": "Finalised" if finalised else "Pending",
            "Marks": t.get("obtained"),
            "Max": t.get("max"),
            "Percent": t.get("percent"),
            "Grade": t.get("grade") or "",
            "Result": ("PASS" if t.get("passed") else "FAIL") if finalised else "",
        })
    return rows


def _ep_profile_panel(store, rk, stu, user, can_edit):
    profile = _ep_get_profile(store, rk)
    photo_key = profile.get("photo_key") or ""
    c1, c2 = st.columns([1, 2.2])
    with c1:
        if photo_key:
            try:
                data = store.b.get_file(photo_key)
                if data:
                    st.image(data, use_container_width=True)
            except Exception:
                st.info(tr("Profile photo is not available."))
        else:
            st.info(tr("No profile photo uploaded yet."))
    with c2:
        st.markdown(f"### {profile.get('name') or stu.get('name', '')}")
        st.caption(trf("Roll No. {0} · Department of {1}", stu.get('roll', ''), store.dept))
        info = [
            (tr("Programme"), profile.get("programme") or "—"),
            (tr("Semester"), profile.get("semester") or stu.get("semester") or "—"),
            (tr("Email"), profile.get("email") or "—"),
            (tr("Phone"), profile.get("phone") or "—"),
            (tr("Date of birth"), profile.get("dob") or "—"),
        ]
        for label, value in info:
            st.markdown(trf("**{0}:** {1}", label, value))
        if profile.get("bio"):
            st.markdown(tr("**About me**"))
            st.write(profile.get("bio"))
    if not can_edit:
        return
    st.markdown("---")
    st.markdown(tr("### Edit student profile"))
    with st.form(f"ep_profile_form_{rk}", clear_on_submit=False):
        e1, e2 = st.columns(2)
        name = e1.text_input(tr("Full name"), value=profile.get("name") or stu.get("name", ""), max_chars=100)
        programme = e2.selectbox(tr("Programme"), EPORTFOLIO_PROGRAMMES,
                                 index=EPORTFOLIO_PROGRAMMES.index(profile.get("programme")) if profile.get("programme") in EPORTFOLIO_PROGRAMMES else 0,
                                 format_func=tr)
        e3, e4 = st.columns(2)
        semester = e3.text_input(tr("Semester"), value=profile.get("semester") or stu.get("semester", ""), max_chars=30)
        email = e4.text_input(tr("Email"), value=profile.get("email", ""), max_chars=120)
        e5, e6 = st.columns(2)
        phone = e5.text_input(tr("Phone"), value=profile.get("phone", ""), max_chars=20)
        # without explicit limits Streamlit only offers about 10 years either side of today
        first_dob, today = datetime(1940, 1, 1).date(), now().date()
        saved = parse_dt(f"{profile.get('dob', '')} 00:00")
        saved = saved.date() if saved and first_dob <= saved.date() <= today else None
        dob = e6.date_input(tr("Date of birth"), value=saved, min_value=first_dob, max_value=today)
        bio = st.text_area(tr("About me"), value=profile.get("bio", ""), max_chars=1000, height=140)
        photo = st.file_uploader(tr("Profile photo (PNG or JPG)"), type=["png", "jpg", "jpeg"], key=f"ep_photo_{rk}")
        save = st.form_submit_button(tr("💾 Save profile"), type="primary", **STRETCH)
    if save:
        doc = dict(profile)
        doc.update({
            "roll_key": rk, "roll": stu.get("roll", ""), "name": _clean_text(name, 100),
            "programme": programme, "semester": _clean_text(semester, 30),
            "email": _clean_text(email, 120), "phone": _clean_text(phone, 20),
            "dob": dob.isoformat() if dob else profile.get("dob", ""),
            "bio": _clean_text(bio, 1000), "updated": now_str(),
            "updated_by": user.get("username", "") if user else "student",
        })
        if photo is not None:
            ext = Path(photo.name).suffix.lower().lstrip(".") or "png"
            key = _ep_photo_key(store, rk, ext)
            try:
                store.b.put_file(key, photo.getvalue(), photo.type or "image/png")
                doc["photo_key"] = key
            except Exception as exc:
                st.error(trf("Could not save the photo: {0}", exc))
        _ep_save_profile(store, rk, doc)
        audit("eportfolio_profile_saved", user.get("username", "") if user else stu.get("roll", ""), f"{store.slug}/{rk}")
        st.success(tr("Profile saved."))
        st.rerun()


def _ep_academic_panel(store, rk, stu):
    rows = _ep_academic_rows(store, rk)
    st.markdown(tr("### Academic record"))
    finalised = [r for r in rows if r["Status"] == "Finalised"]
    percents = [float(r["Percent"]) for r in finalised if r["Percent"] is not None]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(tr("Assessments"), len(rows))
    c2.metric(tr("Finalised"), len(finalised))
    c3.metric(tr("Average score"), f"{(sum(percents) / len(percents)):.1f}%" if percents else "—")
    c4.metric(tr("Best score"), f"{max(percents):.1f}%" if percents else "—")
    if not rows:
        st.info(tr("No assessment records are linked to this roll number yet."))
        return
    df = pd.DataFrame(rows)
    show_df(df)
    st.download_button(
        tr("⬇️ Download academic record CSV"), df.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"{store.slug}_{rk}_academic_record.csv", mime="text/csv", key=f"ep_csv_{rk}", **STRETCH,
    )
    st.caption(tr("Open My Report Card to download the official report card for any finalised assessment."))


def render_eportfolio(store, user):
    banner(tr("🎓 e-Portfolio"),
           trf("{0} — student profile and academic record", store.dept))
    if can_manage(user, store.dept):
        roster = store.roster()
        if not roster:
            st.info(tr("No student roster yet. Import students under Students to build e-Portfolios."))
            return
        pick = st.selectbox(tr("Select student"), sorted(roster.keys()), format_func=lambda k: f"{roster[k].get('name', '')} ({roster[k].get('roll', '')})", key="ep_pick")
        stu = roster[pick]
        t1, t2 = st.tabs([tr("👤 Student profile"), tr("📚 Academic record")])
        with t1:
            _ep_profile_panel(store, pick, stu, user, can_edit=True)
        with t2:
            _ep_academic_panel(store, pick, stu)
        return
    stu = current_student(store.dept)
    if not stu:
        _mt_student_login(store)
        return
    rk = stu.get("key") or norm_roll(stu.get("roll", ""))
    t1, t2 = st.tabs([tr("👤 My profile"), tr("📚 My academic record")])
    with t1:
        _ep_profile_panel(store, rk, stu, user, can_edit=True)
    with t2:
        _ep_academic_panel(store, rk, stu)
