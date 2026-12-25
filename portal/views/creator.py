"""Departmental portal - creator."""
import pandas as pd
import re
import streamlit as st
from portal.config import DEFAULT_MARKS, QUESTION_TYPES
from portal.i18n import lang, tr, trf
from portal.grading import co_tags
from portal.ui import STRETCH, banner, show_df
from portal.views.bengali import _bengali_helper_panel

ss = st.session_state


# ======================================================================
# VIEWS/CREATOR — Teacher question creator: numbering, identifiers, weightage, manager and OCR importer.
# ======================================================================
def _flash():
    if "form_success" in ss:
        st.success(tr(ss.pop("form_success")))


def _math_input_help():
    st.caption(
        "Mathematical notation is supported using LaTeX. Examples: "
        r"`$x^2$`, `$\frac{a}{b}$`, `$\sqrt{x}$`, `$\int_0^1 f(x)\,dx$`, "
        r"`$\alpha+\beta$`. Use `$$ ... $$` for a centred display equation. "
        "The same notation is rendered for students and in question previews."
    )


def _math_preview(label, value, key):
    if value and value.strip():
        with st.expander(label, expanded=False):
            _render_question_markdown(value)


def _add_section(store):
    st.markdown(tr("#### ➕ Add New Question"))
    ver = ss.setdefault("new_q_ver", 0)
    k = lambda name: f"{name}_{ver}"

    qtype = st.selectbox(tr("Question Type"), list(QUESTION_TYPES), key=k("ntype") + "_" + lang(),
                         format_func=lambda c: tr(QUESTION_TYPES[c]))

    c1, c2, c3 = st.columns([1, 2, 1])
    number = c1.text_input(tr("Question No."), value=store.free_number(), key=k("nnum"),
                           help=tr("Printed on the paper and report card, e.g. 1, 2a, Q3"))
    identifier = c2.text_input(tr("Identifier / Topic tag (optional)"), placeholder=tr("e.g. Unit 2 – Kinematics · CO3"), key=k("nid"))
    marks = c3.number_input(tr("Max Marks"), min_value=0.5, max_value=100.0, step=0.5,
                            value=DEFAULT_MARKS[qtype], key=k(f"nmarks_{qtype}"), format="%.1f")

    co = st.text_input(tr("Course Outcome(s) (optional)"), placeholder=tr("e.g. CO1, CO2"), key=k("nco"),
                       help=tr("Used for CO-attainment reports and NAAC evidence. Separate several outcomes with commas."))
    _math_input_help()
    prompt = st.text_area(tr("Question Prompt"), placeholder=tr("Enter question text…"), key=k("nprompt"),
                          height=160, help="Enter ordinary text and LaTeX math in the same field.")
    math_expr = st.text_area(
        "Mathematical expression / equation (LaTeX)",
        placeholder=r"Examples: \frac{a}{b}    x^2+y^2=z^2    \int_0^1 f(x)\,dx",
        key=k("nmath"), height=90,
        help="Enter LaTeX here; it will be added as a display equation below the question text."
    )
    combined_prompt = prompt.strip()
    if math_expr.strip():
        expr = math_expr.strip()
        if not (expr.startswith("$$") or expr.startswith(r"\[") or expr.startswith(r"\(") or expr.startswith("$")):
            expr = "$$\n" + expr + "\n$$"
        combined_prompt = (combined_prompt + "\n\n" + expr).strip()
    _math_preview("Preview question / mathematical notation", combined_prompt, k("nprompt"))
    options, answer = [], ""
    if qtype == "mcq":
        a, b = st.columns(2)
        raw = [a.text_input(tr("Option A"), key=k("oa")), b.text_input(tr("Option B"), key=k("ob")),
               a.text_input(tr("Option C"), key=k("oc")), b.text_input(tr("Option D"), key=k("od"))]
        options = [o.strip() for o in raw if o.strip()]
        for i, option in enumerate(options):
            _math_preview(f"Option {i + 1} preview", option, f"{k('optpreview')}_{i}")
        if options:
            answer = st.selectbox(tr("Correct Option"), options, key=k("ocorrect"))
        else:
            st.info(tr("💡 Type at least 2 options above to activate the correct-option selector."))
    elif qtype == "code":
        answer = st.text_area(tr("Reference solution / marking rubric"), key=k("nans"),
                              placeholder=tr("Expected logic, test cases, rubric…"))
    else:
        answer = st.text_area(tr("Model answer / evaluation guidelines"), key=k("nans"), height=120)

    if st.button(tr("💾 Save Question to Bank"), type="primary", **STRETCH):
        if not combined_prompt:
            st.error(tr("Question prompt cannot be empty."))
        elif not number.strip():
            st.error(tr("Please give the question a number / identifier."))
        elif store.number_exists(number):
            st.error(trf("Question number **{0}** is already used in this department.", number.strip()))
        elif qtype == "mcq" and len(options) < 2:
            st.error(tr("MCQs require at least 2 options."))
        else:
            store.add_question({
                "number": number.strip(), "identifier": identifier.strip(), "type": qtype,
                "question": combined_prompt, "options": options if qtype == "mcq" else [],
                "answer": answer.strip(), "max_marks": float(marks), "co": co.strip(),
            })
            ss["form_success"] = f"Saved Question {number.strip()} ({marks:g} marks)."
            ss["new_q_ver"] = ver + 1
            st.rerun()


