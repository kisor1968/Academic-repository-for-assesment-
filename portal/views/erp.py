"""College ERP module: UG/PG enrolment, CBCS/NEP results, view / edit / export.

Used by question.py, which calls render(ctx). This file has no login, page set-up or database of its
own: the portal hands it the signed-in user, the department and the portal's storage.
"""
import io
import re
from datetime import date
from xml.sax.saxutils import escape

import pandas as pd
import streamlit as st

ENROLLMENT_COLUMNS = [
    "Student ID", "Full Name", "UG/PG", "Date of Birth", "Gender", "Aadhaar Number", "Category",
    "Mobile Number", "Email Address", "Father's Name", "Mother's Name", "Program / Course",
    "Entry Year", "Permanent Address", "Hs School Board Name", "Hs Overall Percentage",
]
SEMESTERS = [f"SEM-{i}" for i in range(1, 9)]
# Starting paper names only. Each department can change them on screen ("Paper names").
DEFAULT_PAPERS = {
    "cbcs": {
        "SEM-1": ["CC-1", "CC-2", "GE-1", "AECC-1"], "SEM-2": ["CC-3", "CC-4", "GE-2", "AECC-2"],
        "SEM-3": ["CC-5", "CC-6", "CC-7", "GE-3", "SEC-1"], "SEM-4": ["CC-8", "CC-9", "CC-10", "GE-4", "SEC-2"],
        "SEM-5": ["CC-11", "CC-12", "DSE-1", "DSE-2"], "SEM-6": ["CC-13", "CC-14", "DSE-3", "DSE-4"],
        "SEM-7": ["Paper-1", "Paper-2", "Paper-3", "Paper-4"], "SEM-8": ["Paper-1", "Paper-2", "Paper-3", "Paper-4"],
    },
    "nep": {s: ["Major", "Minor", "MDC", "AEC", "SEC", "VAC"] for s in SEMESTERS},
}
DATASETS = {"UG Enrollment": "ug_enrollment", "PG Enrollment": "pg_enrollment",
            "CBCS Results": "cbcs_results", "NEP Results": "nep_results"}


def _tr(ctx, text, *args):
    """Screen text in the portal's chosen language. Stored data stays in English."""
    out = ctx.get("tr", str)(text)
    return out.format(*args) if args else out


def _headers(ctx, df):
    """Translated column headings; the data and its column names are not changed."""
    return {c: _tr(ctx, str(c)) for c in df.columns}


# ---------------------------------------------------------------- checks
def _mask_aadhaar(value):
    """Keep only the last four digits."""
    digits = re.sub(r"[^0-9]", "", str(value or ""))
    return "XXXX-XXXX-" + digits[-4:] if len(digits) >= 4 else ""


def _problems(ctx, r):
    """Messages for badly formed optional fields. Blank fields are allowed."""
    get = lambda c: str(r.get(c, "") or "").strip()
    out = []
    aadhaar = get("Aadhaar Number")
    if aadhaar and not re.fullmatch(r"(XXXX-XXXX-)?[0-9]{4}|[0-9]{4}[ -]?[0-9]{4}[ -]?[0-9]{4}", aadhaar):
        out.append(_tr(ctx, "Aadhaar: enter 12 digits or the last 4."))
    mobile = re.sub(r"[ -]", "", get("Mobile Number"))
    if mobile and not re.fullmatch(r"(\+91|91|0)?[6-9][0-9]{9}", mobile):
        out.append(_tr(ctx, "Mobile number is not valid."))
    email = get("Email Address")
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        out.append(_tr(ctx, "Email address is not valid."))
    percent = get("Hs Overall Percentage").rstrip("%").strip()
    if percent:
        try:
            ok = 0 <= float(percent) <= 100
        except ValueError:
            ok = False
        if not ok:
            out.append(_tr(ctx, "Percentage must be between 0 and 100."))
    year = get("Entry Year")
    if year and not (re.fullmatch(r"[0-9]{4}", year) and 1950 <= int(year) <= date.today().year + 1):
        out.append(_tr(ctx, "Entry year is not valid."))
    return out


# ---------------------------------------------------------------- storage
def _key(slug, name):
    return f"departments/{slug}/erp/{name}"


def _load(ctx, table, slug=None):
    return ctx["backend"].get(_key(slug or ctx["slug"], table), []) or []


def _add(ctx, table, records, identity):
    """Append the records whose identity is not already stored. Returns (added, skipped)."""
    with ctx["lock"]:
        rows = _load(ctx, table)
        seen = {identity(r) for r in rows}
        next_id = max([r["id"] for r in rows], default=0) + 1
        added = 0
        for rec in records:
            if identity(rec) in seen:
                continue
            seen.add(identity(rec))
            rows.append({"id": next_id + added, **rec, "Department": ctx["dept"],
                         "Updated At": ctx["now"](), "Updated By": ctx["username"]})
            added += 1
        if added:
            ctx["backend"].put(_key(ctx["slug"], table), rows)
            ctx["audit"]("erp_add", ctx["username"], f"{ctx['slug']}/{table}: {added}")
    return added, len(records) - added


def _student_identity(r):
    return str(r["Student ID"]).strip().upper()


def _result_identity(r):
    return (r["Semester"], r["Session"].strip(), r["Roll No."].strip().upper())


def _scope(ctx, all_departments):
    """[(department name, slug)] to read from. Only an admin can ask for all of them."""
    if all_departments and ctx["is_admin"]:
        return [(d, ctx["slugify"](d)) for d in ctx["departments"]]
    return [(ctx["dept"], ctx["slug"])]


