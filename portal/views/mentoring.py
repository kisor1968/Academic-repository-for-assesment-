"""Departmental portal - mentoring."""
import pandas as pd
import secrets
import streamlit as st
from portal.i18n import tr, trf
from portal.storage_backends import _LOCK, now, now_str
from portal.backups_reviews import _clean_text
from portal.auth import audit, can_manage, current_student, student_login
from portal.ui import STRETCH, banner, show_df
from portal.views.mentoring_common import (
    MENTOR_CONCERN_STATUS,
    MENTOR_GOAL_STATUS,
    MENTOR_MODES,
    MENTOR_TOPICS,
)


def _mt_key(store, kind):
    return f"departments/{store.slug}/mentoring/{kind}/{now():%Y%m%d%H%M%S%f}-{secrets.token_hex(2)}"


def _mt_docs(store, kind, rk=None):
    """[(key, doc)] newest first; optionally only one student's (rk = normalised roll)."""
    rows = sorted(store.b.docs(f"departments/{store.slug}/mentoring/{kind}/"), key=lambda kv: kv[0], reverse=True)
    return [(k, d) for k, d in rows if rk is None or d.get("roll_key") == rk]


def _mt_put(store, kind, key, doc):
    if not key.startswith(f"departments/{store.slug}/mentoring/{kind}/"):
        return
    with _LOCK:
        store.b.put(key, doc)


def _mt_assignments(store):
    return store.b.get(f"departments/{store.slug}/mentoring/assignments", {}) or {}


def _mt_save_assignments(store, data):
    with _LOCK:
        store.b.put(f"departments/{store.slug}/mentoring/assignments", data)


def _mt_goals_panel(store, rk, roll, name, by):
    """Add and review goals for one student. by = 'student' or 'mentor'."""
    with st.form(f"mt_goal_form_{by}_{rk}", clear_on_submit=True):
        goal = st.text_input(tr("New goal"), max_chars=200)
        target = st.text_input(tr("Target (e.g. end of semester, Dec 2026)"), max_chars=60)
        add = st.form_submit_button(tr("➕ Add goal"), **STRETCH)
    if add:
        if not goal.strip():
            st.error(tr("Please write the goal first."))
        else:
            _mt_put(store, "goals", _mt_key(store, "goals"), {
                "roll_key": rk, "roll": roll, "name": name, "goal": _clean_text(goal, 200),
                "target": _clean_text(target, 60), "status": "Open", "added_by": by, "created": now_str()})
            st.rerun()
    goals = _mt_docs(store, "goals", rk)
    if not goals:
        st.info(tr("No goals yet."))
    for key, g in goals:
        with st.container(border=True):
            st.markdown(f"**{g.get('goal', '')}**")
            st.caption(f"{tr('Target')}: {g.get('target') or '—'} · {tr('Added')}: {g.get('created', '')[:10]} · "
                       f"{tr('by ' + g.get('added_by', 'student'))}")
            cur = g.get("status", "Open")
            new = st.selectbox(tr("Status"), MENTOR_GOAL_STATUS, index=MENTOR_GOAL_STATUS.index(cur) if cur in MENTOR_GOAL_STATUS else 0,
                               format_func=tr, key=f"mt_gs_{by}_{key}")
            if new != cur:
                g["status"], g["updated"] = new, now_str()
                _mt_put(store, "goals", key, g)
                st.rerun()


def _mt_meetings_list(store, rk, show_private):
    meetings = _mt_docs(store, "meetings", rk)
    if not meetings:
        st.info(tr("No meetings recorded yet."))
    for key, m in meetings:
        with st.container(border=True):
            st.markdown(f"**{m.get('date', '')}** · {tr(m.get('mode', ''))} · {tr(m.get('topic', ''))}")
            st.markdown(m.get("summary") or "—")
            if m.get("next_steps"):
                st.markdown(f"**{tr('Next steps')}:** {m['next_steps']}")
            if show_private and m.get("private_note"):
                st.caption(f"🔒 {tr('Private note (faculty only)')}: {m['private_note']}")
            st.caption(trf("Recorded by {0}", m.get("mentor", "")))


def _mt_student_login(store):
    st.info(tr("Sign in with your roll number and PIN to open your mentoring diary."))
    with st.form("mt_stu_login"):
        roll = st.text_input(tr("Roll number"))
        pin = st.text_input(tr("PIN"), type="password")
        go = st.form_submit_button(tr("🔓 Sign in"), **STRETCH)
    if go:
        ok, msg = student_login(store.dept, roll.strip(), pin.strip())
        if ok:
            st.rerun()
        st.error(tr(msg))


