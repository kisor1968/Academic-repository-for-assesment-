"""Departmental portal - report."""
import base64
import io
import os
import re
import tempfile
from html import escape as html_escape
from pathlib import Path
from xml.sax.saxutils import escape
from portal.config import (
    BASE_DIR,
    INSTITUTION_ADDRESS,
    INSTITUTION_NAME,
    LOGO_FILES,
    QUESTION_TYPES,
)
from portal.translations_bn import DEPT_BN
from portal.grading import totals
from portal.auth import person_name


# ======================================================================
# REPORT — Official report-card PDF (ReportLab).
# ======================================================================
_FONT_CANDIDATES = [
    "C:/Windows/Fonts/Nirmala.ttc",                      # Windows: Latin + Bengali/Devanagari
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",   # Linux (fonts-freefont-ttf): Latin + Bengali
    "/usr/share/fonts/truetype/noto/NotoSansBengali-Regular.ttf",
    "C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial Unicode.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
]


def _register_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                pdfmetrics.registerFont(TTFont("PortalSans", path, subfontIndex=0) if path.endswith(".ttc") else TTFont("PortalSans", path))
                return "PortalSans", True
            except Exception:
                continue
    return "Helvetica", False


# ---- LaTeX in report cards: $...$ and $$...$$ are drawn as real maths (free: matplotlib mathtext / KaTeX) ----
_MATH_RX = re.compile(r"\$\$(.+?)\$\$|\$(?=\S)([^$\n]+?)(?<=\S)\$(?!\d)", re.S)


def _split_math(text):
    """Split text into [('text'|'inline'|'display', value)]. A lone $ (e.g. a price or a typo) stays plain text."""
    text = str(text if text is not None else "")
    out, pos = [], 0
    for m in _MATH_RX.finditer(text):
        if m.start() > pos:
            out.append(("text", text[pos:m.start()]))
        out.append(("display", m.group(1).strip()) if m.group(1) is not None else ("inline", m.group(2)))
        pos = m.end()
    if pos < len(text):
        out.append(("text", text[pos:]))
    return out


def _truncate_math(text, limit):
    """Shorten text to about `limit` characters without ever cutting a formula in half. -> (parts, was_cut)
    A formula is drawn compactly, so it is counted as a few characters only (not its LaTeX length)."""
    parts = _split_math(text)
    cost = lambda kind, val: len(val) if kind == "text" else (25 if kind == "display" else 8)
    if any(k != "text" for k, _ in parts):
        limit += 45        # a question with formulas gets a little more room so its equation is not dropped
    if sum(cost(k, v) for k, v in parts) <= limit:
        return parts, False
    out, used = [], 0
    for kind, val in parts:
        c = cost(kind, val)
        if kind == "text":
            room = limit - used
            if c <= room:
                out.append((kind, val))
                used += c
            else:
                out.append((kind, val[:max(room, 0)].rstrip()))
                return out, True
        else:
            if out and used + c > limit:
                return out, True
            out.append((kind, val))
            used += c
    return out, False


def _mathtext_ready(tex):
    """Map common LaTeX to what matplotlib's mathtext understands."""
    tex = tex.strip()
    for a, b in ((r"\dfrac", r"\frac"), (r"\tfrac", r"\frac"), (r"\displaystyle", ""), (r"\textstyle", ""),
                 (r"\text{", r"\mathrm{"), (r"\textbf{", r"\mathbf{"), (r"\operatorname{", r"\mathrm{"),
                 (r"\le ", r"\leq "), (r"\ge ", r"\geq "), (r"\ne ", r"\neq "), (r"\dots", r"\ldots"),
                 (r"\cdots", r"\ldots"), (r"\limits", ""), ("\n", " ")):
        tex = tex.replace(a, b)
    return tex


