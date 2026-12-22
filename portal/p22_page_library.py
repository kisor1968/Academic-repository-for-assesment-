# ======================================================================
# VIEWS/LIBRARY — Departmental library: catalogue, circulation, fines.
# ======================================================================
def _open_linked_material(mid, lcode):
    ss[f"mat_choice_{lcode}"] = mid
    goto(P_MATERIALS)


# ====================================================================== departmental stock register
P_STOCK = "📦 Stock Register"
TEACHER_PAGES.add(P_STOCK)
STOCK_CATEGORIES = ["Furniture", "Boards", "Electricals", "Lab Instruments", "Glassware", "Computers & Electronics", "Other"]
STOCK_CONDITIONS = ["Working", "Needs repair", "Not working"]
BN.update({
    "📦 Stock Register": "📦 স্টক রেজিস্টার", "📋 Register": "📋 রেজিস্টার", "➕ Add Item": "➕ সামগ্রী যোগ",
    "✏️ Update / Write-off": "✏️ হালনাগাদ / বাতিল",
})


def _stock_key(store):
    return f"departments/{store.slug}/stock/register"


def stock_items(store):
    return doc_get(_stock_key(store), []) or []


@locked
def stock_add(store, rec, user):
    items = stock_items(store)
    code = DEPT_CODES.get(store.slug, store.slug.upper()[:6])
    rec["id"] = secrets.token_hex(4)
    rec["stock_no"] = rec["stock_no"] or f"{code}-ST-{len(items) + 1:04d}"
    rec["history"] = [f"{now_str()} · {user}: added, qty {rec['qty']}"]
    items.append(rec)
    doc_put(_stock_key(store), items)
    return rec["stock_no"]


@locked
def stock_update(store, sid, changes, note, user, write_off=0):
    items = stock_items(store)
    it = next((i for i in items if i["id"] == sid), None)
    if not it or write_off > it["qty"]:
        return False
    it.update(changes)
    if write_off:
        it["qty"] -= write_off
        it["written_off"] = it.get("written_off", 0) + write_off
    it.setdefault("history", []).append(f"{now_str()} · {user}: {note}")
    doc_put(_stock_key(store), items)
    return True