def _mt_student_view(store, stu):
    rk = stu["key"]
    mentor = (_mt_assignments(store).get(rk) or {}).get("mentor")
    if mentor:
        st.markdown(trf("**Your mentor:** {0}", mentor))
    else:
        st.info(tr("No mentor has been assigned to you yet. You can still set goals and raise concerns."))
    t_meet, t_goal, t_concern = st.tabs([tr("📅 Meetings"), tr("🎯 My goals"), tr("💬 Raise a concern")])
    with t_meet:
        _mt_meetings_list(store, rk, show_private=False)
    with t_goal:
        _mt_goals_panel(store, rk, stu["roll"], stu["name"], "student")
    with t_concern:
        st.caption(tr("Only you and the faculty of your department can see what you write here."))
        with st.form(f"mt_concern_form_{rk}", clear_on_submit=True):
            topic = st.selectbox(tr("Topic"), MENTOR_TOPICS, format_func=tr)
            msg = st.text_area(tr("Describe the problem"), max_chars=1500)
            send = st.form_submit_button(tr("📨 Send to my mentor"), type="primary", **STRETCH)
        if send:
            if not msg.strip():
                st.error(tr("Please describe the problem first."))
            else:
                _mt_put(store, "concerns", _mt_key(store, "concerns"), {
                    "roll_key": rk, "roll": stu["roll"], "name": stu["name"], "topic": topic,
                    "message": _clean_text(msg, 1500), "status": "New", "reply": "", "created": now_str()})
                st.success(tr("Your concern has been sent."))
                st.rerun()
        for key, c in _mt_docs(store, "concerns", rk):
            with st.container(border=True):
                st.markdown(f"**{tr(c.get('topic', ''))}** · {c.get('created', '')[:16]} · {tr(c.get('status', 'New'))}")
                st.markdown(c.get("message", ""))
                if c.get("reply"):
                    st.markdown(f"**{tr('Mentor reply')}:** {c['reply']}")


