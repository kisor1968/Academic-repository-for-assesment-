"""Departmental portal - materials."""
import hashlib
import io
import json
import pandas as pd
import re
import requests
import streamlit as st
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from portal.config import (
    GEMINI_FALLBACK_MODELS,
    GUIDE_COOLDOWN_SEC,
    MATERIAL_CATEGORIES,
    MATERIAL_EXTS,
    MAX_MATERIAL_MB,
    MAX_PAGE_INDEX_CHARS,
    MAX_SECTION_CHARS,
    OPENROUTER_FREE_MODELS,
    SEMESTERS,
)
from portal.i18n import lang, tr, trf
from portal.storage_backends import _secret, now_str, slugify
from portal.department_store import DeptStore
from portal.auth import audit
from portal.ui import STRETCH, banner, render_html, show_df
from portal.utils import _fmt_size

ss = st.session_state


# ======================================================================
# VIEWS/MATERIALS — Syllabus & study materials + chapter search + Free-Tier Gemini study guide.
# ======================================================================


def _sem_label(code):
    return tr("General") if code == "General" else trf("Semester {0}", code)


def _cat_label(code):
    return tr(MATERIAL_CATEGORIES.get(code, code))


@st.cache_data(max_entries=6, ttl=900, show_spinner=False)
def _material_bytes(dept, mid, stamp):
    return DeptStore(dept).read_material(mid)


# ------------------------------------------------------------------ preview (PDF pages, images, text, Word, PowerPoint)
@st.cache_data(max_entries=40, ttl=900, show_spinner=False)
def _pdf_page(dept, mid, stamp, page):
    """(PNG of one PDF page, total pages). `page` is 0-based. Drawn on the server, so it works in every browser."""
    data = _material_bytes(dept, mid, stamp)
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(data)
        n = len(pdf)
        img = pdf[min(page, n - 1)].render(scale=1.5).to_pil()
    except ImportError:                              # fall back to poppler (packages.txt) when pypdfium2 is missing
        from pdf2image import convert_from_bytes, pdfinfo_from_bytes
        n = int(pdfinfo_from_bytes(data)["Pages"])
        img = convert_from_bytes(data, dpi=110, first_page=page + 1, last_page=page + 1)[0]
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue(), n


@st.cache_data(max_entries=40, ttl=300, show_spinner=False)
def _material_link(dept, mid, stamp):
    return DeptStore(dept).material_link(mid)