def _frame(ctx, table, all_departments=False):
    rows = [r for _, slug in _scope(ctx, all_departments) for r in _load(ctx, table, slug)]
    df = pd.DataFrame(rows)
    if "Aadhaar Number" in df.columns:
        df["Aadhaar Number"] = df["Aadhaar Number"].map(_mask_aadhaar)
    return df


def _papers(ctx, scheme):
    saved = ctx["backend"].get(_key(ctx["slug"], f"{scheme}_papers"), {}) or {}
    return {**DEFAULT_PAPERS[scheme], **saved}


# ---------------------------------------------------------------- exports
def _excel(df, title):
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name=title[:31])
        for row in writer.sheets[title[:31]].iter_rows():
            for cell in row:
                if cell.data_type == "f":      # typed text must never run as a formula
                    cell.data_type = "s"
    return buf.getvalue()


def _pdf(df, title, dept, font):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    cell = ParagraphStyle("cell", fontName=font, fontSize=7, leading=9)
    head = ParagraphStyle("head", fontName=font, fontSize=12, leading=15)
    fixed = [c for c in ("Student ID", "Roll No.", "Full Name", "Student Name") if c in df.columns]
    other = [c for c in df.columns if c not in fixed and c != "id"]
    story = []
    # Too many columns for one page: print them in groups, repeating the ID and name each time.
    for start in range(0, len(other), 7):
        cols = fixed + other[start:start + 7]
        data = [[Paragraph(escape(str(c)), cell) for c in cols]]
        data += [[Paragraph(escape("" if pd.isna(v) else str(v)), cell) for v in row]
                 for row in df[cols].itertuples(index=False)]
        table = Table(data, colWidths=[780 / len(cols)] * len(cols), repeatRows=1)
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                                   ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        if story:
            story.append(PageBreak())
        story += [Paragraph(escape(f"{title} — {dept}"), head), Spacer(1, 8), table]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=30, rightMargin=30).build(story)
    return buf.getvalue()


def _downloads(ctx, df, dataset, label):
    name = re.sub(r"\W+", "_", f"{dataset}_{label}")
    left, right = st.columns(2)
    left.download_button(_tr(ctx, "Download Excel (.xlsx)"), _excel(df, dataset), f"{name}.xlsx",
                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         **ctx["stretch"])
    try:
        right.download_button(_tr(ctx, "Download PDF (.pdf)"), _pdf(df, dataset, label, ctx["font"]()), f"{name}.pdf",
                              "application/pdf", **ctx["stretch"])
    except Exception as e:
        right.warning(_tr(ctx, "PDF could not be made: {0}", e))


# ---------------------------------------------------------------- bulk marks
def _marks_records(ctx, df, papers, semester, session):
    """(records, error messages) from an uploaded marks sheet."""
    records, errors = [], []
    for number, row in enumerate(df.to_dict("records"), start=2):
        get = lambda c: str(row.get(c, "")).strip()
        roll, name = get("Roll No."), get("Student Name")
        if not any(str(v).strip() for v in row.values()):
            continue
        bad, values = [], {}
        if not roll or not name:
            bad.append("Roll No. / Student Name")
        for c in [*papers, "SGPA", "CGPA"]:
            top = 10 if c in ("SGPA", "CGPA") else 100
            try:
                v = float(get(c)) if get(c) or c in papers else 0.0
                if not 0 <= v <= top:
                    raise ValueError
                values[c] = v
            except ValueError:
                bad.append(c)
        if bad:
            errors.append(_tr(ctx, "Row {0}: check {1}", number, ", ".join(bad)))
            continue
        marks = {c: values[c] for c in papers}
        records.append({"Semester": semester, "Session": session, "Roll No.": roll,
                        "Registration No.": get("Registration No."), "Student Name": name, **marks,
                        "Grand Total": float(sum(marks.values())), "SGPA": values["SGPA"],
                        "CGPA": values["CGPA"], "Remarks": get("Remarks")})
    return records, errors


def _bulk_marks(ctx, scheme, semester, session, papers):
    columns = ["Roll No.", "Registration No.", "Student Name", *papers, "SGPA", "CGPA", "Remarks"]
    template = io.BytesIO()
    pd.DataFrame(columns=columns).to_excel(template, index=False)
    st.download_button(_tr(ctx, "Download marks template"), template.getvalue(),
                       file_name=f"{scheme}_{semester}_marks.xlsx", key=f"erp_tpl_{scheme}_{semester}")
    st.caption(_tr(ctx, "Semester and session are taken from the boxes above. Every paper needs a mark."))
    uploaded = st.file_uploader(_tr(ctx, "Upload filled template (.xlsx)"), type=["xlsx"],
                                key=f"erp_marks_{ctx['slug']}_{scheme}_{semester}")
    if not uploaded:
        return
    try:
        df = pd.read_excel(uploaded, dtype=str).fillna("")
    except Exception as e:
        st.error(_tr(ctx, "Could not read this file: {0}", e))
        return
    df.columns = [str(c).strip() for c in df.columns]
    missing = [c for c in ["Roll No.", "Student Name", *papers] if c not in df.columns]
    if missing:
        st.error(_tr(ctx, "Missing columns: {0}", ", ".join(missing)))
        return
    records, errors = _marks_records(ctx, df, papers, semester, session)
    st.dataframe(df.head(5), **ctx["stretch"], hide_index=True)
    if errors:
        st.warning(_tr(ctx, "{0} rows have problems and will not be imported.", len(errors)))
        st.write(errors[:50])
    if records and st.button(_tr(ctx, "Import {0} results", len(records)), key=f"erp_import_{scheme}"):
        if not session:
            st.error(_tr(ctx, "Enter the Academic Session."))
            return
        added, skipped = _add(ctx, f"{scheme}_results", records, _result_identity)
        st.success(_tr(ctx, "Imported {0} results. Skipped {1} already saved.", added, skipped))


