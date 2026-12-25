"""Departmental portal - student."""
import pandas as pd
import random
import secrets
import streamlit as st
from datetime import timedelta
from html import escape as html_escape
from portal.config import CODE_EXTS, DOC_EXTS, LATE_GRACE_SECONDS, MAX_UPLOAD_MB, QUESTION_TYPES
from portal.i18n import tr, trf
from portal.grading import natural_key, norm_roll, totals
from portal.storage_backends import attempt_deadline, now, now_str, parse_dt, test_status
from portal.department_store import DEPT_CODES
from portal.auth import (
    clear_failures,
    current_student,
    hash_secret,
    lock_remaining,
    register_failure,
    student_login,
    verify_secret,
)
from portal.ui import STRETCH, banner, render_html, show_df
from portal.report import build_report_html, build_report_pdf

ss = st.session_state


# ======================================================================
# VIEWS/STUDENT — Student side: pick a test -> answer (timed) -> review/edit -> final submit; roster login; My Results.
# ======================================================================
MAX_BYTES = MAX_UPLOAD_MB * 1024 * 1024
SLOTS = {"doc": "w_up_{qid}", "code_file": "w_pyup_{qid}"}
_FLOW_KEYS = ("stu_step", "stu_draft", "stu_primed", "stu_result", "stu_test", "stu_started", "stu_seed")

_TIMER_HTML = """<div id="t" style="font-family:Orbitron,monospace,sans-serif;font-size:26px;color:#fff;text-align:center;
padding:8px;border-radius:14px;background:linear-gradient(120deg,rgba(255,46,151,.35),rgba(123,47,247,.35));
border:1px solid rgba(255,255,255,.3)">⏱️ <span id="s"></span></div>
<script>let r=__SEC__;const s=document.getElementById('s'),t=document.getElementById('t');
function f(){const h=Math.floor(r/3600),m=Math.floor(r%3600/60),x=r%60;
s.textContent=(h?String(h).padStart(2,'0')+':':'')+String(m).padStart(2,'0')+':'+String(x).padStart(2,'0');
if(r<=60)t.style.boxShadow='0 0 25px #ff2e97';if(r<=0){s.textContent='00:00';return}r--;setTimeout(f,1000)}f();</script>"""

if hasattr(st, "fragment"):
    @st.fragment(run_every=10)
    def _expiry_watch(deadline):
        """Every 10 s: when the time is up, rerun the whole app so the answers get auto-submitted."""
        if now() > deadline:
            st.rerun()
else:
    def _expiry_watch(deadline):
        return None


# ------------------------------------------------------------------ state helpers
def _init():
    ss.setdefault("stu_step", "pick")             # pick | answer | review | done
    ss.setdefault("stu_draft", {"name": "", "roll": "", "answers": {}})
    ss.setdefault("stu_primed", False)


def _reset():
    for k in list(ss.keys()):
        if k.startswith("w_") or k in _FLOW_KEYS:
            del ss[k]
    _init()


def _slots_for(q):
    return {"mcq": [], "short": ["doc"], "long": ["doc"], "code": ["code_file", "doc"]}[q["type"]]


def _prime(questions):
    """Copy the saved draft back into widget state when (re)entering the answer step."""
    if ss["stu_primed"]:
        return
    d = ss["stu_draft"]
    for q in questions:
        qid, a = q["id"], d["answers"].get(str(q["id"]), {})
        if q["type"] == "mcq":
            if a.get("choice") in q["options"]:
                ss[f"w_choice_{qid}"] = a["choice"]
            else:
                ss.pop(f"w_choice_{qid}", None)
        elif q["type"] == "code":
            ss[f"w_code_{qid}"] = a.get("code", "")
        else:
            ss[f"w_text_{qid}"] = a.get("text", "")
        for slot in SLOTS:
            ss[f"w_rm_{qid}_{slot}"] = False
    ss["stu_primed"] = True