def _bank_overview(store):
    qs = store.questions()
    st.markdown(tr("#### 📚 Question Bank"))
    if not qs:
        st.info(tr("No questions yet — add the first one above."))
        return qs
    c1, c2, c3 = st.columns(3)
    c1.metric(tr("Questions"), len(qs))
    c2.metric(tr("Total Marks"), f"{sum(q['max_marks'] for q in qs):.1f}")
    c3.metric(tr("MCQs"), sum(q["type"] == "mcq" for q in qs))
    df = pd.DataFrame([{
        "No.": q["number"], "Identifier": q["identifier"], "CO": ", ".join(co_tags(q)), "Type": q["type"].upper(),
        "Marks": q["max_marks"], "Question": q["question"][:90] + ("…" if len(q["question"]) > 90 else ""),
    } for q in qs])
    show_df(df)
    return qs


def _edit_section(store, qs):
    if not qs:
        return
    st.markdown(tr("#### ✏️ Modify or Remove a Question"))
    st.caption(tr("Edits never change submissions already made — each submission keeps its own copy of the paper."))
    labels = {f"Q{q['number']} · {q['question'][:50]}…": q["id"] for q in qs}
    sel = st.selectbox(tr("Select question"), list(labels), key="edit_sel")
    q = next(x for x in qs if x["id"] == labels[sel])
    with st.form(f"edit_form_{q['id']}"):
        c1, c2, c3 = st.columns([1, 2, 1])
        number = c1.text_input(tr("Question No."), value=q["number"])
        identifier = c2.text_input(tr("Identifier / Topic"), value=q["identifier"])
        marks = c3.number_input(tr("Max Marks"), min_value=0.5, max_value=100.0, step=0.5, value=float(q["max_marks"]), format="%.1f")
        co = st.text_input(tr("Course Outcome(s) (optional)"), value=q.get("co", ""))
        st.caption("LaTeX mathematics is supported: use `$x^2$`, `\\frac{a}{b}`, `\\sqrt{x}`, `\\int`, `\\alpha`, or `$$ ... $$` for display equations.")
        prompt = st.text_area(tr("Prompt"), value=q["question"], height=160)
        opts_text = None
        if q["type"] == "mcq":
            opts_text = st.text_area(tr("Options (one per line)"), value="\n".join(q["options"]))
        answer = st.text_area(tr("Correct option / model answer / rubric"), value=q["answer"])
        col_a, col_b = st.columns(2)
        upd = col_a.form_submit_button(tr("🔄 Update"), **STRETCH)
        confirm_del = col_b.checkbox(tr("Confirm deletion"))
        dele = col_b.form_submit_button(tr("🗑️ Delete"), **STRETCH)

    if upd:
        options = [o.strip() for o in opts_text.splitlines() if o.strip()] if opts_text is not None else q["options"]
        if not prompt.strip() or not number.strip():
            st.error(tr("Number and prompt are required."))
        elif store.number_exists(number, exclude_id=q["id"]):
            st.error(tr("That question number is already used."))
        elif q["type"] == "mcq" and (len(options) < 2 or answer.strip() not in options):
            st.error(tr("MCQ needs ≥2 options and the answer must exactly match one of them."))
        else:
            data = [dict(x) for x in store.raw_questions()]
            for x in data:
                if x["id"] == q["id"]:
                    x.update(number=number.strip(), identifier=identifier.strip(), max_marks=float(marks), co=co.strip(),
                             question=prompt.strip(), answer=answer.strip(), options=options)
            store.save_questions(data)
            ss["form_success"] = f"Updated Question {number.strip()}."
            st.rerun()
    if dele:
        if confirm_del:
            store.save_questions([x for x in store.raw_questions() if x["id"] != q["id"]])
            ss["form_success"] = f"Deleted Question {q['number']}."
            st.rerun()
        else:
            st.warning(tr("Tick **Confirm deletion** first."))


