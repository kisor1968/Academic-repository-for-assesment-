"""Departmental portal - auth."""
import hashlib
import hmac
import secrets
import streamlit as st
import time
from datetime import datetime
from portal.config import (
    LOCKOUT_MINUTES,
    MAX_FAILED_LOGINS,
    MIN_PASSWORD_LEN,
    PBKDF2_ITERATIONS,
    SESSION_TIMEOUT_MIN,
    STUDENT_SESSION_HOURS,
)
from portal.i18n import tr
from portal.storage_backends import backend, doc_get, doc_put, locked, now, slugify
from portal.department_store import DeptStore
from portal.ui import STRETCH


# ======================================================================
# AUTH — Authentication, role-based access control (RBAC), lockouts and audit log.
# ======================================================================
K_ACCOUNTS = "auth/accounts"
K_LOCKS = "auth/lockouts"
RESERVED_USERNAMES = {"admin", "administrator", "root"}


# ---------------------------------------------------------------- hashing
def hash_secret(secret, iterations=None):
    iterations = iterations or PBKDF2_ITERATIONS
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", secret.encode(), salt, iterations)
    return {"salt": salt.hex(), "hash": digest.hex(), "iterations": iterations}


def verify_secret(secret, rec):
    digest = hashlib.pbkdf2_hmac(
        "sha256", secret.encode(), bytes.fromhex(rec["salt"]), int(rec["iterations"])
    )
    return hmac.compare_digest(digest.hex(), rec["hash"])


@st.cache_resource
def _dummy_record():
    return hash_secret("dummy-value-for-constant-time-checks")


def password_problem(pw):
    if len(pw) < MIN_PASSWORD_LEN:
        return f"Password must be at least {MIN_PASSWORD_LEN} characters."
    if not any(c.isalpha() for c in pw) or not any(c.isdigit() for c in pw):
        return "Password must contain both letters and digits."
    return None


# ---------------------------------------------------------------- audit & lockouts
def audit(event, user="-", detail=""):
    backend().log(f"{now():%Y-%m-%d %H:%M:%S} | {event} | {user} | {detail}")


def read_audit(limit=60):
    return backend().read_log(limit)


def lock_remaining(key):
    rec = doc_get(K_LOCKS, {}).get(key)
    if not rec:
        return 0
    return max(0, int(rec.get("locked_until", 0) - time.time()))


@locked
def register_failure(key):
    locks = doc_get(K_LOCKS, {})
    rec = locks.get(key, {"count": 0, "locked_until": 0})
    rec["count"] += 1
    if rec["count"] >= MAX_FAILED_LOGINS:
        rec["locked_until"] = time.time() + LOCKOUT_MINUTES * 60
        rec["count"] = 0
    locks[key] = rec
    doc_put(K_LOCKS, locks)


@locked
def clear_failures(key):
    locks = doc_get(K_LOCKS, {})
    if key in locks:
        del locks[key]
        doc_put(K_LOCKS, locks)


# ---------------------------------------------------------------- accounts
def _load():
    data = doc_get(K_ACCOUNTS, {})
    data.setdefault("teachers", {})
    return data


@locked
def ensure_admin_bootstrap():
    """First run: create the admin account with a random password printed to the SERVER console."""
    data = _load()
    if data.get("admin"):
        return
    temp = secrets.token_urlsafe(9)
    rec = hash_secret(temp)
    rec["must_change"] = True
    data["admin"] = rec
    doc_put(K_ACCOUNTS, data)
    audit("admin_bootstrap", "system", "admin account created")
    bar = "=" * 64
    print(f"\n{bar}\n  FIRST RUN - administrator account created\n"
          f"  Username : admin\n  Password : {temp}\n"
          f"  (shown only once - you must change it at first login)\n{bar}\n", flush=True)


