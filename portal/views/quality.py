"""Departmental portal - quality."""
import io
import pandas as pd
import re
import streamlit as st
import zipfile
from xml.sax.saxutils import escape
from portal.config import INSTITUTION_NAME
from portal.i18n import tr, trf
from portal.grading import co_tags, compute_co_attainment, natural_key, norm_roll, totals
from portal.storage_backends import now, now_str, parse_dt
from portal.backups_reviews import _clean_text
from portal.auth import can_manage
from portal.ui import STRETCH, banner, show_df
from portal.report import _register_font
from portal.views.analytics import GRADES
from portal.academic_years import _academic_years
from portal.views.evidence import evidence_tags

ss = st.session_state


# ======================================================================
# VIEWS/QUALITY — Structured feedback survey and NAAC evidence summary (IQAC / AQAR / SSR support).
# ======================================================================
SURVEY_RESPONDENTS = ["Student", "Alumnus / Alumna", "Teacher", "Parent", "Employer"]
SURVEY_SCALE = {1: "Strongly disagree", 2: "Disagree", 3: "Neutral", 4: "Agree", 5: "Strongly agree"}
SURVEY_ITEMS = [
    ("Curriculum", [
        ("cur1", "The syllabus is relevant to current needs and real-life applications of the subject."),
        ("cur2", "What I am expected to learn (course outcomes) is explained clearly at the start."),
    ]),
    ("Teaching & learning", [
        ("tl1", "Teachers explain concepts clearly and complete the syllabus on time."),
        ("tl2", "Teachers use ICT tools, practicals and real-life examples to teach."),
        ("tl3", "Teachers are approachable and give timely guidance and mentoring."),
    ]),
    ("Evaluation", [
        ("ev1", "Tests and assessments are fair and match what was taught."),
        ("ev2", "Marks, remarks and feedback are given on time and are transparent."),
    ]),
    ("Learning resources", [
        ("lr1", "Study materials provided by the department are adequate and easy to find."),
        ("lr2", "Library books and resources are adequate and well managed."),
        ("lr3", "Laboratory, classroom and computing facilities support my learning."),
    ]),
    ("Support & environment", [
        ("se1", "The department is supportive and inclusive, and complaints are handled fairly."),
        ("se2", "I am encouraged to take part in co-curricular and skill-building activities."),
    ]),
    ("Overall", [
        ("ov1", "Overall, I am satisfied with the quality of education in this department."),
    ]),
]


def survey_stats(docs):
    """docs = [(key, response)] -> rows [Category, Statement, Responses, Average (1-5), Agree %]."""
    rows = []
    for cat, items in SURVEY_ITEMS:
        for iid, text in items:
            vals = [int(r["ratings"][iid]) for _, r in docs if iid in (r.get("ratings") or {})]
            if vals:
                rows.append([cat, text, len(vals), round(sum(vals) / len(vals), 2),
                             round(sum(v >= 4 for v in vals) / len(vals) * 100, 1)])
    return rows


def render_survey(store, user):
    banner(tr("📋 Feedback Survey"), trf("{0} — structured, anonymous feedback on curriculum, teaching, evaluation and resources", store.dept))
    if can_manage(user, store.dept):
        t_form, t_res = st.tabs([tr("📝 Give Feedback"), tr("📊 Results & Action Taken")])
        with t_form:
            _survey_form(store)
        with t_res:
            _survey_results(store, user)
    else:
        _survey_form(store)