def _mt_teacher_view(store, user):
    roster = store.roster()
    if not roster:
        st.warning(tr("Add the class list under **Students** first. The diary works with roster students."))
        return
    assign = _mt_assignments(store)
    me = user["username"]
    t_assign, t_meet, t_goal, t_inbox, t_export = st.tabs([
        tr("👥 Mentees"), tr("📅 Meetings"), tr("🎯 Goals"), tr("💬 Concerns"), tr("📥 Export")])

    def label(rk):
        r = roster[rk]
        return f"{r['roll']} · {r['name']}"

    with t_assign:
        mentor_name = st.text_input(tr("Mentor (username or name)"), value=me, key="mt_mentor_name").strip() or me
        free = [rk for rk in roster if rk not in assign]
        pick = st.multiselect(tr("Assign students to this mentor"), sorted(free, key=lambda k: roster[k]["roll"]),
                              format_func=label, key="mt_assign_pick")
        if pick and st.button(tr("💾 Assign"), key="mt_assign_go"):
            for rk in pick:
                assign[rk] = {"mentor": mentor_name, "since": now_str()}
            _mt_save_assignments(store, assign)
            audit("mentoring_assigned", me, f"{store.slug}:{len(pick)}")
            st.rerun()
        if assign:
            rows = [[roster[rk]["roll"], roster[rk]["name"], a.get("mentor", "")] for rk, a in assign.items() if rk in roster]
            show_df(pd.DataFrame(rows, columns=[tr("Roll"), tr("Name"), tr("Mentor")]))
            rem = st.multiselect(tr("Remove assignment"), [rk for rk in assign if rk in roster], format_func=label, key="mt_assign_rm")
            if rem and st.button(tr("Remove"), key="mt_assign_rm_go"):
                for rk in rem:
                    assign.pop(rk, None)
                _mt_save_assignments(store, assign)
                st.rerun()

    mine = [rk for rk, a in assign.items() if rk in roster and a.get("mentor") == me]
    scope = st.radio(tr("Show"), ["mine", "all"], horizontal=True, key="mt_scope",
                     format_func=lambda s: tr("My mentees") if s == "mine" else tr("All students"))
    pool = sorted(mine if scope == "mine" else list(roster), key=lambda k: roster[k]["roll"])

    def pick_student(slot):
        if not pool:
            st.info(tr("No students to show. Assign mentees in the first tab."))
            return None
        return st.selectbox(tr("Student"), pool, format_func=label, key=f"mt_stu_{slot}")

    with t_meet:
        rk = pick_student("meet")
        if rk:
            with st.form(f"mt_meet_form_{rk}", clear_on_submit=True):
                c1, c2, c3 = st.columns(3)
                when = c1.date_input(tr("Meeting date"), value=now().date())
                mode = c2.selectbox(tr("Mode"), MENTOR_MODES, format_func=tr)
                topic = c3.selectbox(tr("Topic"), MENTOR_TOPICS, format_func=tr)
                summary = st.text_area(tr("What was discussed (the student can see this)"), max_chars=1000)
                steps = st.text_area(tr("Agreed next steps (the student can see this)"), max_chars=600)
                private = st.text_area(tr("Private note (faculty only)"), max_chars=600)
                go = st.form_submit_button(tr("💾 Save meeting record"), type="primary", **STRETCH)
            if go:
                if not summary.strip():
                    st.error(tr("Please write a short summary."))
                else:
                    _mt_put(store, "meetings", _mt_key(store, "meetings"), {
                        "roll_key": rk, "roll": roster[rk]["roll"], "name": roster[rk]["name"], "date": str(when),
                        "mode": mode, "topic": topic, "summary": _clean_text(summary, 1000),
                        "next_steps": _clean_text(steps, 600), "private_note": _clean_text(private, 600),
                        "mentor": me, "created": now_str()})
                    audit("mentoring_meeting", me, f"{store.slug}:{rk}")
                    st.success(tr("Meeting saved."))
                    st.rerun()
            _mt_meetings_list(store, rk, show_private=True)

    with t_goal:
        rk = pick_student("goal")
        if rk:
            _mt_goals_panel(store, rk, roster[rk]["roll"], roster[rk]["name"], "mentor")

    with t_inbox:
        allc = _mt_docs(store, "concerns")
        if not allc:
            st.info(tr("No concerns raised yet."))
        new_n = sum(1 for _, c in allc if c.get("status") == "New")
        if allc:
            st.caption(trf("{0} concern(s), {1} new", len(allc), new_n))
        for key, c in allc:
            with st.expander(f"{'🔴' if c.get('status') == 'New' else '⚪'} {c.get('roll', '')} · {c.get('name', '')} · "
                             f"{tr(c.get('topic', ''))} · {c.get('created', '')[:10]}"):
                st.markdown(c.get("message", ""))
                with st.form(f"mt_reply_{key}"):
                    reply = st.text_area(tr("Reply to the student"), value=c.get("reply", ""), max_chars=1000)
                    cur = c.get("status", "New")
                    status = st.selectbox(tr("Status"), MENTOR_CONCERN_STATUS,
                                          index=MENTOR_CONCERN_STATUS.index(cur) if cur in MENTOR_CONCERN_STATUS else 0, format_func=tr)
                    save = st.form_submit_button(tr("💾 Save"), **STRETCH)
                if save:
                    c["reply"], c["status"], c["replied_by"], c["updated"] = _clean_text(reply, 1000), status, me, now_str()
                    _mt_put(store, "concerns", key, c)
                    audit("mentoring_concern_updated", me, f"{store.slug}:{key.rsplit('/', 1)[-1]}")
                    st.rerun()

    with t_export:
        meetings = _mt_docs(store, "meetings")
        if not meetings:
            st.info(tr("No meetings recorded yet."))
        else:
            df = pd.DataFrame([{"Date": m.get("date"), "Roll": m.get("roll"), "Name": m.get("name"), "Mentor": m.get("mentor"),
                                "Mode": m.get("mode"), "Topic": m.get("topic"), "Summary": m.get("summary"),
                                "Next steps": m.get("next_steps")} for _, m in meetings])
            st.metric(tr("Meetings recorded"), len(df))
            st.download_button(tr("📥 Download meeting records (CSV)"), df.to_csv(index=False).encode("utf-8-sig"),
                               file_name=f"{store.slug}_mentoring_meetings.csv", mime="text/csv")


def render_mentoring(store, user):
    banner(tr("🧭 Mentor-Mentee Diary"),
           trf("{0} — meetings, goals and a private place to raise concerns", store.dept))
    if can_manage(user, store.dept):
        _mt_teacher_view(store, user)
        return
    stu = current_student(store.dept)
    if not stu:
        _mt_student_login(store)
        return
    _mt_student_view(store, stu)