def _office_text(data, kind):
    """Plain text of a .docx / .pptx (no pictures or layout). Returns '' when nothing can be read."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 40 * 1024 * 1024:      # refuse zip bombs
                return ""
            if kind == "docx":
                ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                root = ET.fromstring(z.read("word/document.xml"))
                paras = ["".join(t.text or "" for t in p.iter(ns + "t")) for p in root.iter(ns + "p")]
                return "\n\n".join(p for p in paras if p.strip())
            ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
            names = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                           key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))
            out = []
            for i, n in enumerate(names, 1):
                text = " ".join(t.text or "" for t in ET.fromstring(z.read(n)).iter(ns + "t")).strip()
                out.append(f"[{tr('Slide')} {i}]  {text}")
            return "\n\n".join(out)
    except Exception:
        return ""


# ------------------------------------------------------------------ chapter indexing & topic search (zero API cost)
_CHAPTER_HEADING_RX = re.compile(
    r"^(?:chapter|unit|module|part|lesson|section|অধ্যায়|একক)\s+[\dIVXLCDM]+(?:[:.\-\s]+.{1,80})?$",
    re.I,
)
_NUM_HEADING_RX = re.compile(r"^\d{1,2}(?:\.\d{1,2})?\s+[A-Z][A-Za-z0-9 ,\-:&/()]{3,70}$")


def _extract_pdf_pages_and_toc(data):
    """Return (pages_text_list, toc_list) using PyMuPDF first, then pypdfium2/pypdf."""
    pages_text, toc_list = [], []
    try:
        import fitz
        doc = fitz.open(stream=data, filetype="pdf")
        for item in doc.get_toc(simple=True) or []:
            lvl, title, pno = item[0], str(item[1] or "").strip(), int(item[2] or 1)
            if title and lvl <= 2 and 1 <= pno <= len(doc):
                toc_list.append((title, pno))
        for page in doc:
            pages_text.append((page.get_text("text") or "").strip())
        return pages_text, toc_list
    except ImportError:
        pass
    try:
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(data)
        for i in range(len(pdf)):
            tp = pdf[i].get_textpage()
            pages_text.append((tp.get_text_range() or "").strip())
        return pages_text, []
    except Exception:
        pass
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        for page in reader.pages:
            pages_text.append((page.extract_text() or "").strip())
        return pages_text, []
    except Exception:
        return [], []


def _detect_chapters(pages_text, toc_list=None):
    """Build chapter ranges [{title, start_page, end_page}] and per-page records."""
    n = len(pages_text)
    if n == 0:
        return [], []
    raw_hits = list(toc_list or [])
    if not raw_hits:
        for idx, txt in enumerate(pages_text, 1):
            for line in txt.splitlines()[:18]:
                s = re.sub(r"\s+", " ", line).strip()
                if 4 <= len(s) <= 95 and (_CHAPTER_HEADING_RX.match(s) or _NUM_HEADING_RX.match(s)):
                    raw_hits.append((s, idx))
                    break
    # Deduplicate by start_page keeping the earliest meaningful title
    seen_pages, cleaned = set(), []
    for title, pno in sorted(raw_hits, key=lambda x: x[1]):
        pno = max(1, min(n, int(pno)))
        if pno not in seen_pages:
            seen_pages.add(pno)
            cleaned.append((title[:100], pno))
    if not cleaned:
        if n <= 10:
            cleaned = [(f"Full Document (Pages 1–{n})" if n > 1 else "Page 1", 1)]
        else:
            cleaned = [(f"Section {i // 10 + 1} (Pages {i + 1}–{min(n, i + 10)})", i + 1) for i in range(0, n, 10)]

    chapters = []
    for i, (title, start) in enumerate(cleaned[:60]):
        end = (cleaned[i + 1][1] - 1) if i + 1 < len(cleaned[:60]) else n
        end = max(start, min(n, end))
        chapters.append({"title": title, "start_page": start, "end_page": end})

    def chapter_for(pno):
        for ch in chapters:
            if ch["start_page"] <= pno <= ch["end_page"]:
                return ch["title"]
        return chapters[0]["title"]

    pages = [
        {
            "page": idx,
            "chapter": chapter_for(idx),
            "text": re.sub(r"[ \t]+", " ", txt).strip()[:MAX_PAGE_INDEX_CHARS],
        }
        for idx, txt in enumerate(pages_text, 1)
    ]
    return chapters, pages


def _chunk_text_pages(text, chunk_chars=2200):
    """Split plain text into page-sized chunks on paragraph boundaries."""
    paras = [p.strip() for p in re.split(r"\n{2,}", text or "") if p.strip()]
    if not paras:
        return []
    pages, cur, cur_len = [], [], 0
    for p in paras:
        if cur and cur_len + len(p) > chunk_chars:
            pages.append("\n\n".join(cur))
            cur, cur_len = [], 0
        cur.append(p)
        cur_len += len(p) + 2
    if cur:
        pages.append("\n\n".join(cur))
    return pages


def _build_material_index(data, filename, title=""):
    """Extract searchable page text and chapters from PDF, DOCX, PPTX, or text files."""
    ext = Path(filename or "").suffix.lower().lstrip(".")
    pages_text, toc_list = [], []
    if ext == "pdf":
        pages_text, toc_list = _extract_pdf_pages_and_toc(data)
    elif ext in ("docx", "pptx"):
        txt = _office_text(data, ext)
        if ext == "pptx" and txt:
            pages_text = [blk.strip() for blk in txt.split("\n\n") if blk.strip()]
            toc_list = [(blk.splitlines()[0][:80], i) for i, blk in enumerate(pages_text, 1)]
        elif txt:
            pages_text = _chunk_text_pages(txt)
    elif ext in ("txt", "md", "csv", "py"):
        txt = data.decode("utf-8", errors="replace")
        pages_text = _chunk_text_pages(txt)
    else:
        return None

    if not any(p.strip() for p in pages_text):
        return None
    chapters, pages = _detect_chapters(pages_text, toc_list)
    return {
        "source": "auto",
        "title": title or filename,
        "indexed_at": now_str(),
        "total_pages": len(pages),
        "chapters": chapters,
        "pages": pages,
    }


def _parse_manual_toc_index(outline_text, title=""):
    """Turn a teacher-pasted chapter/topic outline into a searchable index (ideal for Drive/scanned books)."""
    lines = [ln.strip() for ln in (outline_text or "").splitlines() if ln.strip()]
    if not lines:
        return None
    chapters, pages = [], []
    for idx, ln in enumerate(lines, 1):
        m = re.search(r"(?:pp?\.?|pages?)\s*(\d+)\s*[-–]\s*(\d+)", ln, re.I)
        if m:
            sp, ep = int(m.group(1)), max(int(m.group(1)), int(m.group(2)))
        else:
            m_single = re.search(r"(?:p\.?|page)\s*(\d+)", ln, re.I)
            sp = ep = int(m_single.group(1)) if m_single else idx
        ch_title = ln.split(":", 1)[0].strip()[:90]
        chapters.append({"title": ch_title, "start_page": sp, "end_page": ep})
        pages.append({"page": sp, "chapter": ch_title, "text": ln})
    total_pages = max([c["end_page"] for c in chapters], default=len(pages))
    return {
        "source": "manual_outline",
        "title": title,
        "indexed_at": now_str(),
        "total_pages": total_pages,
        "chapters": chapters,
        "pages": pages,
    }


def _drive_download_url(url):
    """Convert a public Google Drive view/open URL into a direct download URL."""
    m = re.search(r"drive\.google\.com/file/d/([A-Za-z0-9_-]+)", url)
    if not m:
        m = re.search(r"drive\.google\.com/open\?id=([A-Za-z0-9_-]+)", url)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}", "pdf"
    return url, Path(url.split("?")[0]).suffix.lower().lstrip(".") or "pdf"


def _try_fetch_external_material(url, max_bytes=MAX_MATERIAL_MB * 1024 * 1024):
    """Best-effort download of a public external PDF/doc under max_bytes for one-time indexing."""
    dl_url, guess_ext = _drive_download_url(url.strip())
    try:
        r = requests.get(dl_url, timeout=20, stream=True)
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            return None, "Link points to an HTML/login page rather than a direct downloadable file."
        if "pdf" in ctype:
            guess_ext = "pdf"
        elif "wordprocessingml" in ctype:
            guess_ext = "docx"
        elif "presentationml" in ctype:
            guess_ext = "pptx"
        buf = io.BytesIO()
        total = 0
        for chunk in r.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > max_bytes:
                return None, f"External file exceeds {MAX_MATERIAL_MB} MB auto-index cap."
            buf.write(chunk)
        return buf.getvalue(), guess_ext
    except Exception as exc:
        return None, str(exc)


_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how", "in", "is", "it",
    "of", "on", "or", "that", "the", "this", "to", "what", "where", "which", "with",
}


def _snippet_for(text, terms, width=240):
    low = text.lower()
    pos = -1
    for t in terms:
        pos = low.find(t)
        if pos != -1:
            break
    if pos == -1:
        return text[:width].strip() + ("…" if len(text) > width else "")
    start = max(0, pos - 70)
    end = min(len(text), start + width)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return prefix + text[start:end].replace("\n", " ").strip() + suffix


def _search_material_index(index_doc, query, max_hits=8):
    """Score indexed pages for a topic query. Returns [{chapter, page, score, snippet}]."""
    if not index_doc or not query.strip():
        return []
    q_low = query.strip().lower()
    raw_terms = [t for t in re.findall(r"[A-Za-z0-9\u0980-\u09FF]+", q_low) if t not in _STOPWORDS and (len(t) > 1 or t.isalnum())]
    terms = raw_terms or [q_low]
    hits = []
    for p in index_doc.get("pages", []):
        txt = p.get("text") or ""
        ch = p.get("chapter") or ""
        txt_low = txt.lower()
        ch_low = ch.lower()
        score = 0.0
        if q_low in ch_low:
            score += 12.0
        if q_low in txt_low:
            score += 10.0
        matched = 0
        for t in terms:
            in_ch = ch_low.count(t)
            in_txt = txt_low.count(t)
            if in_ch or in_txt:
                matched += 1
                score += min(in_ch, 3) * 4.0 + min(in_txt, 8) * 1.5
        if score > 0 and (matched == len(terms) or len(terms) == 1 or score >= 6.0):
            hits.append({
                "chapter": ch,
                "page": int(p.get("page") or 1),
                "score": round(score, 2),
                "snippet": _snippet_for(txt or ch, [q_low] + terms),
            })
    hits.sort(key=lambda h: (-h["score"], h["page"]))
    # Keep best hits without flooding from consecutive pages of the same chapter unless distinct
    out, ch_counts = [], {}
    for h in hits:
        c = h["chapter"]
        if ch_counts.get(c, 0) < 2:
            out.append(h)
            ch_counts[c] = ch_counts.get(c, 0) + 1
        if len(out) >= max_hits:
            break
    return out


def _get_section_text(index_doc, start_page, end_page):
    """Extract indexed text across [start_page, end_page], capped to MAX_SECTION_CHARS."""
    parts, total = [], 0
    for p in index_doc.get("pages", []):
        pno = int(p.get("page") or 0)
        if start_page <= pno <= end_page:
            txt = (p.get("text") or "").strip()
            if not txt:
                continue
            block = f"[Page {pno}]\n{txt}"
            if total + len(block) > MAX_SECTION_CHARS:
                remain = MAX_SECTION_CHARS - total
                if remain > 200:
                    parts.append(block[:remain] + "…")
                break
            parts.append(block)
            total += len(block) + 2
    return "\n\n".join(parts)


# ------------------------------------------------------------------ Free-Tier Gemini study guide + Mermaid diagram
def _parse_json_response(raw_text):
    txt = (raw_text or "").strip()
    if not txt:
        raise ValueError("Model returned an empty response body.")
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
        txt = txt.strip()
    if not txt:
        raise ValueError("Model returned an empty response after stripping code fences.")
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", txt, re.S)
        if m:
            return json.loads(m.group(0))
        raise ValueError(f"Model did not return valid JSON: {txt[:200]!r}")


def _has_ai_key():
    """Return True if either OpenRouter or Gemini API key is configured in Secrets / env."""
    return bool((_secret("OPENROUTER_API_KEY") or "").strip() or (_secret("GEMINI_API_KEY") or "").strip())


def _call_gemini_study_guide(material_title, section_title, section_text, out_lang="en"):
    """Call Gemini REST API to produce a summary, Mermaid diagram, and worked-example guide."""
    api_key = (_secret("GEMINI_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY_MISSING")

    lang_instr = (
        "Write all explanations, headings, and example prose in clear Bengali (বাংলা), keeping technical terms and LaTeX math standard."
        if out_lang == "bn"
        else "Write in clear, student-friendly English."
    )
    prompt = f"""You are a helpful college professor creating a study guide from a textbook/material section.
{lang_instr}