def render_stock(store, user):
    banner(tr("📦 Stock Register"), store.dept)
    if not can_manage(user, store.dept):
        st.info("Only faculty of this department and the administrator can open the Stock Register.")
        return
    if "stock_msg" in st.session_state:
        st.success(st.session_state.pop("stock_msg"))
    items = stock_items(store)
    t_reg, t_add, t_upd = st.tabs([tr("📋 Register"), tr("➕ Add Item"), tr("✏️ Update / Write-off")])

    with t_reg:
        if not items:
            st.info("No items in the stock register yet.")
        else:
            cat = st.selectbox("Category", ["All"] + STOCK_CATEGORIES, key="stk_filter")
            df = pd.DataFrame([{
                "Stock No.": i["stock_no"], "Item": i["item"], "Category": i["category"], "Quantity": i["qty"],
                "Written off": i.get("written_off", 0), "Unit cost": i["cost"], "Value": i["qty"] * i["cost"],
                "Purchase date": i["bought"], "Bill No.": i["bill"], "Supplier": i["supplier"],
                "Location": i["location"], "Condition": i["condition"], "Verified on": i.get("verified", ""),
                "Remarks": i["remarks"]} for i in items if cat in ("All", i["category"])])
            show_df(df)
            if len(df):
                st.markdown(f"**Total value:** ₹{df['Value'].sum():,.2f}")
                st.download_button("⬇️ Download register (CSV)", df.to_csv(index=False).encode("utf-8-sig"),
                                   f"stock_register_{store.slug}.csv", "text/csv", key="stk_csv")

    with t_add:
        with st.form("stk_add", clear_on_submit=True):
            item = st.text_input("Item name *")
            c1, c2, c3 = st.columns(3)
            cat = c1.selectbox("Category", STOCK_CATEGORIES)
            qty = c2.number_input("Quantity", min_value=1, value=1, step=1)
            cost = c3.number_input("Unit cost (₹)", min_value=0.0, value=0.0)
            bought = c1.date_input("Purchase date", value=None, format="DD/MM/YYYY")
            bill = c2.text_input("Bill No.")
            supplier = c3.text_input("Supplier")
            stock_no = c1.text_input("Stock No. (blank = automatic)")
            location = c2.text_input("Location")
            condition = c3.selectbox("Condition", STOCK_CONDITIONS)
            remarks = st.text_input("Remarks")
            if st.form_submit_button("Add to register"):
                if not item.strip():
                    st.error("Please enter the item name.")
                else:
                    no = stock_add(store, {
                        "item": item.strip(), "category": cat, "qty": int(qty), "cost": float(cost),
                        "bought": bought.isoformat() if bought else "", "bill": bill.strip(),
                        "supplier": supplier.strip(), "stock_no": stock_no.strip(), "location": location.strip(),
                        "condition": condition, "remarks": remarks.strip()}, user["username"])
                    st.session_state["stock_msg"] = f"Added: {no}"
                    st.rerun()

    with t_upd:
        if not items:
            st.info("Add an item first.")
            return
        by_id = {i["id"]: i for i in items}
        sid = st.selectbox("Item", list(by_id), key="stk_pick",
                           format_func=lambda k: f"{by_id[k]['stock_no']} · {by_id[k]['item']}")
        it = by_id[sid]
        with st.form(f"stk_upd_{sid}"):
            qty = st.number_input("Correct quantity", min_value=0, value=int(it["qty"]), step=1)
            location = st.text_input("Location", it["location"])
            condition = st.selectbox("Condition", STOCK_CONDITIONS, index=STOCK_CONDITIONS.index(it["condition"]))
            verified = st.date_input("Physically verified on", value=None, format="DD/MM/YYYY")
            remarks = st.text_input("Remarks", it["remarks"])
            if st.form_submit_button("Save changes"):
                ch = {"qty": int(qty), "location": location.strip(), "condition": condition, "remarks": remarks.strip()}
                if verified:
                    ch["verified"] = verified.isoformat()
                stock_update(store, sid, ch, f"updated, qty {int(qty)}, {condition}", user["username"])
                st.session_state["stock_msg"] = "Saved."
                st.rerun()
        if it["qty"] > 0:
            with st.form(f"stk_off_{sid}", clear_on_submit=True):
                n = st.number_input("Quantity to write off", min_value=1, max_value=int(it["qty"]), value=1, step=1)
                reason = st.text_input("Reason (breakage, loss, disposal) *")
                if st.form_submit_button("Write off"):
                    if not reason.strip():
                        st.error("Please give the reason.")
                    elif stock_update(store, sid, {}, f"wrote off {int(n)}: {reason.strip()}", user["username"], int(n)):
                        st.session_state["stock_msg"] = "Written off."
                        st.rerun()
        st.caption("History")
        for line in reversed(it.get("history", [])):
            st.text(line)


def render_library(store, user):
    banner(tr("📖 Department Library"), tr("Catalogue, issue & return, fines and library reports for this department"))
    can_edit = bool(user and can_manage(user, store.dept))
    settings = store.library_settings()
    currency = settings.get("currency") or "₹"

    if can_edit:
        tabs = st.tabs([
            tr("📚 Catalogue"),
            tr("➕ Add / Accession"),
            tr("🔄 Issue & Return"),
            tr("💰 Fines"),
            tr("📄 Scanned registers"),
            tr("📊 Library Reports"),
            tr("⚙️ Library Settings"),
        ])
        with tabs[0]:
            _lib_catalogue_view(store, can_edit=True)
        with tabs[1]:
            _lib_accession(store, user)
        with tabs[2]:
            _lib_circulation(store, user, settings)
        with tabs[3]:
            _lib_fines(store, settings, currency)
        with tabs[4]:
            _lib_scanned_docs(store, user, can_edit=True)
        with tabs[5]:
            _lib_reports(store, settings, currency)
        with tabs[6]:
            _lib_settings(store, settings)
    else:
        st.info(tr("Browse the departmental catalogue. Faculty manage issue, return and fines."))
        t1, t2, t3 = st.tabs([tr("📚 Catalogue"), tr("My Loans"), tr("📄 Scanned registers")])
        with t1:
            _lib_catalogue_view(store, can_edit=False)
        with t2:
            _lib_student_loans(store)
        with t3:
            _lib_scanned_docs(store, user, can_edit=False)