def _collect(questions):
    """Read every widget into the draft. Returns a list of problems."""
    d, problems = ss["stu_draft"], []
    answers = {}
    for q in questions:
        qid = q["id"]
        prev = d["answers"].get(str(qid), {})
        a = {"choice": None, "text": "", "code": "", "files": {}}
        if q["type"] == "mcq":
            a["choice"] = ss.get(f"w_choice_{qid}")
        elif q["type"] == "code":
            a["code"] = ss.get(f"w_code_{qid}", "")
        else:
            a["text"] = ss.get(f"w_text_{qid}", "")
        for slot in _slots_for(q):
            up = ss.get(SLOTS[slot].format(qid=qid))
            if up is not None:
                if up.size > MAX_BYTES:
                    problems.append(f"Q{q['number']}: '{up.name}' is larger than {MAX_UPLOAD_MB} MB and was ignored.")
                else:
                    a["files"][slot] = {"name": up.name, "bytes": up.getvalue()}
            elif slot in prev.get("files", {}) and not ss.get(f"w_rm_{qid}_{slot}"):
                a["files"][slot] = prev["files"][slot]
        answers[str(qid)] = a
    d["answers"] = answers
    return problems


def _is_answered(q, a):
    if q["type"] == "mcq":
        return bool(a.get("choice"))
    return bool(a.get("text", "").strip() or a.get("code", "").strip() or a.get("files"))


def _identity(store):
    """(name, roll) of whoever is taking the test: the signed-in roster student, or what was typed."""
    s = current_student(store.dept)
    d = ss["stu_draft"]
    return (s["name"], s["roll"]) if s else (d["name"], d["roll"])


# ------------------------------------------------------------------ roster login
def _render_login(store):
    banner(tr("🎓 Student Login"), trf("Department of {0} — sign in with your roll number and PIN", store.dept))
    st.info(tr("Your class teacher gives you a roll number and a 6-digit PIN. Ask them if you have forgotten the PIN."))
    with st.form("student_login"):
        roll = st.text_input(tr("Roll Number"))
        pin = st.text_input(tr("PIN"), type="password", max_chars=6)
        go = st.form_submit_button(tr("🔓 Login"), **STRETCH)
    if go:
        ok, msg = student_login(store.dept, roll, pin)
        if ok:
            st.rerun()
        else:
            st.error(tr(msg))


# ------------------------------------------------------------------ tests available to students
def _available_tests(store, questions):
    tests = sorted([t for t in store.tests() if t.get("published")], key=lambda t: t.get("open_at") or t["created_at"])
    if not tests and questions:    # departments that have not created tests yet: one general test with all questions
        tests = [{"id": "ALL", "title": "General Assessment", "instructions": "", "question_ids": [q["id"] for q in questions],
                  "open_at": "", "close_at": "", "duration_min": 0, "shuffle_questions": False,
                  "shuffle_options": False, "published": True, "created_at": ""}]
    return tests


def _window_text(t):
    o, c = t.get("open_at"), t.get("close_at")
    parts = []
    if o:
        parts.append(trf("Opens: {0}", o[:16]))
    if c:
        parts.append(trf("Closes: {0}", c[:16]))
    return " · ".join(parts)


def _render_pick(store):
    banner(tr("📝 Take Assessment"), trf("Department of {0} — choose a test to begin", store.dept))
    questions = store.questions()
    tests = _available_tests(store, questions)
    if not tests:
        st.warning(tr("No tests have been published for this department yet. Please check back later."))
        return
    student = current_student(store.dept)
    if student:
        name, roll = student["name"], student["roll"]
        st.success(trf("Signed in as **{0}** (Roll {1})", name, roll))
    else:
        c1, c2 = st.columns(2)
        name = c1.text_input(tr("Student Name"), placeholder=tr("e.g. Rahul Sharma"), key="anon_name").strip()
        roll = c2.text_input(tr("Roll Number"), placeholder=tr("e.g. 102"), key="anon_roll").strip()
    submitted = {(s.get("test_id"), norm_roll(s["roll_no"])) for s in store.submissions()}
    at = now()
    by_id = {q["id"]: q for q in questions}
    for t in tests:
        status = test_status(t, at)
        total = sum(by_id[i]["max_marks"] for i in t["question_ids"] if i in by_id)
        icon = {"open": "🟢", "scheduled": "🕒", "closed": "🔒"}[status]
        with st.expander(f"{icon} {tr(t['title'])}", expanded=True):
            if t.get("instructions"):
                st.info(t["instructions"])
            meta = [trf("{0} question(s)", len(t["question_ids"])), trf("Total marks: {0:g}", total)]
            if t.get("duration_min"):
                meta.append(trf("Time limit: {0} min", t["duration_min"]))
            st.caption(" · ".join(meta))
            if _window_text(t):
                st.caption("🗓️ " + _window_text(t))
            already = bool(roll) and (t["id"], norm_roll(roll)) in submitted
            resume = bool(student and store.get_attempt(t["id"], student["roll"]))
            if already:
                st.success(tr("✅ You have already submitted this test."))
            elif status == "scheduled":
                st.info(tr("🕒 This test has not opened yet."))
            elif status == "closed":
                st.warning(tr("🔒 This test is closed."))
            elif st.button(tr("▶️ Resume test") if resume else tr("▶️ Start test"), key=f"start_{t['id']}", type="primary", **STRETCH):
                if not name or not roll:
                    st.error(tr("Please enter both your name and roll number."))
                else:
                    _start(store, t, student, name, roll)