def _math_img_tag(tex, display, size_pt, tmpdir, cache, max_w):
    """Return a ReportLab <img/> tag for one formula, or None when it cannot be drawn (caller prints the raw LaTeX)."""
    key = (tex, display, size_pt, int(max_w))
    if key in cache:
        return cache[key]
    tag = None
    try:
        import numpy as np
        from matplotlib.font_manager import FontProperties
        from matplotlib.mathtext import MathTextParser
        from PIL import Image
        dpi = 300
        size = size_pt + (1.5 if display else 0)
        r = MathTextParser("agg").parse("$" + _mathtext_ready(tex) + "$", dpi, FontProperties(size=size))
        alpha = np.asarray(r.image, dtype=np.uint8)
        rgba = np.zeros(alpha.shape + (4,), dtype=np.uint8)
        rgba[..., 3] = alpha                                  # black ink, transparent paper
        path = os.path.join(tmpdir, f"m{len(cache)}.png")
        Image.fromarray(rgba, "RGBA").save(path)
        w, h, d = r.width * 72.0 / dpi, r.height * 72.0 / dpi, r.depth * 72.0 / dpi
        if w > max_w:
            k = max_w / w
            w, h, d = w * k, h * k, d * k
        tag = f'<img src="{path}" width="{w:.2f}" height="{h:.2f}" valign="{-d:.2f}"/>'
        if display:
            tag = "<br/>" + tag + "<br/>"
    except Exception:
        tag = None
    cache[key] = tag
    return tag


def _logo_path():
    return next((p for p in (BASE_DIR / n for n in LOGO_FILES) if p.exists()), None)


def _pdf_logo(size):
    """Page callback: draw the college logo in the top-left corner, inside a square of `size` points."""
    def draw(canvas, doc):
        path = _logo_path()
        if path:
            try:
                top = doc.pagesize[1] - doc.topMargin
                canvas.drawImage(str(path), doc.leftMargin, top - size, width=size, height=size,
                                 preserveAspectRatio=True, anchor="nw", mask="auto")
            except Exception:
                pass        # an unreadable logo file must not stop the PDF from being made
    return draw