def _lib_catalogue_view(store, can_edit=False):
    books = store.library_catalogue()
    if not books:
        st.info(tr("No books in the catalogue yet."))
        return
    q = st.text_input(tr("Search catalogue"), placeholder=tr("Title / Author / Accession / ISBN"), key="lib_search")
    cats = [tr("All categories")] + sorted({b.get("category") or "General" for b in books})
    c1, c2, c3 = st.columns(3)
    cat = c1.selectbox(tr("Category"), cats, key="lib_cat")
    avail_only = c2.checkbox(tr("Available only"), key="lib_avail")
    show_wd = c3.checkbox(tr("Show withdrawn"), key="lib_wd") if can_edit else False

    def match(b):
        if not show_wd and b.get("status") == "withdrawn":
            return False
        if avail_only and int(b.get("copies_available") or 0) < 1:
            return False
        if cat != tr("All categories") and (b.get("category") or "General") != cat:
            if (b.get("category") or "General") not in (cat, tr(cat) if isinstance(cat, str) else cat):
                return False
        if q:
            blob = " ".join(str(b.get(k) or "") for k in
                            ("title", "author", "accession_no", "isbn", "publisher")).lower()
            if q.strip().lower() not in blob:
                return False
        return True

    mats = {m["id"]: m for m in store.materials()}
    rows, matched_books = [], []
    for b in books:
        if not match(b):
            continue
        matched_books.append(b)
        rows.append({
            "ID": b.get("id"),
            tr("Accession No."): b.get("accession_no"),
            tr("Title"): b.get("title"),
            tr("Author"): b.get("author"),
            tr("Category"): b.get("category"),
            tr("Copies"): f"{b.get('copies_available', 0)} / {b.get('copies_total', 0)}",
            tr("Location"): b.get("location") or "—",
            tr("Status"): tr(b.get("status") or "available"),
            "Digital Copy": "Yes" if b.get("linked_material_id") in mats else "—",
        })
    if not rows:
        st.info(tr("No books in the catalogue yet."))
        return
    df = pd.DataFrame(rows)
    st.dataframe(df.drop(columns=["ID"], errors="ignore"), hide_index=True, use_container_width=True)

    linked_books = [b for b in matched_books if b.get("linked_material_id") in mats]
    if linked_books:
        st.markdown("#### 📖 Digital Books Linked for Chapter Search & Study Guides")
        for b in linked_books:
            mid = b["linked_material_id"]
            c_info, c_btn = st.columns([3, 1.5])
            c_info.markdown(f"**{b.get('title')}** (`{b.get('accession_no')}`)")
            c_btn.button(
                tr("🔎 Search Chapters & Summarise"),
                key=f"lib_open_mat_{b.get('id')}",
                on_click=_open_linked_material,
                args=(mid, lang()),
                **STRETCH,
            )

    st.download_button(
        tr("Download catalogue (CSV)"),
        pd.DataFrame(books).to_csv(index=False).encode("utf-8-sig"),
        file_name=f"{store.slug}_library_catalogue.csv",
        mime="text/csv",
        key="lib_cat_dl",
    )

    if can_edit and books:
        st.markdown("---")
        st.markdown(tr("Edit book"))
        options = {f"{b.get('accession_no')} — {b.get('title')}": b.get("id") for b in books}
        sel = st.selectbox(tr("Select book"), list(options), key="lib_edit_sel")
        bid = options[sel]
        book = next(b for b in books if b.get("id") == bid)
        mat_opts = [""] + list(mats)
        cur_mid = book.get("linked_material_id") if book.get("linked_material_id") in mats else ""
        with st.form(f"lib_edit_{bid}"):
            t = st.text_input(tr("Title"), value=book.get("title") or "")
            a = st.text_input(tr("Author"), value=book.get("author") or "")
            pub = st.text_input(tr("Publisher"), value=book.get("publisher") or "")
            yr = st.text_input(tr("Year"), value=book.get("year") or "")
            isbn = st.text_input(tr("ISBN"), value=book.get("isbn") or "")
            cat_e = st.selectbox(
                tr("Category"), LIBRARY_CATEGORIES,
                index=LIBRARY_CATEGORIES.index(book.get("category"))
                if book.get("category") in LIBRARY_CATEGORIES else 0,
            )
            copies = st.number_input(tr("Number of copies"), min_value=1, value=int(book.get("copies_total") or 1))
            loc = st.text_input(tr("Shelf / Location"), value=book.get("location") or "")
            linked_mid = st.selectbox(
                tr("Link to Digital Book / Study Material (optional)"),
                mat_opts,
                index=mat_opts.index(cur_mid),
                format_func=lambda x: tr("None") if not x else f"{x} · {mats[x]['title']}",
            )
            if st.form_submit_button(tr("💾 Save Progress"), type="primary"):
                store.update_book(bid, {
                    "title": t, "author": a, "publisher": pub, "year": yr, "isbn": isbn,
                    "category": cat_e, "copies_total": copies, "location": loc,
                    "linked_material_id": linked_mid,
                })
                st.success(tr("Book updated."))
                st.rerun()
        if book.get("status") != "withdrawn":
            if st.button(tr("Withdraw book"), key=f"lib_wd_{bid}"):
                store.withdraw_book(bid)
                st.success(tr("Book withdrawn from circulation."))
                st.rerun()


