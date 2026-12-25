"""Departmental portal - evaluation."""
import streamlit as st
from portal.i18n import lang, tr, trf
from portal.grading import totals
from portal.storage_backends import now_str
from portal.auth import audit, full_name_of, person_name
from portal.ui import STRETCH, banner
from portal.report import build_report_html, build_report_pdf

ss = st.session_state


# ======================================================================
# VIEWS/EVALUATION — Teacher evaluation & marking dashboard + report-card finalisation.
# ======================================================================
STATUS = {"submitted": "PENDING ⏳", "in_review": "IN REVIEW ✏️", "finalized": "FINALISED ✅"}


def _show_files(store, sub, qid, files):
    for slot, f in files.items():
        data = store.read_upload(f.get("path", ""))
        label = "Code file" if slot == "code_file" else "Document / image"
        st.markdown(f"📎 **{label}:** `{f['name']}`")
        if data is None:
            st.warning(tr("File is missing in storage."))
            continue
        low = f["name"].lower()
        if low.endswith((".png", ".jpg", ".jpeg")):
            try:
                st.image(data, width=520)
            except Exception:
                st.warning(tr("Preview not available — use the download button."))
        elif low.endswith((".py", ".txt")):
            st.code(data.decode("utf-8", errors="replace")[:20000], language="python")
        st.download_button(trf("📥 Download {0}", f['name']), data, file_name=f["name"],
                           key=f"dl_{sub['submission_id']}_{qid}_{slot}")


def _answer_block(store, sub, q):
    a = sub["answers"].get(str(q["id"]), {})
    if q["type"] == "mcq":
        ok = a.get("choice") == q["answer"]
        key = q["answer"]
        if ok:
            st.success(trf("Student choice: **{0}** — Correct ✅", a.get('choice')))
        else:
            st.error(trf("Student choice: **{0}** — Incorrect ❌ · Key: **{1}**", a.get('choice'), key))
        return
    if a.get("text", "").strip():
        st.info(trf("**Typed answer**\n\n{0}", a['text']))
    if a.get("code", "").strip():
        st.markdown(tr("**Submitted code (never executed):**"))
        st.code(a["code"], language="python")
    if not a.get("files") and not a.get("text", "").strip() and not a.get("code", "").strip():
        st.warning(tr("No answer provided."))
    _show_files(store, sub, q["id"], a.get("files", {}))
    st.caption(trf("Model key / rubric: {0}", q['answer'] or '—'))


def _collect_marks(sub):
    marks = dict(sub.get("marks", {}))
    remarks = dict(sub.get("remarks", {}))
    sid = sub["submission_id"]
    for q in sub["paper"]:
        if q["type"] == "mcq":
            continue
        qid = str(q["id"])
        marks[qid] = float(ss.get(f"mark_{sid}_{qid}", marks.get(qid, 0.0)))
        remarks[qid] = ss.get(f"remark_{sid}_{qid}", remarks.get(qid, ""))
    return marks, remarks, ss.get(f"feedback_{sid}", sub.get("overall_feedback", ""))


def _save(store, sub, finalize, user):
    marks, remarks, feedback = _collect_marks(sub)
    updates = {"marks": marks, "remarks": remarks, "overall_feedback": feedback, "status": "in_review"}
    if finalize:
        updates.update(status="finalized", evaluated_by=user["username"], evaluated_at=now_str(),
                       evaluated_by_name=full_name_of(store.dept, user["username"]))
    new = store.update_submission(sub["submission_id"], updates)
    if finalize:
        audit("evaluation_finalized", user["username"], f"{store.dept}/{sub['submission_id']}")
        try:
            store.save_report(sub["submission_id"], build_report_pdf(new, store.dept))
            ss["form_success"] = f"✅ Finalised {sub['submission_id']} — report card generated."
        except ImportError:
            ss["form_success"] = "Finalised, but PDF support (reportlab) is not installed — run: pip install reportlab"
    else:
        ss["form_success"] = f"Progress saved for {sub['submission_id']}."
    st.rerun()