def build_report_pdf(sub, dept):
    """Return the report card of a (finalised) submission as PDF bytes."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

    font, unicode_ok = _register_font()

    def clean(text):
        text = str(text if text is not None else "")
        if not unicode_ok:
            text = text.encode("latin-1", "replace").decode("latin-1")
        return escape(text)

    navy, violet = colors.HexColor("#1b0a3d"), colors.HexColor("#7b2ff7")
    title = ParagraphStyle("t", fontName=font, fontSize=18, leading=22, textColor=navy, alignment=1)
    sub_t = ParagraphStyle("s", fontName=font, fontSize=11, leading=14, textColor=violet, alignment=1)
    body = ParagraphStyle("b", fontName=font, fontSize=9, leading=12, autoLeading="max")
    h2 = ParagraphStyle("h", fontName=font, fontSize=11, leading=14, textColor=navy, spaceBefore=8, spaceAfter=4)

    t = totals(sub)
    _tmp = tempfile.TemporaryDirectory()
    _math_cache = {}

    def rich(text, max_w, limit=None):
        """Escape text for ReportLab and draw $...$ / $$...$$ as real maths images."""
        parts, cut = _truncate_math(text, limit) if limit else (_split_math(text), False)
        out = ""
        for kind, val in parts:
            if kind == "text":
                out += clean(val)
                continue
            img = _math_img_tag(val, kind == "display", 9, _tmp.name, _math_cache, max_w)
            out += img if img else clean(("$$" + val + "$$") if kind == "display" else ("$" + val + "$"))
        return out + ("…" if cut else "")

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"Report Card {sub['submission_id']}")
    story = [
        Paragraph(clean(INSTITUTION_NAME), title),
        Paragraph(clean(INSTITUTION_ADDRESS), ParagraphStyle("addr", parent=body, alignment=1, textColor=colors.grey)),
        Spacer(1, 1 * mm),
        Paragraph(f"Department of {clean(dept)}", sub_t),
        Spacer(1, 3 * mm),
        Paragraph("<b>OFFICIAL REPORT CARD</b>", ParagraphStyle("c", parent=sub_t, fontSize=14, textColor=navy)),
        Spacer(1, 5 * mm),
    ]

    info = [
        ["Student Name", clean(sub["student_name"]), "Roll No.", clean(sub["roll_no"])],
        ["Submission ID", clean(sub["submission_id"]), "Report ID", f"RC-{clean(sub['submission_id'])}"],
        ["Submitted", clean(sub["timestamp"]), "Evaluated", clean(sub.get("evaluated_at", "-"))],
        ["Evaluator", clean(person_name(dept, sub.get("evaluated_by", "-"), sub.get("evaluated_by_name"))), "Department", clean(dept)],
        ["Assessment", clean(sub.get("test_title") or "-"), "", ""],
    ]
    it = Table([[Paragraph(f"<b>{a}</b>" if i % 2 == 0 else a, body) for i, a in enumerate(row)] for row in info],
               colWidths=[30 * mm, 55 * mm, 28 * mm, 55 * mm])
    it.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#b9a8e8")),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#efe9ff")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#efe9ff")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story += [it, Paragraph("Marks Statement", h2)]

    rows = [["Q.No", "Question / Topic", "Type", "Max", "Awarded", "Faculty Remark"]]
    for q in sub["paper"]:
        qid = str(q["id"])
        topic = rich(q["question"], 146, limit=110)
        if q.get("identifier"):
            topic = f"<b>{clean(q['identifier'])}</b><br/>{topic}"
        awarded = min(float(sub["marks"].get(qid, 0) or 0), float(q["max_marks"]))
        rows.append([
            Paragraph(clean(q["number"]), body), Paragraph(topic, body),
            Paragraph(clean(QUESTION_TYPES.get(q["type"], q["type"]).split(" ")[0]), body),
            f"{q['max_marks']:.1f}", f"{awarded:.1f}",
            Paragraph(rich(sub.get("remarks", {}).get(qid, ""), 112), body),
        ])
    rows.append(["", Paragraph("<b>TOTAL</b>", body), "", f"{t['max']:g}", f"{t['obtained']:g}", ""])
    mt = Table(rows, colWidths=[12 * mm, 58 * mm, 25 * mm, 12 * mm, 17 * mm, 46 * mm], repeatRows=1)
    mt.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font), ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), navy), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#b9a8e8")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#f7f3ff")]),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#efe9ff")),
        ("ALIGN", (3, 0), (4, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story += [mt, Spacer(1, 5 * mm)]

    res_col = colors.HexColor("#0a8f5a") if t["passed"] else colors.HexColor("#c0143c")
    summ = Table([[
        Paragraph(f"<b>Total</b><br/>{t['obtained']:g} / {t['max']:g}", body),
        Paragraph(f"<b>Percentage</b><br/>{t['percent']:.2f}%", body),
        Paragraph(f"<b>Grade</b><br/>{clean(t['grade'])} ({clean(t['grade_desc'])})", body),
        Paragraph(f"<b>Result</b><br/><font color='{res_col.hexval()}'><b>{'PASS' if t['passed'] else 'FAIL'}</b></font>", body),
    ]], colWidths=[43 * mm] * 4)
    summ.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.2, violet), ("INNERGRID", (0, 0), (-1, -1), .4, violet),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f7f3ff")),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(summ)

    if sub.get("overall_feedback"):
        story += [Paragraph("Overall Feedback", h2), Paragraph(rich(sub["overall_feedback"], 470), body)]

    sig = Table([["", ""], ["Evaluator's Signature", "Head of Department"]], colWidths=[85 * mm, 85 * mm], rowHeights=[16 * mm, 6 * mm])
    sig.setStyle(TableStyle([("LINEABOVE", (0, 1), (0, 1), .6, colors.black), ("LINEABOVE", (1, 1), (1, 1), .6, colors.black),
                             ("FONTNAME", (0, 0), (-1, -1), font), ("FONTSIZE", (0, 0), (-1, -1), 8),
                             ("ALIGN", (0, 0), (-1, -1), "CENTER")]))
    story += [Spacer(1, 12 * mm), sig, Spacer(1, 4 * mm),
              Paragraph("<i>This is a computer-generated report card issued after faculty evaluation was finalised.</i>",
                        ParagraphStyle("f", parent=body, fontSize=7, alignment=1, textColor=colors.grey))]
    try:
        doc.build(story, onFirstPage=_pdf_logo(22 * mm))
    finally:
        _tmp.cleanup()
    return buf.getvalue()


def build_report_html(sub, dept):
    """Bilingual (English / বাংলা) report card as a printable HTML page. Browsers draw Bengali correctly."""
    e = html_escape
    t = totals(sub)
    bn_dept = DEPT_BN.get(dept, "")

    def lab(en, bn):
        return f"{e(en)} <span class='bn'>/ {e(bn)}</span>"

    def rich(text, limit=None):
        """Escape text; wrap $...$ / $$...$$ so KaTeX (loaded below) draws them as real maths."""
        parts, cut = _truncate_math(text, limit) if limit else (_split_math(text), False)
        out = ""
        for kind, val in parts:
            if kind == "text":
                out += e(val)
            else:
                raw = ("$$" + val + "$$") if kind == "display" else ("$" + val + "$")
                out += f"<span class=\"tex{' disp' if kind == 'display' else ''}\" data-tex=\"{e(val)}\">{e(raw)}</span>"
        return out + ("…" if cut else "")

    info = [
        (lab("Student Name", "শিক্ষার্থীর নাম"), e(sub["student_name"]), lab("Roll No.", "রোল নং"), e(sub["roll_no"])),
        (lab("Submission ID", "জমার আইডি"), e(sub["submission_id"]), lab("Report ID", "রিপোর্ট আইডি"), "RC-" + e(sub["submission_id"])),
        (lab("Submitted", "জমা দেওয়ার সময়"), e(sub["timestamp"]), lab("Evaluated", "মূল্যায়নের সময়"), e(sub.get("evaluated_at", "-"))),
        (lab("Evaluator", "মূল্যায়নকারী"), e(person_name(dept, sub.get("evaluated_by", "-"), sub.get("evaluated_by_name"))), lab("Department", "বিভাগ"), e(dept) + (f" / {e(bn_dept)}" if bn_dept else "")),
        (lab("Assessment", "মূল্যায়নের নাম"), e(sub.get("test_title") or "-"), "", ""),
    ]
    info_rows = "".join(f"<tr><th>{a}</th><td>{b}</td><th>{c}</th><td>{d}</td></tr>" for a, b, c, d in info)

    rows = ""
    for q in sub["paper"]:
        qid = str(q["id"])
        got = min(float(sub["marks"].get(qid, 0) or 0), float(q["max_marks"]))
        topic = (f"<b>{e(q['identifier'])}</b><br>" if q.get("identifier") else "") + rich(q["question"], 160)
        rows += (f"<tr><td>{e(q['number'])}</td><td>{topic}</td><td>{e(q['type'].upper())}</td>"
                 f"<td class='c'>{q['max_marks']:.1f}</td><td class='c'>{got:.1f}</td><td>{rich(sub.get('remarks', {}).get(qid, ''))}</td></tr>")
    rows += (f"<tr class='tot'><td></td><td><b>{lab('TOTAL', 'মোট')}</b></td><td></td>"
             f"<td class='c'>{t['max']:g}</td><td class='c'>{t['obtained']:g}</td><td></td></tr>")
    result = "<b class='ok'>PASS / পাস</b>" if t["passed"] else "<b class='bad'>FAIL / ফেল</b>"
    feedback = (f"<h3>{lab('Overall Feedback', 'সামগ্রিক মন্তব্য')}</h3><p>{rich(sub['overall_feedback'])}</p>" if sub.get("overall_feedback") else "")

    logo, path = "", _logo_path()
    if path:        # embedded, so the downloaded file still shows it offline
        kind = "png" if path.suffix.lower() == ".png" else "jpeg"
        data = base64.b64encode(path.read_bytes()).decode()
        logo = f'<img class="logo" alt="College logo" src="data:image/{kind};base64,{data}">'

    return f"""<!DOCTYPE html><html lang="bn"><head><meta charset="utf-8">