def _survey_form(store):
    done_key = f"fb_done_{store.slug}"
    if ss.get(done_key):
        st.success(tr("Thank you! Your feedback has been recorded anonymously."))
        if st.button(tr("Submit another response"), key="fb_again"):
            ss[done_key] = False
            ss["fb_ver"] = ss.get("fb_ver", 0) + 1
            st.rerun()
        return
    ver = ss.setdefault("fb_ver", 0)
    st.caption(tr("Your answers are anonymous: no name or roll number is stored. Rate each statement from 1 (strongly disagree) to 5 (strongly agree)."))
    st.caption(" · ".join(f"{n} = {tr(label)}" for n, label in SURVEY_SCALE.items()))
    with st.form(f"fb_form_{store.slug}_{ver}"):
        c1, c2 = st.columns(2)
        who = c1.selectbox(tr("You are a"), SURVEY_RESPONDENTS, format_func=tr)
        programme = c2.text_input(tr("Programme / semester (optional)"), max_chars=60)
        answers = {}
        for cat, items in SURVEY_ITEMS:
            st.markdown(f"**{tr(cat)}**")
            for iid, text in items:
                answers[iid] = st.radio(tr(text), [1, 2, 3, 4, 5], index=None, horizontal=True, key=f"fb_{ver}_{iid}")
        liked = st.text_area(tr("What do you like most about the department?"), max_chars=500)
        improve = st.text_area(tr("What should be improved?"), max_chars=500)
        send = st.form_submit_button(tr("📨 Submit feedback"), type="primary", **STRETCH)
    if send:
        missing = [i for i, v in answers.items() if v is None]
        if missing:
            st.error(trf("Please rate all {0} statements ({1} still unanswered).", len(answers), len(missing)))
            return
        store.add_feedback({"respondent": who, "programme": _clean_text(programme, 60),
                            "ratings": {i: int(v) for i, v in answers.items()},
                            "liked": _clean_text(liked, 500), "improve": _clean_text(improve, 500),
                            "created": now_str()})
        ss[done_key] = True
        st.rerun()


def _survey_results(store, user):
    docs = store.feedback_responses()
    if not docs:
        st.info(tr("No feedback responses yet."))
    else:
        rows = survey_stats(docs)
        df = pd.DataFrame(rows, columns=["Category", "Statement", "Responses", "Average (1-5)", "Agree %"])
        ov = df[df["Category"] == "Overall"]
        c1, c2, c3 = st.columns(3)
        c1.metric(tr("Responses"), len(docs))
        if len(ov):
            c2.metric(tr("Overall satisfaction (average of 5)"), f"{ov['Average (1-5)'].iloc[0]:.2f}")
            c3.metric(tr("Overall satisfied (4–5)"), f"{ov['Agree %'].iloc[0]:.0f}%")
        who = pd.Series([r.get("respondent", "—") for _, r in docs]).value_counts()
        st.markdown(tr("**Responses by respondent type**"))
        st.bar_chart(who, color="#7b2ff7")
        st.markdown(tr("**Average rating by area (1–5)**"))
        st.bar_chart(df.groupby("Category", sort=False)["Average (1-5)"].mean().round(2), color="#00e5ff")
        shown = df.copy()
        shown["Category"] = shown["Category"].map(tr)
        shown["Statement"] = shown["Statement"].map(tr)
        show_df(shown)
        flat = []
        for key, r in sorted(docs, key=lambda kv: kv[0]):
            row = {"Date": r.get("created", ""), "Respondent": r.get("respondent", ""), "Programme": r.get("programme", "")}
            row.update({iid: (r.get("ratings") or {}).get(iid, "") for _, items in SURVEY_ITEMS for iid, _ in items})
            row["Liked"], row["Improve"] = r.get("liked", ""), r.get("improve", "")
            flat.append(row)
        st.download_button(tr("📥 Download all responses (CSV)"), pd.DataFrame(flat).to_csv(index=False).encode("utf-8-sig"),
                           file_name=f"{store.slug}_feedback.csv", mime="text/csv")
        with st.expander(tr("💬 Comments")):
            any_comment = False
            for key, r in docs:
                if r.get("liked") or r.get("improve"):
                    any_comment = True
                    st.markdown(f"**{r.get('created', '')[:10]} · {tr(r.get('respondent', ''))}**")
                    if r.get("liked"):
                        st.markdown(f"👍 {r['liked']}")
                    if r.get("improve"):
                        st.markdown(f"🔧 {r['improve']}")
            if not any_comment:
                st.caption(tr("No written comments yet."))
        with st.expander(tr("🗑️ Remove a response (spam or test entries)")):
            labels = {f"{r.get('created', '')} · {r.get('respondent', '')}": k for k, r in docs[:100]}
            pick = st.selectbox(tr("Select response"), list(labels), key="fb_del_pick")
            sure = st.checkbox(tr("Confirm deletion"), key="fb_del_ok")
            if st.button(tr("🗑️ Delete"), key="fb_del_btn") and sure:
                store.delete_feedback(labels[pick])
                st.rerun()
    st.markdown(tr("##### ✅ Action taken on feedback"))
    st.caption(tr("Record what the department did in response to the feedback. NAAC asks for the action-taken report."))
    notes = store.feedback_actions()
    for n in reversed(notes):
        st.markdown(f"- **{n.get('date', '')}** — {n.get('note', '')} _({n.get('by', '')})_")
    with st.form("fb_action_form", clear_on_submit=True):
        note = st.text_area(tr("Add an action-taken note"), max_chars=500)
        if st.form_submit_button(tr("💾 Save note"), **STRETCH) and note.strip():
            notes.append({"date": now_str()[:10], "note": _clean_text(note, 500), "by": user["username"]})
            store.save_feedback_actions(notes)
            st.rerun()