@locked
def apply_admin_reset_secret():
    """Recovery: if ADMIN_RESET_PASSWORD is set in Streamlit Secrets, make it the admin password.

    The admin must change it at next login. It is applied once per secret value (so changing the
    password later is not overwritten); put a different value in Secrets to reset again.
    """
    if st.session_state.get("_admin_reset_checked"):
        return
    st.session_state["_admin_reset_checked"] = True
    try:
        pw = st.secrets.get("ADMIN_RESET_PASSWORD")
    except Exception:  # no secrets configured
        return
    if not pw:
        return
    pw = str(pw)
    data = _load()
    done = data.get("admin_reset_marker")
    if done and verify_secret(pw, done):
        return
    if password_problem(pw):
        st.error("ADMIN_RESET_PASSWORD in Secrets is too weak: " + password_problem(pw))
        return
    rec = hash_secret(pw)
    rec["must_change"] = True
    data["admin"] = rec
    data["admin_reset_marker"] = hash_secret(pw)
    doc_put(K_ACCOUNTS, data)
    locks = doc_get(K_LOCKS, {})
    doc_put(K_LOCKS, {k: v for k, v in locks.items() if not k.startswith("login:*:")})
    audit("admin_password_reset", "system", "via Streamlit Secrets")


def list_teachers(dept):
    return sorted(_load()["teachers"].get(slugify(dept), {}).keys())


@locked
def add_teacher(dept, username, password, full_name=""):
    username = username.strip().lower()
    if not username or username in RESERVED_USERNAMES:
        return "Choose a different username."
    problem = password_problem(password)
    if problem:
        return problem
    data = _load()
    dept_accounts = data["teachers"].setdefault(slugify(dept), {})
    if username in dept_accounts:
        return "That username already exists in this department."
    rec = hash_secret(password)
    rec.update({"must_change": True, "created": datetime.now().isoformat(timespec="seconds"),
                "full_name": " ".join(full_name.split())[:80]})
    dept_accounts[username] = rec
    doc_put(K_ACCOUNTS, data)
    audit("teacher_created", "admin", f"{dept}/{username}")
    return None


@locked
def reset_teacher_password(dept, username, password):
    problem = password_problem(password)
    if problem:
        return problem
    data = _load()
    acct = data["teachers"].get(slugify(dept), {}).get(username)
    if not acct:
        return "Account not found."
    rec = hash_secret(password)
    rec.update({"must_change": True, "created": acct.get("created", ""), "full_name": acct.get("full_name", "")})
    data["teachers"][slugify(dept)][username] = rec
    doc_put(K_ACCOUNTS, data)
    clear_failures(f"login:{slugify(dept)}:{username}")
    audit("teacher_password_reset", "admin", f"{dept}/{username}")
    return None


@locked
def delete_teacher(dept, username):
    data = _load()
    data["teachers"].get(slugify(dept), {}).pop(username, None)
    doc_put(K_ACCOUNTS, data)
    audit("teacher_deleted", "admin", f"{dept}/{username}")


def _account_record(data, dept, username):
    if username == "admin":
        return data.get("admin")
    return data["teachers"].get(slugify(dept or ""), {}).get(username)


def full_name_of(dept, username):
    return (_account_record(_load(), dept, username) or {}).get("full_name", "")


def person_name(dept, username, saved=""):
    """Name to print on documents: the one saved with the record, else the account's full name, else the username."""
    return saved or full_name_of(dept, username) or username


@locked
def set_full_name(dept, username, full_name):
    data = _load()
    rec = _account_record(data, dept, username)
    if not rec:
        return "Account not found."
    rec["full_name"] = " ".join(full_name.split())[:80]
    doc_put(K_ACCOUNTS, data)
    audit("full_name_changed", username, str(dept or "*"))
    return None


def full_name_form(dept, username):
    with st.form(f"name_{dept}_{username}"):
        name = st.text_input(tr("Full name (printed on report cards and certificates)"),
                             value=full_name_of(dept, username), max_chars=80)
        if st.form_submit_button(tr("💾 Save full name"), **STRETCH):
            err = set_full_name(dept, username, name)
            if err:
                st.error(tr(err))
            else:
                st.success(tr("Full name saved."))


# ---------------------------------------------------------------- session / RBAC
def current_user():
    """Return the logged-in user dict (enforcing idle timeout) or None for students."""
    user = st.session_state.get("auth")
    if not user:
        return None
    if time.time() - user["last_active"] > SESSION_TIMEOUT_MIN * 60:
        audit("session_timeout", user["username"])
        st.session_state.pop("auth", None)
        st.session_state["flash"] = "⏱️ Your session expired. Please sign in again."
        return None
    user["last_active"] = time.time()
    return user