# ---------------------------------------------------------------- admin tools
def _clean_aadhaar(ctx):
    """Cut every stored Aadhaar number to its last four digits. Returns how many records changed."""
    total = 0
    with ctx["lock"]:
        for _, slug in _scope(ctx, True):
            for table in ("ug_enrollment", "pg_enrollment"):
                rows, changed = _load(ctx, table, slug), 0
                for r in rows:
                    old = str(r.get("Aadhaar Number", "") or "")
                    if old and old != _mask_aadhaar(old):
                        r["Aadhaar Number"] = _mask_aadhaar(old)
                        changed += 1
                if changed:
                    ctx["backend"].put(_key(slug, table), rows)
                    total += changed
        ctx["audit"]("erp_aadhaar_cleanup", ctx["username"], str(total))
    return total


def _storage_test(ctx):
    """Upload three dummy files, see which stores hold each, then delete them."""
    be = ctx["backend"]
    stores = {"Supabase": "primary", "Backblaze": "second", "Drive offsite-copy": "mirror",
              "Drive large-files": "vault", "Drive large-backup": "vault_copy"}
    if any(getattr(be, a, None) is None for a in stores.values()):
        st.error("Not all five storage places are connected. Install the new storage_backends.py and reboot.")
        return
    cases = [("small 200 KB", 200 * 1024, {"Supabase", "Drive offsite-copy"}),
             ("medium 3 MB", 3 * 1024 * 1024, {"Backblaze", "Drive offsite-copy"}),
             ("large 15 MB", 15 * 1024 * 1024, {"Drive large-files", "Drive large-backup"})]
    for label, size, expected in cases:
        key = f"departments/{ctx['slug']}/_storage_test/{label.split()[0]}.bin"
        data = b"A" * size
        try:
            be.put_file(key, data, "application/octet-stream")
            found = set()
            for place, attr in stores.items():
                try:
                    if getattr(be, attr).get_file(key) is not None:
                        found.add(place)
                except Exception as e:
                    st.warning(f"{label}: could not check {place}: {e}")
            opens = be.get_file(key) == data
            text = f"{label}: found in {', '.join(sorted(found)) or 'nowhere'}; download {'OK' if opens else 'FAILED'}"
            if found == expected and opens:
                st.success("PASS. " + text)
            else:
                st.error(f"FAIL. {text}. Expected {', '.join(sorted(expected))}.")
        except Exception as e:
            st.error(f"{label}: {e}")
        finally:
            be.delete_file(key)


# ---------------------------------------------------------------- student status
STATUSES = ["Active", "Promoted", "Passed Out", "Discontinued"]
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
ROUTINE_COLUMNS = ["Day", "Start", "End", "Semester", "Paper", "Teacher", "Room"]


def _change_students(ctx, table, ids, action, value=None):
    """action: status / archive / restore / delete (archived records only, admin only). Returns count."""
    with ctx["lock"]:
        rows, kept, n = _load(ctx, table), [], 0
        for r in rows:
            if r["id"] in ids:
                if action == "delete" and ctx["is_admin"] and r.get("Archived"):
                    n += 1
                    continue
                if action != "delete":
                    change = {"Status": value} if action == "status" else {"Archived": action == "archive"}
                    r = {**r, **change, "Updated At": ctx["now"](), "Updated By": ctx["username"]}
                    n += 1
            kept.append(r)
        if n:
            ctx["backend"].put(_key(ctx["slug"], table), kept)
            ctx["audit"]("erp_" + action, ctx["username"], f"{ctx['slug']}/{table}: {n}")
    return n


def _status(ctx):
    level = st.radio(_tr(ctx, "Select Programme Level"), ["UG", "PG"], horizontal=True, key="erp_st_level")
    table = f"{level.lower()}_enrollment"
    archived = st.checkbox(_tr(ctx, "Show archived students"), key="erp_st_arch")
    year = st.text_input(_tr(ctx, "Filter by Entry Year"), key="erp_st_year").strip()
    rows = [r for r in _load(ctx, table) if bool(r.get("Archived")) == archived
            and (not year or str(r.get("Entry Year", "")) == year)]
    if st.session_state.get("erp_st_msg"):
        st.success(st.session_state.pop("erp_st_msg"))
    if not rows:
        st.info(_tr(ctx, "No records found."))
        return
    everyone = st.checkbox(_tr(ctx, "Select all shown"), key="erp_st_all")
    view = pd.DataFrame([{"Select": everyone, "id": r["id"], "Student ID": r["Student ID"], "Full Name": r["Full Name"],
                          "Entry Year": r.get("Entry Year", ""), "Status": r.get("Status") or "Active"} for r in rows])
    rev = st.session_state.get("erp_st_rev", 0)
    edited = st.data_editor(view, hide_index=True, **ctx["stretch"], disabled=[c for c in view.columns if c != "Select"],
                            column_config=_headers(ctx, view), key=f"erp_st_{table}_{archived}_{year}_{everyone}_{rev}")
    ids = set(edited.loc[edited["Select"], "id"])

    def done(n):
        st.session_state["erp_st_msg"] = _tr(ctx, "{0} records updated.", n)
        st.session_state["erp_st_rev"] = rev + 1
        st.rerun()

    if not archived:
        status = st.selectbox(_tr(ctx, "New status"), STATUSES, key="erp_st_new")
        if st.button(_tr(ctx, "Apply status"), disabled=not ids):
            done(_change_students(ctx, table, ids, "status", status))
        if st.button(_tr(ctx, "Archive selected"), disabled=not ids):
            done(_change_students(ctx, table, ids, "archive"))
    else:
        if st.button(_tr(ctx, "Restore selected"), disabled=not ids):
            done(_change_students(ctx, table, ids, "restore"))
        if ctx["is_admin"]:
            sure = st.checkbox(_tr(ctx, "Yes, permanently delete the selected records"), key=f"erp_st_sure_{rev}")
            if st.button(_tr(ctx, "Delete permanently"), disabled=not (ids and sure)):
                done(_change_students(ctx, table, ids, "delete"))