def _normalise_ocr_math(text):
    """Conservative OCR clean-up: retain text while repairing common OCR math glyphs."""
    replacements = {
        "\u2212": "-", "\u2013": "-", "\u2014": "-", "\u00d7": r"\times ",
        "\u00f7": r"\div ", "\u2264": r"\leq ", "\u2265": r"\geq ",
        "\u2260": r"\ne ", "\u03c0": r"\pi ", "\u03b1": r"\alpha ",
        "\u03b2": r"\beta ", "\u03b8": r"\theta ", "\u221e": r"\infty ",
        "\u221a": r"\sqrt", "\u222b": r"\int ", "\u2202": r"\partial ",
        "\u210f": r"\hbar ", "\u0127": r"\hbar ", "ℏ": r"\hbar ",
        "\u00b2": "^2", "\u00b3": "^3",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = re.sub(r"\b([A-Za-z])\s*([²³23])\b", lambda m: m.group(1) + "^" + ("2" if m.group(2) in "²2" else "3"), text)
    return text


def _pil_to_png_bytes(image):
    from io import BytesIO
    buf = BytesIO()
    image.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _ocr_image(image, pytesseract):
    """Upscale and enhance a scanned page before OCR. Returns plain text only."""
    from PIL import ImageOps, ImageEnhance, ImageFilter
    work = ImageOps.exif_transpose(image).convert("L")
    work = ImageOps.autocontrast(work)
    if work.width < 2400:
        scale = min(3.0, 2400 / max(1, work.width))
        work = work.resize((int(work.width * scale), int(work.height * scale)))
    work = ImageEnhance.Contrast(work).enhance(1.7)
    work = ImageEnhance.Sharpness(work).enhance(1.4)
    work = work.filter(ImageFilter.SHARPEN)
    try:
        return pytesseract.image_to_string(work, config="--oem 3 --psm 4 -l eng")
    except Exception:
        return pytesseract.image_to_string(work, config="--oem 3 --psm 6")


def _extract_question_paper(data, filename):
    import pytesseract
    from PIL import Image
    from io import BytesIO

    texts, images = [], []

    def add_page(img, ocr_text=None):
        images.append(_pil_to_png_bytes(img))
        texts.append(ocr_text if ocr_text is not None else _ocr_image(img, pytesseract))

    if filename.lower().endswith(".pdf"):
        try:
            import fitz
            pdf = fitz.open(stream=data, filetype="pdf")
            for page in pdf:
                pix = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), alpha=False)
                image = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                native = (page.get_text("text") or "").strip()
                if len(re.sub(r"\s", "", native)) >= 80:
                    images.append(_pil_to_png_bytes(image))
                    texts.append(native)
                else:
                    add_page(image)
            return "\n\n".join(texts), images
        except ImportError:
            pass
        try:
            from pdf2image import convert_from_bytes
            for img in convert_from_bytes(data, dpi=300):
                add_page(img)
            return "\n\n".join(texts), images
        except Exception as exc:
            raise RuntimeError(
                "PDF rendering requires PyMuPDF (recommended: add `pymupdf` to requirements.txt) "
                "or pdf2image with Poppler installed."
            ) from exc
    else:
        image = Image.open(BytesIO(data))
        image = image.convert("RGB")
        add_page(image)
        return "\n\n".join(texts), images


