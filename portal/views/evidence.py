"""Departmental portal - evidence."""
import io
import pandas as pd
import re
import requests
import streamlit as st
import zipfile
from pathlib import Path
from portal.config import GEMINI_FALLBACK_MODELS, MATERIAL_EXTS, OPENROUTER_FREE_VISION_MODELS
from portal.i18n import tr, trf
from portal.storage_backends import StorageError, _secret, backend
from portal.backups_reviews import _clean_text
from portal.auth import audit, can_manage, is_admin
from portal.ui import STRETCH, banner, show_df
from portal.utils import _fmt_size
from portal.views.materials import _has_ai_key, _office_text
from portal.views.creator import _extract_question_paper
from portal.academic_years import _academic_years

ss = st.session_state


# ======================================================================
# VIEWS/EVIDENCE — Evidence Locker: one tagged document store per department (IQAC / AQAR / SSR support).
# ======================================================================
EVIDENCE_TAGS_KEY = "settings/evidence_tags"
EVIDENCE_TAGS_DEFAULT = [         # follow the draft NAAC attributes; the administrator can edit the list
    "Curriculum Design", "Faculty Resources", "Infrastructure", "Financial Resources & Management", "Learning & Teaching",
    "Extended Curricular Engagement", "Governance & Administration", "Student Outcomes", "Research & Innovation Outcomes",
    "Sustainability & Green Initiatives", "Uniqueness / Best Practice", "General / Other",
]
EVIDENCE_TYPES = ["Minutes / resolution", "Circular / notice", "Event / activity report", "Certificate / award", "Photographs",
                  "Data sheet / statistics", "Policy / MoU", "Feedback / survey analysis", "Publication / research", "Other"]
EVIDENCE_EXTS = MATERIAL_EXTS + ["csv"]
EVIDENCE_MAX_MB = 25
EVIDENCE_MAX_FILES = 10
EVIDENCE_EXPORT_MAX_MB = 150


def evidence_tags(b=None):
    """The tag list shared by all departments (default: the draft NAAC attributes)."""
    d = (b if b is not None else backend()).get(EVIDENCE_TAGS_KEY, None)
    tags = [str(t).strip() for t in d.get("tags", []) if str(t).strip()] if isinstance(d, dict) else []
    return list(dict.fromkeys(tags)) or list(EVIDENCE_TAGS_DEFAULT)


def save_evidence_tags(tags, b=None):
    clean = list(dict.fromkeys(_clean_text(t, 80) for t in tags if str(t).strip()))
    (b if b is not None else backend()).put(EVIDENCE_TAGS_KEY, {"tags": clean or list(EVIDENCE_TAGS_DEFAULT)})


EVIDENCE_OCR_EXTS = ("pdf", "png", "jpg", "jpeg")

_HANDWRITING_OCR_PROMPT = (
    "Transcribe all handwritten and printed text from this official document or resolution verbatim. "
    "Preserve headings, resolution numbers, dates, signatures/names, and any Bengali or English text accurately. "
    "Mark genuinely illegible words as [illegible] without guessing. Return plain text only, with no markdown fences."
)


def _vision_ocr_png_bytes(png_bytes):
    """Transcribe a PNG page image using OpenRouter Vision or Gemini Vision when configured."""
    import base64
    b64 = base64.b64encode(png_bytes).decode("ascii")

    or_key = (_secret("OPENROUTER_API_KEY") or "").strip()
    if or_key:
        headers = {
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "X-Title": "Academia Evidence OCR",
        }
        configured_v = _secret("OPENROUTER_VISION_MODEL")
        v_models = ([str(configured_v)] if configured_v else []) + [
            m for m in OPENROUTER_FREE_VISION_MODELS if m != str(configured_v)
        ]
        for model in v_models:
            payload = {
                "model": model,
                "temperature": 0.1,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": _HANDWRITING_OCR_PROMPT},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                        ],
                    }
                ],
            }
            try:
                r = requests.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=60,
                )
                if r.status_code == 200:
                    choices = r.json().get("choices") or []
                    txt = (choices[0].get("message", {}).get("content") or "").strip() if choices else ""
                    if txt:
                        return txt
            except Exception:
                continue

    gem_key = (_secret("GEMINI_API_KEY") or "").strip()
    if gem_key:
        configured = _secret("GEMINI_MODEL")
        models = ([str(configured)] if configured else []) + [
            m for m in GEMINI_FALLBACK_MODELS if m != str(configured)
        ]
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": _HANDWRITING_OCR_PROMPT},
                        {"inline_data": {"mime_type": "image/png", "data": b64}},
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.1},
        }
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                r = requests.post(
                    url,
                    headers={"Content-Type": "application/json", "x-goog-api-key": gem_key},
                    json=payload,
                    timeout=45,
                )
                if r.status_code == 200:
                    parts = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
                    txt = "".join(p.get("text", "") for p in parts).strip()
                    if txt:
                        return txt
            except Exception:
                continue

    return ""