Book / Material: {material_title}
Section: {section_title}

Return ONLY valid JSON with these exact 4 string keys:
1. "summary_markdown": Concise bullet-point summary of the section, including key definitions and formulas in LaTeX ($...$ or $$...$$).
2. "illustration_title": A short title for a conceptual diagram illustrating this section.
3. "mermaid_diagram": Valid Mermaid syntax (flowchart TD or flowchart LR or sequenceDiagram) visualizing the core concepts, workflow, or relationships in this section. Always quote node labels like A["Step 1 (Formula)"] and avoid HTML tags so it renders cleanly.
4. "study_guide_markdown": A structured guide containing:
   - Intuitive explanation ("Big Picture")
   - 2 or 3 worked examples with step-by-step solutions (basic to exam level)
   - 2 quick self-check practice questions with brief answers at the bottom.

Section text:
{section_text}
"""
    configured = _secret("GEMINI_MODEL")
    models = ([str(configured)] if configured else []) + [
        m for m in GEMINI_FALLBACK_MODELS if m != str(configured)
    ]
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"},
    }
    last_err = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            r = requests.post(
                url,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json=payload,
                timeout=45,
            )
        except requests.RequestException as exc:
            last_err = f"Network error: {exc}"
            continue
        if r.status_code == 404:
            last_err = f"Model {model} unavailable"
            continue
        if r.status_code == 429:
            raise RuntimeError("Gemini rate limit reached (HTTP 429). Please wait a minute and try again.")
        if r.status_code != 200 or not r.text.strip():
            raise RuntimeError(f"Gemini HTTP {r.status_code}: {r.text[:300]}")
        try:
            data = r.json()
        except ValueError as exc:
            last_err = f"Gemini model {model} returned invalid JSON: {exc}"
            continue
        text = "".join(
            p.get("text", "")
            for p in data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        )
        parsed = _parse_json_response(text)
        return {
            "model": model,
            "summary_markdown": str(parsed.get("summary_markdown") or "").strip(),
            "illustration_title": str(parsed.get("illustration_title") or section_title).strip(),
            "mermaid_diagram": str(parsed.get("mermaid_diagram") or "").strip(),
            "study_guide_markdown": str(parsed.get("study_guide_markdown") or "").strip(),
            "created_at": now_str(),
        }
    raise RuntimeError(last_err or "Could not reach any Gemini model.")


def _call_openrouter_study_guide(material_title, section_title, section_text, out_lang="en"):
    """Call OpenRouter chat completions using free-tier models to produce a study guide."""
    api_key = (_secret("OPENROUTER_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY_MISSING")

    lang_instr = (
        "Write all explanations, headings, and example prose in clear Bengali (বাংলা), keeping technical terms and LaTeX math standard."
        if out_lang == "bn"
        else "Write in clear, student-friendly English."
    )
    prompt = f"""You are a helpful college professor creating a study guide from a textbook/material section.
{lang_instr}

Book / Material: {material_title}
Section: {section_title}

Return ONLY valid JSON with these exact 4 string keys:
1. "summary_markdown": Concise bullet-point summary of the section, including key definitions and formulas in LaTeX ($...$ or $$...$$).
2. "illustration_title": A short title for a conceptual diagram illustrating this section.
3. "mermaid_diagram": Valid Mermaid syntax (flowchart TD or flowchart LR or sequenceDiagram) visualizing the core concepts, workflow, or relationships in this section. Always quote node labels like A["Step 1 (Formula)"] and avoid HTML tags so it renders cleanly.
4. "study_guide_markdown": A structured guide containing:
   - Intuitive explanation ("Big Picture")
   - 2 or 3 worked examples with step-by-step solutions (basic to exam level)
   - 2 quick self-check practice questions with brief answers at the bottom.

