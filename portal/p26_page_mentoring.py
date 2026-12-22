# ======================================================================
# VIEWS/MENTORING — Mentor-Mentee Diary (meetings, goals, private concerns).
# ======================================================================
P_MENTOR = "🧭 Mentor-Mentee Diary"
P_GRIEVANCE = "📮 Grievance Box"
GRIEVANCE_CATEGORIES = ["Academics", "Attendance", "Examination", "Fees / scholarship", "Library", "Laboratory / infrastructure", "Harassment / discrimination", "Other"]
GRIEVANCE_STATUS = ["New", "Under review", "Action taken", "Resolved", "Closed"]

P_EPORTFOLIO = "🎓 e-Portfolio"
EPORTFOLIO_PROGRAMMES = ["Undergraduate", "Postgraduate", "Diploma", "Certificate", "Other"]

P_EVENTS = "🎟️ Events & Certificates"
EVENT_TYPES = ["Seminar / workshop", "NSS / NCC", "Sports", "Cultural", "Other"]
CERTIFICATE_TYPES = ["Participation", "Achievement", "Organiser", "Volunteer", "Other"]
MENTOR_MODES = ["In person", "Phone / video", "Group meeting"]
MENTOR_TOPICS = ["Academics", "Attendance", "Career / higher studies", "Personal / wellbeing",
                 "Finance / scholarship", "Other"]
MENTOR_GOAL_STATUS = ["Open", "In progress", "Done"]
MENTOR_CONCERN_STATUS = ["New", "Seen", "Resolved"]


def _mt_key(store, kind):
    return f"departments/{store.slug}/mentoring/{kind}/{now():%Y%m%d%H%M%S%f}-{secrets.token_hex(2)}"


def _mt_docs(store, kind, rk=None):
    """[(key, doc)] newest first; optionally only one student's (rk = normalised roll)."""
    rows = sorted(store.b.docs(f"departments/{store.slug}/mentoring/{kind}/"), key=lambda kv: kv[0], reverse=True)
    return [(k, d) for k, d in rows if rk is None or d.get("roll_key") == rk]


def _mt_put(store, kind, key, doc):
    if not key.startswith(f"departments/{store.slug}/mentoring/{kind}/"):
        return
    with _LOCK:
        store.b.put(key, doc)


def _mt_assignments(store):
    return store.b.get(f"departments/{store.slug}/mentoring/assignments", {}) or {}


def _mt_save_assignments(store, data):
    with _LOCK:
        store.b.put(f"departments/{store.slug}/mentoring/assignments", data)


def _mt_goals_panel(store, rk, roll, name, by):
    """Add and review goals for one student. by = 'student' or 'mentor'."""
    with st.form(f"mt_goal_form_{by}_{rk}", clear_on_submit=True):
        goal = st.text_input(tr("New goal"), max_chars=200)
        target = st.text_input(tr("Target (e.g. end of semester, Dec 2026)"), max_chars=60)
        add = st.form_submit_button(tr("➕ Add goal"), **STRETCH)
    if add:
        if not goal.strip():
            st.error(tr("Please write the goal first."))
        else:
            _mt_put(store, "goals", _mt_key(store, "goals"), {
                "roll_key": rk, "roll": roll, "name": name, "goal": _clean_text(goal, 200),
                "target": _clean_text(target, 60), "status": "Open", "added_by": by, "created": now_str()})
            st.rerun()
    goals = _mt_docs(store, "goals", rk)
    if not goals:
        st.info(tr("No goals yet."))
    for key, g in goals:
        with st.container(border=True):
            st.markdown(f"**{g.get('goal', '')}**")
            st.caption(f"{tr('Target')}: {g.get('target') or '—'} · {tr('Added')}: {g.get('created', '')[:10]} · "
                       f"{tr('by ' + g.get('added_by', 'student'))}")
            cur = g.get("status", "Open")
            new = st.selectbox(tr("Status"), MENTOR_GOAL_STATUS, index=MENTOR_GOAL_STATUS.index(cur) if cur in MENTOR_GOAL_STATUS else 0,
                               format_func=tr, key=f"mt_gs_{by}_{key}")
            if new != cur:
                g["status"], g["updated"] = new, now_str()
                _mt_put(store, "goals", key, g)
                st.rerun()