def _start(store, t, student, name, roll):
    if student:
        started = parse_dt(store.start_attempt(t["id"], student["roll"])["started_at"])
        seed = f"{t['id']}-{student['key']}"
    else:
        started = now()
        seed = f"{t['id']}-{secrets.token_hex(4)}"
    deadline = attempt_deadline(t, started)
    if deadline and now() > deadline + timedelta(seconds=LATE_GRACE_SECONDS):
        st.error(tr("⏰ Your time for this test is over."))
        return
    _reset()
    ss.update(stu_test=t["id"], stu_started=started.strftime("%Y-%m-%d %H:%M:%S"), stu_seed=seed, stu_step="answer",
              stu_primed=False, stu_draft={"name": name, "roll": roll, "answers": {}})
    st.rerun()


def _test_context(store):
    """(test, questions in the order this student sees them, deadline) for the running attempt."""
    questions = store.questions()
    t = next((x for x in _available_tests(store, questions) if x["id"] == ss.get("stu_test")), None)
    if t is None:
        _reset()
        st.rerun()
    ids = set(t["question_ids"])
    qs = [dict(q) for q in questions if q["id"] in ids]
    seed = ss["stu_seed"]
    if t.get("shuffle_questions"):
        random.Random(seed).shuffle(qs)
    if t.get("shuffle_options"):
        for q in qs:
            if q["type"] == "mcq":
                opts = list(q["options"])
                random.Random(f"{seed}-{q['id']}").shuffle(opts)
                q["options"] = opts
    deadline = attempt_deadline(t, parse_dt(ss["stu_started"]))
    return t, qs, deadline


def _timer(deadline):
    if not deadline:
        return
    remaining = max(0, int((deadline - now()).total_seconds()))
    render_html(_TIMER_HTML.replace("__SEC__", str(remaining)), height=64)
    _expiry_watch(deadline)


# ------------------------------------------------------------------ step 1: answer
def _question_header(q):
    st.markdown(f"#### Q{html_escape(str(q['number']))}.")
    st.markdown(q["question"])
    tag = f" · _{q['identifier']}_" if q.get("identifier") else ""
    st.caption(trf("{0:.1f} mark(s) · {1}{2}", q['max_marks'], QUESTION_TYPES.get(q['type'], q['type']), tag))


def _file_slot(q, slot, label, types):
    qid = q["id"]
    existing = ss["stu_draft"]["answers"].get(str(qid), {}).get("files", {}).get(slot)
    if existing:
        c1, c2 = st.columns([3, 1])
        c1.caption(trf("📎 Attached: **{0}** ({1:.1f} KB) — upload below to replace", existing['name'], len(existing['bytes']) / 1024))
        c2.checkbox(tr("Remove"), key=f"w_rm_{qid}_{slot}")
    st.file_uploader(tr(label), type=types, key=SLOTS[slot].format(qid=qid))


def _render_answer(store, t, questions, deadline):
    _prime(questions)
    banner(tr(t["title"]), trf("Department of {0} — answer, review, modify, then submit", store.dept))
    _timer(deadline)
    name, roll = _identity(store)
    st.caption(trf("**Name:** {0}  ·  **Roll No.:** {1}", name, roll))
    st.info(tr("💡 Nothing is final yet. After answering you will get a **review screen** where you can still "
            "edit answers and replace uploaded files before the final submission."))
    st.markdown("---")

    for q in questions:
        qid = q["id"]
        _question_header(q)
        if q["type"] == "mcq":
            st.radio(tr("Choose"), q["options"], index=None, key=f"w_choice_{qid}", label_visibility="collapsed")
        elif q["type"] == "short":
            st.text_input(tr("Answer"), placeholder=tr("Type a concise answer…"), key=f"w_text_{qid}", label_visibility="collapsed")
            _file_slot(q, "doc", "📄 Upload handwritten answer (PDF / PNG / JPG) — optional", DOC_EXTS)
        elif q["type"] == "long":
            st.text_area(tr("Answer"), placeholder=tr("Write the detailed answer / derivation…"), height=180,
                         key=f"w_text_{qid}", label_visibility="collapsed")
            _file_slot(q, "doc", "📄 Upload handwritten answer script (PDF / PNG / JPG) — optional", DOC_EXTS)
        else:  # code
            st.text_area(tr("Code"), placeholder=tr("# Paste or type your Python code here (it is stored, never executed)"),
                         height=220, key=f"w_code_{qid}", label_visibility="collapsed")
            _file_slot(q, "code_file", "🐍 Upload code file (.py / .txt editor output)", CODE_EXTS)
            _file_slot(q, "doc", "🖼️ Upload output screenshot / report (PDF / PNG / JPG) — optional", DOC_EXTS)
        st.markdown(tr("<br>"), unsafe_allow_html=True)

    if st.button(tr("👀 Review My Answers →"), type="primary", **STRETCH):
        for p in _collect(questions):
            st.warning(tr(p))
        ss["stu_step"], ss["stu_primed"] = "review", False
        st.rerun()