Section text:
{section_text}
"""
    configured = _secret("OPENROUTER_MODEL")
    models = ([str(configured)] if configured else []) + [
        m for m in OPENROUTER_FREE_MODELS if m != str(configured)
    ]

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Title": "Academia Study Guide",
    }
    referer = _secret("OPENROUTER_REFERER")
    if referer:
        headers["HTTP-Referer"] = str(referer).strip()

    last_err = None
    for model in models:
        payload = {
            "model": model,
            "temperature": 0.3,
            "messages": [
                {
                    "role": "system",
                    "content": "You return only valid JSON with keys summary_markdown, illustration_title, mermaid_diagram, and study_guide_markdown.",
                },
                {"role": "user", "content": prompt},
            ],
        }
        try:
            r = requests.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=60,
            )
        except requests.RequestException as exc:
            last_err = f"Network error: {exc}"
            continue

        if r.status_code in (404, 429, 502, 503):
            last_err = f"Model {model} returned HTTP {r.status_code}"
            continue
        if r.status_code != 200 or not r.text.strip():
            raise RuntimeError(f"OpenRouter HTTP {r.status_code}: {r.text[:300]}")

        try:
            data = r.json()
        except ValueError as exc:
            last_err = f"Model {model} returned invalid JSON: {exc}"
            continue
        choices = data.get("choices") or []
        msg = choices[0].get("message", {}) if choices else {}
        content = msg.get("content", "")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        parsed = _parse_json_response(content)
        used_model = data.get("model") or model
        return {
            "model": used_model,
            "summary_markdown": str(parsed.get("summary_markdown") or "").strip(),
            "illustration_title": str(parsed.get("illustration_title") or section_title).strip(),
            "mermaid_diagram": str(parsed.get("mermaid_diagram") or "").strip(),
            "study_guide_markdown": str(parsed.get("study_guide_markdown") or "").strip(),
            "created_at": now_str(),
        }

    raise RuntimeError(last_err or "Could not reach any OpenRouter free model.")


def _generate_study_guide(material_title, section_title, section_text, out_lang="en"):
    """Try OpenRouter first when configured, else fall back to Gemini."""
    errors = []
    if (_secret("OPENROUTER_API_KEY") or "").strip():
        try:
            return _call_openrouter_study_guide(material_title, section_title, section_text, out_lang=out_lang)
        except Exception as exc:
            errors.append(f"OpenRouter: {exc}")
    if (_secret("GEMINI_API_KEY") or "").strip():
        try:
            return _call_gemini_study_guide(material_title, section_title, section_text, out_lang=out_lang)
        except Exception as exc:
            errors.append(f"Gemini: {exc}")
    if errors:
        raise RuntimeError(" | ".join(errors))
    raise RuntimeError("NO_AI_KEY_CONFIGURED")

def _render_mermaid(mermaid_code, height=380):
    """Render a Mermaid diagram safely in an iframe using dark neon-friendly styling."""
    if not mermaid_code or not mermaid_code.strip():
        return
    code_json = json.dumps(mermaid_code.strip())
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
  html,body{{margin:0;padding:8px;background:#120628;color:#e9e4ff;font-family:sans-serif;overflow:auto;}}
  #box{{display:flex;justify-content:center;align-items:center;min-height:180px;}}
  svg{{max-width:100%;height:auto;}}
</style>
</head><body>
<div id="box"><div id="m" class="mermaid"></div></div>
<script type="module">
  import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';
  const el = document.getElementById('m');
  el.textContent = {code_json};
  mermaid.initialize({{ startOnLoad: false, theme: 'dark', securityLevel: 'strict' }});
  try {{
    await mermaid.run({{ nodes: [el] }});
  }} catch (e) {{
    el.innerHTML = '<pre style="color:#ffd400;white-space:pre-wrap;"></pre>';
    el.firstChild.textContent = {code_json};
  }}
</script></body></html>"""
    render_html(html, height)


def _local_extractive_summary(section_text, section_title):
    """Zero-API fallback preview when GEMINI_API_KEY is not configured."""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in section_text.splitlines() if ln.strip() and not ln.startswith("[Page ")]
    kept = []
    for ln in lines:
        if len(ln) >= 35 and ln not in kept:
            kept.append(ln)
        if len(kept) >= 8:
            break
    bullets = "\n".join(f"- {ln}" for ln in kept) if kept else section_text[:600]
    return f"### {section_title}\n\n{bullets}"


def _guide_markdown_export(material_title, section_title, pages_label, guide):
    parts = [
        f"# {material_title}",
        f"## {section_title} ({pages_label})",
        "",
        "### Summary",
        guide.get("summary_markdown", ""),
    ]
    if guide.get("mermaid_diagram"):
        parts += ["", f"### Illustration: {guide.get('illustration_title', '')}", "```mermaid", guide["mermaid_diagram"], "```"]
    parts += ["", "### Study Guide & Worked Examples", guide.get("study_guide_markdown", "")]
    return "\n".join(parts)


def _jump_to_material_page(mid, page_num, chapter_title="", lcode="en"):
    ss[f"mat_cat_{lcode}"] = "all"
    ss[f"mat_sem_{lcode}"] = "all"
    ss["mat_q"] = ""
    ss[f"mat_choice_{lcode}"] = mid
    ss[f"pv_pg_{mid}_{lcode}"] = max(1, int(page_num))
    if chapter_title:
        ss[f"guide_prefill_{mid}"] = chapter_title