def _mt_meetings_list(store, rk, show_private):
    meetings = _mt_docs(store, "meetings", rk)
    if not meetings:
        st.info(tr("No meetings recorded yet."))
    for key, m in meetings:
        with st.container(border=True):
            st.markdown(f"**{m.get('date', '')}** · {tr(m.get('mode', ''))} · {tr(m.get('topic', ''))}")
            st.markdown(m.get("summary") or "—")
            if m.get("next_steps"):
                st.markdown(f"**{tr('Next steps')}:** {m['next_steps']}")
            if show_private and m.get("private_note"):
                st.caption(f"🔒 {tr('Private note (faculty only)')}: {m['private_note']}")
            st.caption(trf("Recorded by {0}", m.get("mentor", "")))


def _mt_student_login(store):
    st.info(tr("Sign in with your roll number and PIN to open your mentoring diary."))
    with st.form("mt_stu_login"):
        roll = st.text_input(tr("Roll number"))
        pin = st.text_input(tr("PIN"), type="password")
        go = st.form_submit_button(tr("🔓 Sign in"), **STRETCH)
    if go:
        ok, msg = student_login(store.dept, roll.strip(), pin.strip())
        if ok:
            st.rerun()
        st.error(tr(msg))


def _mt_student_view(store, stu):
    rk = stu["key"]
    mentor = (_mt_assignments(store).get(rk) or {}).get("mentor")
    if mentor:
        st.markdown(trf("**Your mentor:** {0}", mentor))
    else:
        st.info(tr("No mentor has been assigned to you yet. You can still set goals and raise concerns."))
    t_meet, t_goal, t_concern = st.tabs([tr("📅 Meetings"), tr("🎯 My goals"), tr("💬 Raise a concern")])
    with t_meet:
        _mt_meetings_list(store, rk, show_private=False)
    with t_goal:
        _mt_goals_panel(store, rk, stu["roll"], stu["name"], "student")
    with t_concern:
        st.caption(tr("Only you and the faculty of your department can see what you write here."))
        with st.form(f"mt_concern_form_{rk}", clear_on_submit=True):
            topic = st.selectbox(tr("Topic"), MENTOR_TOPICS, format_func=tr)
            msg = st.text_area(tr("Describe the problem"), max_chars=1500)
            send = st.form_submit_button(tr("📨 Send to my mentor"), type="primary", **STRETCH)
        if send:
            if not msg.strip():
                st.error(tr("Please describe the problem first."))
            else:
                _mt_put(store, "concerns", _mt_key(store, "concerns"), {
                    "roll_key": rk, "roll": stu["roll"], "name": stu["name"], "topic": topic,
                    "message": _clean_text(msg, 1500), "status": "New", "reply": "", "created": now_str()})
                st.success(tr("Your concern has been sent."))
                st.rerun()
        for key, c in _mt_docs(store, "concerns", rk):
            with st.container(border=True):
                st.markdown(f"**{tr(c.get('topic', ''))}** · {c.get('created', '')[:16]} · {tr(c.get('status', 'New'))}")
                st.markdown(c.get("message", ""))
                if c.get("reply"):
                    st.markdown(f"**{tr('Mentor reply')}:** {c['reply']}")


