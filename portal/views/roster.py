"""Departmental portal - roster."""
import csv
import io
import pandas as pd
import streamlit as st
from portal.config import SEMESTERS
from portal.i18n import tr, trf
from portal.ui import STRETCH, banner, show_df

ss = st.session_state


# ======================================================================
# VIEWS/ROSTER — Teacher: class roster. Importing it switches the department to roll-number + PIN student login.
# ======================================================================
_TEMPLATE = "roll,name,semester\n101,Rahul Sharma,1\n102,Ananya Das,1\n"
_ROLL = ("roll", "roll no", "roll no.", "roll number", "rollno", "id", "student id", "reg no", "registration no")
_NAME = ("name", "student name", "student", "full name")
_SEM = ("semester", "sem", "section", "class")


def _parse(text):
    """CSV / tab / semicolon text -> [{roll, name, semester}]. Header row optional."""
    text = text.lstrip("\ufeff").strip()
    if not text:
        return []
    first = text.splitlines()[0]
    delim = max(",\t;", key=first.count) if any(d in first for d in ",\t;") else ","
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]
    ri, ni, si, start = 0, 1, 2, 0
    head = [c.lower() for c in rows[0]]
    if any(h in _ROLL for h in head) and any(h in _NAME for h in head):
        ri = next(i for i, h in enumerate(head) if h in _ROLL)
        ni = next(i for i, h in enumerate(head) if h in _NAME)
        si = next((i for i, h in enumerate(head) if h in _SEM), None)
        start = 1
    out = []
    for r in rows[start:]:
        if len(r) > max(ri, ni):
            out.append({"roll": r[ri], "name": r[ni], "semester": r[si] if si is not None and len(r) > si else ""})
    return out


def _show_credentials():
    creds = ss.get("roster_creds")
    if not creds:
        return
    st.warning(tr("🔑 Write down or download these PINs NOW. They are stored only in scrambled form and cannot be shown again "
                  "(you can always generate a new PIN for a student)."))
    df = pd.DataFrame(creds).rename(columns={"roll": "Roll", "name": "Name", "pin": "PIN"})
    show_df(df)
    st.download_button(tr("📥 Download PIN sheet (CSV)"), df.to_csv(index=False).encode("utf-8-sig"),
                       file_name="student_pins.csv", mime="text/csv", **STRETCH)
    if st.button(tr("✅ I have saved the PINs — clear them from the screen"), **STRETCH):
        ss.pop("roster_creds", None)
        st.rerun()


def render_roster_manager(store, user):
    banner(tr("👥 Student Roster & Logins"), trf("Department of {0} — class list with roll numbers and private PINs", store.dept))
    roster = store.roster()
    if roster:
        st.success(trf("Student login is ON: {0} student(s) on the roster. Only they can take tests here.", len(roster)))
    else:
        st.info(tr("No roster yet — students type their own name and roll number. Import a class list to switch on "
                   "roll-number + PIN login (this also enforces one attempt per student and test time limits)."))
    _show_credentials()
    t_import, t_list = st.tabs([tr("📥 Import class list"), tr("👥 Students")])

    with t_import:
        st.caption(tr("Columns: roll, name, and optionally semester. A header row is recommended."))
        st.download_button(tr("📄 Download CSV template"), _TEMPLATE.encode("utf-8"), file_name="roster_template.csv",
                           mime="text/csv", **STRETCH)
        up = st.file_uploader(tr("Upload class list (CSV)"), type=["csv", "txt"], key="roster_file")
        pasted = st.text_area(tr("…or paste it here (one student per line: roll, name, semester)"), key="roster_paste", height=120)
        reset = st.checkbox(tr("Also generate new PINs for students who are already on the roster"), key="roster_reset")
        if st.button(tr("📥 Import students"), type="primary", **STRETCH):
            text = up.getvalue().decode("utf-8-sig", errors="replace") if up is not None else pasted
            rows = _parse(text)
            if not rows:
                st.error(tr("No students found. Check the columns and try again."))
            else:
                with st.spinner(tr("Creating logins…")):
                    creds, updated = store.import_students(rows, reset_existing=reset)
                ss["roster_creds"] = creds
                st.success(trf("Imported: {0} new, {1} updated.", len(creds), updated))
                st.rerun()

    with t_list:
        roster = store.roster()
        if not roster:
            st.info(tr("The roster is empty."))
        else:
            q = st.text_input(tr("Search roll or name"), key="roster_q").strip().lower()
            items = [(k, v) for k, v in sorted(roster.items()) if not q or q in k.lower() or q in v["name"].lower()]
            show_df(pd.DataFrame([{"Roll": v["roll"], "Name": v["name"], "Semester": v.get("semester", ""),
                                   "Added": v.get("created", "")[:10]} for _, v in items]))
            if items:
                by_key = dict(items)
                key = st.selectbox(tr("Select student"), list(by_key), key="roster_sel",
                                   format_func=lambda k: f"{by_key[k]['roll']} · {by_key[k]['name']}")
                c1, c2 = st.columns(2)
                if c1.button(tr("🔑 Generate new PIN"), **STRETCH):
                    pin = store.reset_student_pin(key)
                    ss["roster_creds"] = [{"roll": by_key[key]["roll"], "name": by_key[key]["name"], "pin": pin}]
                    st.rerun()
                ok = c2.checkbox(tr("Confirm deletion"), key=f"roster_del_ok_{key}")
                if c2.button(tr("🗑️ Remove student"), **STRETCH):
                    if ok:
                        store.delete_student(key)
                        st.rerun()
                    else:
                        st.warning(tr("Tick **Confirm deletion** first."))
        st.markdown("---")
        with st.form("roster_add_one", clear_on_submit=True):
            st.markdown(tr("#### ➕ Add one student"))
            a, b, c = st.columns([1, 2, 1])
            roll = a.text_input(tr("Roll Number"))
            name = b.text_input(tr("Student Name"))
            sem = c.selectbox(tr("Semester"), SEMESTERS, format_func=lambda s: tr("General") if s == "General" else trf("Semester {0}", s))
            add = st.form_submit_button(tr("Add student"), **STRETCH)
        if add:
            creds, _ = store.import_students([{"roll": roll, "name": name, "semester": "" if sem == "General" else sem}])
            if creds:
                ss["roster_creds"] = creds
                st.rerun()
            else:
                st.error(tr("Enter a roll number and a name (a student with this roll may already exist)."))
        if roster:
            st.markdown("---")
            st.caption(tr("Removing the whole roster switches this department back to anonymous mode (students type their own name and roll)."))
            ok = st.checkbox(tr("Confirm deletion"), key="roster_clear_ok")
            if st.button(tr("🗑️ Remove the whole roster"), **STRETCH):
                if ok:
                    store.clear_roster()
                    st.rerun()
                else:
                    st.warning(tr("Tick **Confirm deletion** first."))