def _render_question_markdown(body):
    if not body or not str(body).strip():
        return
    st.markdown(body)


def _split_ocr_questions(text):
    text = _normalise_ocr_math(text.replace("\r", "\n"))
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    items, parent, active_no, active_lines = [], None, None, []

    def flush():
        nonlocal active_no, active_lines
        body = "\n".join(active_lines).strip()
        body = re.sub(r"\s+(?:\d+\s*\+\s*\d+)\s*$", "", body).strip()
        if active_no is not None and body:
            items.append((active_no, body))
        active_no, active_lines = None, []

    for line in lines:
        main = re.match(r"^(\d{1,3}|II|IH|Il|Hl|HI|H1|I{1,3})\s*[.)]\s*(.*)$", line, re.I)
        if main:
            flush()
            raw_parent = main.group(1).upper()
            parent = {"I": "1", "II": "2", "III": "3", "IH": "11", "IL": "11", "HL": "11", "HI": "11", "H1": "11"}.get(raw_parent, raw_parent)
            rest = main.group(2).strip()
            inline_sub = re.match(r"^\(?([a-h])\)\s*(.*)$", rest, re.I)
            if inline_sub:
                active_no = f"{parent}({inline_sub.group(1).lower()})"
                if inline_sub.group(2):
                    active_lines.append(inline_sub.group(2))
            else:
                active_no = parent
                if rest:
                    active_lines.append(rest)
            continue

        sub = re.match(r"^\(?([a-h])\)\s*(.*)$", line, re.I)
        if sub and parent is not None:
            flush()
            active_no = f"{parent}({sub.group(1).lower()})"
            if sub.group(2):
                active_lines.append(sub.group(2))
            continue

        if active_no is not None:
            active_lines.append(line)
    flush()
    return [(n, q.strip()) for n, q in items if q.strip()]