# ------------------------------------------------------------------ step 2: review
def _preview_files(a):
    for slot, f in a.get("files", {}).items():
        kind = "Code file" if slot == "code_file" else "Document / image"
        st.markdown(trf("📎 **{0}:** `{1}` ({2:.1f} KB)", kind, f['name'], len(f['bytes']) / 1024))
        name = f["name"].lower()
        if name.endswith((".png", ".jpg", ".jpeg")):
            try:
                st.image(f["bytes"], width=380)
            except Exception:
                st.warning(tr("Preview not available for this file (it will still be submitted)."))
        elif name.endswith((".py", ".txt")):
            st.code(f["bytes"].decode("utf-8", errors="replace")[:5000], language="python")


def _render_review(store, t, questions, deadline):
    d = ss["stu_draft"]
    banner(tr("🔍 Review Before Final Submission"), tr("Check everything. You can still go back and change any answer."))
    _timer(deadline)
    name, roll = _identity(store)
    st.markdown(trf("**Name:** {0}  ·  **Roll No.:** {1}  ·  **Department:** {2}", name, roll, store.dept))
    st.markdown("---")
    missing = []
    for q in questions:
        a = d["answers"].get(str(q["id"]), {})
        _question_header(q)
        if not _is_answered(q, a):
            missing.append(q["number"])
            st.error(tr("⚠️ Not answered"))
        elif q["type"] == "mcq":
            st.success(trf("Selected: **{0}**", a['choice']))
        else:
            if a.get("text", "").strip():
                st.info(tr(a["text"]))
            if a.get("code", "").strip():
                st.code(a["code"], language="python")
            _preview_files(a)
        st.markdown(tr("<br>"), unsafe_allow_html=True)

    if missing:
        st.warning(trf("Unanswered question(s): {0}. You may still submit, but unanswered questions get zero.",
                       ", ".join(f"Q{m}" for m in missing)))
    confirm = st.checkbox(tr("✅ I confirm these answers are my own work and I want to submit them."), key="w_confirm")

    c1, c2 = st.columns(2)
    if c1.button(tr("✏️ Edit My Answers"), **STRETCH):
        ss["stu_step"], ss["stu_primed"] = "answer", False
        st.rerun()
    if c2.button(tr("🚀 Final Submit"), type="primary", disabled=not confirm, **STRETCH):
        _final_submit(store, t, questions)