def _mt_teacher_view(store, user):
    roster = store.roster()
    if not roster:
        st.warning(tr("Add the class list under **Students** first. The diary works with roster students."))
        return
    assign = _mt_assignments(store)
    me = user["username"]
    t_assign, t_meet, t_goal, t_inbox, t_export = st.tabs([
        tr("👥 Mentees"), tr("📅 Meetings"), tr("🎯 Goals"), tr("💬 Concerns"), tr("📥 Export")])

    def label(rk):
        r = roster[rk]
        return f"{r['roll']} · {r['name']}"

    with t_assign:
        mentor_name = st.text_input(tr("Mentor (username or name)"), value=me, key="mt_mentor_name").strip() or me
        free = [rk for rk in roster if rk not in assign]
        pick = st.multiselect(tr("Assign students to this mentor"), sorted(free, key=lambda k: roster[k]["roll"]),
                              format_func=label, key="mt_assign_pick")
        if pick and st.button(tr("💾 Assign"), key="mt_assign_go"):
            for rk in pick:
                assign[rk] = {"mentor": mentor_name, "since": now_str()}
            _mt_save_assignments(store, assign)
            audit("mentoring_assigned", me, f"{store.slug}:{len(pick)}")
            st.rerun()
        if assign:
            rows = [[roster[rk]["roll"], roster[rk]["name"], a.get("mentor", "")] for rk, a in assign.items() if rk in roster]
            show_df(pd.DataFrame(rows, columns=[tr("Roll"), tr("Name"), tr("Mentor")]))
            rem = st.multiselect(tr("Remove assignment"), [rk for rk in assign if rk in roster], format_func=label, key="mt_assign_rm")
            if rem and st.button(tr("Remove"), key="mt_assign_rm_go"):
                for rk in rem:
                    assign.pop(rk, None)
                _mt_save_assignments(store, assign)
                st.rerun()

    mine = [rk for rk, a in assign.items() if rk in roster and a.get("mentor") == me]
    scope = st.radio(tr("Show"), ["mine", "all"], horizontal=True, key="mt_scope",
                     format_func=lambda s: tr("My mentees") if s == "mine" else tr("All students"))
    pool = sorted(mine if scope == "mine" else list(roster), key=lambda k: roster[k]["roll"])

    def pick_student(slot):
        if not pool:
            st.info(tr("No students to show. Assign mentees in the first tab."))
            return None
        return st.selectbox(tr("Student"), pool, format_func=label, key=f"mt_stu_{slot}")

    with t_meet:
        rk = pick_student("meet")
        if rk:
            with st.form(f"mt_meet_form_{rk}", clear_on_submit=True):
                c1, c2, c3 = st.columns(3)
                when = c1.date_input(tr("Meeting date"), value=now().date())
                mode = c2.selectbox(tr("Mode"), MENTOR_MODES, format_func=tr)
                topic = c3.selectbox(tr("Topic"), MENTOR_TOPICS, format_func=tr)
                summary = st.text_area(tr("What was discussed (the student can see this)"), max_chars=1000)
                steps = st.text_area(tr("Agreed next steps (the student can see this)"), max_chars=600)
                private = st.text_area(tr("Private note (faculty only)"), max_chars=600)
                go = st.form_submit_button(tr("💾 Save meeting record"), type="primary", **STRETCH)
            if go:
                if not summary.strip():
                    st.error(tr("Please write a short summary."))
                else:
                    _mt_put(store, "meetings", _mt_key(store, "meetings"), {
                        "roll_key": rk, "roll": roster[rk]["roll"], "name": roster[rk]["name"], "date": str(when),
                        "mode": mode, "topic": topic, "summary": _clean_text(summary, 1000),
                        "next_steps": _clean_text(steps, 600), "private_note": _clean_text(private, 600),
                        "mentor": me, "created": now_str()})
                    audit("mentoring_meeting", me, f"{store.slug}:{rk}")
                    st.success(tr("Meeting saved."))
                    st.rerun()
            _mt_meetings_list(store, rk, show_private=True)

    with t_goal:
        rk = pick_student("goal")
        if rk:
            _mt_goals_panel(store, rk, roster[rk]["roll"], roster[rk]["name"], "mentor")

    with t_inbox:
        allc = _mt_docs(store, "concerns")
        if not allc:
            st.info(tr("No concerns raised yet."))
        new_n = sum(1 for _, c in allc if c.get("status") == "New")
        if allc:
            st.caption(trf("{0} concern(s), {1} new", len(allc), new_n))
        for key, c in allc:
            with st.expander(f"{'🔴' if c.get('status') == 'New' else '⚪'} {c.get('roll', '')} · {c.get('name', '')} · "
                             f"{tr(c.get('topic', ''))} · {c.get('created', '')[:10]}"):
                st.markdown(c.get("message", ""))
                with st.form(f"mt_reply_{key}"):
                    reply = st.text_area(tr("Reply to the student"), value=c.get("reply", ""), max_chars=1000)
                    cur = c.get("status", "New")
                    status = st.selectbox(tr("Status"), MENTOR_CONCERN_STATUS,
                                          index=MENTOR_CONCERN_STATUS.index(cur) if cur in MENTOR_CONCERN_STATUS else 0, format_func=tr)
                    save = st.form_submit_button(tr("💾 Save"), **STRETCH)
                if save:
                    c["reply"], c["status"], c["replied_by"], c["updated"] = _clean_text(reply, 1000), status, me, now_str()
                    _mt_put(store, "concerns", key, c)
                    audit("mentoring_concern_updated", me, f"{store.slug}:{key.rsplit('/', 1)[-1]}")
                    st.rerun()

    with t_export:
        meetings = _mt_docs(store, "meetings")
        if not meetings:
            st.info(tr("No meetings recorded yet."))
        else:
            df = pd.DataFrame([{"Date": m.get("date"), "Roll": m.get("roll"), "Name": m.get("name"), "Mentor": m.get("mentor"),
                                "Mode": m.get("mode"), "Topic": m.get("topic"), "Summary": m.get("summary"),
                                "Next steps": m.get("next_steps")} for _, m in meetings])
            st.metric(tr("Meetings recorded"), len(df))
            st.download_button(tr("📥 Download meeting records (CSV)"), df.to_csv(index=False).encode("utf-8-sig"),
                               file_name=f"{store.slug}_mentoring_meetings.csv", mime="text/csv")