def _preview(store, m, mid, data):
    name = m["filename"].lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    if ext == "pdf":
        try:
            _, n = _pdf_page(store.dept, mid, m["uploaded_at"], 0)
            page = 1
            if n > 1:
                c1, c2 = st.columns([1, 3])
                page = c1.number_input(tr("Page"), 1, n, 1, key=f"pv_pg_{mid}_{lang()}")
                c2.markdown("<br>", unsafe_allow_html=True)
                c2.caption(trf("of {0} page(s)", n))
            png, _ = _pdf_page(store.dept, mid, m["uploaded_at"], int(page) - 1)
            st.image(png, caption=trf("Page {0}", int(page)))

            with st.expander(tr("📸 Save page screenshot(s)"), expanded=False):
                selected_pages = st.multiselect(
                    tr("Choose page(s) to save"),
                    options=list(range(1, n + 1)),
                    default=[int(page)],
                    key=f"mat_screenshot_pages_{mid}_{lang()}",
                )
                if selected_pages:
                    if len(selected_pages) == 1:
                        shot, _ = _pdf_page(store.dept, mid, m["uploaded_at"], selected_pages[0] - 1)
                        st.download_button(
                            tr("⬇️ Download page as PNG"), shot,
                            file_name=f"{Path(m['filename']).stem}_page_{selected_pages[0]}.png",
                            mime="image/png", key=f"mat_shot_png_{mid}_{selected_pages[0]}",
                            **STRETCH,
                        )
                    else:
                        shots = io.BytesIO()
                        with zipfile.ZipFile(shots, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                            for selected_page in selected_pages:
                                page_png, _ = _pdf_page(store.dept, mid, m["uploaded_at"], selected_page - 1)
                                archive.writestr(
                                    f"{Path(m['filename']).stem}_page_{selected_page}.png", page_png
                                )
                        st.download_button(
                            tr("⬇️ Download selected pages as PNGs (ZIP)"), shots.getvalue(),
                            file_name=f"{Path(m['filename']).stem}_selected_pages.zip",
                            mime="application/zip", key=f"mat_shot_zip_{mid}_{lang()}",
                            **STRETCH,
                        )
                else:
                    st.caption(tr("Select at least one page to enable downloading."))
        except Exception:
            st.warning(tr("Preview not available for this PDF (it may be password-protected or damaged). Please download it."))
        link = _material_link(store.dept, mid, m["uploaded_at"])
        if link:
            st.link_button(tr("🔗 Open the full PDF in a new tab"), link)
    elif ext in ("png", "jpg", "jpeg"):
        try:
            st.image(data, width=700)
        except Exception:
            st.warning(tr("Preview not available for this image."))
    elif ext in ("txt", "py", "csv", "json", "md"):
        st.code(data.decode("utf-8", errors="replace")[:20000], language="python" if ext == "py" else "text")
    elif ext in ("docx", "pptx"):
        text = _office_text(data, ext)
        if text:
            st.caption(tr("Showing the text only (pictures and formatting are not shown)."))
            st.code(text[:12000], language="text", wrap_lines=True)
        else:
            st.info(tr("Direct preview is not available for this file type."))
    else:
        st.info(tr("Direct preview is not available for this file type."))


def _ensure_index_ui(store, m, mid, data):
    """Return existing index or let the user trigger local indexing on demand."""
    idx = store.material_index(mid)
    if idx is not None:
        return idx
    is_ext = bool(m.get("external_url") or m.get("storage") == "external")
    if is_ext:
        st.info("This external Drive/web item has not been indexed yet. A teacher can add a chapter outline or auto-index a public link under Upload Materials → Manage.")
        return None
    if data is not None and st.button(tr("📇 Index this material for chapter search"), key=f"idx_btn_{mid}", **STRETCH):
        with st.spinner("Indexing chapters and pages…"):
            idx = _build_material_index(data, m.get("filename") or "", m.get("title") or "")
        if idx:
            store.save_material_index(mid, idx)
            st.success(f"Indexed {idx['total_pages']} page(s) and {len(idx['chapters'])} chapter(s)/section(s).")
            st.rerun()
        else:
            st.warning("Could not extract text from this file (it may be a scanned image PDF or an unsupported format).")
    return None


def _render_study_assistant(store, m, mid, idx):
    """Chapter finder + Free-Tier Gemini section summary, Mermaid illustration & worked-example guide."""
    st.markdown("---")
    st.markdown(f"### {tr('✨ Study Guide & Chapter Assistant')}")
    chapters = idx.get("chapters", [])
    total_pages = max(1, int(idx.get("total_pages") or 1))
    is_ext = bool(m.get("external_url") or m.get("storage") == "external")

    t_find, t_guide = st.tabs([tr("📑 Chapters & Topic Search"), tr("✨ Summarise, Illustrate & Examples")])

    with t_find:
        if chapters:
            with st.expander(f"📚 Chapters / Sections ({len(chapters)})", expanded=False):
                for ch in chapters:
                    c1, c2 = st.columns([3.5, 1.3])
                    c1.markdown(f"**{ch['title']}** · Pages {ch['start_page']}–{ch['end_page']}")
                    if not is_ext:
                        c2.button(
                            trf("📖 Open & Jump to Page {0}", ch["start_page"]),
                            key=f"ch_jmp_{mid}_{ch['start_page']}",
                            on_click=_jump_to_material_page,
                            args=(mid, ch["start_page"], ch["title"], lang()),
                            **STRETCH,
                        )
        q_in = st.text_input(
            tr("Search inside this material"),
            placeholder=tr("Type a topic, keyword, or concept (e.g. Gauss law, recursion, photosynthesis)"),
            key=f"mat_in_q_{mid}",
        ).strip()
        if q_in:
            hits = _search_material_index(idx, q_in)
            if not hits:
                st.warning(tr("No indexed content matches that topic yet. Try simpler keywords or index unindexed books below."))
            else:
                for i, h in enumerate(hits):
                    with st.container(border=True):
                        st.markdown(f"**{h['chapter']}** · Page {h['page']}")
                        st.caption(h["snippet"])
                        if not is_ext:
                            st.button(
                                trf("📖 Open & Jump to Page {0}", h["page"]),
                                key=f"in_jmp_{mid}_{i}_{h['page']}",
                                on_click=_jump_to_material_page,
                                args=(mid, h["page"], h["chapter"], lang()),
                            )

    with t_guide:
        mode = "chapter"
        if chapters:
            ch_labels = [f"{c['title']} (pp. {c['start_page']}–{c['end_page']})" for c in chapters]
            prefill = ss.get(f"guide_prefill_{mid}")
            def_idx = next((i for i, c in enumerate(chapters) if c["title"] == prefill), 0)
            pick_mode = st.radio("Select by", [tr("Choose chapter or section"), tr("Custom page range")],
                                 horizontal=True, key=f"sg_mode_{mid}_{lang()}")
            if pick_mode == tr("Choose chapter or section"):
                sel_label = st.selectbox(tr("Choose chapter or section"), ch_labels, index=def_idx, key=f"sg_ch_{mid}_{lang()}")
                ch = chapters[ch_labels.index(sel_label)]
                sp, ep, sec_title = ch["start_page"], ch["end_page"], ch["title"]
            else:
                mode = "range"
        if not chapters or mode == "range":
            c1, c2 = st.columns(2)
            sp = int(c1.number_input(tr("Start page"), 1, total_pages, 1, key=f"sg_sp_{mid}"))
            ep = int(c2.number_input(tr("End page"), sp, total_pages, min(total_pages, sp + 9), key=f"sg_ep_{mid}"))
            sec_title = f"Pages {sp}–{ep}"

        guide_key = hashlib.sha1(f"{sec_title}|{sp}|{ep}|{lang()}".encode("utf-8")).hexdigest()[:16]
        cached = store.study_guide(mid, guide_key)
        section_text = _get_section_text(idx, sp, ep)

        if not section_text.strip():
            st.warning("No readable text is indexed for this page range.")
            return

        if cached:
            st.caption(f"Loaded saved study guide ({cached.get('created_at', '')[:16]} · {cached.get('model', 'cached')} — 0 API calls used)")
        elif not _has_ai_key():
            st.info(
                "To unlock AI summaries, Mermaid diagrams, and worked examples, "
                "add `OPENROUTER_API_KEY` or `GEMINI_API_KEY` to Streamlit Secrets. "
                "Showing a local extractive preview below in the meantime."
            )
            st.markdown(_local_extractive_summary(section_text, sec_title))

        btn_label = "🔄 Regenerate Study Guide" if cached else tr("✨ Generate Summary, Illustration & Guide")
        if _has_ai_key() and st.button(btn_label, type="primary", key=f"sg_go_{mid}_{guide_key}", **STRETCH):
            wait = GUIDE_COOLDOWN_SEC - (time.time() - ss.get("sg_last_call", 0))
            if wait > 0:
                st.warning(f"Please wait {int(wait) + 1}s before generating another uncached guide (protects the Free Tier quota).")
            else:
                try:
                    with st.spinner(tr("Generating summary, illustration and worked examples…")):
                        guide = _generate_study_guide(m["title"], sec_title, section_text, out_lang=lang())
                    store.save_study_guide(mid, guide_key, guide)
                    ss["sg_last_call"] = time.time()
                    cached = guide
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

        if cached:
            st.markdown(f"#### {tr('📝 Section Summary')}")
            st.markdown(cached.get("summary_markdown") or "")
            if cached.get("mermaid_diagram"):
                st.markdown(f"#### {tr('🎨 Conceptual Illustration')}: {cached.get('illustration_title', sec_title)}")
                _render_mermaid(cached["mermaid_diagram"], height=390)
                with st.expander("View diagram code (Mermaid)", expanded=False):
                    st.code(cached["mermaid_diagram"], language="mermaid")
            st.markdown(f"#### {tr('📘 Study Guide & Worked Examples')}")
            st.markdown(cached.get("study_guide_markdown") or "")
            md_blob = _guide_markdown_export(m["title"], sec_title, f"Pages {sp}–{ep}", cached)
            st.download_button(
                tr("📥 Download Study Guide (.md)"),
                md_blob.encode("utf-8"),
                file_name=f"{slugify(m['title'])}_{slugify(sec_title)[:30]}_guide.md",
                mime="text/markdown",
                key=f"sg_dl_{mid}_{guide_key}",
                **STRETCH,
            )


# ------------------------------------------------------------------ students (and everyone): browse + search + download
def render_study_materials(store):
    banner(tr("📚 Study Materials & Syllabus"),
           trf("Department of {0} — pick a folder, choose a material and download", store.dept))
    mats = store.materials()
    if not mats:
        st.info(tr("No study materials have been uploaded for this department yet. Please check back later."))
        return

    c1, c2, c3 = st.columns([2, 1.4, 2])
    cat = c1.selectbox(tr("Folder"), ["all"] + list(MATERIAL_CATEGORIES), key=f"mat_cat_{lang()}",
                       format_func=lambda c: tr("All folders") if c == "all" else "📁 " + _cat_label(c))
    sem = c2.selectbox(tr("Semester"), ["all"] + SEMESTERS, key=f"mat_sem_{lang()}",
                       format_func=lambda c: tr("All semesters") if c == "all" else _sem_label(c))
    q = c3.text_input(tr("Search title or subject"), key="mat_q").strip().lower()

    shown = [m for m in mats
             if (cat == "all" or m["category"] == cat) and (sem == "all" or m["semester"] == sem)
             and (not q or q in m["title"].lower() or q in m.get("subject", "").lower())]
    st.caption(trf("{0} material(s) found", len(shown)))

    # Global inside-book chapter & topic search
    with st.expander(tr("🔎 Find a Chapter or Topic Inside Books & Materials"), expanded=False):
        s_col1, s_col2 = st.columns([3, 1.5])
        topic_q = s_col1.text_input(
            tr("Type a topic, keyword, or concept (e.g. Gauss law, recursion, photosynthesis)"),
            key="mat_global_topic_q",
        ).strip()
        all_folders = s_col2.checkbox(tr("Search across all folders"), value=True, key="mat_global_all_folders")
        if topic_q:
            pool = mats if all_folders else shown
            indexes = store.all_material_indexes()
            global_hits = []
            for item in pool:
                idx_doc = indexes.get(item["id"])
                if not idx_doc:
                    continue
                for h in _search_material_index(idx_doc, topic_q, max_hits=3):
                    global_hits.append((item, h))
            global_hits.sort(key=lambda pair: -pair[1]["score"])
            if not global_hits:
                st.info(tr("No indexed content matches that topic yet. Try simpler keywords or index unindexed books below."))
            else:
                for k_i, (item, h) in enumerate(global_hits[:12]):
                    with st.container(border=True):
                        st.markdown(f"**{item['title']}** ({_cat_label(item['category'])}) › **{h['chapter']}** · Page {h['page']}")
                        st.caption(h["snippet"])
                        st.button(
                            trf("📖 Open & Jump to Page {0}", h["page"]),
                            key=f"g_jmp_{item['id']}_{k_i}_{h['page']}",
                            on_click=_jump_to_material_page,
                            args=(item["id"], h["page"], h["chapter"], lang()),
                        )

    if not shown:
        st.warning(tr("Nothing matches your filters."))
        return

    show_df(pd.DataFrame([{
        "Title": m["title"], "Folder": _cat_label(m["category"]), "Subject / Paper": m.get("subject", ""),
        "Semester": _sem_label(m["semester"]), "Size": _fmt_size(m["size"]), "Uploaded": m["uploaded_at"][:10],
    } for m in shown]))

    by_id = {m["id"]: m for m in shown}
    # Ensure programmatic jump (e.g. from Search All Folders or Library) stays valid in selectbox
    sel_key = f"mat_choice_{lang()}"
    if ss.get(sel_key) not in by_id:
        ss[sel_key] = next(iter(by_id))
    mid = st.selectbox(tr("Choose a material to download"), list(by_id), key=sel_key,
                       format_func=lambda i: f"{by_id[i]['title']}  ·  {_cat_label(by_id[i]['category'])}")
    m = by_id[mid]
    st.markdown("### " + m["title"])
    st.caption(trf("📁 {0} › {1}", store.dept, _cat_label(m["category"])))
    if m.get("subject"):
        st.markdown(trf("**Subject / Paper:** {0}", m["subject"]))
    if m.get("description"):
        st.info(m["description"])
    st.caption(trf("Uploaded by {0} on {1} · {2}", m.get("uploaded_by", "-"), m["uploaded_at"],
                   tr("External link") if m.get("external_url") or m.get("storage") == "external" else _fmt_size(m["size"])))

    data = None
    if m.get("external_url") or m.get("storage") == "external":
        ext_url = m.get("external_url") or "#"
        is_video = m.get("category") == "videos" or any(
            h in ext_url.lower() for h in ("youtube.com", "youtu.be", "vimeo.com")
        )
        if is_video:
            st.info(tr("This item is an external video link (such as YouTube)."))
            if "youtube.com" in ext_url.lower() or "youtu.be" in ext_url.lower():
                try:
                    st.video(ext_url)
                except Exception:
                    pass
            st.link_button(tr("🎬 Watch Video"), ext_url, **STRETCH)
        else:
            st.info(tr("This item is stored on Google Drive (or another external site). Nothing large is kept in the college portal database."))
            st.link_button(tr("Open on Google Drive / external site"), ext_url, **STRETCH)
    else:
        data = _material_bytes(store.dept, mid, m["uploaded_at"])
        if data is None:
            st.warning(tr("File is missing in storage."))
        else:
            with st.expander(tr("🔍 Preview Material"), expanded=True):
                _preview(store, m, mid, data)
        st.download_button(trf("⬇️ Download {0}", m["filename"]), data, file_name=m["filename"],
                           key=f"dlm_file_{mid}_{m.get('path', '')}", **STRETCH)

    idx_doc = _ensure_index_ui(store, m, mid, data)
    if idx_doc:
        _render_study_assistant(store, m, mid, idx_doc)


# ------------------------------------------------------------------ teachers / admin: upload + manage
def render_materials_manager(store, user):
    banner(tr("📤 Upload Study Materials"),
           trf("Department of {0} — add syllabus, notes and other materials to this department's folders", store.dept))
    if "mat_ok" in ss:
        n, cat = ss.pop("mat_ok")
        st.success(trf("Uploaded {0} file(s) to the “{1}” folder.", n, _cat_label(cat)))
    if "mat_msg" in ss:
        st.success(tr(ss.pop("mat_msg")))
    t_up, t_video, t_link, t_manage = st.tabs([
        tr("File upload (uses Supabase space — keep small)"),
        tr("🎬 Video link (YouTube)"),
        tr("🔗 Google Drive / external link"),
        tr("🗂️ Manage uploaded files"),
    ])
    st.caption(tr("Link materials use almost no Supabase storage. Prefer Drive links for books, large PYQs and scanned registers."))

    with t_up:
        st.caption(trf("Files are saved only in the {0} department's own folders — other departments never see them.", store.dept))
        ver = ss.setdefault("mat_ver", 0)
        with st.form(f"mat_upload_{ver}"):
            cat = st.selectbox(tr("Folder (category)"), list(MATERIAL_CATEGORIES),
                               format_func=lambda c: "📁 " + _cat_label(c), key="mat_up_cat")
            title = st.text_input(tr("Title (optional if you upload several files)"), key="mat_up_title")
            c1, c2 = st.columns(2)
            subject = c1.text_input(tr("Subject / Paper (optional)"), placeholder=tr("e.g. Mechanics · PHYS-101"), key="mat_up_subj")
            sem = c2.selectbox(tr("Semester"), SEMESTERS, format_func=_sem_label, key="mat_up_sem")
            desc = st.text_area(tr("Description (optional)"), key="mat_up_desc")
            files = st.file_uploader(tr("Choose file(s) to upload"), type=MATERIAL_EXTS, accept_multiple_files=True)
            go = st.form_submit_button(tr("⬆️ Upload"), **STRETCH)
        st.caption(trf("Allowed: PDF, Word, PowerPoint, Excel, text, images, ZIP · max {0} MB per file", MAX_MATERIAL_MB))
        if go:
            if not files:
                st.error(tr("Please choose at least one file."))
            else:
                done = 0
                for f in files:
                    ext = Path(f.name).suffix.lower().lstrip(".")
                    if ext not in MATERIAL_EXTS:
                        st.error(trf("'{0}': file type not allowed.", f.name))
                    elif f.size > MAX_MATERIAL_MB * 1024 * 1024:
                        st.error(trf("'{0}' is larger than {1} MB and was skipped.", f.name, MAX_MATERIAL_MB))
                    else:
                        stem = Path(f.name).stem
                        name = (title.strip() if title.strip() and len(files) == 1
                                else f"{title.strip()} – {stem}" if title.strip() else stem)
                        raw_bytes = f.getvalue()
                        mid = store.add_material({"title": name, "category": cat, "subject": subject.strip(),
                                                  "semester": sem, "description": desc.strip(),
                                                  "uploaded_by": user["username"]}, f.name, raw_bytes)
                        try:
                            idx_doc = _build_material_index(raw_bytes, f.name, name)
                            if idx_doc:
                                store.save_material_index(mid, idx_doc)
                        except Exception:
                            pass
                        done += 1
                if done:
                    ss["mat_ok"] = (done, cat)
                    ss["mat_ver"] = ver + 1
                    st.rerun()

    with t_video:
        st.markdown(tr("Add video link (YouTube / external)"))
        st.caption(tr("Paste a YouTube or video link. Only the link is saved in the portal (uses no storage space)."))
        with st.form("mat_video_form"):
            v_title = st.text_input(tr("Title"), key="mat_vid_title")
            vc1, vc2 = st.columns(2)
            v_subject = vc1.text_input(tr("Subject / Paper (optional)"), key="mat_vid_subj")
            v_sem = vc2.selectbox(tr("Semester"), SEMESTERS, format_func=_sem_label, key="mat_vid_sem")
            v_desc = st.text_area(tr("Description (optional)"), key="mat_vid_desc")
            v_url = st.text_input(tr("YouTube / video link"),
                                  placeholder="https://www.youtube.com/watch?v=... or https://youtu.be/...",
                                  key="mat_vid_url")
            go_vid = st.form_submit_button(tr("Add video link"), type="primary", **STRETCH)
        if go_vid:
            v_url = (v_url or "").strip()
            if not v_title.strip():
                st.error(tr("Title") + " — required")
            elif not (v_url.startswith("http://") or v_url.startswith("https://")):
                st.error(tr("Please paste a valid http(s) link."))
            else:
                mid = store.add_material_link(
                    {
                        "title": v_title.strip(),
                        "category": "videos",
                        "subject": (v_subject or "").strip(),
                        "semester": v_sem,
                        "description": (v_desc or "").strip(),
                        "uploaded_by": user.get("username", ""),
                    },
                    v_url,
                    user_name=user.get("username", ""),
                )
                audit("material_video_added", user["username"], f"{store.dept}/{mid}")
                ss["mat_msg"] = "Video link saved in the “Videos” folder."
                st.rerun()

    with t_link:
        st.markdown(tr("Add material by Google Drive link"))
        st.caption(tr("Paste a shareable Google Drive (or any) link. The file stays on Drive — only the link is stored here (saves Supabase space)."))
        with st.form("mat_link_form"):
            cat = st.selectbox(tr("Folder (category)"), list(MATERIAL_CATEGORIES),
                               format_func=lambda c: "📁 " + _cat_label(c), key="mat_link_cat")
            title = st.text_input(tr("Title"), key="mat_link_title")
            c1, c2 = st.columns(2)
            subject = c1.text_input(tr("Subject / Paper (optional)"), key="mat_link_subj")
            sem = c2.selectbox(tr("Semester"), SEMESTERS, format_func=_sem_label, key="mat_link_sem")
            desc = st.text_area(tr("Description (optional)"), key="mat_link_desc")
            url = st.text_input(tr("Shareable link (Google Drive, OneDrive, etc.)"),
                                placeholder=tr("https://drive.google.com/file/d/..."), key="mat_link_url")
            outline = st.text_area(
                tr("Chapter / Topic Outline (optional — helps students search Drive books)"),
                placeholder=tr("One per line, e.g. Ch 1 (pp. 1-24): Electrostatics, Gauss Law"),
                height=100,
                key="mat_link_outline",
            )
            auto_idx = st.checkbox(
                trf("Try auto-indexing public Drive/web file (under {0} MB)", MAX_MATERIAL_MB),
                value=True,
                key="mat_link_autoidx",
            )
            go_link = st.form_submit_button(tr("Add link"), type="primary", **STRETCH)
        if go_link:
            url = (url or "").strip()
            if not title.strip():
                st.error(tr("Title") + " — required")
            elif not (url.startswith("http://") or url.startswith("https://")):
                st.error(tr("Please paste a valid http(s) link."))
            else:
                mid = store.add_material_link(
                    {
                        "title": title.strip(),
                        "category": cat,
                        "subject": (subject or "").strip(),
                        "semester": sem,
                        "description": (desc or "").strip(),
                        "uploaded_by": user.get("username", ""),
                    },
                    url,
                    user_name=user.get("username", ""),
                )
                idx_doc = None
                if auto_idx:
                    raw_bytes, ext = _try_fetch_external_material(url)
                    if raw_bytes:
                        idx_doc = _build_material_index(raw_bytes, f"{title.strip()}.{ext}", title.strip())
                if idx_doc is None and outline.strip():
                    idx_doc = _parse_manual_toc_index(outline, title.strip())
                if idx_doc:
                    store.save_material_index(mid, idx_doc)
                audit("material_link_added", user["username"], f"{store.dept}/{mid}")
                ss["mat_msg"] = "Link saved. Students will open it on Google Drive."
                st.rerun()

    with t_manage:
        mats = store.materials()
        if not mats:
            st.info(tr("No materials uploaded yet."))
            return
        indexes = store.all_material_indexes()
        st.metric(tr("Files in this department"), len(mats))
        show_df(pd.DataFrame([{
            "ID": m["id"], "Title": m["title"], "Folder": _cat_label(m["category"]),
            "Semester": _sem_label(m["semester"]), "Size": _fmt_size(m["size"]),
            "Indexed": (f"{indexes[m['id']]['total_pages']}p / {len(indexes[m['id']]['chapters'])}ch"
                        if m["id"] in indexes else "No"),
            "Uploaded": m["uploaded_at"][:10],
        } for m in mats]))
        by_id = {m["id"]: m for m in mats}
        mid = st.selectbox(tr("Select material"), list(by_id), key="mat_edit_sel",
                           format_func=lambda i: f"{i} · {by_id[i]['title']}")
        m = by_id[mid]
        st.caption(tr("To move a file to another folder, delete it and upload it again."))
        with st.form(f"mat_edit_{mid}"):
            e_title = st.text_input(tr("Title"), value=m["title"])
            e_subject = st.text_input(tr("Subject / Paper (optional)"), value=m.get("subject", ""))
            e_sem = st.selectbox(tr("Semester"), SEMESTERS, index=SEMESTERS.index(m["semester"]),
                                 format_func=_sem_label)
            e_desc = st.text_area(tr("Description (optional)"), value=m.get("description", ""))
            a, b = st.columns(2)
            save = a.form_submit_button(tr("💾 Save changes"), **STRETCH)
            confirm = b.checkbox(tr("Confirm deletion"))
            delete = b.form_submit_button(tr("🗑️ Delete"), **STRETCH)
        if save:
            if not e_title.strip():
                st.error(tr("Title cannot be empty."))
            else:
                store.update_material(mid, {"title": e_title.strip(), "subject": e_subject.strip(),
                                            "semester": e_sem, "description": e_desc.strip()})
                ss["mat_msg"] = "Updated."
                st.rerun()
        if delete:
            if confirm:
                store.delete_material(mid)
                ss["mat_msg"] = "Deleted."
                st.rerun()
            else:
                st.warning(tr("Tick **Confirm deletion** first."))

        with st.expander("📇 Search Index & AI Study Guide Cache", expanded=False):
            c_idx1, c_idx2 = st.columns(2)
            if c_idx1.button("🔄 Rebuild Search Index", key=f"reidx_{mid}", **STRETCH):
                idx_doc = None
                if m.get("external_url") or m.get("storage") == "external":
                    raw_bytes, ext = _try_fetch_external_material(m.get("external_url") or "")
                    if raw_bytes:
                        idx_doc = _build_material_index(raw_bytes, f"{m['title']}.{ext}", m["title"])
                else:
                    raw_bytes = store.read_material(mid)
                    if raw_bytes:
                        idx_doc = _build_material_index(raw_bytes, m.get("filename") or "", m["title"])
                if idx_doc:
                    store.save_material_index(mid, idx_doc)
                    st.success(f"Indexed {idx_doc['total_pages']} page(s) and {len(idx_doc['chapters'])} chapter(s).")
                    st.rerun()
                else:
                    st.warning("Automatic text extraction returned nothing. Paste a chapter outline below instead.")
            if c_idx2.button("🧹 Clear Cached AI Study Guides", key=f"clrgd_{mid}", **STRETCH):
                store.delete_material_guides(mid)
                st.success("Cleared cached AI guides for this material.")
            manual_outline = st.text_area(
                tr("Chapter / Topic Outline (optional — helps students search Drive books)"),
                placeholder=tr("One per line, e.g. Ch 1 (pp. 1-24): Electrostatics, Gauss Law"),
                key=f"man_out_{mid}",
            )
            if st.button("💾 Save Manual Chapter Outline", key=f"sav_out_{mid}"):
                idx_doc = _parse_manual_toc_index(manual_outline, m["title"])
                if idx_doc:
                    store.save_material_index(mid, idx_doc)
                    st.success(f"Saved {len(idx_doc['chapters'])} chapter(s) to search index.")
                    st.rerun()
                else:
                    st.warning("Enter at least one chapter line.")