def _final_submit(store, t, questions, auto=False):
    d = ss["stu_draft"]
    student = current_student(store.dept)
    if store.has_roster() and not student:
        st.error(tr("Your login session expired. Please sign in again — your answers are still here."))
        return
    name, roll = _identity(store)
    if store.submission_for(t["id"], roll):
        st.error(tr("A submission already exists for this roll number in this test. Please contact your faculty if this is a mistake."))
        return
    deadline = attempt_deadline(t, parse_dt(ss["stu_started"]))
    late = bool(deadline and now() > deadline + timedelta(seconds=LATE_GRACE_SECONDS))
    pin = None if student else f"{secrets.randbelow(10 ** 6):06d}"
    paper = [{**{k: q[k] for k in ("id", "number", "identifier", "type", "question", "options", "answer", "max_marks")},
              "co": q.get("co", "")}
             for q in sorted(questions, key=lambda q: natural_key(q["number"]))]
    marks, answers = {}, {}
    for q in questions:
        a = d["answers"].get(str(q["id"]), {"choice": None, "text": "", "code": "", "files": {}})
        answers[str(q["id"])] = {"choice": a["choice"], "text": a["text"], "code": a["code"], "files": {}}
        if q["type"] == "mcq":
            if not a["choice"]:
                marks[str(q["id"])] = 0.0
            else:
                marks[str(q["id"])] = q["max_marks"] if a["choice"] == q["answer"] else 0.0
    sid = store.add_submission({
        "department": store.dept, "student_name": name, "roll_no": roll, "timestamp": now_str(),
        "test_id": t["id"], "test_title": t["title"], "started_at": ss["stu_started"], "late": late, "auto_submitted": auto,
        "pin": hash_secret(pin, iterations=200_000) if pin else None, "paper": paper, "answers": answers,
        "marks": marks, "remarks": {}, "overall_feedback": "", "status": "submitted",
    })
    for q in questions:
        for slot, f in d["answers"].get(str(q["id"]), {}).get("files", {}).items():
            rel = store.save_upload(sid, q["id"], slot, f["name"], f["bytes"])
            answers[str(q["id"])]["files"][slot] = {"name": f["name"], "path": rel}
    store.update_submission(sid, {"answers": answers})
    mcq_total = sum(q["max_marks"] for q in questions if q["type"] == "mcq")
    ss["stu_result"] = {"id": sid, "pin": pin, "name": name, "mcq_got": max(0.0, sum(marks.values())),
                        "mcq_total": mcq_total, "celebrated": False, "late": late, "auto": auto, "test": t["title"]}
    ss["stu_step"] = "done"
    ss["stu_primed"] = False
    st.rerun()


# ------------------------------------------------------------------ step 3: done
def _render_done():
    r = ss["stu_result"]
    st.success(trf("🎉 Assessment submitted successfully, {0}!", r['name']))
    if r.get("auto"):
        st.warning(tr("⏰ Time was up, so your answers were submitted automatically."))
    if r.get("late"):
        st.warning(tr("⚠️ This submission arrived after the deadline and has been marked as late."))
    if not r["celebrated"]:
        st.balloons()
        r["celebrated"] = True
    st.markdown(trf("### Submission ID: `{0}`", r['id']))
    if r["pin"]:
        st.markdown(trf("<div class='pin-card'>YOUR PRIVATE ACCESS PIN<div class='pin'>{0}</div><div>Shown only once — you need <b>Submission ID + PIN</b> to download your report card.</div></div>", r['pin']),
                    unsafe_allow_html=True)
    else:
        st.info(tr("Your result will appear under **My Report Card** after your teacher finishes the evaluation."))
    if r["mcq_total"]:
        c1, c2 = st.columns(2)
        c1.metric(tr("MCQ marks (auto-graded)"), f"{r['mcq_got']:g} / {r['mcq_total']:g}")
        c2.metric(tr("Other answers"), tr("Awaiting faculty evaluation ⏳"))
    if r["pin"]:
        st.download_button(tr("📥 Download Submission Receipt"),
                           f"Submission ID: {r['id']}\nAccess PIN: {r['pin']}\nStudent: {r['name']}\n"
                           f"Keep this safe. Use both on the 'My Report Card' page once evaluation is finished.\n",
                           file_name=f"receipt_{r['id']}.txt", **STRETCH)
    if st.button(tr("🔄 Back to the test list"), **STRETCH):
        _reset()
        st.rerun()


# ------------------------------------------------------------------ entry points
def render_assessment(store):
    _init()
    if store.has_roster() and not current_student(store.dept):
        _render_login(store)
        return
    step = ss["stu_step"]
    if step == "done":
        _render_done()
    elif step in ("answer", "review"):
        t, questions, deadline = _test_context(store)
        if deadline and now() > deadline:
            if step == "answer":
                _collect(questions)
            _final_submit(store, t, questions, auto=True)
            return
        if step == "review":
            _render_review(store, t, questions, deadline)
        else:
            _render_answer(store, t, questions, deadline)
    else:
        _render_pick(store)