def _grievance_key(store):
    return f"departments/{store.slug}/grievances/{now():%Y%m%d%H%M%S%f}-{secrets.token_hex(3)}"


def _grievance_docs(store, roll_key=None):
    rows = sorted(store.b.docs(f"departments/{store.slug}/grievances/"), key=lambda kv: kv[0], reverse=True)
    if roll_key is None:
        return rows
    return [(k, d) for k, d in rows if d.get("roll_key") == roll_key]


def _grievance_put(store, key, doc):
    if not key.startswith(f"departments/{store.slug}/grievances/"):
        return
    with _LOCK:
        store.b.put(key, doc)


def render_grievance(store, user):
    banner(tr("📮 Grievance Box"),
           trf("{0} — submit, track and resolve departmental grievances", store.dept))
    if can_manage(user, store.dept):
        docs = _grievance_docs(store)
        c1, c2, c3 = st.columns([2, 1.4, 1.4])
        status = c1.selectbox(tr("Filter by status"), ["all"] + GRIEVANCE_STATUS, format_func=lambda x: tr("All statuses") if x == "all" else tr(x), key="grv_status")
        category = c2.selectbox(tr("Filter by category"), ["all"] + GRIEVANCE_CATEGORIES, format_func=lambda x: tr("All categories") if x == "all" else tr(x), key="grv_category")
        query = c3.text_input(tr("Search"), key="grv_search").strip().lower()
        shown = [(k, d) for k, d in docs
                 if (status == "all" or d.get("status") == status)
                 and (category == "all" or d.get("category") == category)
                 and (not query or query in (d.get("message", "") + " " + d.get("name", "") + " " + d.get("roll", "")).lower())]
        st.caption(trf("{0} grievance(s) shown.", len(shown)))
        if not shown:
            st.info(tr("No grievances match this filter."))
        for key, g in shown:
            with st.container(border=True):
                head = f"**{g.get('category', 'Other')}** · {g.get('created', '')[:10]} · {tr(g.get('status', 'New'))}"
                if g.get("name") or g.get("roll"):
                    head += f" · {g.get('name') or '—'} ({g.get('roll') or '—'})"
                else:
                    head += f" · {tr('Anonymous')}"
                st.markdown(head)
                st.markdown(g.get("message", ""))
                if g.get("reply"):
                    st.info(trf("**Department response:** {0}", g.get("reply")))
                col1, col2 = st.columns([1.2, 2])
                new_status = col1.selectbox(tr("Update status"), GRIEVANCE_STATUS,
                                            index=GRIEVANCE_STATUS.index(g.get("status", "New")) if g.get("status", "New") in GRIEVANCE_STATUS else 0,
                                            format_func=tr, key=f"grv_st_{key}")
                reply = col2.text_area(tr("Department response"), value=g.get("reply", ""), max_chars=1000, key=f"grv_rp_{key}")
                if st.button(tr("💾 Save response"), key=f"grv_save_{key}", **STRETCH):
                    g["status"] = new_status
                    g["reply"] = _clean_text(reply, 1000)
                    g["updated"] = now_str()
                    g["updated_by"] = user.get("username", "") if user else ""
                    _grievance_put(store, key, g)
                    audit("grievance_updated", user.get("username", "") if user else "", f"{store.slug}/{key}")
                    st.success(tr("Grievance updated."))
                    st.rerun()
        return

    stu = current_student(store.dept)
    ref_key = f"stu_grv_ref_{store.slug}"      # "stu_" keys are cleared on student logout
    with st.form("grievance_form", clear_on_submit=True):
        anonymous = st.checkbox(tr("Submit anonymously"), value=not bool(stu), key="grv_anon")
        name = "" if anonymous or not stu else stu.get("name", "")
        roll = "" if anonymous or not stu else stu.get("roll", "")
        if not anonymous and not stu:
            name = st.text_input(tr("Your name (optional)"), max_chars=80)
            roll = st.text_input(tr("Roll number (optional)"), max_chars=30)
        category = st.selectbox(tr("Grievance category"), GRIEVANCE_CATEGORIES, format_func=tr, key="grv_cat")
        message = st.text_area(tr("Describe your grievance"), max_chars=2000, height=180)
        send = st.form_submit_button(tr("📨 Submit grievance"), type="primary", **STRETCH)
    if send:
        if not message.strip():
            st.error(tr("Please describe your grievance first."))
        else:
            key = _grievance_key(store)
            doc = {"category": category, "message": _clean_text(message, 2000), "status": "New", "reply": "",
                   "name": _clean_text(name, 80), "roll": _clean_text(roll, 30),
                   "roll_key": norm_roll(roll) if roll else "", "created": now_str()}
            _grievance_put(store, key, doc)
            actor = "anonymous" if anonymous else user.get("username", "") if user else (stu.get("roll", "") if stu else "guest")
            audit("grievance_submitted", actor, f"{store.slug}/{key}")
            st.session_state[ref_key] = key.rsplit("/", 1)[-1]
            st.rerun()
    if st.session_state.get(ref_key):
        st.success(tr("Grievance submitted. Copy and keep this reference number:"))
        st.code(st.session_state[ref_key], language=None)
        if st.button(tr("I have saved it"), key="grv_ref_done"):
            del st.session_state[ref_key]
            st.rerun()
    with st.expander(tr("🔎 Track a grievance by reference number")):
        ref = st.text_input(tr("Reference number"), key="grv_lookup").strip().lower()
        if ref:
            found = None
            if re.fullmatch(r"\d{20}-[0-9a-f]{6}", ref):
                found = store.b.get(f"departments/{store.slug}/grievances/{ref}", None)
            if not found:
                st.error(tr("No grievance with this reference number in this department."))
            else:
                st.markdown(f"**{tr(found.get('category', 'Other'))}** · {found.get('created', '')[:10]} · {tr(found.get('status', 'New'))}")
                if found.get("reply"):
                    st.info(trf("**Department response:** {0}", found.get("reply")))
                else:
                    st.caption(tr("No response yet."))
    if stu:
        mine = _grievance_docs(store, norm_roll(stu.get("roll", "")))
        st.markdown(tr("### My grievances"))
        if not mine:
            st.info(tr("You have not submitted any grievance yet."))
        for key, g in mine:
            with st.container(border=True):
                st.markdown(f"**{g.get('category', 'Other')}** · {g.get('created', '')[:10]} · {tr(g.get('status', 'New'))}")
                st.markdown(g.get("message", ""))
                if g.get("reply"):
                    st.info(trf("**Department response:** {0}", g.get("reply")))
    else:
        st.caption(tr("Anonymous grievances cannot be linked to your student login. Save the reference number shown after submission."))