# ---------------------------------------------------------------- teaching routine
def _minutes(text):
    m = re.fullmatch(r"([01]?[0-9]|2[0-3]):([0-5][0-9])", str(text or "").strip())
    return int(m[1]) * 60 + int(m[2]) if m else None


def _overlap(a, b):
    return a["Day"] == b["Day"] and _minutes(a["Start"]) < _minutes(b["End"]) and _minutes(b["Start"]) < _minutes(a["End"])


def _same(a, b, column):
    return a[column].strip().lower() == b[column].strip().lower() != ""


def _check_routine(rows, others=()):
    """(errors, warnings). others: rows of other departments, for shared rooms and teachers."""
    errors, warnings = [], []
    for i, r in enumerate(rows, 1):
        start, end = _minutes(r["Start"]), _minutes(r["End"])
        if r["Day"] not in DAYS or start is None or end is None or start >= end or not r["Paper"]:
            errors.append(f"Row {i}: check Day, Start, End (24-hour HH:MM) and Paper.")
    if errors:
        return errors, warnings
    for i, a in enumerate(rows):
        for j in range(i + 1, len(rows)):
            b = rows[j]
            if not _overlap(a, b):
                continue
            for column in ("Teacher", "Room"):
                if _same(a, b, column):
                    errors.append(f"Rows {i + 1} and {j + 1}: {column} clash.")
            if _same(a, b, "Semester"):
                warnings.append(f"Rows {i + 1} and {j + 1}: same semester at the same time.")
        for dept, b in others:
            if _overlap(a, b):
                for column in ("Teacher", "Room"):
                    if _same(a, b, column):
                        warnings.append(f"Row {i + 1}: {column} also booked by {dept}.")
    return errors, warnings


def _routine(ctx):
    rows = _load(ctx, "routine")
    view = pd.DataFrame(rows, columns=ROUTINE_COLUMNS)
    st.caption(_tr(ctx, "Add rows at the bottom. Times use the 24-hour clock, such as 10:45 or 14:00."))
    config = _headers(ctx, view)
    config["Day"] = st.column_config.SelectboxColumn(_tr(ctx, "Day"), options=DAYS)
    config["Semester"] = st.column_config.SelectboxColumn(_tr(ctx, "Semester"), options=SEMESTERS)
    edited = st.data_editor(view.astype(object).fillna(""), num_rows="dynamic", hide_index=True, column_config=config,
                            key=f"erp_routine_{ctx['slug']}", **ctx["stretch"])
    if st.button(_tr(ctx, "Save routine")):
        new = [{c: "" if pd.isna(r.get(c)) else str(r.get(c)).strip() for c in ROUTINE_COLUMNS}
               for r in edited.to_dict("records")]
        new = [r for r in new if any(r.values())]
        others = [(d, r) for d in ctx["departments"] if d != ctx["dept"]
                  for r in _load(ctx, "routine", ctx["slugify"](d))]
        errors, warnings = _check_routine(new, others)
        for w in warnings:
            st.warning(w)
        if errors:
            for e in errors:
                st.error(e)
        else:
            new.sort(key=lambda r: (DAYS.index(r["Day"]), _minutes(r["Start"])))
            with ctx["lock"]:
                ctx["backend"].put(_key(ctx["slug"], "routine"), new)
                ctx["audit"]("erp_routine", ctx["username"], f"{ctx['slug']}: {len(new)}")
            st.success(_tr(ctx, "Routine saved."))
            rows = new
    if rows:
        _downloads(ctx, pd.DataFrame(rows, columns=ROUTINE_COLUMNS), "Teaching Routine", ctx["dept"])


# ---------------------------------------------------------------- NAAC reports
def _gender_category(df):
    cols = {c: df[c].fillna("").astype(str).str.strip().replace("", "Not stated") for c in ("Category", "Gender")}
    return pd.crosstab(cols["Category"], cols["Gender"], margins=True, margins_name="Total").reset_index()


def _pass_table(df, pass_mark):
    other = {"id", "Semester", "Session", "Roll No.", "Registration No.", "Student Name", "Grand Total", "SGPA",
             "CGPA", "Remarks", "Department", "Updated At", "Updated By"}
    papers = [c for c in df.columns if c not in other]
    marks = df[papers].apply(pd.to_numeric, errors="coerce")
    passed = marks.notna().any(axis=1) & ((marks >= pass_mark) | marks.isna()).all(axis=1)
    out = (df.assign(Passed=passed).groupby(["Department", "Session", "Semester"])["Passed"]
           .agg(["size", "sum"]).reset_index().rename(columns={"size": "Appeared", "sum": "Passed"}))
    out["Pass %"] = (100 * out["Passed"] / out["Appeared"]).round(2)
    return out


