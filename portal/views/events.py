"""Departmental portal - events."""
import io
import pandas as pd
import secrets
import streamlit as st
from datetime import timedelta
from html import escape as html_escape
from urllib.parse import quote
from portal.i18n import tr, trf
from portal.storage_backends import _LOCK, backend, now, now_str, slugify
from portal.backups_reviews import _clean_text
from portal.auth import audit, can_manage, current_student, full_name_of, person_name
from portal.ui import STRETCH, banner, show_df
from portal.report import _pdf_logo
from portal.views.mentoring_common import CERTIFICATE_TYPES, EVENT_TYPES, _BENGALI
from portal.views.mentoring import _mt_student_login


def _ev_event_key(store, event_id):
    return f"departments/{store.slug}/events/{event_id}"


def _ev_registration_key(store, event_id, rk):
    return f"departments/{store.slug}/events/{event_id}/registrations/{rk}"


def _ev_attendance_key(store, event_id, rk):
    return f"departments/{store.slug}/events/{event_id}/attendance/{rk}"


def _ev_events(store):
    rows = [(k, d) for k, d in store.b.docs(f"departments/{store.slug}/events/")]
    return sorted(rows, key=lambda kv: kv[1].get("date") or "", reverse=True)


def _ev_get_event(store, event_id):
    return store.b.get(_ev_event_key(store, event_id), None)


def _ev_save_event(store, event_id, doc):
    with _LOCK:
        store.b.put(_ev_event_key(store, event_id), doc)


def _ev_delete_event(store, event_id):
    with _LOCK:
        store.b.delete(_ev_event_key(store, event_id))
        for k in list(store.b.keys(_ev_registration_key(store, event_id, ""))):
            store.b.delete(k)
        for k in list(store.b.keys(_ev_attendance_key(store, event_id, ""))):
            store.b.delete(k)


def _ev_registrations(store, event_id):
    rows = [(k, d) for k, d in store.b.docs(_ev_registration_key(store, event_id, ""))]
    return sorted(rows, key=lambda kv: kv[1].get("registered_at") or "", reverse=True)


def _ev_attendance(store, event_id):
    return {d.get("roll_key"): d for _, d in store.b.docs(_ev_attendance_key(store, event_id, ""))}


def _ev_certificate_key(cert_id):
    return f"certificates/{cert_id}"


def _ev_get_certificate(cert_id):
    return backend().get(_ev_certificate_key(cert_id), None)


def _ev_save_certificate(cert_id, doc):
    with _LOCK:
        backend().put(_ev_certificate_key(cert_id), doc)


def _ev_qr_png(data):
    """Return a PNG QR code; requires the qrcode package."""
    try:
        import qrcode
    except ImportError as exc:
        raise RuntimeError("QR codes need the 'qrcode' package. Add `qrcode[pil]` to requirements.txt and restart the app.") from exc
    import io
    img = qrcode.make(str(data))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _ev_public_url(base_url, params):
    base = (base_url or "").strip().rstrip("/")
    if not base.startswith("http"):
        return ""
    query = "&".join(f"{k}={quote(str(v))}" for k, v in params.items() if v)
    return f"{base}/?{query}"