def _extract_evidence_ocr(file_pairs):
    """Extract searchable text from uploaded evidence files using Vision OCR (if keyed) with Tesseract fallback."""
    from PIL import Image, ImageOps
    chunks = []
    use_vision = _has_ai_key()

    for name, data in file_pairs:
        ext = Path(name).suffix.lower().lstrip(".")
        extracted = ""
        try:
            if ext in EVIDENCE_OCR_EXTS:
                if use_vision:
                    page_pngs = []
                    if ext == "pdf":
                        import fitz
                        pdf = fitz.open(stream=data, filetype="pdf")
                        for page in pdf[:12]:
                            pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
                            page_pngs.append(pix.tobytes("png"))
                    else:
                        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
                        buf = io.BytesIO()
                        img.save(buf, format="PNG")
                        page_pngs.append(buf.getvalue())

                    vision_pages = []
                    for idx, png_bytes in enumerate(page_pngs, start=1):
                        v_txt = _vision_ocr_png_bytes(png_bytes)
                        if v_txt:
                            prefix = f"[Page {idx}]\n" if len(page_pngs) > 1 else ""
                            vision_pages.append(prefix + v_txt)
                    if vision_pages:
                        extracted = "\n\n".join(vision_pages)

                if not extracted.strip():
                    extracted, _ = _extract_question_paper(data, name)
            elif ext in ("txt", "md", "csv"):
                extracted = data.decode("utf-8", errors="ignore")
            elif ext in ("docx", "pptx", "xlsx"):
                extracted = _office_text(data, ext)
        except Exception:
            extracted = ""

        cleaned = re.sub(r"[ \t]+", " ", (extracted or "").replace("\r", "\n")).strip()
        if cleaned:
            chunks.append(f"[{name}]\n{cleaned}")
    return "\n\n".join(chunks)[:100000]