def _reports(ctx):
    all_depts = ctx["is_admin"] and st.checkbox(_tr(ctx, "All departments"), key="erp_rep_all")
    label = "All departments" if all_depts else ctx["dept"]
    enrolment, results = st.tabs([_tr(ctx, "Enrolment"), _tr(ctx, "Pass percentage")])
    with enrolment:
        level = st.radio(_tr(ctx, "Select Programme Level"), ["UG", "PG"], horizontal=True, key="erp_rep_level")
        df = _frame(ctx, f"{level.lower()}_enrollment", all_depts)
        year = st.text_input(_tr(ctx, "Entry Year (blank for all)"), key="erp_rep_year").strip()
        if year and not df.empty:
            df = df[df["Entry Year"].astype(str) == year]
        if df.empty:
            st.info(_tr(ctx, "No records found."))
        else:
            table = _gender_category(df)
            st.dataframe(table, hide_index=True, **ctx["stretch"])
            _downloads(ctx, table, f"{level} Enrolment by Gender and Category {year}".strip(), label)
    with results:
        scheme = st.radio("CBCS / NEP", ["CBCS", "NEP"], horizontal=True, key="erp_rep_scheme")
        pass_mark = st.number_input(_tr(ctx, "Pass mark in each paper (out of 100)"), min_value=1.0, max_value=100.0,
                                    value=None, key="erp_rep_pass")
        df = _frame(ctx, f"{scheme.lower()}_results", all_depts)
        if df.empty:
            st.info(_tr(ctx, "No records found."))
        elif pass_mark is None:
            st.info(_tr(ctx, "Enter the pass mark from your university regulations."))
        else:
            table = _pass_table(df, pass_mark)
            st.dataframe(table, hide_index=True, **ctx["stretch"])
            _downloads(ctx, table, f"{scheme} Pass Percentage", label)


# ---------------------------------------------------------------- screens
def _dashboard(ctx):
    all_depts = ctx["is_admin"] and st.checkbox(_tr(ctx, "All departments"), key="erp_dash_all")
    cols = st.columns(4)
    for col, (label, table) in zip(cols, DATASETS.items()):
        count = sum(not r.get("Archived") for _, slug in _scope(ctx, all_depts) for r in _load(ctx, table, slug))
        col.metric(_tr(ctx, label), count)
    if not ctx["is_admin"]:
        return
    with st.expander(_tr(ctx, "Admin tools")):
        sure = st.checkbox(_tr(ctx, "I understand full Aadhaar numbers will be removed permanently"), key="erp_aad_sure")
        if st.button(_tr(ctx, "Clean stored Aadhaar numbers"), disabled=not sure):
            st.success(_tr(ctx, "{0} records cleaned.", _clean_aadhaar(ctx)))
        if st.button(_tr(ctx, "Run three-file storage test")):
            with st.spinner(_tr(ctx, "Testing storage...")):
                _storage_test(ctx)


