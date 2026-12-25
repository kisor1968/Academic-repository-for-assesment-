"""Departmental portal - tests."""
import pandas as pd
import streamlit as st
from datetime import timedelta
from portal.config import TIMEZONE
from portal.i18n import tr, trf
from portal.grading import natural_key
from portal.storage_backends import now, parse_dt, test_status
from portal.ui import STRETCH, banner, show_df

ss = st.session_state


# ======================================================================
# VIEWS/TESTS — Teacher: create and manage tests - question selection, opening/closing time, time limit, shuffling.
# ======================================================================
STATUS_LABELS = {"draft": "Draft", "scheduled": "Scheduled", "open": "Open", "closed": "Closed"}


def _status(t):
    return "draft" if not t.get("published") else test_status(t, now())


def _editor(store, prefix, test=None):
    """Draws the test form. Returns the data dict when the teacher presses Save, else None."""
    qs = store.questions()
    if not qs:
        st.warning(tr("Add questions in the Question Creator first — a test is made from the question bank."))
        return None
    by_id = {q["id"]: q for q in qs}
    t = test or {}
    k = lambda n: f"{prefix}_{n}"
    st.caption(trf("All dates and times are in {0}.", TIMEZONE))
    title = st.text_input(tr("Test title"), value=t.get("title", ""), placeholder=tr("e.g. Internal Assessment 1"), key=k("title"))
    instr = st.text_area(tr("Instructions for students (optional)"), value=t.get("instructions", ""), key=k("instr"))
    default = [i for i in t.get("question_ids", list(by_id)) if i in by_id]
    chosen = st.multiselect(tr("Questions in this test"), list(by_id), default=default, key=k("qs"),
                            format_func=lambda i: f"Q{by_id[i]['number']} · {by_id[i]['question'][:60]} ({by_id[i]['max_marks']:.1f})")
    st.caption(trf("Total marks: {0:.1f}", sum(by_id[i]["max_marks"] for i in chosen)))

    o, c = parse_dt(t.get("open_at")), parse_dt(t.get("close_at"))
    c1, c2 = st.columns(2)
    use_open = c1.checkbox(tr("Set an opening time"), value=bool(o), key=k("use_open"))
    open_at = ""
    if use_open:
        base = o or now().replace(second=0, microsecond=0)
        od = c1.date_input(tr("Opens on"), value=base.date(), key=k("od"))
        ot = c1.time_input(tr("Opening time"), value=base.time(), key=k("ot"))
        open_at = f"{od} {ot.strftime('%H:%M')}:00"
    use_close = c2.checkbox(tr("Set a closing time"), value=bool(c), key=k("use_close"))
    close_at = ""
    if use_close:
        base = c or (now() + timedelta(days=1)).replace(second=0, microsecond=0)
        cd = c2.date_input(tr("Closes on"), value=base.date(), key=k("cd"))
        ct = c2.time_input(tr("Closing time"), value=base.time(), key=k("ct"))
        close_at = f"{cd} {ct.strftime('%H:%M')}:00"

    dur = st.number_input(tr("Time limit in minutes (0 = no time limit)"), min_value=0, max_value=600, step=5,
                          value=int(t.get("duration_min") or 0), key=k("dur"))
    s1, s2 = st.columns(2)
    shuf_q = s1.checkbox(tr("Shuffle the order of questions"), value=bool(t.get("shuffle_questions")), key=k("sq"))
    shuf_o = s2.checkbox(tr("Shuffle the options of MCQs"), value=bool(t.get("shuffle_options")), key=k("so"))
    published = st.checkbox(tr("Publish (visible to students)"), value=t.get("published", True), key=k("pub"))
    if dur and not store.has_roster():
        st.warning(tr("There is no student roster yet, so a student could restart the timer by refreshing the page. "
                      "Import a class list (👥 Students) to enforce the time limit."))
    if st.button(tr("💾 Save test"), type="primary", key=k("save"), **STRETCH):
        if not title.strip():
            st.error(tr("Please give the test a title."))
        elif not chosen:
            st.error(tr("Select at least one question."))
        elif open_at and close_at and parse_dt(close_at) <= parse_dt(open_at):
            st.error(tr("The closing time must be after the opening time."))
        else:
            return {"title": title.strip(), "instructions": instr.strip(),
                    "question_ids": sorted(chosen, key=lambda i: natural_key(by_id[i]["number"])),
                    "open_at": open_at, "close_at": close_at, "duration_min": int(dur),
                    "shuffle_questions": shuf_q, "shuffle_options": shuf_o, "published": published}
    return None


def render_tests_manager(store, user):
    banner(tr("🧪 Tests"), trf("Department of {0} — schedule tests, set time limits and choose their questions", store.dept))
    if "test_msg" in ss:
        st.success(tr(ss.pop("test_msg")))
    t_new, t_manage = st.tabs([tr("➕ Create test"), tr("📋 Manage tests")])

    with t_new:
        ver = ss.setdefault("test_ver", 0)
        data = _editor(store, f"newt{ver}")
        if data:
            store.add_test({**data, "created_by": user["username"]})
            ss["test_msg"] = "Test saved."
            ss["test_ver"] = ver + 1
            st.rerun()

    with t_manage:
        tests = store.tests()
        if not tests:
            st.info(tr("No tests yet. Create one in the first tab — until then students see one general test with all questions."))
            return
        counts = {}
        for s in store.submissions():
            counts[s.get("test_id")] = counts.get(s.get("test_id"), 0) + 1
        by_q = {q["id"]: q for q in store.questions()}
        show_df(pd.DataFrame([{
            "ID": t["id"], "Title": t["title"], "Status": tr(STATUS_LABELS[_status(t)]),
            "Opens": (t.get("open_at") or "—")[:16], "Closes": (t.get("close_at") or "—")[:16],
            "Minutes": str(t.get("duration_min") or "—"), "Questions": len(t["question_ids"]),
            "Marks": sum(by_q[i]["max_marks"] for i in t["question_ids"] if i in by_q),
            "Submissions": counts.get(t["id"], 0),
        } for t in tests]))
        by_id = {t["id"]: t for t in tests}
        tid = st.selectbox(tr("Select test"), list(by_id), key="test_sel", format_func=lambda i: f"{i} · {by_id[i]['title']}")
        t = by_id[tid]
        data = _editor(store, f"edit_{tid}", t)
        if data:
            store.update_test(tid, data)
            ss["test_msg"] = "Test updated."
            st.rerun()
        st.markdown("---")
        ok = st.checkbox(tr("Confirm deletion"), key=f"deltest_ok_{tid}")
        if st.button(tr("🗑️ Delete test"), key=f"deltest_{tid}", **STRETCH):
            if ok:
                store.delete_test(tid)
                ss["test_msg"] = "Test deleted."
                st.rerun()
            else:
                st.warning(tr("Tick **Confirm deletion** first."))
        st.caption(tr("Deleting a test does not delete the answers students already submitted."))