def _ep_profile_key(store, rk):
    return f"departments/{store.slug}/eportfolio/profile/{rk}"


def _ep_photo_key(store, rk, ext="png"):
    return f"departments/{store.slug}/eportfolio/files/{rk}_photo.{ext}"


def _ep_get_profile(store, rk):
    return store.b.get(_ep_profile_key(store, rk), None) or {}


def _ep_save_profile(store, rk, profile):
    with _LOCK:
        store.b.put(_ep_profile_key(store, rk), profile)


def _ep_academic_rows(store, rk):
    """Academic record pulled from this department's assessment submissions."""
    rows = []
    for sub in store.submissions():
        if norm_roll(sub.get("roll_no", "")) != rk:
            continue
        finalised = sub.get("status") == "finalized"
        t = totals(sub) if finalised else {"obtained": None, "max": None, "percent": None, "grade": "", "passed": None}
        rows.append({
            "Assessment": sub.get("test_title") or "General assessment",
            "Submitted": (sub.get("timestamp") or "")[:10],
            "Status": "Finalised" if finalised else "Pending",
            "Marks": t.get("obtained"),
            "Max": t.get("max"),
            "Percent": t.get("percent"),
            "Grade": t.get("grade") or "",
            "Result": ("PASS" if t.get("passed") else "FAIL") if finalised else "",
        })
    return rows