def _show_report(store, sub):
    sid = sub["submission_id"]
    t = totals(sub)
    st.success(trf("Report card ready for **{0}** (Roll {1})", sub['student_name'], sub['roll_no']))
    if sub.get("test_title"):
        st.caption(trf("Assessment: {0}", sub["test_title"]))
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(tr("Marks"), f"{t['obtained']:.1f} / {t['max']:.1f}")
    c2.metric(tr("Percentage"), f"{t['percent']:.1f}%")
    c3.metric(tr("Grade"), t["grade"])
    c4.metric(tr("Result"), tr("PASS ✅") if t["passed"] else tr("FAIL ❌"))
    try:
        data = build_report_pdf(sub, store.dept)
        st.download_button(tr("📄 Download Official Report Card (PDF)"), data,
                           file_name=f"ReportCard_{sid}.pdf", mime="application/pdf", key=f"pdf_{sid}", **STRETCH)
        st.download_button(tr("🖨️ Printable report card — English + বাংলা (HTML)"),
                           build_report_html(sub, store.dept).encode("utf-8"),
                           file_name=f"ReportCard_{sid}.html", mime="text/html", key=f"html_{sid}", **STRETCH)
        st.caption(tr("Use the HTML version if the name or remarks are in Bengali: open it, then Print → Save as PDF."))
    except ImportError:
        st.error(tr("PDF support (reportlab) is not installed on the server."))


def _render_my_results(store, student):
    banner(tr("🎓 My Report Card"), trf("{0} · Roll {1}", student["name"], student["roll"]))
    mine = [s for s in store.submissions() if norm_roll(s["roll_no"]) == student["key"]]
    if not mine:
        st.info(tr("You have not submitted any test yet."))
        return
    rows, done = [], []
    for s in sorted(mine, key=lambda s: s["timestamp"]):
        t = totals(s)
        fin = s["status"] == "finalized"
        rows.append({"Test": s.get("test_title") or "—", "Submitted": s["timestamp"][:16],
                     "Status": tr("Finalised") if fin else tr("Pending"),
                     "Marks": f"{t['obtained']:.1f} / {t['max']:.1f}" if fin else "—",
                     "Percent": round(t["percent"], 1) if fin else None, "Grade": t["grade"] if fin else "—"})
        if fin:
            done.append((s, t))
    show_df(pd.DataFrame(rows))
    if done:
        c1, c2, c3 = st.columns(3)
        c1.metric(tr("Tests evaluated"), len(done))
        c2.metric(tr("Average"), f"{sum(t['percent'] for _, t in done) / len(done):.1f}%")
        c3.metric(tr("Best score"), f"{max(t['percent'] for _, t in done):.1f}%")
        if len(done) >= 2:
            st.markdown(tr("**Your progress across tests (%)**"))
            st.line_chart(pd.DataFrame({"%": [t["percent"] for _, t in done]},
                                       index=[f"{i + 1}. {s.get('test_title') or '—'}" for i, (s, _) in enumerate(done)]),
                          color="#00e5ff")
        by_id = {s["submission_id"]: s for s, _ in done}
        pick = st.selectbox(tr("Choose a report card"), list(by_id), key=f"res_pick_{ss.get('lang', 'en')}",
                            format_func=lambda i: f"{by_id[i].get('test_title') or '—'} · {by_id[i]['timestamp'][:10]}")
        _show_report(store, by_id[pick])
    else:
        st.info(tr("⏳ Your answers are received, but the faculty has not finalised the evaluation yet."))


def render_report_card(store):
    student = current_student(store.dept)
    if store.has_roster():
        if not student:
            _render_login(store)
        else:
            _render_my_results(store, student)
        return
    banner(tr("🎓 My Report Card"), tr("Enter the Submission ID and PIN you received after submitting"))
    with st.form("card_lookup"):
        sid = st.text_input(tr("Submission ID"), placeholder=trf("e.g. {0}-0001", DEPT_CODES.get(store.slug, store.slug[:3].upper()))).strip().upper()
        pin = st.text_input(tr("Access PIN"), type="password", max_chars=6)
        go = st.form_submit_button(tr("🔎 Find My Report Card"), **STRETCH)
    if go:
        key = f"pin:{store.slug}:{sid}"
        wait = lock_remaining(key)
        sub = store.get_submission(sid) if sid else None
        if wait:
            st.error(trf("Too many wrong PINs. Try again in {0} minute(s).", wait // 60 + 1))
        elif not sub or not sub.get("pin") or not verify_secret(pin, sub["pin"]):
            register_failure(key if sub else f"pin:{store.slug}:unknown")
            st.error(tr("Submission ID or PIN is incorrect."))
        else:
            clear_failures(key)
            ss["card_sid"] = sid
    sid = ss.get("card_sid")
    sub = store.get_submission(sid) if sid else None
    if sub:
        if sub["status"] != "finalized":
            st.info(tr("⏳ Your answers are received, but the faculty has not finalised the evaluation yet."))
        else:
            _show_report(store, sub)