def _import_section(store):
    st.markdown(tr("#### 📄 Smart PDF / Scanned Image Importer"))
    st.caption(
        "Upload a text-based or scanned PDF, JPG or JPEG. Scanned pages are rendered at high resolution "
        "and OCR-processed. Mathematical OCR is not perfectly reliable, so the original page image is "
        "always shown for faithful preview — correct the text/LaTeX before importing."
    )
    up = st.file_uploader(tr("Upload Question Paper"), type=["pdf", "png", "jpg", "jpeg"], key="import_file")
    c1, c2 = st.columns(2)
    default_marks = c1.number_input(tr("Marks per imported question"), 0.5, 100.0, 5.0, 0.5)
    itype = c2.selectbox(tr("Import as type"), ["long", "short", "code"], format_func=lambda c: tr(QUESTION_TYPES[c]))
    if up is None and not ss.get("import_extracted_text") and not ss.get("import_extracted_pages"):
        return

    if up is not None and st.button(tr("🚀 Process & Import Questions"), **STRETCH):
        try:
            with st.spinner(tr("Reading the paper…")):
                extracted, page_images = _extract_question_paper(up.getvalue(), up.name)
            if not (extracted or "").strip() and not page_images:
                st.error(tr("OCR could not extract readable text."))
                return
            ss.pop("import_review_text", None)
            ss.pop("import_preview_items", None)
            ss["import_extracted_text"] = extracted or ""
            ss["import_extracted_pages"] = page_images
            ss["import_extracted_name"] = up.name
            ss["import_extracted_type"] = itype
            ss["import_extracted_marks"] = float(default_marks)
            st.rerun()
        except ImportError as e:
            st.error(trf("Importer needs extra packages: {0}. See requirements.txt.", e))
            return
        except Exception as e:
            st.error(trf("Import error: {0}", e))
            return

    extracted = ss.get("import_extracted_text")
    page_images = ss.get("import_extracted_pages") or []
    if not extracted and not page_images:
        return

    st.markdown("**Review and correct the extracted text before creating questions.**")
    st.info(
        "Mathematical formulae in scans are often imperfect after OCR. "
        "**Use the original page image below as the authoritative view.** "
        "Edit the text and write important equations in LaTeX "
        r"(e.g. `$\psi(x)$`, `$$-\cot z=\sqrt{(z_0/z)^2-1}$$`)."
    )
    st.caption(
        r"LaTeX examples: `$\sin^2 x$`, `$\frac{x^3}{3!}$`, "
        r"`$\frac{ds}{dt}=e^{-t}$`, `$\begin{bmatrix}1&2\\3&4\end{bmatrix}$`, "
        r"`$$V(x)=\begin{cases}-V_0 & |x|\le a\\ 0 & |x|>a\end{cases}$$`."
    )

    if page_images:
        st.markdown("##### Original uploaded page(s) — authoritative preview")
        tabs = st.tabs([f"Page {i + 1}" for i in range(len(page_images))])
        for i, (tab, png) in enumerate(zip(tabs, page_images)):
            with tab:
                st.image(png, use_container_width=True, caption=f"Original page {i + 1}")

    reviewed = st.text_area(
        "Extracted question paper text (editable)",
        value=extracted or "",
        height=360,
        key="import_review_text",
    )
    if st.button("Preview questions detected", key="preview_import_questions"):
        ss["import_preview_items"] = _split_ocr_questions(reviewed)

    parsed = ss.get("import_preview_items", [])
    if parsed:
        st.write(f"Detected **{len(parsed)}** question/subquestion(s).")
        for qno, body in parsed:
            with st.expander(f"Question {qno}", expanded=True):
                if page_images:
                    c_img, c_txt = st.columns([1.1, 1])
                    with c_img:
                        st.caption("Original scan")
                        st.image(page_images[0], use_container_width=True)
                    with c_txt:
                        st.caption("Text / LaTeX preview (edit above if needed)")
                        _render_question_markdown(body)
                else:
                    _render_question_markdown(body)

    if st.button("Import reviewed questions into Question Bank", type="primary", key="confirm_import_questions"):
        parsed = _split_ocr_questions(reviewed)
        if not parsed:
            st.warning(
                "No numbered questions were detected. "
                "Add question numbers (e.g. 8. or 8(a)) and preview again."
            )
            return
        added, skipped = 0, []
        for qno, body in parsed:
            number = qno
            if store.number_exists(number):
                skipped.append(number)
                continue
            store.add_question({
                "number": number,
                "identifier": "Imported — review mathematical notation",
                "type": ss.get("import_extracted_type", itype),
                "question": body,
                "options": [],
                "answer": (
                    "Faculty review required. "
                    "Verify mathematical symbols and notation against the original paper."
                ),
                "max_marks": float(ss.get("import_extracted_marks", default_marks)),
            })
            added += 1
        ss.pop("import_extracted_text", None)
        ss.pop("import_extracted_pages", None)
        ss.pop("import_preview_items", None)
        ss.pop("import_review_text", None)
        ss["form_success"] = (
            f"Imported {added} question(s). Check every formula against the original scan before publishing."
            + (f" Skipped duplicate numbers: {', '.join(skipped)}." if skipped else "")
        )
        st.rerun()


def render_creator(store):
    banner(tr("✍️ Question Creator Studio"), trf("{0} — numbering, weightage, editing and import", store.dept))
    _flash()
    _bengali_helper_panel()
    _add_section(store)
    st.markdown("---")
    qs = _bank_overview(store)
    st.markdown("---")
    _edit_section(store, qs)
    st.markdown("---")
    _import_section(store)