def render_evaluation(store, user):
    banner(tr("👨‍🏫 Evaluation & Marking Dashboard"), trf("{0} — review code and scripts, award marks, issue report cards", store.dept))
    if "form_success" in ss:
        st.success(tr(ss.pop("form_success")))

    subs = store.submissions()
    if not subs:
        st.info(tr("No student submissions yet."))
        return
    test_titles = {}
    for s in subs:
        test_titles[s.get("test_id") or "-"] = s.get("test_title") or "—"
    if len(test_titles) > 1:
        tsel = st.selectbox(tr("Test"), ["all"] + list(test_titles), key=f"ev_test_{lang()}",
                            format_func=lambda i: tr("All tests") if i == "all" else test_titles[i])
        if tsel != "all":
            subs = [s for s in subs if (s.get("test_id") or "-") == tsel]
    counts = {k: sum(s["status"] == k for s in subs) for k in STATUS}
    c1, c2, c3 = st.columns(3)
    c1.metric(tr("Pending"), counts["submitted"])
    c2.metric(tr("In review"), counts["in_review"])
    c3.metric(tr("Finalised"), counts["finalized"])

    flt = st.radio(tr("Show"), ["All", "Pending", "In review", "Finalised"], horizontal=True, format_func=tr)
    want = {"All": None, "Pending": "submitted", "In review": "in_review", "Finalised": "finalized"}[flt]
    shown = [s for s in subs if want is None or s["status"] == want]
    if not shown:
        st.info(tr("Nothing in this category."))
        return
    labels = {f"{s['submission_id']} — {s['student_name']} (Roll {s['roll_no']}) [{tr(STATUS[s['status']])}]"
              + (f" · {s['test_title']}" if s.get("test_title") else "") + (" ⚠️" if s.get("late") else ""): s["submission_id"]
              for s in shown}
    sid = labels[st.selectbox(tr("Select submission"), list(labels))]
    sub = store.get_submission(sid)
    finalized = sub["status"] == "finalized"

    st.markdown(trf("### {0} · Roll {1} · `{2}`", sub['student_name'], sub['roll_no'], sid))
    st.caption(trf("Submitted {0}", sub['timestamp']))
    if sub.get("test_title"):
        st.caption(trf("Assessment: {0}", sub["test_title"]))
    if sub.get("late"):
        st.warning(tr("⚠️ Late submission — it arrived after the deadline."))
    if sub.get("auto_submitted"):
        st.info(tr("⏰ Auto-submitted when the time limit ended."))
    live_marks = _collect_marks(sub)[0] if not finalized else sub["marks"]
    t = totals({**sub, "marks": live_marks})
    m1, m2, m3, m4 = st.columns(4)
    m1.metric(tr("Marks"), f"{t['obtained']:.1f} / {t['max']:.1f}")
    m2.metric(tr("Percentage"), f"{t['percent']:.1f}%")
    m3.metric(tr("Grade"), t["grade"])
    m4.metric(tr("Result"), tr("PASS") if t["passed"] else tr("FAIL"))
    st.markdown("---")

    for q in sub["paper"]:
        qid = str(q["id"])
        with st.expander(trf("Q{0} · {1:.1f} marks · {2}", q["number"], q["max_marks"], q["type"].upper())
                         + (f" · {q['identifier']}" if q.get("identifier") else ""), expanded=True):
            st.markdown(f"**{q['question']}**")
            _answer_block(store, sub, q)
            if q["type"] == "mcq":
                st.caption(trf("Auto-awarded: {0:.1f} / {1:.1f}", sub['marks'].get(qid, 0), q['max_marks']))
            elif finalized:
                st.markdown(trf("**Awarded:** {0:.1f} / {1:.1f}  \n**Remark:** {2}", sub['marks'].get(qid, 0), q['max_marks'], sub.get('remarks', {}).get(qid) or '—'))
            else:
                a, b = st.columns([1, 3])
                a.number_input(trf("Marks (max {0:.1f})", q['max_marks']), 0.0, float(q["max_marks"]), step=0.5,
                               value=min(float(sub["marks"].get(qid, 0.0)), float(q["max_marks"])),
                               key=f"mark_{sid}_{qid}")
                b.text_input(tr("Faculty remark"), value=sub.get("remarks", {}).get(qid, ""),
                             placeholder=tr("e.g. Correct logic, missing edge-case handling"), key=f"remark_{sid}_{qid}")

    if finalized:
        st.markdown(trf("**Overall feedback:** {0}", sub.get('overall_feedback') or '—'))
        st.caption(trf("Finalised by {0} on {1}", person_name(store.dept, sub.get('evaluated_by'), sub.get('evaluated_by_name')), sub.get('evaluated_at')))
        _report_download(store, sub)
        if st.button(tr("🔓 Re-open for editing"), **STRETCH):
            store.update_submission(sid, {"status": "in_review"})
            audit("evaluation_reopened", user["username"], f"{store.dept}/{sid}")
            st.rerun()
    else:
        st.text_area(tr("Overall feedback for the student"), value=sub.get("overall_feedback", ""), key=f"feedback_{sid}")
        b1, b2 = st.columns(2)
        if b1.button(tr("💾 Save Progress"), **STRETCH):
            _save(store, sub, False, user)
        if b2.button(tr("✅ Finalise & Generate Report Card"), type="primary", **STRETCH):
            _save(store, sub, True, user)

    with st.expander(tr("⚠️ Danger zone")):
        ok = st.checkbox(tr("I understand this permanently deletes the submission and its files"), key=f"del_ok_{sid}")
        if st.button(tr("🗑️ Delete submission"), disabled=not ok, key=f"del_{sid}"):
            store.delete_submission(sid)
            audit("submission_deleted", user["username"], f"{store.dept}/{sid}")
            st.rerun()


def _report_download(store, sub):
    st.download_button(tr("🖨️ Printable report card — English + বাংলা (HTML)"), build_report_html(sub, store.dept).encode("utf-8"),
                       file_name=f"ReportCard_{sub['submission_id']}.html", mime="text/html", key=f"rch_{sub['submission_id']}", **STRETCH)
    try:
        data = build_report_pdf(sub, store.dept)
        st.download_button(tr("📄 Download Report Card (PDF)"), data, file_name=f"ReportCard_{sub['submission_id']}.pdf",
                           mime="application/pdf", key=f"rc_{sub['submission_id']}", **STRETCH)
    except ImportError:
        st.error(tr("Install reportlab to generate PDFs: pip install reportlab"))