def _ep_profile_panel(store, rk, stu, user, can_edit):
    profile = _ep_get_profile(store, rk)
    photo_key = profile.get("photo_key") or ""
    c1, c2 = st.columns([1, 2.2])
    with c1:
        if photo_key:
            try:
                data = store.b.get_file(photo_key)
                if data:
                    st.image(data, use_container_width=True)
            except Exception:
                st.info(tr("Profile photo is not available."))
        else:
            st.info(tr("No profile photo uploaded yet."))
    with c2:
        st.markdown(f"### {profile.get('name') or stu.get('name', '')}")
        st.caption(trf("Roll No. {0} · Department of {1}", stu.get('roll', ''), store.dept))
        info = [
            (tr("Programme"), profile.get("programme") or "—"),
            (tr("Semester"), profile.get("semester") or stu.get("semester") or "—"),
            (tr("Email"), profile.get("email") or "—"),
            (tr("Phone"), profile.get("phone") or "—"),
            (tr("Date of birth"), profile.get("dob") or "—"),
        ]
        for label, value in info:
            st.markdown(trf("**{0}:** {1}", label, value))
        if profile.get("bio"):
            st.markdown(tr("**About me**"))
            st.write(profile.get("bio"))
    if not can_edit:
        return
    st.markdown("---")
    st.markdown(tr("### Edit student profile"))
    with st.form(f"ep_profile_form_{rk}", clear_on_submit=False):
        e1, e2 = st.columns(2)
        name = e1.text_input(tr("Full name"), value=profile.get("name") or stu.get("name", ""), max_chars=100)
        programme = e2.selectbox(tr("Programme"), EPORTFOLIO_PROGRAMMES,
                                 index=EPORTFOLIO_PROGRAMMES.index(profile.get("programme")) if profile.get("programme") in EPORTFOLIO_PROGRAMMES else 0,
                                 format_func=tr)
        e3, e4 = st.columns(2)
        semester = e3.text_input(tr("Semester"), value=profile.get("semester") or stu.get("semester", ""), max_chars=30)
        email = e4.text_input(tr("Email"), value=profile.get("email", ""), max_chars=120)
        e5, e6 = st.columns(2)
        phone = e5.text_input(tr("Phone"), value=profile.get("phone", ""), max_chars=20)
        # without explicit limits Streamlit only offers about 10 years either side of today
        first_dob, today = datetime(1940, 1, 1).date(), now().date()
        saved = parse_dt(f"{profile.get('dob', '')} 00:00")
        saved = saved.date() if saved and first_dob <= saved.date() <= today else None
        dob = e6.date_input(tr("Date of birth"), value=saved, min_value=first_dob, max_value=today)
        bio = st.text_area(tr("About me"), value=profile.get("bio", ""), max_chars=1000, height=140)
        photo = st.file_uploader(tr("Profile photo (PNG or JPG)"), type=["png", "jpg", "jpeg"], key=f"ep_photo_{rk}")
        save = st.form_submit_button(tr("💾 Save profile"), type="primary", **STRETCH)
    if save:
        doc = dict(profile)
        doc.update({
            "roll_key": rk, "roll": stu.get("roll", ""), "name": _clean_text(name, 100),
            "programme": programme, "semester": _clean_text(semester, 30),
            "email": _clean_text(email, 120), "phone": _clean_text(phone, 20),
            "dob": dob.isoformat() if dob else profile.get("dob", ""),
            "bio": _clean_text(bio, 1000), "updated": now_str(),
            "updated_by": user.get("username", "") if user else "student",
        })
        if photo is not None:
            ext = Path(photo.name).suffix.lower().lstrip(".") or "png"
            key = _ep_photo_key(store, rk, ext)
            try:
                store.b.put_file(key, photo.getvalue(), photo.type or "image/png")
                doc["photo_key"] = key
            except Exception as exc:
                st.error(trf("Could not save the photo: {0}", exc))
        _ep_save_profile(store, rk, doc)
        audit("eportfolio_profile_saved", user.get("username", "") if user else stu.get("roll", ""), f"{store.slug}/{rk}")
        st.success(tr("Profile saved."))
        st.rerun()