def _year_bounds(label):
    if label == "all":
        return "0000-00-00", "9999-12-31"
    y = int(label[:4])
    return f"{y}-07-01", f"{y + 1}-06-30"


def build_naac_evidence(store, year_label):
    """Collect evidence from the portal's own records for one academic year (July-June).
    -> {"year", "dept", "sections": [{"title", "kpis": [(label, value)], "tables": [(name, headers, rows)]}]}"""
    from collections import Counter
    lo, hi = _year_bounds(year_label)
    in_year = lambda ts: bool(ts) and lo <= str(ts)[:10] <= hi
    sections = []

    # ---- 1. assessments and evaluation
    subs = [x for x in store.submissions() if in_year(x.get("timestamp"))]
    fin = [x for x in subs if x.get("status") == "finalized"]
    tot = [totals(x) for x in fin]
    avg = sum(t["percent"] for t in tot) / len(tot) if tot else 0.0
    pass_pct = sum(t["passed"] for t in tot) / len(tot) * 100 if tot else 0.0
    by_test = {}
    for x in fin:
        by_test.setdefault((x.get("test_id") or "-", x.get("test_title") or "—"), []).append(x)
    test_rows = []
    for (_, title), lst in sorted(by_test.items(), key=lambda kv: min(v["timestamp"] for v in kv[1])):
        tl = [totals(v) for v in lst]
        test_rows.append([title, min(v["timestamp"] for v in lst)[:10], len({norm_roll(v.get("roll_no", "")) for v in lst}),
                          round(sum(t["percent"] for t in tl) / len(tl), 1), round(sum(t["passed"] for t in tl) / len(tl) * 100, 1)])
    grade_counts = Counter(t["grade"] for t in tot)
    sections.append({
        "title": "1. Online assessments and evaluation",
        "kpis": [("Tests held", len({x.get("test_id") or "-" for x in subs})), ("Submissions", len(subs)),
                 ("Students assessed", len({norm_roll(x.get("roll_no", "")) for x in subs})), ("Evaluated and finalised", len(fin)),
                 ("Average score %", round(avg, 1)), ("Pass %", round(pass_pct, 1))],
        "tables": [("Test-wise results", ["Test", "First submission", "Students", "Average %", "Pass %"], test_rows),
                   ("Grade distribution", ["Grade", "Students"], [[g, grade_counts.get(g, 0)] for g in GRADES])],
    })

    # ---- 2. question bank and course outcomes
    qs = store.questions()
    by_type = Counter(q["type"] for q in qs)
    cos = sorted({t for q in qs for t in co_tags(q)}, key=natural_key)
    co_rows_d, tagged, total_q = compute_co_attainment(fin, qs)
    co_headers = ["CO", "Questions", "Students", "Avg %", "Students meeting target", "% meeting target", "Attainment level"]
    sections.append({
        "title": "2. Question bank and Course Outcome (CO) attainment",
        "kpis": [("Questions in bank", len(qs)), ("Tagged with a CO", sum(bool(co_tags(q)) for q in qs)), ("Distinct COs", len(cos)),
                 ("MCQ / Short / Long / Code", " / ".join(str(by_type.get(t, 0)) for t in ("mcq", "short", "long", "code")))],
        "tables": [("CO attainment (target 50% of CO marks; level 1 / 2 / 3 at 50 / 60 / 70% of students meeting it)",
                    co_headers, [[r[h] for h in co_headers] for r in co_rows_d])],
    })

    # ---- 3. study materials
    mats = store.materials()
    cat_counts = Counter(m.get("category", "—") for m in mats)
    sections.append({
        "title": "3. Study materials repository",
        "kpis": [("Items in repository", len(mats)), (f"Added in {year_label}" if year_label != "all" else "Added (all time)",
                                                       sum(in_year(m.get("uploaded_at")) for m in mats))],
        "tables": [("Items by folder", ["Folder", "Items"], [[k, v] for k, v in sorted(cat_counts.items())])],
    })

    # ---- 4. library
    cat = [b for b in store.library_catalogue() if b.get("status") != "withdrawn"]
    issues = store.library_issues()
    iss_y = [i for i in issues if in_year(i.get("issued_at"))]
    active = [i for i in issues if i.get("status") == "issued"]
    overdue = 0
    for i in active:
        due = parse_dt(i.get("due_at"))
        if due is not None and due < now():
            overdue += 1
    title_of = {b.get("id"): b.get("title", "") for b in store.library_catalogue()}
    top = Counter(title_of.get(i.get("book_id"), "—") for i in iss_y).most_common(10)
    mtypes = Counter(i.get("member_type", "—") for i in iss_y)
    sections.append({
        "title": "4. Department library",
        "kpis": [("Titles", len(cat)), ("Copies", sum(int(b.get("copies_total") or 1) for b in cat)),
                 ("Titles with a digital copy", sum(bool(b.get("linked_material_id")) for b in cat)),
                 ("Scanned registers / documents", len(store.library_documents())),
                 ("Books issued in the period", len(iss_y)), ("Currently on loan", len(active)), ("Overdue now", overdue),
                 ("Fines charged (Rs.)", round(sum(float(i.get("fine_amount") or 0) for i in iss_y if i.get("status") != "issued"), 2)),
                 ("Fines collected (Rs.)", round(sum(float(i.get("fine_paid") or 0) for i in iss_y), 2))],
        "tables": [("Issues by member type", ["Member type", "Issues"], [[k, v] for k, v in sorted(mtypes.items())]),
                   ("Most issued titles", ["Title", "Issues"], [[t, n] for t, n in top])],
    })

    # ---- 5. feedback
    docs = [(k, r) for k, r in store.feedback_responses() if in_year(r.get("created"))]
    fb_rows = survey_stats(docs)
    ov = [r for r in fb_rows if r[0] == "Overall"]
    who = Counter(r.get("respondent", "—") for _, r in docs)
    notes = [n for n in store.feedback_actions() if in_year(n.get("date"))]
    sections.append({
        "title": "5. Stakeholder feedback and action taken",
        "kpis": [("Responses", len(docs)), ("Overall satisfaction (of 5)", ov[0][3] if ov else "—"),
                 ("Overall satisfied % (4-5)", ov[0][4] if ov else "—"), ("Action-taken notes", len(notes))],
        "tables": [("Responses by respondent type", ["Respondent", "Responses"], [[k, v] for k, v in sorted(who.items())]),
                   ("Statement-wise results", ["Category", "Statement", "Responses", "Average (1-5)", "Agree %"], fb_rows),
                   ("Action taken", ["Date", "Action", "Recorded by"], [[n.get("date", ""), n.get("note", ""), n.get("by", "")] for n in notes])],
    })
    # ---- 6. Evidence Locker (documents)
    items = [e for e in (store.evidence_items() if hasattr(store, "evidence_items") else []) if year_label == "all" or e.get("year") == year_label]
    all_tags = evidence_tags(getattr(store, "b", None))
    tag_counts = Counter(t for e in items for t in (e.get("tags") or []))
    covered = [t for t in all_tags if tag_counts.get(t)]
    type_counts = Counter(e.get("doc_type") or "Other" for e in items)
    sections.append({
        "title": "6. Evidence Locker (documents)",
        "kpis": [("Documents filed", len(items)), ("Files stored", sum(len(e.get("files", [])) for e in items)),
                 ("Tags with evidence", len(covered)), ("Tags still empty", len(all_tags) - len(covered))],
        "tables": [("Items by tag", ["Tag", "Items"], [[t, tag_counts.get(t, 0)] for t in all_tags]),
                   ("Items by document type", ["Type", "Items"], [[k, v] for k, v in sorted(type_counts.items())])],
    })
    return {"year": year_label, "dept": store.dept, "sections": sections}


