"""Departmental portal - stock."""
import pandas as pd
import secrets
import streamlit as st
from portal.translations_bn import BN
from portal.i18n import tr
from portal.storage_backends import doc_get, doc_put, locked, now_str
from portal.department_store import DEPT_CODES
from portal.auth import can_manage
from portal.ui import TEACHER_PAGES, banner, show_df
from portal.views.library import P_STOCK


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