def _enrollment(ctx):
    slug = ctx["slug"]
    level = st.radio(_tr(ctx, "Select Programme Level"), ["UG", "PG"], horizontal=True, key="erp_level")
    table = f"{level.lower()}_enrollment"
    single, bulk = st.tabs([_tr(ctx, "Single Student Entry"), _tr(ctx, "Bulk Excel Upload")])

    with single:
        with st.form(f"erp_enroll_{slug}_{level}", clear_on_submit=True):
            st.subheader(_tr(ctx, "Core Details"))
            c = st.columns(4)
            sid = c[0].text_input(_tr(ctx, "Student ID *"))
            name = c[1].text_input(_tr(ctx, "Full Name *"))
            dob = c[2].date_input(_tr(ctx, "Date of Birth"), value=None, min_value=date(1950, 1, 1), max_value=date.today())
            gender = c[3].selectbox(_tr(ctx, "Gender"), ["Female", "Male", "Other"], format_func=ctx.get("tr", str))
            c = st.columns(4)
            aadhaar = c[0].text_input(_tr(ctx, "Aadhaar Number"))
            category = c[1].selectbox(_tr(ctx, "Category"), ["General", "SC", "ST", "OBC-A", "OBC-B", "EWS"],
                                       format_func=ctx.get("tr", str))
            mobile = c[2].text_input(_tr(ctx, "Mobile Number"))
            email = c[3].text_input(_tr(ctx, "Email Address"))
            st.subheader(_tr(ctx, "Family, Academic & Programme Details"))
            c = st.columns(4)
            father = c[0].text_input(_tr(ctx, "Father's Name"))
            mother = c[1].text_input(_tr(ctx, "Mother's Name"))
            program = c[2].text_input(_tr(ctx, "Program / Course"))
            entry_year = c[3].text_input(_tr(ctx, "Entry Year"), value=str(date.today().year))
            c = st.columns(3)
            address = c[0].text_input(_tr(ctx, "Permanent Address"))
            board = c[1].text_input(_tr(ctx, "Hs School Board Name"))
            percent = c[2].text_input(_tr(ctx, "Hs Overall Percentage"))
            if st.form_submit_button(_tr(ctx, "Save {0} Student", level), **ctx["stretch"]):
                if not sid.strip() or not name.strip():
                    st.error(_tr(ctx, "Student ID and Full Name are required."))
                elif errors := _problems(ctx, {"Aadhaar Number": aadhaar, "Mobile Number": mobile, "Email Address": email,
                                              "Hs Overall Percentage": percent, "Entry Year": entry_year}):
                    st.error(" ".join(errors) + " " + _tr(ctx, "Not saved. Please enter the form again."))
                else:
                    values = [sid.strip(), name.strip(), level, str(dob or ""), gender, _mask_aadhaar(aadhaar), category,
                              mobile, email, father, mother, program, entry_year, address, board, percent]
                    added, _ = _add(ctx, table, [dict(zip(ENROLLMENT_COLUMNS, values))], _student_identity)
                    if added:
                        st.success(_tr(ctx, "Student saved."))
                    else:
                        st.error(_tr(ctx, "This Student ID already exists."))

    with bulk:
        uploaded = st.file_uploader(_tr(ctx, "Upload Enrollment Excel (.xlsx)"), type=["xlsx"], key=f"erp_up_{slug}_{level}")
        if not uploaded:
            return
        try:
            xls = pd.ExcelFile(uploaded)
            sheet = st.selectbox(_tr(ctx, "Select Sheet"), xls.sheet_names)
            header = st.number_input(_tr(ctx, "Header row number (1 = first row)"), min_value=1, value=1, step=1)
            df = pd.read_excel(xls, sheet_name=sheet, header=header - 1, dtype=str).fillna("")
        except Exception as e:
            st.error(_tr(ctx, "Could not read this file: {0}", e))
            return
        df.columns = [str(col).strip() for col in df.columns]
        st.write(_tr(ctx, "Loaded **{0}** rows and **{1}** columns.", len(df), len(df.columns)))
        st.dataframe(df.head(5), **ctx["stretch"])
        cols = list(df.columns)
        if not cols:
            return
        left, right = st.columns(2)
        sid_col = left.selectbox(_tr(ctx, "Map column for Student ID *"), cols,
                                 index=cols.index("Student ID") if "Student ID" in cols else 0)
        name_col = right.selectbox(_tr(ctx, "Map column for Full Name *"), cols,
                                   index=cols.index("Full Name") if "Full Name" in cols else min(1, len(cols) - 1))
        if st.button(_tr(ctx, "Import Rows into Database")):
            records, invalid = [], []
            for number, row in df.iterrows():
                sid, name = row[sid_col].strip(), row[name_col].strip()
                if sid and name:
                    rec = {col: str(row.get(col, "")).strip() for col in ENROLLMENT_COLUMNS}
                    rec.update({"Student ID": sid, "Full Name": name, "UG/PG": level})
                    errors = _problems(ctx, rec)
                    if errors:
                        invalid.append(f"{sid}: {' '.join(errors)}")
                        continue
                    rec["Aadhaar Number"] = _mask_aadhaar(rec["Aadhaar Number"])
                    records.append(rec)
            added, skipped = _add(ctx, table, records, _student_identity)
            st.success(_tr(ctx, "Imported {0} records. Skipped {1} duplicates and {2} rows without an ID or name.",
                           added, skipped, len(df) - len(records) - len(invalid)))
            if invalid:
                st.warning(_tr(ctx, "{0} rows had invalid details and were not imported.", len(invalid)))
                st.write(invalid[:50])