NAAC_FIT = [
    ["All attributes", "Section 6 (documents in the Evidence Locker, tagged by attribute and year); download the locker ZIP as the supporting-documents folder."],
    ["Learning & Teaching", "Section 1 (online assessments, results, grade distribution) and Section 3 (study materials)."],
    ["Student Outcomes", "Section 1 (pass %, score distribution) and Section 2 (CO attainment)."],
    ["Infrastructure", "Section 4 (library holdings, circulation, digital copies, scanned registers)."],
    ["Governance & Administration", "Section 5 (stakeholder feedback and the action taken) and the audit log in the Admin Console."],
    ["Curriculum Design", "Section 3 (syllabus repository) and the curriculum items of the feedback survey."],
]


def evidence_csv_zip(ev):
    """All evidence tables as CSV files inside one ZIP (no student names or roll numbers)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        kp = [["Section", "Indicator", "Value"]]
        for sec in ev["sections"]:
            kp += [[sec["title"], k, v] for k, v in sec["kpis"]]
        z.writestr("00_summary.csv", pd.DataFrame(kp[1:], columns=kp[0]).to_csv(index=False))
        n = 1
        for sec in ev["sections"]:
            for name, headers, rows in sec["tables"]:
                if rows:
                    safe = re.sub(r"[^A-Za-z0-9]+", "_", name)[:40].strip("_")
                    z.writestr(f"{n:02d}_{safe}.csv", pd.DataFrame(rows, columns=headers).to_csv(index=False))
                    n += 1
    return buf.getvalue()


def build_evidence_pdf(ev):
    """NAAC evidence summary as a PDF (bytes)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether

    font, unicode_ok = _register_font()

    def clean(text):
        text = str(text if text is not None else "")
        if not unicode_ok:
            text = text.encode("latin-1", "replace").decode("latin-1")
        return escape(text)

    navy, violet = colors.HexColor("#1b0a3d"), colors.HexColor("#7b2ff7")
    title = ParagraphStyle("t", fontName=font, fontSize=17, leading=21, textColor=navy, alignment=1)
    sub_t = ParagraphStyle("s", fontName=font, fontSize=10.5, leading=14, textColor=violet, alignment=1)
    h2 = ParagraphStyle("h2", fontName=font, fontSize=12, leading=15, textColor=violet, spaceBefore=10, spaceAfter=3)
    h3 = ParagraphStyle("h3", fontName=font, fontSize=9.5, leading=12, textColor=navy, spaceBefore=6, spaceAfter=2)
    body = ParagraphStyle("b", fontName=font, fontSize=8.5, leading=11.5)
    small = ParagraphStyle("sm", fontName=font, fontSize=7.8, leading=10, textColor=colors.HexColor("#555555"))
    W = A4[0] - 30 * mm

    def tbl(headers, rows, widths=None, head_bg=violet):
        data = [[Paragraph(f"<b>{clean(h)}</b>", ParagraphStyle("th", parent=body, textColor=colors.white)) for h in headers]]
        data += [[Paragraph(clean(c), body) for c in r] for r in rows]
        n = len(headers)
        if not widths:       # column widths follow the longest text in each column
            wts = [min(max(len(str(headers[i])) * 0.8, *(len(str(r[i])) for r in rows), 11), 60) for i in range(n)]
            widths = [W * w / sum(wts) for w in wts]
        t = Table(data, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), head_bg), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cfc4ec")),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f0ff")]),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
        return t

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"NAAC evidence summary - {ev['dept']} - {ev['year']}", author=INSTITUTION_NAME)
    period = "all records" if ev["year"] == "all" else f"academic year {ev['year']} (July-June)"
    story = [Paragraph(clean(INSTITUTION_NAME), title), Paragraph(f"Department of {clean(ev['dept'])}", sub_t),
             Spacer(1, 3 * mm), Paragraph("NAAC EVIDENCE SUMMARY", ParagraphStyle("t2", parent=title, fontSize=14)),
             Paragraph(clean(period), sub_t), Spacer(1, 2 * mm),
             Paragraph("Compiled automatically from the records held in the ACADEMIA portal (assessments, question bank, study materials, "
                       "library and feedback). It supports the IQAC, AQAR and SSR documentation; verify the figures against source records "
                       "before submission. No student names or roll numbers appear in this summary.", small)]
    for sec in ev["sections"]:
        block = [Paragraph(clean(sec["title"]), h2)]
        k = sec["kpis"]
        for i in range(0, len(k), 3):
            chunk = k[i:i + 3]
            cells = [[Paragraph(f"<b>{clean(v)}</b>", ParagraphStyle("kv", parent=body, fontSize=11, textColor=violet)), Paragraph(clean(lab), small)]
                     for lab, v in chunk]
            while len(cells) < 3:
                cells.append([Paragraph("", small)])
            row = Table([cells], colWidths=[W / 3] * 3)
            row.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.4, colors.HexColor("#cfc4ec")), ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cfc4ec")),
                                     ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#faf7ff"))]))
            block.append(row)
        story.append(KeepTogether(block[:2]))
        story += block[2:]
        for name, headers, rows in sec["tables"]:
            if rows:
                story += [Paragraph(clean(name), h3), tbl(headers, rows)]
            else:
                story += [Paragraph(clean(name), h3), Paragraph("No records for this period.", small)]
    story += [Paragraph("Where this evidence fits (draft NAAC attributes)", h2),
              tbl(["Attribute", "Use these sections"], NAAC_FIT, [W * 0.3, W * 0.7]),
              Spacer(1, 2 * mm),
              Paragraph(f"Generated on {now_str()} by ACADEMIA. Attribute names follow the draft Binary Accreditation framework and may change in the final NAAC manual.", small)]
    doc.build(story)
    return buf.getvalue()