def _ev_bengali_fonts():
    """Register FreeSans (Latin + Bengali) for certificates. Bengali also needs uharfbuzz to join letters correctly."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    folder = "/usr/share/fonts/truetype/freefont/"
    try:
        import uharfbuzz  # noqa: F401
        if "CertBn" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("CertBn", folder + "FreeSans.ttf", shapable=True))
            # FreeSansBold has no Bengali letters, so "bold" also maps to the regular face
            pdfmetrics.registerFontFamily("CertBn", normal="CertBn", bold="CertBn", italic="CertBn", boldItalic="CertBn")
    except Exception as exc:
        raise RuntimeError("Bengali certificates need `uharfbuzz` in requirements.txt and "
                           "`fonts-freefont-ttf` in packages.txt. Add them and reboot the app.") from exc


def _ev_certificate_pdf(cert, event, qr_bytes):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
    cert = dict(cert, issued_by=person_name(cert.get("department"), cert.get("issued_by", ""), cert.get("issued_by_name")))
    # Paragraph() reads its text as markup, so typed values must be escaped
    cert = {k: html_escape(str(v), quote=False) for k, v in cert.items()}
    base_paragraph = Paragraph

    def Paragraph(text, style):          # switch to the Bengali font only where the text needs it
        if _BENGALI.search(text):
            _ev_bengali_fonts()
            style = ParagraphStyle(style.name + "-bn", parent=style, fontName="CertBn", shaping=1)
        return base_paragraph(text, style)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm, title=f"Certificate {cert['cert_id']}")
    navy, violet = colors.HexColor("#1b0a3d"), colors.HexColor("#7b2ff7")
    title = ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=26, leading=32, textColor=navy, alignment=1)
    sub = ParagraphStyle("s", fontName="Helvetica", fontSize=12, leading=16, textColor=violet, alignment=1)
    body = ParagraphStyle("b", fontName="Helvetica", fontSize=11, leading=15, textColor=colors.black, alignment=1)
    small = ParagraphStyle("sm", fontName="Helvetica", fontSize=8, leading=11, textColor=colors.grey, alignment=1)
    story = [
        Paragraph("CERTIFICATE", title),
        Spacer(1, 4 * mm),
        Paragraph("This is to certify that", sub),
        Spacer(1, 3 * mm),
        Paragraph(f"<b>{cert.get('name', '')}</b>", ParagraphStyle("n", parent=body, fontSize=20, leading=26)),
        Paragraph(f"Roll No. {cert.get('roll', '')}", sub),
        Spacer(1, 4 * mm),
        Paragraph("has successfully participated in", sub),
        Spacer(1, 2 * mm),
        Paragraph(f"<b>{cert.get('event_title', '')}</b>", ParagraphStyle("e", parent=body, fontSize=16, leading=22)),
        Paragraph(f"{cert.get('event_type', '')} · {cert.get('event_date', '')} · {cert.get('venue', '')}", sub),
    ]
    if cert.get("remarks"):
        story += [Spacer(1, 4 * mm), Paragraph(cert.get("remarks"), body)]
    story += [Spacer(1, 8 * mm)]
    info = Table([
        [Paragraph("<b>Certificate ID</b>", body), Paragraph(cert.get("cert_id", ""), body),
         Paragraph("<b>Issued on</b>", body), Paragraph(cert.get("issued_at", "")[:10], body)],
        [Paragraph("<b>Department</b>", body), Paragraph(cert.get("department", ""), body),
         Paragraph("<b>Issued by</b>", body), Paragraph(cert.get("issued_by", ""), body)],
    ], colWidths=[35 * mm, 85 * mm, 30 * mm, 70 * mm])
    info.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#b9a8e8")),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#efe9ff")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#efe9ff")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(info)
    story += [Spacer(1, 6 * mm)]
    if qr_bytes:
        story.append(Image(io.BytesIO(qr_bytes), width=28 * mm, height=28 * mm))
        story.append(Paragraph("Scan this QR code to verify this certificate.", small))
    story += [Spacer(1, 6 * mm),
              Paragraph("This certificate is computer-generated and can be verified using the QR code or Certificate ID.", small)]
    doc.build(story, onFirstPage=_pdf_logo(28 * mm))
    return buf.getvalue()


def _ev_student_login(store):
    banner(tr("🎟️ Events & Certificates"), trf("Department of {0} — sign in to register and download certificates", store.dept))
    st.info(tr("Sign in with your roll number and PIN to register for events and download certificates."))
    _mt_student_login(store)


def _ev_event_card(store, ev, stu, user):
    eid = ev.get("id")
    with st.container(border=True):
        c1, c2 = st.columns([3, 1.4])
        c1.markdown(f"### {ev.get('title', '')}")
        c1.caption(trf("{0} · {1} · {2}", ev.get('type', ''), ev.get('date', ''), ev.get('venue', '') or '—'))
        if ev.get("description"):
            c1.write(ev.get("description"))
        regs = _ev_registrations(store, eid)
        att = _ev_attendance(store, eid)
        capacity = int(ev.get("capacity") or 0)
        c2.metric(tr("Registered"), len(regs))
        c2.metric(tr("Attended"), len(att))
        if capacity:
            c2.caption(trf("Capacity: {0}", capacity))
        registered = stu and any(d.get("roll_key") == stu.get("key") for _, d in regs)
        attended = stu and stu.get("key") in att
        if attended:
            st.success(tr("✅ Attendance marked."))
        elif registered:
            st.info(tr("You are registered for this event."))
        today = now().date().isoformat()
        opens, closes = ev.get("reg_open") or "", ev.get("reg_close") or ""
        open_now = not (opens and today < opens) and not (closes and today > closes)
        if stu:
            if registered:
                st.button(tr("Registered"), disabled=True, key=f"ev_reg_done_{eid}")
            elif open_now and (not capacity or len(regs) < capacity):
                if st.button(tr("📝 Register"), key=f"ev_reg_{eid}", type="primary", **STRETCH):
                    doc = {"roll_key": stu.get("key"), "roll": stu.get("roll", ""), "name": stu.get("name", ""),
                           "semester": stu.get("semester", ""), "registered_at": now_str()}
                    with _LOCK:
                        store.b.put(_ev_registration_key(store, eid, stu.get("key")), doc)
                    audit("event_registered", stu.get("roll", ""), f"{store.slug}/{eid}")
                    st.success(tr("Registration successful."))
                    st.rerun()
            else:
                st.button(tr("Registration closed"), disabled=True, key=f"ev_closed_{eid}")
        else:
            st.caption(tr("Sign in to register for this event."))


def _ev_student_view(store, user):
    stu = current_student(store.dept)
    if not stu:
        _ev_student_login(store)
        return
    events = _ev_events(store)
    t1, t2, t3 = st.tabs([tr("🎪 Events"), tr("📋 My registrations"), tr("🏅 My certificates")])
    with t1:
        if not events:
            st.info(tr("No events have been published yet."))
        for _, ev in events:
            _ev_event_card(store, ev, stu, user)
    with t2:
        mine = []
        for _, ev in events:
            reg = store.b.get(_ev_registration_key(store, ev.get("id"), stu.get("key")), None)
            if reg:
                att = store.b.get(_ev_attendance_key(store, ev.get("id"), stu.get("key")), None)
                mine.append({"Event": ev.get("title", ""), "Type": ev.get("type", ""), "Date": ev.get("date", ""),
                             "Registered": (reg.get("registered_at") or "")[:10],
                             "Attendance": "Marked" if att else "Pending"})
        if not mine:
            st.info(tr("You have not registered for any event yet."))
        else:
            show_df(pd.DataFrame(mine))
    with t3:
        docs = [(k, d) for k, d in backend().docs("certificates/") if d.get("roll_key") == stu.get("key")]
        docs = sorted(docs, key=lambda kv: kv[1].get("issued_at") or "", reverse=True)
        if not docs:
            st.info(tr("No certificates have been issued to you yet."))
        for key, cert in docs:
            with st.container(border=True):
                st.markdown(f"**{cert.get('event_title', '')}** · {cert.get('certificate_type', '')}")
                st.caption(trf("Certificate ID: `{0}` · Issued: {1}", cert.get('cert_id', ''), (cert.get('issued_at') or '')[:10]))
                if st.button(tr("⬇️ Download certificate PDF"), key=f"ev_cert_{key}", **STRETCH):
                    ev = _ev_get_event(store, cert.get("event_id", "")) or {}
                    qr = _ev_qr_png(_ev_public_url(cert.get("base_url", ""), {"goto": "events", "dept": slugify(cert.get("department", "")), "verify": cert.get("cert_id", "")}))
                    try:
                        pdf = _ev_certificate_pdf(cert, ev, qr)
                    except RuntimeError as exc:
                        st.error(str(exc))
                    else:
                        st.download_button(tr("⬇️ Download certificate PDF"), pdf,
                                           file_name=f"{cert.get('cert_id', 'certificate')}.pdf", mime="application/pdf",
                                           key=f"ev_cert_dl_{key}", **STRETCH)


def _ev_faculty_view(store, user):
    t1, t2, t3, t4 = st.tabs([tr("➕ Create event"), tr("🗂️ Manage events"), tr("🏅 Issue certificates"), tr("🔍 Verify certificate")])
    with t1:
        with st.form("ev_create", clear_on_submit=True):
            title = st.text_input(tr("Event title"), max_chars=150)
            etype = st.selectbox(tr("Event type"), EVENT_TYPES, format_func=tr)
            c1, c2 = st.columns(2)
            date = c1.date_input(tr("Event date"), value=now().date())
            venue = c2.text_input(tr("Venue"), max_chars=120)
            description = st.text_area(tr("Description"), max_chars=1000, height=120)
            c3, c4, c5 = st.columns(3)
            reg_open = c3.date_input(tr("Registration opens"), value=now().date())
            reg_close = c4.date_input(tr("Registration closes"), value=now().date() + timedelta(days=7))
            capacity = c5.number_input(tr("Capacity (0 = unlimited)"), min_value=0, step=1, value=0)
            base_url = st.text_input(tr("Public portal URL (for QR codes)"), placeholder="https://your-app.streamlit.app", max_chars=200)
            create = st.form_submit_button(tr("➕ Create event"), type="primary", **STRETCH)
        if create:
            if not title.strip():
                st.error(tr("Please enter the event title."))
            else:
                eid = secrets.token_hex(6)
                doc = {"id": eid, "title": _clean_text(title, 150), "type": etype, "date": date.isoformat(),
                       "venue": _clean_text(venue, 120), "description": _clean_text(description, 1000),
                       "reg_open": reg_open.isoformat(), "reg_close": reg_close.isoformat(),
                       "capacity": int(capacity), "base_url": _clean_text(base_url, 200),
                       "attendance_token": secrets.token_urlsafe(16), "created_by": user.get("username", ""),
                       "created": now_str()}
                _ev_save_event(store, eid, doc)
                audit("event_created", user.get("username", ""), f"{store.slug}/{eid}")
                st.success(trf("Event created. ID: `{0}`", eid))
                st.rerun()
    with t2:
        events = _ev_events(store)
        if not events:
            st.info(tr("No events yet. Create one in the first tab."))
        else:
            pick = st.selectbox(tr("Select event"), [e[0] for e in events],
                                format_func=lambda k: next(f"{d.get('title', '')} ({d.get('date', '')})" for x, d in events if x == k), key="ev_pick")
            ev = dict(events[[x for x, _ in events].index(pick)][1])
            st.markdown(f"### {ev.get('title', '')}")
            st.caption(trf("{0} · {1} · {2}", ev.get('type', ''), ev.get('date', ''), ev.get('venue', '') or '—'))
            if ev.get("description"):
                st.write(ev.get("description"))
            base_url = st.text_input(tr("Public portal URL (for QR codes)"), value=ev.get("base_url", ""), key=f"ev_base_{pick}")
            if st.button(tr("💾 Save portal URL"), key=f"ev_base_save_{pick}", **STRETCH):
                ev["base_url"] = _clean_text(base_url, 200)
                _ev_save_event(store, pick, ev)
                st.success(tr("Portal URL saved."))
                st.rerun()
            url = _ev_public_url(base_url, {"goto": "events", "dept": store.slug, "event": pick, "token": ev.get("attendance_token", "")})
            if url:
                try:
                    qr = _ev_qr_png(url)
                    c1, c2 = st.columns([1, 2])
                    c1.image(qr, caption=tr("Attendance QR code"))
                    c2.write(tr("Students scan this QR code to mark attendance."))
                    c2.code(url, language="text")
                    st.download_button(tr("⬇️ Download QR code"), qr, file_name=f"{pick}_attendance_qr.png",
                                       mime="image/png", key=f"ev_qr_dl_{pick}", **STRETCH)
                except Exception as exc:
                    st.error(str(exc))
            else:
                st.warning(tr("Enter the public portal URL to generate the attendance QR code."))
            st.markdown("---")
            regs = _ev_registrations(store, pick)
            att = _ev_attendance(store, pick)
            st.metric(tr("Registrations"), len(regs))
            st.metric(tr("Attendance marked"), len(att))
            if regs:
                rows = [{"Roll": d.get("roll", ""), "Name": d.get("name", ""), "Semester": d.get("semester", ""),
                         "Registered": (d.get("registered_at") or "")[:10],
                         "Attendance": "Marked" if d.get("roll_key") in att else "Pending"} for _, d in regs]
                show_df(pd.DataFrame(rows))
                st.download_button(tr("⬇️ Download registrations CSV"),
                                   pd.DataFrame(rows).to_csv(index=False).encode("utf-8-sig"),
                                   file_name=f"{pick}_registrations.csv", mime="text/csv", key=f"ev_regs_csv_{pick}", **STRETCH)
            else:
                st.info(tr("No registrations yet."))
            st.markdown("---")
            st.markdown(tr("### Mark attendance manually"))
            rk = st.selectbox(tr("Select registered student"), [d.get("roll_key") for _, d in regs if d.get("roll_key") not in att],
                              format_func=lambda k: next(f"{d.get('name', '')} ({d.get('roll', '')})" for _, d in regs if d.get("roll_key") == k),
                              key=f"ev_manual_{pick}") if regs else None
            if rk and st.button(tr("✅ Mark attendance"), key=f"ev_manual_btn_{pick}", **STRETCH):
                reg = dict(store.b.get(_ev_registration_key(store, pick, rk), {}))
                doc = {"roll_key": rk, "roll": reg.get("roll", ""), "name": reg.get("name", ""),
                       "marked_at": now_str(), "method": "Manual"}
                with _LOCK:
                    store.b.put(_ev_attendance_key(store, pick, rk), doc)
                audit("event_attendance_marked", user.get("username", ""), f"{store.slug}/{pick}/{rk}")
                st.success(tr("Attendance marked."))
                st.rerun()
            if st.checkbox(tr("Delete this event"), key=f"ev_del_ok_{pick}"):
                if st.button(tr("🗑️ Delete event"), key=f"ev_del_{pick}", **STRETCH):
                    _ev_delete_event(store, pick)
                    audit("event_deleted", user.get("username", ""), f"{store.slug}/{pick}")
                    st.success(tr("Event deleted."))
                    st.rerun()
    with t3:
        events = _ev_events(store)
        if not events:
            st.info(tr("Create an event first."))
        else:
            pick = st.selectbox(tr("Select event"), [e[0] for e in events],
                                format_func=lambda k: next(f"{d.get('title', '')} ({d.get('date', '')})" for x, d in events if x == k), key="ev_cert_pick")
            ev = dict(events[[x for x, _ in events].index(pick)][1])
            att = _ev_attendance(store, pick)
            if not att:
                st.info(tr("No attendance has been marked for this event yet."))
            else:
                rk = st.selectbox(tr("Select attended student"), sorted(att.keys()),
                                  format_func=lambda k: f"{att[k].get('name', '')} ({att[k].get('roll', '')})", key=f"ev_cert_student_{pick}")
                with st.form(f"ev_cert_form_{pick}_{rk}", clear_on_submit=True):
                    ctype = st.selectbox(tr("Certificate type"), CERTIFICATE_TYPES, format_func=tr)
                    remarks = st.text_area(tr("Remarks (optional)"), max_chars=500)
                    issue = st.form_submit_button(tr("🏅 Issue certificate"), type="primary", **STRETCH)
                if issue:
                    cert_id = f"CERT-{secrets.token_hex(6).upper()}"
                    doc = {"cert_id": cert_id, "event_id": pick, "event_title": ev.get("title", ""),
                           "event_type": ev.get("type", ""), "event_date": ev.get("date", ""), "venue": ev.get("venue", ""),
                           "roll_key": rk, "roll": att[rk].get("roll", ""), "name": att[rk].get("name", ""),
                           "department": store.dept, "certificate_type": ctype, "remarks": _clean_text(remarks, 500),
                           "base_url": ev.get("base_url", ""), "issued_at": now_str(), "issued_by": user.get("username", ""),
                           "issued_by_name": full_name_of(store.dept, user.get("username", "")),
                           "status": "active"}
                    _ev_save_certificate(cert_id, doc)
                    audit("certificate_issued", user.get("username", ""), f"{store.slug}/{pick}/{cert_id}")
                    st.success(trf("Certificate issued. ID: `{0}`", cert_id))
                    st.rerun()
    with t4:
        cert_id = st.text_input(tr("Certificate ID or scanned code"), key="ev_verify_input").strip().upper()
        if cert_id:
            cert = _ev_get_certificate(cert_id)
            if not cert:
                st.error(tr("Certificate not found. Check the ID or scan the QR code again."))
            elif cert.get("status") != "active":
                st.error(tr("This certificate has been revoked."))
            else:
                st.success(tr("✅ Certificate verified."))
                st.markdown(trf("**{0}** ({1}) · Roll No. {2}", cert.get('name', ''), cert.get('department', ''), cert.get('roll', '')))
                st.write(trf("**Event:** {0} · **Type:** {1} · **Date:** {2}", cert.get('event_title', ''), cert.get('event_type', ''), cert.get('event_date', '')))
                st.caption(trf("Certificate ID: `{0}` · Issued: {1}", cert.get('cert_id', ''), (cert.get('issued_at') or '')[:10]))


def render_events(store, user):
    banner(tr("🎟️ Events & Certificates"),
           trf("{0} — seminars, NSS/NCC, sports, cultural events and verifiable certificates", store.dept))
    params = st.query_params
    verify_id = (params.get("verify") or "").strip().upper()
    event_id = (params.get("event") or "").strip()
    token = (params.get("token") or "").strip()
    if verify_id:
        st.info(tr("Certificate verification"))
        cert = _ev_get_certificate(verify_id)
        if not cert:
            st.error(tr("Certificate not found. Check the ID or scan the QR code again."))
        elif cert.get("status") != "active":
            st.error(tr("This certificate has been revoked."))
        else:
            st.success(tr("✅ Certificate verified."))
            st.markdown(trf("**{0}** ({1}) · Roll No. {2}", cert.get('name', ''), cert.get('department', ''), cert.get('roll', '')))
            st.write(trf("**Event:** {0} · **Type:** {1} · **Date:** {2}", cert.get('event_title', ''), cert.get('event_type', ''), cert.get('event_date', '')))
            st.caption(trf("Certificate ID: `{0}` · Issued: {1}", cert.get('cert_id', ''), (cert.get('issued_at') or '')[:10]))
        return
    if can_manage(user, store.dept):
        _ev_faculty_view(store, user)
        return
    stu = current_student(store.dept)
    if not stu:
        _ev_student_login(store)
        return
    if event_id and token:
        ev = _ev_get_event(store, event_id)
        if not ev or ev.get("attendance_token") != token:
            st.error(tr("This attendance QR code is invalid or has expired."))
        else:
            att = store.b.get(_ev_attendance_key(store, event_id, stu.get("key")), None)
            if att:
                st.success(tr("✅ Attendance already marked for this event."))
            else:
                doc = {"roll_key": stu.get("key"), "roll": stu.get("roll", ""), "name": stu.get("name", ""),
                       "marked_at": now_str(), "method": "QR"}
                with _LOCK:
                    store.b.put(_ev_attendance_key(store, event_id, stu.get("key")), doc)
                audit("event_attendance_marked", stu.get("roll", ""), f"{store.slug}/{event_id}/{stu.get('key')}")
                st.success(trf("✅ Attendance marked for {0}.", ev.get('title', '')))
    _ev_student_view(store, user)