def _results(ctx, scheme):
    slug = ctx["slug"]
    c1, c2 = st.columns(2)
    semester = c1.selectbox(_tr(ctx, "Semester"), SEMESTERS, key=f"erp_{scheme}_sem")
    session = c2.text_input(_tr(ctx, "Academic Session"), value="2025-2026", key=f"erp_{scheme}_session")
    papers = _papers(ctx, scheme)

    with st.expander(_tr(ctx, "Paper names")):
        text = st.text_area(_tr(ctx, "One paper per line"), "\n".join(papers[semester]),
                            key=f"erp_names_{slug}_{scheme}_{semester}")
        if st.button(_tr(ctx, "Save paper names"), key=f"erp_names_save_{scheme}"):
            names = list(dict.fromkeys(n.strip() for n in text.splitlines() if n.strip()))
            if not names:
                st.error(_tr(ctx, "Enter at least one paper."))
            else:
                with ctx["lock"]:
                    saved = ctx["backend"].get(_key(slug, f"{scheme}_papers"), {}) or {}
                    saved[semester] = names
                    ctx["backend"].put(_key(slug, f"{scheme}_papers"), saved)
                st.rerun()

    with st.expander(_tr(ctx, "Bulk marks upload (Excel)")):
        _bulk_marks(ctx, scheme, semester, session.strip(), papers[semester])

    enrolled = {f"{r['Student ID']} | {r['Full Name']}": r
                for table in ("ug_enrollment", "pg_enrollment") for r in _load(ctx, table) if not r.get("Archived")}
    picked = st.selectbox(_tr(ctx, "Select Enrolled Student (optional auto-fill)"),
                          ["-- Manual Entry --", *enrolled], key=f"erp_{scheme}_{slug}_pick",
                          format_func=ctx.get("tr", str))
    student = enrolled.get(picked, {})

    # Not a st.form: the grand total has to follow the marks as they are typed.
    # A new "version" after each save gives empty boxes for the next student.
    version = st.session_state.get("erp_version", 0)
    base = f"erp_{scheme}_{slug}_{semester}_{version}"
    c = st.columns(3)
    roll = c[0].text_input(_tr(ctx, "Roll No. *"), value=str(student.get("Student ID", "")), key=f"{base}_roll_{picked}")
    reg = c[1].text_input(_tr(ctx, "Registration No."), key=f"{base}_reg_{picked}")
    name = c[2].text_input(_tr(ctx, "Student Name *"), value=str(student.get("Full Name", "")), key=f"{base}_name_{picked}")

    st.subheader(_tr(ctx, "Paper Marks — {0}", semester))
    marks, cols = {}, st.columns(4)
    for i, paper in enumerate(papers[semester]):
        marks[paper] = cols[i % 4].number_input(_tr(ctx, "{0} (Total)", paper), min_value=0.0, max_value=100.0,
                                                step=1.0, key=f"{base}_mark_{paper}")
    total = float(sum(marks.values()))
    c = st.columns(4)
    grand = c[0].number_input(_tr(ctx, "Grand Total"), min_value=0.0, value=total, key=f"{base}_total_{total}")
    sgpa = c[1].number_input(_tr(ctx, "SGPA"), min_value=0.0, max_value=10.0, step=0.01, key=f"{base}_sgpa")
    cgpa = c[2].number_input(_tr(ctx, "CGPA (final semester)"), min_value=0.0, max_value=10.0, step=0.01,
                             key=f"{base}_cgpa") if semester in ("SEM-4", "SEM-6", "SEM-8") else 0.0
    remarks = c[3].text_input(_tr(ctx, "Remarks"), key=f"{base}_remarks")

    if st.session_state.pop("erp_saved", False):
        st.success(_tr(ctx, "Result record saved."))
    if st.button(_tr(ctx, "Save Result Record"), **ctx["stretch"], key=f"erp_{scheme}_save"):
        if not roll.strip() or not name.strip() or not session.strip():
            st.error(_tr(ctx, "Roll No., Student Name and Academic Session are required."))
            return
        rec = {"Semester": semester, "Session": session.strip(), "Roll No.": roll.strip(),
               "Registration No.": reg.strip(), "Student Name": name.strip(), **marks,
               "Grand Total": grand, "SGPA": sgpa, "CGPA": cgpa, "Remarks": remarks}
        added, _ = _add(ctx, f"{scheme}_results", [rec], _result_identity)
        if added:
            st.session_state["erp_version"] = version + 1
            st.session_state["erp_saved"] = True
            st.rerun()
        else:
            st.error(_tr(ctx, "A result for this roll number, semester and session already exists."))


def _save_edits(ctx, table, edited):
    """Write edited enrolment rows back to their own department. Returns an error message or None."""
    changed = {}
    for row in edited.fillna("").to_dict("records"):
        changed.setdefault(row["Department"], {})[int(row["id"])] = row
    with ctx["lock"]:
        writes = []
        for dept, by_id in changed.items():
            if not ctx["is_admin"] and dept != ctx["dept"]:
                return _tr(ctx, "You can edit only your own department.")
            slug = ctx["slugify"](dept)
            rows = _load(ctx, table, slug)
            for i, old in enumerate(rows):
                new = by_id.get(old["id"])
                shown = {**old, "Aadhaar Number": _mask_aadhaar(old.get("Aadhaar Number"))}
                if new and any(str(new[c]) != str(shown.get(c, "")) for c in ENROLLMENT_COLUMNS):
                    errors = _problems(ctx, {c: new[c] for c in ENROLLMENT_COLUMNS if str(new[c]) != str(shown.get(c, ""))})
                    if errors:
                        return f"{new['Student ID']}: {' '.join(errors)}"
                    new = {**new, "Aadhaar Number": _mask_aadhaar(new["Aadhaar Number"])}
                    rows[i] = {**old, **{c: str(new[c]).strip() for c in ENROLLMENT_COLUMNS},
                               "Updated At": ctx["now"](), "Updated By": ctx["username"]}
            ids = [_student_identity(r) for r in rows]
            if "" in ids or len(ids) != len(set(ids)) or any(not r["Full Name"] for r in rows):
                return _tr(ctx, "Not saved: every student needs a name and a unique Student ID.")
            writes.append((slug, rows))
        for slug, rows in writes:
            ctx["backend"].put(_key(slug, table), rows)
            ctx["audit"]("erp_edit", ctx["username"], f"{slug}/{table}")
    return None