def _lib_accession(store, user):
    st.markdown(tr("Add book to catalogue"))
    mats = {m["id"]: m for m in store.materials()}
    mat_opts = [""] + list(mats)
    with st.form("lib_add_book"):
        c1, c2 = st.columns(2)
        acc = c1.text_input(tr("Accession number (leave blank to auto-generate)"))
        title = c2.text_input(tr("Title") + " *")
        author = c1.text_input(tr("Author"))
        pub = c2.text_input(tr("Publisher"))
        year = c1.text_input(tr("Year"))
        isbn = c2.text_input(tr("ISBN"))
        cat = c1.selectbox(tr("Category"), LIBRARY_CATEGORIES)
        copies = c2.number_input(tr("Number of copies"), min_value=1, value=1)
        loc = st.text_input(tr("Shelf / Location"))
        linked_mid = st.selectbox(
            tr("Link to Digital Book / Study Material (optional)"),
            mat_opts,
            format_func=lambda x: tr("None") if not x else f"{x} · {mats[x]['title']}",
        )
        if st.form_submit_button(tr("➕ Add / Accession"), type="primary"):
            rec, err = store.add_book({
                "accession_no": acc, "title": title, "author": author, "publisher": pub,
                "year": year, "isbn": isbn, "category": cat, "copies_total": copies, "location": loc,
                "linked_material_id": linked_mid,
            }, user_name=user.get("username") if user else "")
            if err:
                st.error(tr(err))
            else:
                st.success(tr("Book added successfully.") + f" ({rec.get('accession_no')})")
                audit("library_book_added", user["username"] if user else "-", f"{store.dept}/{rec.get('accession_no')}")
                st.rerun()

    st.markdown("---")
    st.markdown(tr("Import books from CSV"))
    st.caption(tr("CSV columns: accession_no (optional), title, author, publisher, year, isbn, category, copies, location"))
    up = st.file_uploader("CSV", type=["csv"], key="lib_csv")
    if up is not None:
        try:
            df = pd.read_csv(up)
            df.columns = [str(c).strip().lower() for c in df.columns]
            added = skipped = 0
            for _, row in df.iterrows():
                title = str(row.get("title") or "").strip()
                if not title:
                    skipped += 1
                    continue
                copies = 1
                try:
                    copies = max(1, int(float(row.get("copies") or 1)))
                except (TypeError, ValueError):
                    pass
                rec, err = store.add_book({
                    "accession_no": str(row.get("accession_no") or "").strip(),
                    "title": title,
                    "author": str(row.get("author") or "").strip(),
                    "publisher": str(row.get("publisher") or "").strip(),
                    "year": str(row.get("year") or "").strip(),
                    "isbn": str(row.get("isbn") or "").strip(),
                    "category": str(row.get("category") or "General").strip() or "General",
                    "copies_total": copies,
                    "location": str(row.get("location") or "").strip(),
                }, user_name=user.get("username") if user else "")
                if err:
                    skipped += 1
                else:
                    added += 1
            st.success(trf("Books imported: {0} added, {1} skipped (duplicates or invalid).", added, skipped))
            if added:
                audit("library_csv_import", user["username"] if user else "-", f"{store.dept}/{added}")
                st.rerun()
        except Exception as e:
            st.error(str(e))