def _ep_academic_panel(store, rk, stu):
    rows = _ep_academic_rows(store, rk)
    st.markdown(tr("### Academic record"))
    finalised = [r for r in rows if r["Status"] == "Finalised"]
    percents = [float(r["Percent"]) for r in finalised if r["Percent"] is not None]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric(tr("Assessments"), len(rows))
    c2.metric(tr("Finalised"), len(finalised))
    c3.metric(tr("Average score"), f"{(sum(percents) / len(percents)):.1f}%" if percents else "—")
    c4.metric(tr("Best score"), f"{max(percents):.1f}%" if percents else "—")
    if not rows:
        st.info(tr("No assessment records are linked to this roll number yet."))
        return
    df = pd.DataFrame(rows)
    show_df(df)
    st.download_button(
        tr("⬇️ Download academic record CSV"), df.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"{store.slug}_{rk}_academic_record.csv", mime="text/csv", key=f"ep_csv_{rk}", **STRETCH,
    )
    st.caption(tr("Open My Report Card to download the official report card for any finalised assessment."))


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


_BENGALI = re.compile("[\u0980-\u09ff]")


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


def render_eportfolio(store, user):
    banner(tr("🎓 e-Portfolio"),
           trf("{0} — student profile and academic record", store.dept))
    if can_manage(user, store.dept):
        roster = store.roster()
        if not roster:
            st.info(tr("No student roster yet. Import students under Students to build e-Portfolios."))
            return
        pick = st.selectbox(tr("Select student"), sorted(roster.keys()), format_func=lambda k: f"{roster[k].get('name', '')} ({roster[k].get('roll', '')})", key="ep_pick")
        stu = roster[pick]
        t1, t2 = st.tabs([tr("👤 Student profile"), tr("📚 Academic record")])
        with t1:
            _ep_profile_panel(store, pick, stu, user, can_edit=True)
        with t2:
            _ep_academic_panel(store, pick, stu)
        return
    stu = current_student(store.dept)
    if not stu:
        _mt_student_login(store)
        return
    rk = stu.get("key") or norm_roll(stu.get("roll", ""))
    t1, t2 = st.tabs([tr("👤 My profile"), tr("📚 My academic record")])
    with t1:
        _ep_profile_panel(store, rk, stu, user, can_edit=True)
    with t2:
        _ep_academic_panel(store, rk, stu)


def render_mentoring(store, user):
    banner(tr("🧭 Mentor-Mentee Diary"),
           trf("{0} — meetings, goals and a private place to raise concerns", store.dept))
    if can_manage(user, store.dept):
        _mt_teacher_view(store, user)
        return
    stu = current_student(store.dept)
    if not stu:
        _mt_student_login(store)
        return
    _mt_student_view(store, stu)