def _save_results(ctx, table, shown, edited):
    """Apply corrections and deletions to result records. Returns an error message or None."""
    before = {(r["Department"], int(r["id"])): r for r in shown.to_dict("records")}
    after = {(r["Department"], int(r["id"])): r for r in edited.to_dict("records")}
    fixed = {"id", "Semester", "Session", "Department", "Updated At", "Updated By", "Delete"}
    blank = lambda v: v is None or (not isinstance(v, str) and pd.isna(v)) or str(v).strip() == ""
    with ctx["lock"]:
        writes = []
        for dept in sorted({d for d, _ in after}):
            if not ctx["is_admin"] and dept != ctx["dept"]:
                return _tr(ctx, "You can edit only your own department.")
            slug = ctx["slugify"](dept)
            rows, kept, changed = _load(ctx, table, slug), [], 0
            for old in rows:
                key = (dept, int(old["id"]))
                new = after.get(key)
                if new is None:
                    kept.append(old)
                    continue
                if new.get("Delete"):
                    changed += 1
                    continue
                diff = {}
                for c, v in new.items():
                    if c in fixed or c not in old:
                        continue
                    was = before[key].get(c)
                    if (blank(v) and blank(was)) or v == was:
                        continue
                    if isinstance(old[c], str):
                        diff[c] = "" if blank(v) else str(v).strip()
                    else:
                        if blank(v):
                            return _tr(ctx, "Not saved: a mark or grade point is empty.")
                        top = 10 if c in ("SGPA", "CGPA") else None if c == "Grand Total" else 100
                        if v < 0 or (top and v > top):
                            return _tr(ctx, "Not saved: {0} is out of range.", c)
                        diff[c] = float(v)
                if not diff:
                    kept.append(old)
                    continue
                rec = {**old, **diff, "Updated At": ctx["now"](), "Updated By": ctx["username"]}
                marks = [c for c in old if c not in fixed and c not in
                         ("Roll No.", "Registration No.", "Student Name", "Grand Total", "SGPA", "CGPA", "Remarks")]
                if "Grand Total" not in diff and any(c in diff for c in marks):
                    rec["Grand Total"] = float(sum(rec[c] for c in marks))
                if not rec["Roll No."] or not rec["Student Name"]:
                    return _tr(ctx, "Not saved: Roll No. and Student Name are required.")
                kept.append(rec)
                changed += 1
            ids = [_result_identity(r) for r in kept]
            if len(ids) != len(set(ids)):
                return _tr(ctx, "A result for this roll number, semester and session already exists.")
            if changed:
                writes.append((slug, kept, changed))
        for slug, kept, changed in writes:
            ctx["backend"].put(_key(slug, table), kept)
            ctx["audit"]("erp_edit", ctx["username"], f"{slug}/{table}: {changed}")
    return None


def _view(ctx):
    dataset = st.selectbox(_tr(ctx, "Select Dataset"), list(DATASETS), key="erp_dataset",
                           format_func=ctx.get("tr", str))
    table = DATASETS[dataset]
    all_depts = ctx["is_admin"] and st.checkbox(_tr(ctx, "All departments"), key="erp_view_all")
    label = "All departments" if all_depts else ctx["dept"]
    if st.session_state.pop("erp_changed", False):
        st.success(_tr(ctx, "Changes saved."))
    df = _frame(ctx, table, all_depts)
    if df.empty:
        st.warning(_tr(ctx, "No records found."))
        return

    if table.endswith("enrollment"):
        search = st.text_input(_tr(ctx, "Search by Student ID or Name"), key="erp_search")
        if search:
            mask = (df["Student ID"].astype(str).str.contains(search, case=False, regex=False)
                    | df["Full Name"].astype(str).str.contains(search, case=False, regex=False))
            df = df[mask]
        edited = st.data_editor(df, num_rows="fixed", **ctx["stretch"], hide_index=True,
                                disabled=["id", "UG/PG", "Department", "Updated At", "Updated By", "Status", "Archived"],
                                column_config=_headers(ctx, df),
                                key=f"erp_edit_{table}_{label}_{search}")
        if st.button(_tr(ctx, "Save Edits to Database")):
            error = _save_edits(ctx, table, edited)
            if error:
                st.error(error)
                return
            st.success(_tr(ctx, "Changes saved."))
        df = edited
    else:
        c1, c2 = st.columns(2)
        semester = c1.selectbox(_tr(ctx, "Filter Semester"), ["All", *SEMESTERS], key="erp_filter_sem",
                                format_func=ctx.get("tr", str))
        session = c2.text_input(_tr(ctx, "Filter Session (e.g., 2025-2026)"), key="erp_filter_session").strip()
        if semester != "All":
            df = df[df["Semester"] == semester]
        if session:
            df = df[df["Session"] == session]
        df = df.dropna(axis=1, how="all")       # papers of other semesters
        if df.empty:
            st.warning(_tr(ctx, "No result records found for the selected filters."))
            return
        table_view = df.assign(Delete=False)
        edited = st.data_editor(table_view, num_rows="fixed", **ctx["stretch"], hide_index=True,
                                disabled=["id", "Semester", "Session", "Department", "Updated At", "Updated By"],
                                column_config=_headers(ctx, table_view),
                                key=f"erp_redit_{table}_{label}_{semester}_{session}_{st.session_state.get('erp_rev', 0)}")
        doomed = int(edited["Delete"].sum())
        sure = not doomed or st.checkbox(_tr(ctx, "Yes, permanently delete {0} record(s)", doomed))
        if st.button(_tr(ctx, "Save Corrections")):
            error = _save_results(ctx, table, df, edited) if sure else _tr(ctx, "Tick the box to confirm deletion.")
            if error:
                st.error(error)
                return
            st.session_state["erp_changed"] = True
            st.session_state["erp_rev"] = st.session_state.get("erp_rev", 0) + 1
            st.rerun()
    if not df.empty:
        _downloads(ctx, df, dataset, label)


def render(ctx):
    """Entry point. ctx keys: username, is_admin, dept, slug, departments, slugify, backend, lock,
    now (returns a time string), audit, tr (translates screen text), stretch (full-width arguments), font (returns a ReportLab font name)."""
    screens = {
        "Dashboard": _dashboard,
        "UG / PG Enrollment Entry": _enrollment,
        "ERP Results Entry (CBCS)": lambda c: _results(c, "cbcs"),
        "ERP Results Entry (NEP)": lambda c: _results(c, "nep"),
        "View, Edit & Export Data": _view,
        "Student Status": _status,
        "Teaching Routine": _routine,
        "NAAC Reports": _reports,
    }
    choice = st.radio(_tr(ctx, "ERP section"), list(screens), horizontal=True, key="erp_section",
                      format_func=ctx.get("tr", str))
    st.divider()
    screens[choice](ctx)