def _lib_circulation(store, user, settings):
    books = [b for b in store.library_catalogue()
             if b.get("status") != "withdrawn" and int(b.get("copies_available") or 0) > 0]
    st.markdown(tr("Issue a book"))
    with st.form("lib_issue"):
        labels = {}
        if books:
            labels = {f"{b.get('accession_no')} — {b.get('title')} ({b.get('copies_available')} avail.)": b.get("id")
                      for b in books}
            book_label = st.selectbox(tr("Select book (available only)"), list(labels))
        else:
            st.warning(tr("No available copies of this book."))
            book_label = None
        mtype_labels = [tr("Student (from roster)"), tr("Faculty / Staff"), tr("Other member")]
        mtype = st.selectbox(tr("Member type"), mtype_labels)
        mt = "student"
        if mtype == tr("Faculty / Staff"):
            mt = "faculty"
        elif mtype == tr("Other member"):
            mt = "other"

        roster = store.roster()
        if mt == "student" and roster:
            opts = {f"{v.get('roll')} — {v.get('name')}": k for k, v in roster.items()}
            pick = st.selectbox(tr("Roll number"), list(opts))
            member_id = roster[opts[pick]]["roll"]
            member_name = roster[opts[pick]]["name"]
        else:
            member_id = st.text_input(tr("Member ID / Username") if mt != "student" else tr("Roll number"))
            member_name = st.text_input(tr("Member name"))
        due_days = st.number_input(tr("Loan period (days)"), min_value=1, value=int(settings.get("loan_days") or 14))
        notes = st.text_input(tr("Notes"))
        if st.form_submit_button(tr("Issue book"), type="primary"):
            if not books or not book_label:
                st.error(tr("No available copies of this book."))
            elif not str(member_id or "").strip():
                st.error("Member required.")
            else:
                bid = labels[book_label]
                issue, err = store.issue_book(
                    bid, mt, member_id, member_name,
                    issued_by=user.get("username") if user else "",
                    notes=notes, due_days=int(due_days),
                )
                if err:
                    st.error(tr(err))
                else:
                    st.success(trf("Book issued successfully. Due: {0}", issue["due_at"][:10]))
                    audit("library_issue", user["username"] if user else "-", f"{store.dept}/{issue['accession_no']}")
                    st.rerun()

    st.markdown("---")
    st.markdown(tr("Active loans"))
    issues = [i for i in store.library_issues() if i.get("status") == "issued"]
    if not issues:
        st.info(tr("No active loans."))
        return
    for i in issues:
        i["_fine_now"] = store._fine_for_issue(i, settings)
        due = parse_dt(i.get("due_at"))
        i["_overdue"] = bool(due and now() > due)

    issues_sorted = sorted(issues, key=lambda x: x.get("due_at") or "")
    for iss in issues_sorted:
        overdue_tag = " ⚠️" if iss.get("_overdue") else ""
        with st.expander(
            f"{iss.get('accession_no')} — {iss.get('title')} → {iss.get('member_name')} ({iss.get('member_id')})"
            f" · due {str(iss.get('due_at') or '')[:10]}{overdue_tag}"
        ):
            c1, c2, c3 = st.columns(3)
            c1.write(f"**{tr('Issued on')}:** {str(iss.get('issued_at') or '')[:16]}")
            c2.write(f"**{tr('Due on')}:** {str(iss.get('due_at') or '')[:10]}")
            c3.write(f"**{tr('Fine amount')}:** {settings.get('currency', '₹')}{iss.get('_fine_now', 0):.2f}")
            if iss.get("notes"):
                st.caption(f"{tr('Notes')}: {iss['notes']}")
            b1, b2, b3 = st.columns(3)
            if b1.button(tr("Return"), key=f"ret_{iss['id']}"):
                out, err = store.return_book(iss["id"], mark_lost=False)
                if err:
                    st.error(tr(err))
                else:
                    fine = float(out.get("fine_amount") or 0)
                    if fine > 0:
                        st.warning(trf("Returned. Fine due: {0} {1}", settings.get("currency", "₹"), f"{fine:.2f}"))
                    else:
                        st.success(tr("Returned with no fine."))
                    audit("library_return", user["username"] if user else "-", f"{store.dept}/{iss.get('accession_no')}")
                    st.rerun()
            if b2.button(tr("Renew"), key=f"ren_{iss['id']}"):
                out, err = store.renew_book(iss["id"])
                if err:
                    st.error(tr(err))
                else:
                    st.success(trf("Renewed. New due date: {0}", str(out.get("due_at") or "")[:10]))
                    audit("library_renew", user["username"] if user else "-", f"{store.dept}/{iss.get('accession_no')}")
                    st.rerun()
            if b3.button(tr("Mark lost"), key=f"lost_{iss['id']}"):
                out, err = store.return_book(iss["id"], mark_lost=True)
                if err:
                    st.error(tr(err))
                else:
                    st.warning(tr("Book marked as lost. Full replacement fine may apply."))
                    audit("library_lost", user["username"] if user else "-", f"{store.dept}/{iss.get('accession_no')}")
                    st.rerun()