<title>Report Card {e(sub['submission_id'])}</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/KaTeX/0.16.9/katex.min.css">
<style>
 .tex.disp {{ display:block; text-align:center; margin:4px 0; }}
 @page {{ size: A4; margin: 14mm; }}
 .head {{ position:relative; padding:0 90px; min-height:80px; }} .logo {{ position:absolute; left:0; top:0; width:80px; height:80px; object-fit:contain; object-position:left top; }}
 body {{ font-family: 'Noto Sans Bengali','Nirmala UI','Vrinda','Segoe UI',Arial,sans-serif; color:#1b0a3d; max-width:190mm; margin:0 auto; padding:10px; }}
 h1 {{ text-align:center; margin:0; font-size:22px; }} .addr {{ text-align:center; color:#666; font-size:12px; }}
 h2 {{ text-align:center; color:#7b2ff7; font-size:15px; margin:6px 0; }} h2.t {{ color:#1b0a3d; font-size:18px; margin:10px 0 14px; }}
 h3 {{ font-size:14px; margin:14px 0 4px; }} .bn {{ color:#444; font-weight:normal; }}
 table {{ width:100%; border-collapse:collapse; font-size:12.5px; margin-bottom:10px; }}
 th,td {{ border:1px solid #b9a8e8; padding:5px 7px; vertical-align:top; text-align:left; }}
 .info th {{ background:#efe9ff; width:20%; }} .m th {{ background:#1b0a3d; color:#fff; }} .m tr.tot td {{ background:#efe9ff; }}
 .m th .bn {{ color:#e9e4ff; }} .c {{ text-align:center; }} .sum td {{ background:#f7f3ff; text-align:center; padding:10px; font-size:14px; }}
 .ok {{ color:#0a8f5a; }} .bad {{ color:#c0143c; }}
 .sig {{ display:flex; justify-content:space-between; margin-top:60px; font-size:12px; }} .sig div {{ width:44%; border-top:1px solid #000; text-align:center; padding-top:4px; }}
 .foot {{ text-align:center; color:#888; font-size:10.5px; margin-top:18px; }}
 .noprint {{ text-align:center; margin:10px; }} button {{ padding:8px 18px; font-size:14px; }}
 @media print {{ .noprint {{ display:none; }} }}
</style></head><body>
<div class="noprint"><button onclick="window.print()">🖨️ Print / Save as PDF</button></div>
<div class="head">{logo}
<h1>{e(INSTITUTION_NAME)} <span class="bn">/ প্রভু জগদ্বন্ধু কলেজ</span></h1>
<div class="addr">{e(INSTITUTION_ADDRESS)}</div>
<h2>Department of {e(dept)}{(" / " + e(bn_dept) + " বিভাগ") if bn_dept else ""}</h2>
</div>
<h2 class="t">OFFICIAL REPORT CARD <span class="bn">/ অফিসিয়াল রিপোর্ট কার্ড</span></h2>
<table class="info">{info_rows}</table>
<h3>{lab("Marks Statement", "নম্বরের বিবরণ")}</h3>
<table class="m"><tr><th>{lab("Q.No", "প্রশ্ন নং")}</th><th>{lab("Question / Topic", "প্রশ্ন / বিষয়")}</th><th>{lab("Type", "ধরন")}</th>
<th>{lab("Max", "পূর্ণমান")}</th><th>{lab("Awarded", "প্রাপ্ত")}</th><th>{lab("Faculty Remark", "শিক্ষকের মন্তব্য")}</th></tr>{rows}</table>
<table class="sum"><tr><td><b>{lab("Total", "মোট")}</b><br>{t['obtained']:g} / {t['max']:g}</td>
<td><b>{lab("Percentage", "শতকরা")}</b><br>{t['percent']:.2f}%</td>
<td><b>{lab("Grade", "গ্রেড")}</b><br>{e(t['grade'])} ({e(t['grade_desc'])})</td>
<td><b>{lab("Result", "ফলাফল")}</b><br>{result}</td></tr></table>
{feedback}
<div class="sig"><div>{lab("Evaluator's Signature", "মূল্যায়নকারীর স্বাক্ষর")}</div><div>{lab("Head of Department", "বিভাগীয় প্রধান")}</div></div>
<div class="foot">This is a computer-generated report card issued after faculty evaluation was finalised.<br>
এটি শিক্ষকের মূল্যায়ন চূড়ান্ত হওয়ার পর কম্পিউটার-উৎপন্ন রিপোর্ট কার্ড।</div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/KaTeX/0.16.9/katex.min.js"></script>
<script>
 if (typeof katex !== "undefined") {{
   document.querySelectorAll(".tex").forEach(function (el) {{
     try {{ katex.render(el.getAttribute("data-tex"), el, {{displayMode: el.classList.contains("disp"), throwOnError: false}}); }} catch (err) {{}}
   }});
 }}
</script>
</body></html>"""