def is_admin(user):
    return bool(user) and user["role"] == "admin" and not user.get("must_change")


def can_manage(user, dept):
    """True only for the department's own teacher (or the admin) - never for students."""
    if not user or user.get("must_change") or not dept:
        return False
    if user["role"] == "admin":
        return True
    return user["role"] == "teacher" and user["dept"] == slugify(dept)


def login(username, password, dept):
    """Returns (ok, message)."""
    uname = username.strip().lower()
    if not uname or not password:
        return False, "Enter both username and password."
    is_admin_login = uname == "admin"
    if not is_admin_login and not dept:
        return False, "Select your department on the Home page first."
    scope = "*" if is_admin_login else slugify(dept)
    key = f"login:{scope}:{uname}"
    wait = lock_remaining(key)
    if wait:
        return False, f"Too many failed attempts. Try again in {max(1, wait // 60 + 1)} minute(s)."

    data = _load()
    rec = data.get("admin") if is_admin_login else data["teachers"].get(scope, {}).get(uname)
    ok = verify_secret(password, rec or _dummy_record()) and rec is not None
    if not ok:
        register_failure(key)
        audit("login_failed", uname, scope)
        return False, "Invalid username or password."

    clear_failures(key)
    st.session_state["auth"] = {
        "role": "admin" if is_admin_login else "teacher",
        "username": uname,
        "dept": None if is_admin_login else scope,
        "must_change": bool(rec.get("must_change")),
        "last_active": time.time(),
    }
    audit("login_ok", uname, scope)
    return True, "Signed in."


def logout():
    user = st.session_state.pop("auth", None)
    if user:
        audit("logout", user["username"])


@locked
def change_password(user, old, new):
    problem = password_problem(new)
    if problem:
        return problem
    data = _load()
    if user["role"] == "admin":
        rec = data.get("admin")
    else:
        rec = data["teachers"].get(user["dept"], {}).get(user["username"])
    if not rec or not verify_secret(old, rec):
        return "Current password is incorrect."
    if old == new:
        return "New password must differ from the current one."
    new_rec = hash_secret(new)
    new_rec["created"] = rec.get("created", "")
    new_rec["full_name"] = rec.get("full_name", "")
    if user["role"] == "admin":
        data["admin"] = new_rec
    else:
        data["teachers"][user["dept"]][user["username"]] = new_rec
    doc_put(K_ACCOUNTS, data)
    st.session_state["auth"]["must_change"] = False
    audit("password_changed", user["username"])
    return None


# ---------------------------------------------------------------- students (roster login)
def student_login(dept, roll, pin):
    """Roll number + PIN from the department roster. Returns (ok, message)."""
    store = DeptStore(dept)
    key_roll = store.norm_roll(roll)
    if not key_roll or not pin:
        return False, "Enter both roll number and PIN."
    lock_key = f"student:{store.slug}:{key_roll}"
    wait = lock_remaining(lock_key)
    if wait:
        return False, f"Too many failed attempts. Try again in {max(1, wait // 60 + 1)} minute(s)."
    rec = store.roster().get(key_roll)
    ok = verify_secret(pin, rec["pin"] if rec else _dummy_record())
    if not (rec and ok):
        register_failure(lock_key)
        audit("student_login_failed", key_roll, store.slug)
        return False, "Invalid roll number or PIN."
    clear_failures(lock_key)
    st.session_state["student"] = {"dept": store.slug, "roll": rec["roll"], "key": key_roll, "name": rec["name"],
                                   "semester": rec.get("semester", ""), "last_active": time.time()}
    audit("student_login_ok", key_roll, store.slug)
    return True, "Signed in."


def current_student(dept):
    """The signed-in student of THIS department (or None)."""
    s = st.session_state.get("student")
    if not s or not dept or s["dept"] != slugify(dept):
        return None
    if time.time() - s["last_active"] > STUDENT_SESSION_HOURS * 3600:
        st.session_state.pop("student", None)
        return None
    s["last_active"] = time.time()
    return s


def student_logout():
    st.session_state.pop("student", None)