def _lib_fines(store, settings, currency):
    issues = store.library_issues()
    rows = []
    for i in issues:
        if i.get("status") == "issued":
            fine = store._fine_for_issue(i, settings)
        else:
            fine = float(i.get("fine_amount") or 0)
        paid = float(i.get("fine_paid") or 0)
        outstanding = max(0.0, fine - paid)
        if outstanding <= 0 and i.get("status") != "issued":
            continue
        if fine <= 0 and i.get("status") == "issued":
            continue
        rows.append({"issue": i, "fine": fine, "paid": paid, "outstanding": outstanding})

    st.markdown(tr("Outstanding fines"))
    if not rows:
        st.success(tr("No outstanding fines."))
    else:
        for r in rows:
            i = r["issue"]
            label = (f"{i.get('accession_no')} — {i.get('member_name')} ({i.get('member_id')}) · "
                     f"{currency}{r['outstanding']:.2f} ({tr(i.get('status') or '')})")
            with st.expander(label):
                st.write(f"**{tr('Fine amount')}:** {currency}{r['fine']:.2f} · "
                         f"**{tr('Amount paid')}:** {currency}{r['paid']:.2f}")
                amt = st.number_input(tr("Amount paid"), min_value=0.0, value=float(r["outstanding"]),
                                      step=1.0, key=f"pay_{i['id']}")
                if st.button(tr("Record fine payment"), key=f"paybtn_{i['id']}"):
                    store.pay_fine(i["id"], amt)
                    st.success(tr("Payment recorded."))
                    st.rerun()

    st.markdown("---")
    st.markdown(tr("Overdue loans"))
    overdue = []
    for i in issues:
        if i.get("status") != "issued":
            continue
        due = parse_dt(i.get("due_at"))
        if due and now() > due:
            days = (now().date() - due.date()).days
            overdue.append({
                tr("Accession No."): i.get("accession_no"),
                tr("Title"): i.get("title"),
                tr("Issued to"): f"{i.get('member_name')} ({i.get('member_id')})",
                tr("Due on"): str(i.get("due_at") or "")[:10],
                tr("Days overdue"): days,
                tr("Fine amount"): f"{currency}{store._fine_for_issue(i, settings):.2f}",
            })
    if overdue:
        st.dataframe(pd.DataFrame(overdue), hide_index=True, use_container_width=True)
    else:
        st.info(tr("No outstanding fines."))


def _lib_reports(store, settings, currency):
    from collections import Counter
    books = store.library_catalogue()
    issues = store.library_issues()
    active = [i for i in issues if i.get("status") == "issued"]
    overdue = [i for i in active if parse_dt(i.get("due_at")) and now() > parse_dt(i.get("due_at"))]
    collected = sum(float(i.get("fine_paid") or 0) for i in issues)
    outstanding = 0.0
    for i in issues:
        fine = store._fine_for_issue(i, settings) if i.get("status") == "issued" else float(i.get("fine_amount") or 0)
        outstanding += max(0.0, fine - float(i.get("fine_paid") or 0))

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(tr("Titles"), len(books))
    c2.metric(tr("Total books"), sum(int(b.get("copies_total") or 0) for b in books))
    c3.metric(tr("Copies on loan"), len(active))
    c4.metric(tr("Overdue count"), len(overdue))
    c5.metric(tr("Fines collected"), f"{currency}{collected:.2f}")
    st.metric(tr("Fines outstanding"), f"{currency}{outstanding:.2f}")

    cnt = Counter(i.get("title") or i.get("accession_no") for i in issues)
    if cnt:
        st.markdown(tr("Most issued titles"))
        top = pd.DataFrame(cnt.most_common(10), columns=[tr("Title"), "Issues"])
        st.bar_chart(top.set_index(tr("Title")))

    st.markdown(tr("Recent issues"))
    recent = sorted(issues, key=lambda x: x.get("issued_at") or "", reverse=True)[:30]
    if recent:
        df = pd.DataFrame([{
            tr("Accession No."): i.get("accession_no"),
            tr("Title"): i.get("title"),
            tr("Issued to"): i.get("member_name"),
            tr("Issued on"): str(i.get("issued_at") or "")[:16],
            tr("Due on"): str(i.get("due_at") or "")[:10],
            tr("Status"): tr(i.get("status") or ""),
            tr("Fine amount"): float(i.get("fine_amount") or 0),
        } for i in recent])
        st.dataframe(df, hide_index=True, use_container_width=True)

    if issues:
        st.download_button(
            tr("Download circulation log (CSV)"),
            pd.DataFrame(issues).to_csv(index=False).encode("utf-8-sig"),
            file_name=f"{store.slug}_library_circulation.csv",
            mime="text/csv",
            key="lib_circ_dl",
        )