def _evidence_match_snippet(e, query, width=240):
    """Return a short context snippet from ocr_text matching any keyword in query."""
    ocr = e.get("ocr_text") or ""
    terms = [t for t in re.split(r"\s+", (query or "").strip().lower()) if t]
    if not ocr or not terms:
        return ""
    low = ocr.lower()
    positions = [low.find(t) for t in terms if low.find(t) != -1]
    if not positions:
        return ""
    pos = min(positions)
    start = max(0, pos - width // 3)
    end = min(len(ocr), start + width)
    snippet = re.sub(r"\s+", " ", ocr[start:end]).strip()
    return ("…" if start > 0 else "") + snippet + ("…" if end < len(ocr) else "")


def evidence_filter(items, year="all", tag="all", dtype="all", text=""):
    terms = [t for t in re.split(r"\s+", (text or "").strip().lower()) if t]
    out = []
    for e in items:
        if year != "all" and e.get("year") != year:
            continue
        if tag != "all" and tag not in (e.get("tags") or []):
            continue
        if dtype != "all" and e.get("doc_type") != dtype:
            continue
        if terms:
            file_names = " ".join(f.get("name", "") for f in (e.get("files") or []))
            haystack = f"{e.get('title', '')} {e.get('description', '')} {file_names} {e.get('ocr_text', '')}".lower()
            if not all(t in haystack for t in terms):
                continue
        out.append(e)
    return out


def _zip_safe(text, limit=60):
    return re.sub(r"[^A-Za-z0-9._ -]", "_", str(text or "")).strip(" .")[:limit] or "item"


def build_evidence_zip(store, items):
    """ZIP of the items' files, in folders  year / first tag / ID_title /  plus index.csv. -> (bytes, [names of unreadable files])"""
    buf, skipped = io.BytesIO(), []
    head = ["ID", "Title", "Academic year", "Document type", "Tags", "Date", "Description", "Link", "Files", "Added by", "Added on"]
    rows = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for e in items:
            tags = e.get("tags") or ["General / Other"]
            folder = f"{_zip_safe(e.get('year') or 'no-year')}/{_zip_safe(tags[0])}/{e.get('id', '')}_{_zip_safe(e.get('title'), 40)}"
            names = []
            for i, f in enumerate(e.get("files", []), 1):
                data = store.read_evidence_file(f["path"])
                if data is None:
                    skipped.append(f"{e.get('id')}: {f.get('name')}")
                    continue
                z.writestr(f"{folder}/{i:02d}_{_zip_safe(f.get('name'), 80)}", data)
                names.append(f.get("name", ""))
            rows.append([e.get("id", ""), e.get("title", ""), e.get("year", ""), e.get("doc_type", ""), "; ".join(tags),
                         e.get("activity_date", ""), e.get("description", ""), e.get("link", ""), "; ".join(names),
                         e.get("uploaded_by", ""), e.get("uploaded_at", "")])
        z.writestr("index.csv", pd.DataFrame(rows, columns=head).to_csv(index=False).encode("utf-8-sig"))
    return buf.getvalue(), skipped


def render_locker(store, user):
    banner(tr("🗄️ Evidence Locker"), trf("{0} — keep minutes, circulars, reports, certificates and photos for IQAC, AQAR and the SSR in one tagged place", store.dept))
    if not can_manage(user, store.dept):
        st.info(tr("Only faculty of this department and the administrator can open the Evidence Locker."))
        return
    st.info(tr("File only what you are happy to keep for accreditation. Avoid documents with students' private details unless they are really needed."))
    t_add, t_browse, t_cov, t_exp = st.tabs([tr("📤 Add Evidence"), tr("🗂️ Browse & Manage"), tr("🧭 Coverage"), tr("📦 Export")])
    with t_add:
        _locker_add(store, user)
    with t_browse:
        _locker_browse(store, user)
    with t_cov:
        _locker_coverage(store)
    with t_exp:
        _locker_export(store)
    if is_admin(user):
        with st.expander(tr("⚙️ Edit the tag list (administrator)")):
            st.caption(tr("One tag per line, shared by all departments. The default list follows the draft NAAC attributes; change it when the final manual is published. Existing items keep their tags."))
            txt = st.text_area(tr("Tags"), value="\n".join(evidence_tags(store.b)), height=260, key="evd_tags_txt")
            c1, c2 = st.columns(2)
            if c1.button(tr("💾 Save tags"), key="evd_tags_save", **STRETCH):
                save_evidence_tags(txt.split("\n"), store.b)
                audit("evidence_tags_saved", user["username"], "")
                st.success(tr("Tags saved."))
            if c2.button(tr("↩️ Restore default tags"), key="evd_tags_reset", **STRETCH):
                save_evidence_tags(EVIDENCE_TAGS_DEFAULT, store.b)
                audit("evidence_tags_reset", user["username"], "")
                st.rerun()


def _evd_check_files(files, existing=0):
    """-> list of problem messages for uploaded files."""
    problems = []
    if existing + len(files) > EVIDENCE_MAX_FILES:
        problems.append(trf("At most {0} files per item.", EVIDENCE_MAX_FILES))
    for f in files:
        ext = Path(f.name).suffix.lower().lstrip(".")
        if ext not in EVIDENCE_EXTS:
            problems.append(trf("'{0}': file type not allowed.", f.name))
        elif f.size > EVIDENCE_MAX_MB * 1024 * 1024:
            problems.append(trf("'{0}' is larger than {1} MB and was skipped.", f.name, EVIDENCE_MAX_MB))
    return problems


def _locker_add(store, user):
    ver = ss.setdefault("evd_ver", 0)
    if ss.pop("evd_ok", None):
        st.success(tr("Evidence saved."))
    all_tags = evidence_tags(store.b)
    with st.form(f"evd_form_{store.slug}_{ver}"):
        title = st.text_input(tr("Title"), max_chars=150)
        c1, c2, c3 = st.columns(3)
        year = c1.selectbox(tr("Academic year"), [y for y in _academic_years() if y != "all"])
        dtype = c2.selectbox(tr("Document type"), EVIDENCE_TYPES, format_func=tr)
        adate = c3.date_input(tr("Date of the activity or document (optional)"), value=None)
        tags = st.multiselect(tr("NAAC attribute / criterion tags"), all_tags, format_func=tr,
                              help=tr("Tags help you find the item later and show which NAAC area it supports."))
        desc = st.text_area(tr("Description (optional)"), max_chars=1000)
        files = st.file_uploader(tr("Files"), type=EVIDENCE_EXTS, accept_multiple_files=True)
        run_ocr = st.checkbox(
            tr("Extract searchable text with OCR (recommended for minutes, resolutions, circulars and scanned PDFs/images)"),
            value=True,
        )
        link = st.text_input(tr("Or a shareable link (Google Drive etc.)"), placeholder="https://drive.google.com/...")
        go = st.form_submit_button(tr("⬆️ Save to the locker"), type="primary", **STRETCH)
    st.caption(trf("Allowed: PDF, Word, PowerPoint, Excel, CSV, text, images, ZIP · max {0} MB per file, up to {1} files per item", EVIDENCE_MAX_MB, EVIDENCE_MAX_FILES))
    if go:
        files, link = list(files or []), (link or "").strip()
        problems = []
        if not title.strip():
            problems.append(tr("Please enter a title."))
        if not files and not link:
            problems.append(tr("Add at least one file or a link."))
        if link and not link.lower().startswith(("http://", "https://")):
            problems.append(tr("The link must start with http:// or https://"))
        problems += _evd_check_files(files)
        if problems:
            for p in problems:
                st.error(p)
            return
        file_pairs = [(f.name, f.getvalue()) for f in files]
        ocr_text = ""
        if run_ocr and file_pairs:
            with st.spinner(tr("Running OCR to index document text…")):
                ocr_text = _extract_evidence_ocr(file_pairs)
        try:
            eid = store.add_evidence(
                {
                    "title": _clean_text(title, 150),
                    "year": year,
                    "doc_type": dtype,
                    "tags": tags or ["General / Other"],
                    "activity_date": adate.isoformat() if adate else "",
                    "description": _clean_text(desc, 1000),
                    "link": link,
                    "ocr_text": ocr_text,
                },
                file_pairs,
                user["username"],
            )
        except StorageError as e:
            st.error(str(e))
            return
        audit("evidence_added", user["username"], f"{store.slug}:{eid}")
        ss["evd_ok"] = True
        ss["evd_ver"] = ver + 1
        st.rerun()


def _locker_browse(store, user):
    items = store.evidence_items()
    if not items:
        st.info(tr("The locker is empty. Add your first document in the first tab."))
        return
    years = sorted({e.get("year", "") for e in items if e.get("year")}, reverse=True)
    used_tags = sorted({t for e in items for t in (e.get("tags") or [])})
    c1, c2, c3 = st.columns(3)
    fy = c1.selectbox(tr("Academic year"), ["all"] + years, format_func=lambda y: tr("All years") if y == "all" else y, key="evd_fy")
    ft = c2.selectbox(tr("Tag"), ["all"] + used_tags, format_func=lambda t: tr("All tags") if t == "all" else tr(t), key="evd_ft")
    fd = c3.selectbox(tr("Document type"), ["all"] + EVIDENCE_TYPES, format_func=lambda d: tr("All types") if d == "all" else tr(d), key="evd_fd")
    q = st.text_input(
        tr("Keyword search (title, description & OCR text of resolutions/documents)"),
        placeholder=tr("e.g. BoS resolution, syllabus revision, committee, budget…"),
        key="evd_q",
    )
    shown = evidence_filter(items, fy, ft, fd, q)
    st.caption(trf("{0} of {1} items shown. Newest first.", len(shown), len(items)))
    limit = ss.get("evd_limit", 15)
    all_tags = evidence_tags(store.b)
    for e in shown[:limit]:
        _locker_item(store, user, e, all_tags, query=q)
    if len(shown) > limit and st.button(tr("Show more"), key="evd_more"):
        ss["evd_limit"] = limit + 15
        st.rerun()


def _locker_item(store, user, e, all_tags, query=""):
    eid = e["id"]
    files = e.get("files", [])
    ocr_badge = " · 🔍 OCR" if (e.get("ocr_text") or "").strip() else ""
    head = f"{eid} · {e.get('title', '')} · {e.get('year', '')} · {', '.join(tr(t) for t in (e.get('tags') or []))}{ocr_badge}"
    with st.expander(head, expanded=bool(query and _evidence_match_snippet(e, query))):
        st.markdown(f"**{tr('Type')}:** {tr(e.get('doc_type', ''))} · **{tr('Date')}:** {e.get('activity_date') or '—'} · "
                    f"{tr('Added')}: {str(e.get('uploaded_at', ''))[:10]} ({e.get('uploaded_by', '')})")
        if e.get("description"):
            st.write(e["description"])
        snippet = _evidence_match_snippet(e, query)
        if snippet:
            st.info(f"**{tr('Matched text')}:** {snippet}")
        if e.get("link"):
            st.markdown(f"🔗 [{tr('Open link')}]({e['link']})")

        if (e.get("ocr_text") or "").strip():
            if st.checkbox(tr("📄 View extracted OCR text"), key=f"evd_ocr_view_{eid}"):
                st.text_area(
                    tr("Extracted text"),
                    value=e["ocr_text"],
                    height=220,
                    disabled=True,
                    key=f"evd_ocr_ro_{eid}",
                )
        elif files:
            if st.button(tr("🔍 Extract searchable text (OCR)"), key=f"evd_ocr_run_{eid}"):
                pairs = []
                for f in files:
                    data = store.read_evidence_file(f["path"])
                    if data is not None:
                        pairs.append((f["name"], data))
                with st.spinner(tr("Running OCR on stored files…")):
                    extracted = _extract_evidence_ocr(pairs)
                if not extracted:
                    st.warning(tr("OCR could not extract readable text."))
                else:
                    store.update_evidence(eid, {"ocr_text": extracted})
                    audit("evidence_ocr_indexed", user["username"], f"{store.slug}:{eid}")
                    st.success(tr("Searchable text extracted."))
                    st.rerun()

        if files and st.checkbox(trf("Show {0} file(s)", len(files)), key=f"evd_show_{eid}"):
            for i, f in enumerate(files):
                link = store.evidence_file_link(f["path"])
                if link:
                    st.markdown(f"📎 [{f['name']}]({link}) · {_fmt_size(f.get('size', 0))}")
                else:
                    data = store.read_evidence_file(f["path"])
                    if data is None:
                        st.warning(trf("{0} could not be read.", f["name"]))
                    else:
                        st.download_button(f"⬇️ {f['name']} ({_fmt_size(len(data))})", data, file_name=f["name"], key=f"evd_dl_{eid}_{i}")
        if st.checkbox(tr("✏️ Edit this item"), key=f"evd_edit_{eid}"):
            year_opts = [y for y in _academic_years() if y != "all"]
            if e.get("year") and e["year"] not in year_opts:
                year_opts.append(e["year"])
            tag_opts = all_tags + [t for t in (e.get("tags") or []) if t not in all_tags]
            with st.form(f"evd_editform_{eid}"):
                title = st.text_input(tr("Title"), value=e.get("title", ""), max_chars=150)
                c1, c2 = st.columns(2)
                year = c1.selectbox(tr("Academic year"), year_opts, index=year_opts.index(e["year"]) if e.get("year") in year_opts else 0)
                dtype = c2.selectbox(tr("Document type"), EVIDENCE_TYPES, format_func=tr,
                                     index=EVIDENCE_TYPES.index(e["doc_type"]) if e.get("doc_type") in EVIDENCE_TYPES else len(EVIDENCE_TYPES) - 1)
                tags = st.multiselect(tr("NAAC attribute / criterion tags"), tag_opts, default=e.get("tags") or [], format_func=tr)
                desc = st.text_area(tr("Description (optional)"), value=e.get("description", ""), max_chars=1000)
                ocr_edit = st.text_area(tr("Extracted OCR text (editable for keyword search)"), value=e.get("ocr_text", ""), height=180)
                link = st.text_input(tr("Or a shareable link (Google Drive etc.)"), value=e.get("link", ""))
                remove = st.multiselect(tr("Remove files"), [f["path"] for f in files],
                                        format_func=lambda p: next((f["name"] for f in files if f["path"] == p), p))
                add = st.file_uploader(tr("Add more files"), type=EVIDENCE_EXTS, accept_multiple_files=True, key=f"evd_add_{eid}")
                go = st.form_submit_button(tr("💾 Save changes"), **STRETCH)
            if go:
                add, link = list(add or []), (link or "").strip()
                problems = []
                if not title.strip():
                    problems.append(tr("Please enter a title."))
                if link and not link.lower().startswith(("http://", "https://")):
                    problems.append(tr("The link must start with http:// or https://"))
                problems += _evd_check_files(add, existing=len(files) - len(remove))
                if len(files) - len(remove) + len(add) == 0 and not link:
                    problems.append(tr("Add at least one file or a link."))
                if problems:
                    for p in problems:
                        st.error(p)
                else:
                    add_pairs = [(f.name, f.getvalue()) for f in add]
                    merged_ocr = ocr_edit.strip()
                    if add_pairs:
                        with st.spinner(tr("Running OCR on newly added files…")):
                            extra_ocr = _extract_evidence_ocr(add_pairs)
                        if extra_ocr:
                            merged_ocr = f"{merged_ocr}\n\n{extra_ocr}".strip() if merged_ocr else extra_ocr
                    store.update_evidence(
                        eid,
                        {
                            "title": _clean_text(title, 150),
                            "year": year,
                            "doc_type": dtype,
                            "tags": tags or ["General / Other"],
                            "description": _clean_text(desc, 1000),
                            "ocr_text": merged_ocr[:100000],
                            "link": link,
                        },
                        add_pairs,
                        remove,
                    )
                    audit("evidence_edited", user["username"], f"{store.slug}:{eid}")
                    st.success(tr("Changes saved."))
                    st.rerun()
        if st.checkbox(tr("🗑️ Delete this item"), key=f"evd_del_{eid}"):
            st.warning(tr("This permanently deletes the item and its files."))
            if st.button(tr("Confirm delete"), key=f"evd_delok_{eid}"):
                store.delete_evidence(eid)
                audit("evidence_deleted", user["username"], f"{store.slug}:{eid}")
                st.rerun()


def _locker_coverage(store):
    items = store.evidence_items()
    if not items:
        st.info(tr("The locker is empty. Add your first document in the first tab."))
        return
    all_tags = evidence_tags(store.b)
    years = sorted({e.get("year", "") for e in items if e.get("year")}, reverse=True)
    st.markdown(tr("**Number of items by tag and academic year**"))
    rows = [[tr(t)] + [sum(1 for e in items if e.get("year") == y and t in (e.get("tags") or [])) for y in years] for t in all_tags]
    show_df(pd.DataFrame(rows, columns=[tr("Tag")] + years))
    sel = st.selectbox(tr("Academic year"), years, key="evd_cov_year")
    missing = [t for t in all_tags if not any(e.get("year") == sel and t in (e.get("tags") or []) for e in items)]
    if missing:
        st.warning(trf("No evidence yet in {0} for: {1}", sel, ", ".join(tr(t) for t in missing)))
    else:
        st.success(trf("Every tag has at least one item in {0}.", sel))
    totals_by_tag = pd.Series({tr(t): sum(1 for e in items if t in (e.get("tags") or [])) for t in all_tags})
    st.bar_chart(totals_by_tag, color="#7b2ff7")


def _locker_export(store):
    items = store.evidence_items()
    if not items:
        st.info(tr("The locker is empty. Add your first document in the first tab."))
        return
    years = sorted({e.get("year", "") for e in items if e.get("year")}, reverse=True)
    c1, c2 = st.columns(2)
    ey = c1.selectbox(tr("Academic year"), ["all"] + years, format_func=lambda y: tr("All years") if y == "all" else y, key="evd_ex_year")
    et = c2.multiselect(tr("Tags (leave empty for all)"), sorted({t for e in items for t in (e.get("tags") or [])}), format_func=tr, key="evd_ex_tags")
    sel = [e for e in evidence_filter(items, ey) if not et or any(t in (e.get("tags") or []) for t in et)]
    nfiles = sum(len(e.get("files", [])) for e in sel)
    total = sum(f.get("size", 0) for e in sel for f in e.get("files", []))
    st.caption(trf("{0} items, {1} files, about {2}.", len(sel), nfiles, _fmt_size(total)))
    key = (ey, tuple(sorted(et)), len(sel), nfiles)
    if total > EVIDENCE_EXPORT_MAX_MB * 1024 * 1024:
        st.warning(trf("The selection is larger than {0} MB. Narrow it by year or tag.", EVIDENCE_EXPORT_MAX_MB))
    elif sel and st.button(tr("📦 Prepare ZIP"), key="evd_zip_btn", **STRETCH):
        with st.spinner(tr("Preparing…")):
            data, skipped = build_evidence_zip(store, sel)
        ss["evd_zip"] = (key, data, skipped)
    zipped = ss.get("evd_zip")
    if zipped and zipped[0] == key:
        if zipped[2]:
            st.warning(trf("{0} file(s) could not be read and were skipped.", len(zipped[2])))
        st.download_button(tr("📥 Download evidence ZIP"), zipped[1], file_name=f"{store.slug}_evidence_{ey}.zip", mime="application/zip", **STRETCH)