def render_naac_evidence(store, user):
    banner(tr("📑 NAAC Evidence"), tr("Ready summaries of assessment, outcome, library, material and feedback records — for IQAC, AQAR and the SSR"))
    st.info(tr("This page only collects what the portal already holds. It supports your documentation but does not replace institution-wide data, and it does not calculate any NAAC score."))
    ysel = st.selectbox(tr("Academic year (July–June)"), _academic_years(), key="naac_year",
                        format_func=lambda y: tr("All records") if y == "all" else y)
    ev = build_naac_evidence(store, ysel)
    for sec in ev["sections"]:
        st.markdown(f"#### {tr(sec['title'])}")
        kp = sec["kpis"]
        for i in range(0, len(kp), 4):
            cols = st.columns(4)
            for col, (label, value) in zip(cols, kp[i:i + 4]):
                col.metric(tr(label), value)
        for name, headers, rows in sec["tables"]:
            if rows:
                with st.expander(tr(name)):
                    show_df(pd.DataFrame(rows, columns=headers))
    with st.expander(tr("🧭 Where this evidence fits (draft NAAC attributes)")):
        show_df(pd.DataFrame(NAAC_FIT, columns=["Attribute", "Use these sections"]))
        st.caption(tr("Attribute names follow the draft Binary Accreditation framework; confirm them against the final NAAC manual."))
    c1, c2 = st.columns(2)
    try:
        c1.download_button(tr("📄 Download evidence summary (PDF)"), build_evidence_pdf(ev),
                           file_name=f"NAAC_evidence_{store.slug}_{ysel}.pdf", mime="application/pdf", **STRETCH)
    except Exception as exc:
        c1.warning(trf("PDF could not be built: {0}", exc))
    c2.download_button(tr("🗂️ Download all tables (CSV in a ZIP)"), evidence_csv_zip(ev),
                       file_name=f"NAAC_evidence_{store.slug}_{ysel}.zip", mime="application/zip", **STRETCH)