def _lib_settings(store, settings):
    with st.form("lib_settings"):
        loan_days = st.number_input(tr("Loan period (days)"), min_value=1, max_value=365,
                                    value=int(settings.get("loan_days") or 14))
        max_books = st.number_input(tr("Max books per member"), min_value=1, max_value=20,
                                    value=int(settings.get("max_books_per_member") or 3))
        fine = st.number_input(tr("Fine per day (₹)"), min_value=0.0, value=float(settings.get("fine_per_day") or 2.0),
                               step=0.5)
        renew = st.number_input(tr("Renewal limit"), min_value=0, max_value=10,
                                value=int(settings.get("renewal_limit") or 1))
        prefix = st.text_input(tr("Accession number prefix"),
                               value=settings.get("accession_prefix") or "")
        if st.form_submit_button(tr("💾 Save Progress"), type="primary"):
            store.save_library_settings({
                "loan_days": int(loan_days),
                "max_books_per_member": int(max_books),
                "fine_per_day": float(fine),
                "renewal_limit": int(renew),
                "currency": settings.get("currency") or "₹",
                "accession_prefix": prefix.strip(),
            })
            st.success(tr("Settings saved."))
            st.rerun()


def _lib_scanned_docs(store, user, can_edit=False):
    st.caption(tr("Scanned departmental registers and photos of old paper records. Faculty upload; everyone can view."))
    st.caption(tr("Link materials use almost no Supabase storage. Prefer Drive links for books, large PYQs and scanned registers."))
    if can_edit:
        u1, u2 = st.tabs([tr("File upload (uses Supabase space — keep small)"), tr("🔗 Google Drive / external link")])
        with u1:
            st.markdown(tr("Upload scanned register or photo"))
            with st.form("lib_doc_upload"):
                dtype = st.selectbox(tr("Document type"), LIBRARY_DOC_TYPES, key="lib_up_type")
                title = st.text_input(tr("Title / description"),
                                      placeholder=tr("e.g. Accession Register 2018–2022, pages 1–40"), key="lib_up_title")
                acc = st.text_input(tr("Related accession no. (optional)"), key="lib_up_acc")
                up = st.file_uploader(tr("Upload document"), type=LIBRARY_DOC_EXTS)
                st.caption(trf("Allowed: PDF, PNG, JPG · max {0} MB per file", MAX_LIBRARY_DOC_MB))
                if st.form_submit_button(tr("Upload document"), type="primary"):
                    if not up:
                        st.error("Choose a file.")
                    elif up.size > MAX_LIBRARY_DOC_MB * 1024 * 1024:
                        st.error(trf("'{0}' is larger than {1} MB and was skipped.", up.name, MAX_LIBRARY_DOC_MB))
                    else:
                        data = up.getvalue()
                        did = store.add_library_document(
                            {
                                "doc_type": dtype,
                                "title": (title or up.name).strip(),
                                "accession_no": (acc or "").strip(),
                            },
                            up.name,
                            data,
                            user_name=user.get("username") if user else "",
                        )
                        audit("library_doc_upload", user["username"] if user else "-", f"{store.dept}/{did}")
                        st.success(tr("Document uploaded."))
                        st.rerun()
        with u2:
            st.markdown(tr("Add scanned register by Google Drive link"))
            st.caption(tr("Paste a shareable Google Drive (or any) link. The file stays on Drive — only the link is stored here (saves Supabase space)."))
            with st.form("lib_doc_link"):
                dtype = st.selectbox(tr("Document type"), LIBRARY_DOC_TYPES, key="lib_link_type")
                title = st.text_input(tr("Title / description"), key="lib_link_title")
                acc = st.text_input(tr("Related accession no. (optional)"), key="lib_link_acc")
                url = st.text_input(tr("Shareable link (Google Drive, OneDrive, etc.)"),
                                    placeholder=tr("https://drive.google.com/file/d/..."), key="lib_link_url")
                if st.form_submit_button(tr("Add link"), type="primary"):
                    url = (url or "").strip()
                    if not (title or "").strip():
                        st.error(tr("Title / description") + " — required")
                    elif not (url.startswith("http://") or url.startswith("https://")):
                        st.error(tr("Please paste a valid http(s) link."))
                    else:
                        did = store.add_library_document_link(
                            {
                                "doc_type": dtype,
                                "title": title.strip(),
                                "accession_no": (acc or "").strip(),
                            },
                            url,
                            user_name=user.get("username") if user else "",
                        )
                        audit("library_doc_link", user["username"] if user else "-", f"{store.dept}/{did}")
                        st.success(tr("Link saved. Students will open it on Google Drive."))
                        st.rerun()

    docs = store.library_documents()
    if not docs:
        st.info(tr("No scanned registers uploaded yet."))
        return

    types = [tr("All types")] + sorted({d.get("doc_type") or "Other" for d in docs})
    filt = st.selectbox(tr("Filter by type"), types, key="lib_doc_filt")
    for d in docs:
        if filt != tr("All types") and (d.get("doc_type") or "Other") != filt:
            continue
        label = f"{d.get('doc_type') or 'Other'} — {d.get('title') or d.get('filename')}"
        if d.get("accession_no"):
            label += f" · {d.get('accession_no')}"
        with st.expander(label):
            st.caption(
                f"{tr('Uploaded by')}: {d.get('uploaded_by') or '—'} · "
                f"{str(d.get('uploaded_at') or '')[:16]} · "
                f"{d.get('filename')} ({(d.get('size') or 0) // 1024} KB)"
            )
            if d.get("external_url") or d.get("storage") == "external":
                st.info(tr("This item is stored on Google Drive (or another external site). Nothing large is kept in the college portal database."))
                st.link_button(tr("Open on Google Drive / external site"), d.get("external_url") or "#")
            else:
                link = store.library_document_link(d["id"])
                data = None
                if link:
                    st.markdown(f"[{tr('Open file')}]({link})")
                else:
                    data = store.read_library_document(d["id"])
                    if data:
                        mime = mimetypes.guess_type(d.get("filename") or "")[0] or "application/octet-stream"
                        st.download_button(
                            tr("View / download"),
                            data,
                            file_name=d.get("filename") or f"{d['id']}.bin",
                            mime=mime,
                            key=f"lib_doc_dl_{d['id']}",
                        )
                        ext = (Path(d.get("filename") or "").suffix or "").lower()
                        if ext in (".png", ".jpg", ".jpeg", ".webp"):
                            st.image(data, use_container_width=True)
            if can_edit:
                if st.button(tr("Delete document"), key=f"lib_doc_del_{d['id']}"):
                    store.delete_library_document(d["id"])
                    audit("library_doc_delete", user["username"] if user else "-", f"{store.dept}/{d['id']}")
                    st.success(tr("Document deleted."))
                    st.rerun()


def _lib_student_loans(store):
    stu = current_student(store.dept)
    if not stu:
        st.info(tr("Student loans (sign in with roll + PIN to see yours)"))
        return
    loans = store.member_active_loans("student", stu.get("roll") or "")
    if not loans:
        loans = store.member_active_loans("student", norm_roll(stu.get("roll") or ""))
    if not loans:
        st.success(tr("You have no books on loan."))
        return
    settings = store.library_settings()
    currency = settings.get("currency") or "₹"
    for i in loans:
        fine = store._fine_for_issue(i, settings)
        due = str(i.get("due_at") or "")[:10]
        st.markdown(
            f"**{i.get('title')}** (`{i.get('accession_no')}`)  \n"
            f"{tr('Issued on')}: {str(i.get('issued_at') or '')[:16]} · {tr('Due on')}: {due}  \n"
            f"{tr('Fine amount')}: {currency}{fine:.2f}"
        )


