"""College Lab Attendance & Experiment Tracker
Departments -> individual teacher login -> rotating-QR student attendance.
Data tables: Supabase (PostgreSQL).  Records, backups & saved reports: their OWN Backblaze B2 bucket
(secrets section [b2_attendance]; the portal's B2_* secrets are not used or changed by this file).
Run locally:  streamlit run lab_attendance.py   (needs .streamlit/secrets.toml)

Two ways to use this file (it needs no change to switch):
  1. Stand-alone: its own staff login, as before.
  2. Inside the departmental portal (question.py): the portal's faculty login is the only login.
     The portal calls render_embedded(portal) for teachers and render_student() for QR scans.
"""
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import tempfile
import time
import zipfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from datetime import time as dtime
from xml.sax.saxutils import escape as xml_escape

import bcrypt
import pandas as pd
import psycopg2
import qrcode
import streamlit as st
import streamlit.components.v1 as components
from psycopg2.extras import RealDictCursor
from psycopg2.pool import PoolError, ThreadedConnectionPool

ROT_STEP, ROT_GRACE = 30, 1   # QR code changes every 30 s; accepted for 30-60 s
SUBMIT_SEC = 120              # after a valid scan, time allowed to type roll number and PIN
MAX_FAILS, LOCK_MIN, PIN_LEN = 5, 10, 4
TIME_SLOTS = ["09:00 - 11:00", "11:00 - 13:00", "14:00 - 16:00", "16:00 - 18:00"]
THEORY_SLOTS = ["09:00 - 09:50", "10:00 - 10:50", "11:00 - 11:50", "12:00 - 12:50",
                "14:00 - 14:50", "15:00 - 15:50", "16:00 - 16:50"]

CODE_STEP, CODE_GRACE = 60, 1   # class code changes every 60 s; accepted for 60-120 s
MODE_LABELS = {
    "qr": "QR code shown on a screen",
    "code": "Class code: read it out or write it on the board (no screen needed)",
    "both": "Both: QR code on a screen and class code",
    "roll": "Teacher roll call only (students do not use phones)",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS departments(id SERIAL PRIMARY KEY, name TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id SERIAL PRIMARY KEY, dept_id INTEGER REFERENCES departments(id),
  name TEXT NOT NULL, username TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','coordinator','teacher')),
  must_change INTEGER DEFAULT 1, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS students(
  id SERIAL PRIMARY KEY, dept_id INTEGER NOT NULL REFERENCES departments(id),
  roll TEXT NOT NULL, name TEXT NOT NULL, programme TEXT DEFAULT '',
  semester TEXT DEFAULT '', batch TEXT DEFAULT '', pin_hash TEXT NOT NULL,
  UNIQUE(dept_id, roll));
CREATE TABLE IF NOT EXISTS courses(
  id SERIAL PRIMARY KEY, dept_id INTEGER NOT NULL REFERENCES departments(id),
  code TEXT NOT NULL, title TEXT NOT NULL, UNIQUE(dept_id, code));
CREATE TABLE IF NOT EXISTS experiments(
  id SERIAL PRIMARY KEY, course_id INTEGER NOT NULL REFERENCES courses(id),
  number INTEGER, title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  id SERIAL PRIMARY KEY, dept_id INTEGER NOT NULL REFERENCES departments(id),
  course_id INTEGER NOT NULL REFERENCES courses(id), experiment_id INTEGER,
  topic TEXT NOT NULL, batch TEXT NOT NULL, teacher_id INTEGER NOT NULL,
  start_ts TEXT NOT NULL, window_min INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', token TEXT NOT NULL, closed_ts TEXT,
  archived_ts TEXT);
CREATE TABLE IF NOT EXISTS attendance(
  id SERIAL PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES sessions(id),
  student_id INTEGER NOT NULL REFERENCES students(id),
  ts TEXT NOT NULL, method TEXT NOT NULL, UNIQUE(session_id, student_id));
CREATE TABLE IF NOT EXISTS experiment_completion(
  id SERIAL PRIMARY KEY, dept_id INTEGER NOT NULL REFERENCES departments(id),
  session_id INTEGER NOT NULL REFERENCES sessions(id),
  experiment_id INTEGER REFERENCES experiments(id),
  course_id INTEGER NOT NULL REFERENCES courses(id),
  student_id INTEGER NOT NULL REFERENCES students(id),
  teacher_id INTEGER NOT NULL, completed_ts TEXT NOT NULL, remarks TEXT DEFAULT '',
  UNIQUE(session_id, student_id));
CREATE TABLE IF NOT EXISTS teacher_batches(
  id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL,
  dept_id INTEGER NOT NULL REFERENCES departments(id),
  batch TEXT NOT NULL, UNIQUE(user_id, batch));
CREATE TABLE IF NOT EXISTS attempts(id SERIAL PRIMARY KEY, kind TEXT, ref INTEGER, ts TEXT);
CREATE TABLE IF NOT EXISTS audit_log(
  id SERIAL PRIMARY KEY, ts TEXT, user_id INTEGER, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS programmes(
  id SERIAL PRIMARY KEY, dept_id INTEGER NOT NULL REFERENCES departments(id),
  name TEXT NOT NULL, UNIQUE(dept_id, name));
CREATE TABLE IF NOT EXISTS semesters(
  id SERIAL PRIMARY KEY, dept_id INTEGER NOT NULL REFERENCES departments(id),
  name TEXT NOT NULL, UNIQUE(dept_id, name));
CREATE TABLE IF NOT EXISTS batches(
  id SERIAL PRIMARY KEY, dept_id INTEGER NOT NULL REFERENCES departments(id),
  name TEXT NOT NULL, programme TEXT DEFAULT '', semester TEXT DEFAULT '',
  UNIQUE(dept_id, name));
ALTER TABLE courses ADD COLUMN IF NOT EXISTS programme TEXT DEFAULT '';
ALTER TABLE courses ADD COLUMN IF NOT EXISTS semester TEXT DEFAULT '';
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS slot_date TEXT DEFAULT '';
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS slot TEXT DEFAULT '';
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS late_after_min INTEGER DEFAULT 0;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS auto_closed INTEGER DEFAULT 0;
ALTER TABLE attendance ADD COLUMN IF NOT EXISTS late INTEGER DEFAULT 0;
ALTER TABLE experiments ADD COLUMN IF NOT EXISTS co TEXT DEFAULT '';
ALTER TABLE experiment_completion ADD COLUMN IF NOT EXISTS performed INTEGER DEFAULT 1;
ALTER TABLE experiment_completion ADD COLUMN IF NOT EXISTS perf_date TEXT DEFAULT '';
ALTER TABLE experiment_completion ADD COLUMN IF NOT EXISTS marks DOUBLE PRECISION;
ALTER TABLE experiment_completion ADD COLUMN IF NOT EXISTS grade TEXT DEFAULT '';
ALTER TABLE experiment_completion ADD COLUMN IF NOT EXISTS co TEXT DEFAULT '';
ALTER TABLE experiment_completion ADD COLUMN IF NOT EXISTS attempt_type TEXT DEFAULT 'Regular';
ALTER TABLE experiment_completion ADD COLUMN IF NOT EXISTS verified_by INTEGER;
UPDATE experiment_completion SET verified_by=teacher_id WHERE verified_by IS NULL;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS one_per_device INTEGER DEFAULT 1;
ALTER TABLE attendance ADD COLUMN IF NOT EXISTS device_id TEXT DEFAULT '';
CREATE UNIQUE INDEX IF NOT EXISTS attendance_device_once ON attendance(session_id, device_id)
  WHERE device_id <> '';
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS reason TEXT DEFAULT '';
ALTER TABLE users ADD COLUMN IF NOT EXISTS portal_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS users_portal_key ON users(portal_key) WHERE portal_key IS NOT NULL;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'lab';
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'qr';
CREATE INDEX IF NOT EXISTS sessions_kind ON sessions(dept_id, kind, status);
"""


# ---------------------------------------------------------------- database
def secret(section, default=None):
    """Read a section from Streamlit secrets (None if there are no secrets)."""
    try:
        return st.secrets[section]
    except Exception:
        return default


def default_url():
    cfg = secret("app") or {}
    return os.environ.get("LAB_BASE_URL") or cfg.get("base_url", "http://localhost:8501")


def _db_url():
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    cfg = secret("database")
    if not cfg:
        return None
    if "host" in cfg:   # separate fields: the password may contain any characters
        from psycopg2.extensions import make_dsn
        return make_dsn(host=cfg["host"], port=str(cfg.get("port", 5432)),
                        dbname=cfg.get("dbname", "postgres"), user=cfg["user"],
                        password=str(cfg["password"]), sslmode=cfg.get("sslmode", "require"))
    return cfg["url"]


@st.cache_resource
def _pool(url):
    return ThreadedConnectionPool(1, 10, url, connect_timeout=15, cursor_factory=RealDictCursor)


class _Conn:
    """Thin wrapper so queries can keep using ? placeholders."""
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, args=()):
        cur = self.raw.cursor()
        cur.execute(sql.replace("?", "%s"), tuple(args))
        return cur


def _getconn(pool):
    """Wait (up to ~25 s) for a free connection instead of failing when a big class marks attendance at once."""
    for _ in range(100):
        try:
            return pool.getconn()
        except PoolError:
            time.sleep(0.25)
    return pool.getconn()


@contextmanager
def db():
    url = _db_url()
    if not url:
        st.error("The database is not configured. Add [database] url to the Streamlit secrets.")
        st.stop()
    pool = _pool(url)
    raw = _getconn(pool)
    if raw.closed:
        pool.putconn(raw, close=True)
        raw = _getconn(pool)
    try:
        yield _Conn(raw)
        raw.commit()
    except Exception as e:
        try:
            raw.rollback()
        except Exception:
            pass
        if isinstance(e, (psycopg2.OperationalError, psycopg2.InterfaceError)):
            pool.putconn(raw, close=True)
            raw = None
        raise
    finally:
        if raw is not None:
            pool.putconn(raw)


def _retry(fn):
    try:
        return fn()
    except psycopg2.OperationalError:   # stale connection: try once more
        return fn()


def q(sql, args=()):
    def go():
        with db() as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]
    return _retry(go)


def x(sql, args=()):
    """Run a write. For INSERTs into tables with an id, returns the new id."""
    up = sql.upper()
    want_id = sql.lstrip().upper().startswith("INSERT") and "RETURNING" not in up and "INTO SETTINGS" not in up

    def go():
        with db() as c:
            cur = c.execute(sql + (" RETURNING id" if want_id else ""), args)
            if want_id:
                row = cur.fetchone()
                return row["id"] if row else None
    return _retry(go)


def now():
    return datetime.now().replace(microsecond=0)


def iso(dt):
    return dt.isoformat(sep=" ")


def parse(s):
    return datetime.fromisoformat(s)


def hash_pw(p, rounds=12):
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt(rounds)).decode()


def check_pw(p, h):
    try:
        return bcrypt.checkpw(p.encode(), h.encode())
    except Exception:
        return False


def new_pin():
    return f"{secrets.randbelow(10 ** PIN_LEN):0{PIN_LEN}d}"


def get_setting(key, default=""):
    r = q("SELECT value FROM settings WHERE key=?", (key,))
    return r[0]["value"] if r else default


def set_setting(key, value):
    x("INSERT INTO settings(key,value) VALUES(?,?) "
      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def audit(user_id, action, detail="", reason=""):
    x("INSERT INTO audit_log(ts,user_id,action,detail,reason) VALUES(?,?,?,?,?)",
      (iso(now()), user_id, action, detail, reason.strip()))


@st.cache_resource
def _ensure_schema(url, schema_sig):
    """schema_sig changes whenever SCHEMA changes, so new tables are created on redeploy."""
    with db() as c:
        c.execute(SCHEMA)
        if not c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            c.execute("INSERT INTO users(dept_id,name,username,pw_hash,role,must_change) "
                      "VALUES(NULL,'Administrator','admin',?, 'admin',1)", (hash_pw("admin123"),))
    return True


def init_db():
    _ensure_schema(_db_url(), hashlib.md5(SCHEMA.encode()).hexdigest())


# ------------------------------------------------- Backblaze B2 (records)
TABLES = ["departments", "programmes", "semesters", "batches", "users", "students", "courses", "experiments", "sessions",
          "attendance", "experiment_completion", "teacher_batches", "audit_log", "settings"]
NULL_COLS = {"dept_id", "experiment_id", "closed_ts", "archived_ts", "number", "user_id", "marks", "verified_by"}


# The attendance module uses its OWN bucket. First secrets section found wins:
#   [b2_attendance]  (recommended)   [b2_secondary]   [b2]  (old name, kept so nothing breaks)
# The portal's flat B2_KEY_ID / B2_APPLICATION_KEY / B2_BUCKET / B2_ENDPOINT secrets are never read here.
B2_SECTIONS = ("b2_attendance", "b2_secondary", "b2")
STORAGE_LIMIT_GB = 10      # Backblaze free allowance
BACKUP_KEEP = 90           # newest daily backups kept (older ones are deleted so the 10 GB is never filled)


def b2_config():
    """dict(section, endpoint, key_id, app_key, bucket, region) or None."""
    for name in B2_SECTIONS:
        cfg = secret(name)
        try:
            ok = bool(cfg) and all(k in cfg for k in ("endpoint", "key_id", "app_key", "bucket"))
        except Exception:
            ok = False
        if ok:
            ep = str(cfg["endpoint"]).strip().rstrip("/")
            if not ep.startswith("http"):
                ep = "https://" + ep
            region = str(cfg.get("region", "")).strip() or re.sub(
                r"^https?://s3\.([^./]+)\.backblazeb2\.com.*$", r"\1", ep)
            return {"section": name, "endpoint": ep, "key_id": str(cfg["key_id"]).strip(),
                    "app_key": str(cfg["app_key"]).strip(), "bucket": str(cfg["bucket"]).strip(),
                    "region": region if "/" not in region else ""}
    return None


@st.cache_resource
def _b2():
    """(boto3 client, bucket name) for the attendance bucket, or None if not configured."""
    cfg = b2_config()
    if not cfg:
        return None
    import boto3
    from botocore.config import Config
    opts = dict(signature_version="s3v4", s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=10, read_timeout=60)
    try:    # newer boto3 adds checksum headers that Backblaze B2 rejects
        conf = Config(request_checksum_calculation="when_required",
                      response_checksum_validation="when_required", **opts)
    except TypeError:
        conf = Config(**opts)
    client = boto3.client("s3", endpoint_url=cfg["endpoint"], aws_access_key_id=cfg["key_id"],
                          aws_secret_access_key=cfg["app_key"], region_name=cfg["region"] or None,
                          config=conf)
    return client, cfg["bucket"]


def b2_explain(e):
    """A plain-language hint for the common Backblaze errors."""
    t = str(e)
    if "InvalidAccessKeyId" in t or "is not valid" in t:
        return ("The key ID is not accepted. Use the keyID (it starts with 005...), not the key name, and make "
                "sure the endpoint region matches the key's region. " + t[:120])
    if "SignatureDoesNotMatch" in t:
        return "The application key (secret) is wrong. Paste it again exactly as shown when it was created."
    if "NoSuchBucket" in t:
        return "The bucket name is wrong (names are case-sensitive) or the key belongs to a different account."
    if "AccessDenied" in t or "not authorized" in t.lower() or "Unauthorized" in t:
        return "This key is not allowed to use this bucket. Create a Read and Write key limited to the bucket."
    return t[:200]


def b2_put(key, data, ctype="application/octet-stream"):
    """Upload one object to the attendance bucket. Falls back to a plain pre-signed PUT, which Backblaze
    accepts even when the SDK's upload headers are rejected."""
    b = _b2()
    if not b:
        raise RuntimeError("Backblaze B2 is not configured.")
    try:
        b[0].put_object(Bucket=b[1], Key=key, Body=data, ContentType=ctype)
        return
    except Exception as first:
        import requests
        try:
            url = b[0].generate_presigned_url("put_object", Params={"Bucket": b[1], "Key": key,
                                                                     "ContentType": ctype},
                                              ExpiresIn=600, HttpMethod="PUT")
            r = requests.put(url, data=data, headers={"Content-Type": ctype}, timeout=120)
        except Exception as second:
            raise RuntimeError(f"{first} | retry failed: {second}") from second
        if r.status_code not in (200, 201, 204):
            raise RuntimeError(f"{first} | retry HTTP {r.status_code}: {r.text[:150]}")


def b2_selftest():
    """Write, read back and delete a small object. Returns (ok, message)."""
    b = _b2()
    if not b:
        return False, "Not configured."
    key, data = f"_health/test_{int(time.time())}.txt", b"lab attendance storage test"
    try:
        b2_put(key, data, "text/plain")
        got = b[0].get_object(Bucket=b[1], Key=key)["Body"].read()
        try:
            b[0].delete_object(Bucket=b[1], Key=key)
        except Exception:
            pass
        return got == data, ("Write, read and delete all worked." if got == data
                             else "The file read back differently from what was written.")
    except Exception as e:
        return False, b2_explain(e)


def b2_usage():
    """(total_bytes, {top folder: (files, bytes)}) of the attendance bucket."""
    b = _b2()
    per = {}
    for page in b[0].get_paginator("list_objects_v2").paginate(Bucket=b[1]):
        for o in page.get("Contents", []):
            top = o["Key"].split("/")[0]
            n, sz = per.get(top, (0, 0))
            per[top] = (n + 1, sz + o["Size"])
    return sum(v[1] for v in per.values()), per


def prune_backups(keep=BACKUP_KEEP):
    """Keep only the newest `keep` daily backups."""
    b = _b2()
    keys = []
    for page in b[0].get_paginator("list_objects_v2").paginate(Bucket=b[1], Prefix="backups/lab_attendance_"):
        keys += [o["Key"] for o in page.get("Contents", [])]
    for k in sorted(keys)[:-keep] if len(keys) > keep else []:
        b[0].delete_object(Bucket=b[1], Key=k)


def _report_dept_slug():
    u = st.session_state.get("user") or {}
    did = st.session_state.get("lab_dept_id") or st.session_state.get("work_dept") or u.get("dept_id")
    return _slug(dept_name(did)) if did else "college"


def save_report(filename, data, ctype):
    """Store a copy of a generated report in the attendance bucket: reports/<dept>/<year>/<name>_<time>.<ext>."""
    stem, dot, ext = filename.rpartition(".")
    stem, ext = (stem, "." + ext) if dot else (filename, "")
    key = f"reports/{_report_dept_slug()}/{date.today().year}/{_slug(stem)}_{now():%Y%m%d_%H%M%S}{ext}"
    try:
        b2_put(key, data, ctype)
        return True, key
    except Exception as e:
        return False, b2_explain(e)


def cloud_download(label, data, file_name, mime, key=None):
    """The usual download button, plus a button that files a copy in the attendance cloud storage."""
    st.download_button(label, data, file_name, mime, key=key)
    if _b2() and st.button("☁️ Save a copy to cloud storage",
                           key="cloudsave_" + hashlib.md5((label + file_name + str(key)).encode()).hexdigest()[:10]):
        ok, msg = save_report(file_name, data, mime)
        (st.success if ok else st.error)(f"Saved to cloud storage: {msg}" if ok else f"Not saved: {msg}")


def _slug(t):
    return re.sub(r"[^A-Za-z0-9]+", "-", t).strip("-") or "dept"


def session_record(sid):
    s = q("SELECT s.id, s.start_ts, s.closed_ts, s.topic, s.batch, s.window_min, s.slot_date, s.slot, "
          "s.late_after_min, s.auto_closed, s.kind, "
          "d.name AS department, c.code AS course_code, c.title AS course_title, u.name AS teacher "
          "FROM sessions s JOIN departments d ON d.id=s.dept_id JOIN courses c ON c.id=s.course_id "
          "JOIN users u ON u.id=s.teacher_id WHERE s.id=?", (sid,))[0]
    s["present"] = q("SELECT st.roll, st.name, st.batch, a.ts, a.method, a.late FROM attendance a "
                     "JOIN students st ON st.id=a.student_id WHERE a.session_id=? ORDER BY st.roll", (sid,))
    s["experiment_completed"] = q(
        "SELECT st.roll, st.name, ec.performed, ec.perf_date, ec.marks, ec.grade, ec.co, "
        "ec.attempt_type, ec.completed_ts, ec.remarks, v.name AS verified_by FROM experiment_completion ec "
        "JOIN students st ON st.id=ec.student_id LEFT JOIN users v ON v.id=ec.verified_by WHERE ec.session_id=? ORDER BY st.roll", (sid,))
    s["saved_at"] = iso(now())
    return s


def archive_session(sid):
    """Save the final attendance record of a session to Backblaze. Returns (ok, message)."""
    b = _b2()
    if not b:
        return False, "Backblaze B2 is not configured."
    try:
        rec = session_record(sid)
        key = (f"records/{_slug(rec['department'])}/{rec['start_ts'][:4]}/{rec['start_ts'][5:7]}/"
               f"session_{sid}.json")
        b2_put(key, json.dumps(rec, indent=2, default=str).encode(), "application/json")
        x("UPDATE sessions SET archived_ts=? WHERE id=?", (iso(now()), sid))
        return True, key
    except Exception as e:
        return False, b2_explain(e)


def archive_all_closed(progress=None):
    """Save every closed session's record to the attendance bucket (used after switching to a new bucket).
    Returns (saved, total, first few error messages)."""
    ids = [r["id"] for r in q("SELECT id FROM sessions WHERE status='closed' ORDER BY id")]
    saved, errs = 0, []
    for n, i in enumerate(ids, 1):
        ok, msg = archive_session(i)
        saved += bool(ok)
        if not ok and len(errs) < 3:
            errs.append(f"session {i}: {msg}")
        if progress:
            progress(n / len(ids))
    return saved, len(ids), errs


def make_backup_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for t in TABLES:
            rows = q(f"SELECT * FROM {t} ORDER BY 1")
            if rows:
                z.writestr(f"{t}.csv", pd.DataFrame(rows, dtype=object).to_csv(index=False))
    return buf.getvalue()


def backup_to_b2(force=False):
    b = _b2()
    if not b:
        return False, "Backblaze B2 is not configured."
    key = f"backups/lab_attendance_{date.today()}.zip"
    if not force:
        try:
            b[0].head_object(Bucket=b[1], Key=key)
            return True, key
        except Exception:
            pass
    b2_put(key, make_backup_zip(), "application/zip")
    return True, key


@st.cache_data(ttl=3600, show_spinner=False)
def _daily_backup_check(day):
    try:
        backup_to_b2()
        prune_backups()
    except Exception:
        pass
    return True


def restore_zip(data):
    """Load a backup zip into an EMPTY database (no departments or students yet)."""
    if q("SELECT 1 FROM departments LIMIT 1") or q("SELECT 1 FROM students LIMIT 1"):
        raise ValueError("Restore is only allowed into an empty database.")
    z = zipfile.ZipFile(io.BytesIO(data))
    with db() as c:
        c.execute("DELETE FROM users")   # remove the temporary first-run admin
        for t in TABLES:
            if f"{t}.csv" not in z.namelist():
                continue
            df = pd.read_csv(z.open(f"{t}.csv"), dtype=str, keep_default_na=False)
            cols = list(df.columns)
            sql = (f"INSERT INTO {t}({','.join(cols)}) VALUES({','.join('?' * len(cols))}) "
                   "ON CONFLICT DO NOTHING")
            for row in df.itertuples(index=False):
                c.execute(sql, [None if (v == "" and col in NULL_COLS) else v
                                for v, col in zip(row, cols)])
        for t in TABLES:
            if t != "settings":
                c.execute(f"SELECT setval(pg_get_serial_sequence('{t}','id'), "
                          f"COALESCE((SELECT MAX(id) FROM {t}),0)+1, false)")


# ------------------------------------------------- rotating QR code
def rot_code(token, slot):
    return hmac.new(token.encode(), str(slot).encode(), hashlib.sha256).hexdigest()[:10]


def current_rot(token):
    return rot_code(token, int(time.time() // ROT_STEP))


def rot_valid(token, given):
    slot = int(time.time() // ROT_STEP)
    g = (given or "").encode()
    return any(hmac.compare_digest(rot_code(token, slot - k).encode(), g) for k in range(ROT_GRACE + 1))


def class_code(token, slot):
    """4-digit code for the typed (no screen) way of marking attendance."""
    d = hmac.new(token.encode(), b"code" + str(slot).encode(), hashlib.sha256).digest()
    return f"{int.from_bytes(d[:4], 'big') % 10000:04d}"


def current_class_code(token):
    return class_code(token, int(time.time() // CODE_STEP))


def class_code_valid(token, given):
    slot = int(time.time() // CODE_STEP)
    g = (given or "").strip().encode()
    return any(hmac.compare_digest(class_code(token, slot - k).encode(), g) for k in range(CODE_GRACE + 1))


def _nat(t):
    """Natural sort key so that roll 9 comes before roll 10."""
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", str(t))]


def parse_roll_list(text, rolls):
    """'12, 45, 101-110' -> (set of roll numbers found in `rolls`, list of tokens not understood).
    A range A-B means every roll from A to B in the class's sorted roll list."""
    order = sorted(rolls, key=_nat)
    pos = {r.upper(): i for i, r in enumerate(order)}
    hit, bad = set(), []
    for tok in re.split(r"[,;\s]+", (text or "").replace("\u2013", "-").strip()):
        if not tok:
            continue
        if tok.upper() in pos:
            hit.add(order[pos[tok.upper()]])
            continue
        done = False
        for i, ch in enumerate(tok):      # try every '-' (rolls may contain a hyphen themselves)
            if ch == "-" and tok[:i].upper() in pos and tok[i + 1:].upper() in pos:
                a, b = sorted((pos[tok[:i].upper()], pos[tok[i + 1:].upper()]))
                hit.update(order[a:b + 1])
                done = True
                break
        if not done:
            bad.append(tok)
    return hit, bad


def recent_fails(kind, ref):
    cutoff = iso(now() - timedelta(minutes=LOCK_MIN))
    return q("SELECT COUNT(*) n FROM attempts WHERE kind=? AND ref=? AND ts>=?",
             (kind, ref, cutoff))[0]["n"]


def clear_fails(kind, ref):
    x("DELETE FROM attempts WHERE kind=? AND ref=?", (kind, ref))


def dept_name(dept_id):
    r = q("SELECT name FROM departments WHERE id=?", (dept_id,))
    return r[0]["name"] if r else ""


def teacher_batches(user_id):
    """Batches assigned to a teacher by the coordinator (empty = no restriction)."""
    return [r["batch"] for r in q("SELECT batch FROM teacher_batches WHERE user_id=? ORDER BY batch",
                                  (user_id,))]


def dept_batches(dept_id):
    """All batch names of a department: created in Setup or found in the student list."""
    names = {r["name"] for r in q("SELECT name FROM batches WHERE dept_id=?", (dept_id,))}
    names |= {r["batch"] for r in q("SELECT DISTINCT batch FROM students WHERE dept_id=? AND batch<>''",
                                    (dept_id,))}
    return sorted(names, key=str.lower)


def course_roster(dept_id, course, cols="id, roll, name, batch"):
    """Whole class of a theory course: students of the course's programme and semester."""
    prog = (course.get("programme") or "").strip()
    sem = (course.get("semester") or "").strip()
    if not prog or not sem:
        return []
    return q(f"SELECT {cols} FROM students WHERE dept_id=? AND LOWER(programme)=LOWER(?) "
             "AND LOWER(semester)=LOWER(?) ORDER BY roll", (dept_id, prog, sem))


# ------------------------------------------------------- student logic
ALIASES = {
    "roll": {"roll", "rollno", "rollnumber", "rollnum"},
    "name": {"name", "studentname"},
    "programme": {"programme", "program"},
    "semester": {"semester", "sem"},
    "batch": {"batch", "group"},
}


def normalize(df):
    cols = {}
    for c in df.columns:
        key = re.sub(r"[^a-z]", "", str(c).lower())
        for k, al in ALIASES.items():
            if key in al and k not in cols.values():
                cols[c] = k
    return df.rename(columns=cols).fillna("")


def read_table(file):
    if file.name.lower().endswith(".csv"):
        df = pd.read_csv(file, dtype=str)
    else:
        df = pd.read_excel(file, dtype=str)
    return normalize(df)


def register_groups(c, dept_id, programme, semester, batch):
    """Programmes, semesters and batches found in student data join the Setup lists."""
    if programme:
        c.execute("INSERT INTO programmes(dept_id,name) VALUES(?,?) ON CONFLICT DO NOTHING",
                  (dept_id, programme))
    if semester:
        c.execute("INSERT INTO semesters(dept_id,name) VALUES(?,?) ON CONFLICT DO NOTHING",
                  (dept_id, semester))
    if batch:
        c.execute("INSERT INTO batches(dept_id,name,programme,semester) VALUES(?,?,?,?) "
                  "ON CONFLICT DO NOTHING", (dept_id, batch, programme, semester))


def import_students(dept_id, df):
    df = normalize(df)
    if not {"roll", "name"} <= set(df.columns):
        raise ValueError("The file needs at least 'Roll' and 'Name' columns.")
    added, updated = [], 0
    with db() as c:
        for r in df.to_dict("records"):
            roll, nm = str(r["roll"]).strip(), str(r["name"]).strip()
            if not roll or not nm:
                continue
            vals = tuple(str(r.get(k, "")).strip() for k in ("programme", "semester", "batch"))
            register_groups(c, dept_id, *vals)
            ex = c.execute("SELECT id FROM students WHERE dept_id=? AND roll=?",
                           (dept_id, roll)).fetchone()
            if ex:
                c.execute("UPDATE students SET name=?,programme=?,semester=?,batch=? WHERE id=?",
                          (nm, *vals, ex["id"]))
                updated += 1
            else:
                pin = new_pin()
                c.execute("INSERT INTO students(dept_id,roll,name,programme,semester,batch,pin_hash)"
                          " VALUES(?,?,?,?,?,?,?)", (dept_id, roll, nm, *vals, hash_pw(pin, 4)))
                added.append({"Roll": roll, "Name": nm, "Batch": vals[2], "PIN": pin})
    return added, updated


def scan_window_open(s):
    return s["status"] == "open" and now() <= parse(s["start_ts"]) + timedelta(minutes=s["window_min"])


def auto_close_session(sid, end_dt):
    """Close a session whose scan window has ended and save its record. Safe to call twice."""
    with db() as c:
        changed = c.execute("UPDATE sessions SET status='closed', closed_ts=?, auto_closed=1 "
                            "WHERE id=? AND status='open'", (iso(end_dt), sid)).rowcount
    if changed:
        audit(None, "session_auto_close", f"session {sid}")
        archive_session(sid)


def auto_close_expired():
    for r in q("SELECT id, start_ts, window_min FROM sessions WHERE status='open'"):
        end = parse(r["start_ts"]) + timedelta(minutes=r["window_min"])
        if now() > end:
            auto_close_session(r["id"], end)


DEVICE_HTML = """<!doctype html><html><body><script>
function send(type, data) {
  window.parent.postMessage(Object.assign({isStreamlitMessage: true, type: type}, data), "*");
}
function newId() {
  var a = new Uint8Array(16);
  crypto.getRandomValues(a);
  return Array.from(a, function (b) { return b.toString(16).padStart(2, "0"); }).join("");
}
window.addEventListener("message", function (e) {
  if (e.data.type !== "streamlit:render") return;
  var id = "";
  try {
    id = localStorage.getItem("lab_device_id") || newId();
    localStorage.setItem("lab_device_id", id);
  } catch (err) { id = "blocked"; }
  send("streamlit:setComponentValue", {value: id, dataType: "json"});
});
send("streamlit:componentReady", {apiVersion: 1});
send("streamlit:setFrameHeight", {height: 0});
</script></body></html>"""


@st.cache_resource
def _device_component():
    path = tempfile.mkdtemp(prefix="lab_device_")
    with open(os.path.join(path, "index.html"), "w", encoding="utf-8") as f:
        f.write(DEVICE_HTML)
    return components.declare_component("lab_device_id", path=path)


def device_id():
    """Random ID kept in this browser. None while loading, 'blocked' if storage is unavailable."""
    return _device_component()(key="device", default=None)


DEVICE_USED = ("This device has already been used to mark another student in this session. "
               "Use your own phone or ask your teacher.")


def _check_student(dept_id, roll, pin):
    """Roll number + PIN check with lock-out. Returns (True, student) or (False, message)."""
    bad = "Roll number or PIN is incorrect."
    rows = q("SELECT * FROM students WHERE dept_id=? AND UPPER(roll)=UPPER(?)", (dept_id, (roll or "").strip()))
    if not rows or not (pin or "").strip():
        return False, bad
    s = rows[0]
    if recent_fails("student", s["id"]) >= MAX_FAILS:
        return False, f"Too many wrong attempts. Try again after {LOCK_MIN} minutes or ask your teacher."
    if not check_pw(pin.strip(), s["pin_hash"]):
        x("INSERT INTO attempts(kind,ref,ts) VALUES('student',?,?)", (s["id"], iso(now())))
        return False, bad
    clear_fails("student", s["id"])
    return True, s


def _not_eligible(sess, s):
    """Empty string if this student belongs to the class, else the reason."""
    if sess.get("kind") == "theory":
        c = q("SELECT programme, semester FROM courses WHERE id=?", (sess["course_id"],))[0]
        mine_cls = ((s["programme"] or "").strip().lower(), (s["semester"] or "").strip().lower())
        this_cls = ((c["programme"] or "").strip().lower(), (c["semester"] or "").strip().lower())
        if mine_cls != this_cls:
            return "This class is not for your programme and semester."
    elif sess["batch"] != "All" and s["batch"].lower() != sess["batch"].lower():
        return "This session is not for your batch."
    return ""


def _mark_student(sess, s, device, method):
    why = _not_eligible(sess, s)
    if why:
        return False, why
    mine = q("SELECT 1 FROM attendance WHERE session_id=? AND student_id=?", (sess["id"], s["id"]))
    if mine:
        return True, f"You are already marked present, {s['name']}."
    if device and q("SELECT 1 FROM attendance WHERE session_id=? AND device_id=?", (sess["id"], device)):
        audit(None, "device_blocked", f"session {sess['id']}; roll {s['roll']}")
        return False, DEVICE_USED
    late_after = int(sess.get("late_after_min") or 0)
    mins_in = (now() - parse(sess["start_ts"])).total_seconds() / 60
    late = 1 if late_after and mins_in > late_after else 0
    with db() as c:
        cur = c.execute("INSERT INTO attendance(session_id,student_id,ts,method,late,device_id) "
                        "VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                        (sess["id"], s["id"], iso(now()), method, late, device))
        inserted = cur.rowcount
    if not inserted:   # a simultaneous submission got there first
        if q("SELECT 1 FROM attendance WHERE session_id=? AND student_id=?", (sess["id"], s["id"])):
            return True, f"You are already marked present, {s['name']}."
        return False, DEVICE_USED
    if late:
        return True, (f"Attendance marked for {s['name']}, but flagged as LATE "
                      f"({int(mins_in)} min after the class started). You may close this page.")
    return True, f"Attendance marked for {s['name']}. You may close this page."


def student_mark(sess, roll, pin, device=""):
    """QR route: the session is already known from the scanned code."""
    ok, s = _check_student(sess["dept_id"], roll, pin)
    if not ok:
        return False, s
    return _mark_student(sess, s, device, "QR")


def student_mark_code(dept_id, roll, pin, code, device):
    """Class-code route: the session is found from the department, the code and the student's class."""
    ok, s = _check_student(dept_id, roll, pin)
    if not ok:
        return False, s
    if recent_fails("code", s["id"]) >= MAX_FAILS:
        return False, f"Too many wrong class codes. Try again after {LOCK_MIN} minutes or ask your teacher."
    open_ = q("SELECT s.*, c.code AS ccode FROM sessions s JOIN courses c ON c.id=s.course_id "
              "WHERE s.dept_id=? AND s.status='open' AND s.mode IN ('code','both')", (dept_id,))
    hits = [r for r in open_ if scan_window_open(r) and class_code_valid(r["token"], code)]
    if not hits:
        x("INSERT INTO attempts(kind,ref,ts) VALUES('code',?,?)", (s["id"], iso(now())))
        return False, "This class code is wrong or has expired. Check the code your teacher is showing now."
    mine = [r for r in hits if not _not_eligible(r, s)]
    if not mine:
        return False, _not_eligible(hits[0], s)
    sess = max(mine, key=lambda r: r["start_ts"])
    clear_fails("code", s["id"])
    dev = ""
    if sess.get("one_per_device"):
        if not device:
            return False, "The page is still loading. Press the button again."
        if device == "blocked":
            return False, ("Your browser is blocking storage. Allow it (or leave private mode) and try again, "
                           "or ask your teacher to mark you manually.")
        dev = device
    ok, msg = _mark_student(sess, s, dev, "Code")
    if ok and msg.endswith("You may close this page."):
        msg = msg.replace("You may close this page.",
                          f"Class: {sess['ccode']} - {sess['topic']}. You may close this page.")
    return ok, msg


def make_qr(url):
    buf = io.BytesIO()
    qrcode.make(url).save(buf, format="PNG")
    return buf.getvalue()


# ------------------------------------------------------------ student page
def student_page(sid, token):
    rows = q("""SELECT s.*, d.name AS dept, c.code, c.title AS ctitle
                FROM sessions s JOIN departments d ON d.id=s.dept_id
                JOIN courses c ON c.id=s.course_id WHERE s.id=?""", (sid,))
    is_theory = bool(rows) and rows[0].get("kind") == "theory"
    st.title("📚 Theory Class Attendance" if is_theory else "🔬 Lab Attendance")
    if rows and (rows[0].get("mode") or "qr") not in ("qr", "both"):
        st.error("This class does not use QR scanning. Please ask your teacher how to mark attendance.")
        return
    # The QR code is checked when the page opens; the student then has SUBMIT_SEC to submit.
    key = f"scan_{sid}_{token}"
    if rows and key not in st.session_state and rot_valid(rows[0]["token"], token):
        st.session_state[key] = time.time()
    if not rows or time.time() - st.session_state.get(key, 0) > SUBMIT_SEC:
        st.error("This QR code is invalid or has expired. Please scan the code that is "
                 "currently shown on your teacher's screen.")
        return
    s = rows[0]
    if is_theory:
        st.markdown(f"**{s['dept']}**  \nTheory · **{s['code']} {s['ctitle']}** · {s['topic']}")
    else:
        st.markdown(f"**{s['dept']}** · {s['code']} {s['ctitle']}  \n"
                    f"Experiment: **{s['topic']}** · Batch: {s['batch']}")
    if not scan_window_open(s):
        st.warning("Attendance for this session is closed. Please contact your teacher.")
        return
    late_after = int(s.get("late_after_min") or 0)
    if late_after:
        st.caption(f"Entries made more than {late_after} minutes after the session started are flagged as late.")
    enforce = bool(s.get("one_per_device"))
    device = device_id() if enforce else ""
    if enforce and device == "blocked":
        st.error("Your browser is blocking storage. Allow it (or leave private mode) and scan again, "
                 "or ask your teacher to mark you manually.")
        return
    st.caption(f"Submit within {SUBMIT_SEC // 60} minutes of scanning.")
    with st.form("mark"):
        roll = st.text_input("Roll number")
        pin = st.text_input("Your PIN", type="password")
        go = st.form_submit_button("Mark me present", type="primary")
    if go:
        if enforce and not device:
            st.warning("The page is still loading. Press the button again.")
            return
        ok, msg = student_mark(s, roll, pin, device)
        (st.success if ok else st.error)(msg)


# -------------------------------------------------------------- auth pages
def login_page():
    st.title("📋 College Attendance")
    depts = q("SELECT * FROM departments ORDER BY name")
    admin_label = "— Administration —"
    choice = st.selectbox("Department", [admin_label] + [d["name"] for d in depts])
    if choice == admin_label:
        users = q("SELECT * FROM users WHERE role='admin' AND active=1 AND portal_key IS NULL ORDER BY name")
    else:
        did = next(d["id"] for d in depts if d["name"] == choice)
        users = q("SELECT * FROM users WHERE dept_id=? AND active=1 AND portal_key IS NULL ORDER BY name", (did,))
    if not users:
        st.info("No staff accounts in this department yet. Ask the administrator.")
        return
    with st.form("login"):
        uid = st.selectbox("Teacher", [u["id"] for u in users],
                           format_func=lambda i: next(f"{u['name']} ({u['role']})" for u in users if u["id"] == i))
        pw = st.text_input("Password", type="password")
        go = st.form_submit_button("Log in", type="primary")
    if go:
        if recent_fails("user", uid) >= MAX_FAILS:
            st.error(f"Too many wrong attempts. Try again after {LOCK_MIN} minutes.")
            return
        u = next(u for u in users if u["id"] == uid)
        if check_pw(pw, u["pw_hash"]):
            clear_fails("user", uid)
            st.session_state.user = u
            audit(uid, "login")
            st.rerun()
        else:
            x("INSERT INTO attempts(kind,ref,ts) VALUES('user',?,?)", (uid, iso(now())))
            st.error("Incorrect password.")


def change_pw_form(forced=False):
    u = st.session_state.user
    st.subheader("Set a new password" if forced else "Change password")
    with st.form("chpw"):
        old = None if forced else st.text_input("Current password", type="password")
        p1 = st.text_input("New password (min 8 characters)", type="password")
        p2 = st.text_input("Confirm new password", type="password")
        go = st.form_submit_button("Save", type="primary")
    if go:
        if not forced and not check_pw(old, u["pw_hash"]):
            st.error("Current password is incorrect.")
        elif len(p1) < 8:
            st.error("Password must be at least 8 characters.")
        elif p1 != p2:
            st.error("Passwords do not match.")
        else:
            h = hash_pw(p1)
            x("UPDATE users SET pw_hash=?, must_change=0 WHERE id=?", (h, u["id"]))
            audit(u["id"], "password_change")
            u["pw_hash"], u["must_change"] = h, 0
            st.success("Password updated.")
            if forced:
                st.rerun()


def work_dept():
    u = st.session_state.user
    if st.session_state.get("lab_embedded"):
        return st.session_state.get("lab_dept_id")
    if u["dept_id"]:
        return u["dept_id"]
    depts = q("SELECT * FROM departments ORDER BY name")
    if not depts:
        st.warning("Create a department first (Administration page).")
        return None
    return st.sidebar.selectbox("Working department", [d["id"] for d in depts],
                                format_func=lambda i: dept_name(i), key="work_dept")


def student_code_page(dept_id):
    """Fixed link for a department (?lc=<id>): roll number + PIN + the class code the teacher gives."""
    st.title("📋 Class Attendance")
    d = q("SELECT name FROM departments WHERE id=?", (dept_id,))
    if not d:
        st.error("This link is not valid.")
        return
    st.markdown(f"**{d[0]['name']}**  \nType your roll number, your PIN and the class code your teacher "
                "has just given (read out or written on the board).")
    device = device_id()
    with st.form("markcode"):
        roll = st.text_input("Roll number")
        pin = st.text_input("Your PIN", type="password")
        code = st.text_input("Class code (4 digits)", max_chars=4)
        go = st.form_submit_button("Mark me present", type="primary")
    if go:
        ok, msg = student_mark_code(dept_id, roll, pin, code, device)
        (st.success if ok else st.error)(msg)


# ----------------------------------------------------------- teacher pages
def _attendance_options(pfx, default_mode, win_default, win_max):
    """How students mark attendance + the timing rules. Returns (mode, window, late_after, one_per_device)."""
    keys = list(MODE_LABELS)
    mode = st.radio("How will students mark attendance?", keys, index=keys.index(default_mode),
                    format_func=MODE_LABELS.get, key=f"{pfx}_mode")
    if mode == "roll":
        st.caption("The class stays open for 3 hours. Enter the absent roll numbers on the class page "
                   "and everyone else is marked present.")
        return mode, 180, 0, False
    if mode in ("code", "both"):
        st.caption("The class page shows a 4-digit code that changes every minute, and a link for students. "
                   "Students open the link and type roll number, PIN and the code.")
    window = st.slider("Students can mark attendance for (minutes)", 5, win_max, win_default, key=f"{pfx}_window")
    late_after = st.number_input("Flag entries as late after (minutes from start)", 1, window,
                                 min(5, window), key=f"{pfx}_late")
    one_dev = st.checkbox("Allow only one submission per device", value=True, key=f"{pfx}_dev",
                          help="Stops one phone from marking several students.")
    return mode, window, int(late_after), one_dev


def page_new_session():
    u = st.session_state.user
    dept = work_dept()
    if not dept:
        return
    st.subheader("Start a lab class")
    courses = q("SELECT * FROM courses WHERE dept_id=? ORDER BY code", (dept,))
    if not courses:
        st.info("No courses yet. A coordinator can add them under Setup.")
        return
    cmap = {c["id"]: f"{c['code']} · {c['title']}" for c in courses}
    course_id = st.selectbox("Course", list(cmap), format_func=cmap.get)
    exps = q("SELECT * FROM experiments WHERE course_id=? ORDER BY number, id", (course_id,))
    emap = {e["id"]: f"{e['number'] or ''} {e['title']}".strip() for e in exps}
    exp_id = st.selectbox("Experiment", [None] + list(emap),
                          format_func=lambda i: "Other (type below)" if i is None else emap[i])
    topic = emap[exp_id] if exp_id else st.text_input("Experiment / topic title")
    batches = dept_batches(dept)
    mine = teacher_batches(u["id"]) if u["role"] == "teacher" else []
    if mine:
        st.caption("You can run sessions for the batches assigned to you.")
    batch = st.selectbox("Batch", mine if mine else ["All"] + batches)

    d1, d2 = st.columns(2)
    sdate = d1.date_input("Session date", date.today(),
                          min_value=date.today() - timedelta(days=7), max_value=date.today())
    pick = d2.selectbox("Time slot", TIME_SLOTS + ["Custom"])
    slot = pick
    slot_ok = True
    if pick == "Custom":
        t1, t2 = st.columns(2)
        t_from = t1.time_input("Slot starts", dtime(9, 0))
        t_to = t2.time_input("Slot ends", dtime(11, 0))
        slot = f"{t_from:%H:%M} - {t_to:%H:%M}"
        slot_ok = t_to > t_from
    if sdate != date.today():
        st.caption("The QR code goes live as soon as you press the button; the chosen date and "
                   "slot are recorded on the session and in reports.")
    mode, window, late_after, one_dev = _attendance_options("lab", "qr", 15, 60)
    st.caption("The class closes automatically when the time above ends. You can also close it earlier.")
    if st.button("Start lab class", type="primary"):
        if not topic.strip():
            st.error("Please enter the experiment or topic title.")
            return
        if not slot_ok:
            st.error("The custom time slot must end after it starts.")
            return
        if mine and batch not in mine:
            st.error("This batch is not assigned to you.")
            return
        sid = x("INSERT INTO sessions(dept_id,course_id,experiment_id,topic,batch,teacher_id,"
                "start_ts,window_min,token,slot_date,slot,late_after_min,one_per_device,mode) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (dept, course_id, exp_id, topic.strip(), batch, u["id"], iso(now()), window,
                 secrets.token_urlsafe(8), str(sdate), slot, int(late_after), int(one_dev), mode))
        audit(u["id"], "session_start", f"session {sid}; {sdate} {slot}")
        st.session_state.open_session = sid
        st.session_state.lab_sub_pending_lab = LIST_LABEL["lab"]
        st.rerun()


def page_new_theory():
    u = st.session_state.user
    dept = work_dept()
    if not dept:
        return
    st.subheader("Start a theory class")
    courses = q("SELECT * FROM courses WHERE dept_id=? ORDER BY code", (dept,))
    if not courses:
        st.info("No courses yet. A coordinator can add them under Setup.")
        return
    cmap = {c["id"]: f"{c['code']} · {c['title']}" for c in courses}
    course_id = st.selectbox("Course (theory paper)", list(cmap), format_func=cmap.get, key="th_course")
    course = next(c for c in courses if c["id"] == course_id)
    roster = course_roster(dept, course, "id")
    if roster:
        st.caption(f"Class: {course['programme']} · Semester {course['semester']} · {len(roster)} students")
    else:
        st.warning("This course has no programme and semester, or no students match them. Set them under "
                   "Setup (courses) and Students before starting a theory class.")
    topic = st.text_input("Topic / unit taught", key="th_topic")
    d1, d2 = st.columns(2)
    sdate = d1.date_input("Class date", date.today(), key="th_date",
                          min_value=date.today() - timedelta(days=7), max_value=date.today())
    pick = d2.selectbox("Period", THEORY_SLOTS + ["Custom"], key="th_slot")
    slot, slot_ok = pick, True
    if pick == "Custom":
        t1, t2 = st.columns(2)
        t_from = t1.time_input("Period starts", dtime(10, 0), key="th_from")
        t_to = t2.time_input("Period ends", dtime(10, 50), key="th_to")
        slot = f"{t_from:%H:%M} - {t_to:%H:%M}"
        slot_ok = t_to > t_from
    mode, window, late_after, one_dev = _attendance_options("th", "both", 15, 60)
    st.caption("The class closes automatically when the time above ends. You can also close it earlier.")
    if st.button("Start theory class", type="primary", key="th_start"):
        if not topic.strip():
            st.error("Please enter the topic or unit taught.")
            return
        if not roster:
            st.error("This course has no class roll list (programme and semester).")
            return
        if not slot_ok:
            st.error("The custom period must end after it starts.")
            return
        sid = x("INSERT INTO sessions(dept_id,course_id,experiment_id,topic,batch,teacher_id,"
                "start_ts,window_min,token,slot_date,slot,late_after_min,one_per_device,kind,mode) "
                "VALUES(?,?,NULL,?,'All',?,?,?,?,?,?,?,?,'theory',?)",
                (dept, course_id, topic.strip(), u["id"], iso(now()), window,
                 secrets.token_urlsafe(8), str(sdate), slot, int(late_after), int(one_dev), mode))
        audit(u["id"], "session_start", f"session {sid}; theory; {sdate} {slot}")
        st.session_state.open_session = sid
        st.session_state.lab_sub_pending_theory = LIST_LABEL["theory"]
        st.rerun()


@st.fragment(run_every=10)
def qr_panel(sid, base):
    s = q("SELECT token, status, start_ts, window_min FROM sessions WHERE id=?", (sid,))[0]
    if s["status"] == "open":
        end = parse(s["start_ts"]) + timedelta(minutes=s["window_min"])
        if now() > end:   # time window over: close automatically and refresh the page
            auto_close_session(sid, end)
            st.rerun()
    if s["status"] != "open":
        st.caption("Session closed.")
        return
    st.image(make_qr(f"{base}/?s={sid}&t={current_rot(s['token'])}"), width=300)
    st.caption("This code changes every 30 seconds. Students must scan it live from the screen.")


@st.fragment(run_every=5)
def live_list(sid):
    rows = q('SELECT st.roll AS "Roll", st.name AS "Name", a.ts AS "Time", a.method AS "Method", '
             "CASE WHEN a.late=1 THEN 'Late' ELSE '' END AS \"Flag\" "
             "FROM attendance a JOIN students st ON st.id=a.student_id "
             "WHERE a.session_id=? ORDER BY a.ts", (sid,))
    m1, m2 = st.columns(2)
    m1.metric("Present", len(rows))
    m2.metric("Late", sum(r["Flag"] == "Late" for r in rows))
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True)
    else:
        st.caption("No scans yet.")


@st.fragment(run_every=5)
def code_panel(sid, base, dept_id):
    s = q("SELECT token, status, start_ts, window_min FROM sessions WHERE id=?", (sid,))[0]
    if s["status"] == "open":
        end = parse(s["start_ts"]) + timedelta(minutes=s["window_min"])
        if now() > end:
            auto_close_session(sid, end)
            st.rerun()
    if s["status"] != "open":
        st.caption("Class closed.")
        return
    code = current_class_code(s["token"])
    left = CODE_STEP - int(time.time()) % CODE_STEP
    st.markdown("<div style='text-align:center;font-size:68px;font-weight:700;letter-spacing:14px;"
                f"line-height:1.1'>{code}</div>", unsafe_allow_html=True)
    st.caption(f"Class code. Read it out or write it on the board. A new code appears in {left} s; "
               "the previous one still works for about a minute.")
    link = f"{base}/?lc={dept_id}"
    st.markdown("Students open this link and type roll number, PIN and the code:")
    st.code(link, language=None)
    with st.expander("QR for this link (it never changes: print it once and stick it on the wall)"):
        st.image(make_qr(link), width=200)


ATTEMPT_TYPES = ["Regular", "Repeat", "Makeup"]


def _txt(v):
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()


def experiment_panel(s, u):
    """Per present student: performed Yes/No, date, marks or grade, CO, repeat/makeup flag, remarks."""
    sid = s["id"]
    present = q("SELECT st.id, st.roll, st.name FROM attendance a JOIN students st ON st.id=a.student_id "
                "WHERE a.session_id=? ORDER BY st.roll", (sid,))
    recs = {r["student_id"]: r for r in q("SELECT * FROM experiment_completion WHERE session_id=?", (sid,))}
    n_done = sum(1 for p in present if recs.get(p["id"], {}).get("performed") == 1)
    exp_co = ""
    if s["experiment_id"]:
        r = q("SELECT co FROM experiments WHERE id=?", (s["experiment_id"],))
        exp_co = (r[0]["co"] or "") if r else ""
    try:
        default_date = date.fromisoformat(s.get("slot_date") or s["start_ts"][:10])
    except ValueError:
        default_date = date.today()
    with st.expander(f"Experiment records · {n_done} of {len(present)} present performed it"):
        st.caption(f"Experiment: {s['topic']}. Record each present student's result, then save. "
                   "For a makeup, first add the student as present under 'Manual attendance changes'.")
        if not present:
            st.info("No students are marked present yet.")
            return
        everyone = st.checkbox("Treat students without a saved record as 'performed'", key=f"ec_all_{sid}")
        rows = []
        for p in present:
            r = recs.get(p["id"])
            pdate = default_date
            if r and r.get("perf_date"):
                try:
                    pdate = date.fromisoformat(r["perf_date"][:10])
                except ValueError:
                    pass
            rows.append({"Roll": p["roll"], "Name": p["name"],
                         "Performed": bool(r["performed"]) if r else everyone,
                         "Date": pdate,
                         "Marks": r["marks"] if r else None,
                         "Grade": (r.get("grade") or "") if r else "",
                         "CO": (r.get("co") or "") if r else exp_co,
                         "Type": (r.get("attempt_type") or "Regular") if r else "Regular",
                         "Remarks": (r.get("remarks") or "") if r else ""})
        df = pd.DataFrame(rows, index=[p["id"] for p in present])
        df["Marks"] = pd.to_numeric(df["Marks"])
        edited = st.data_editor(
            df, hide_index=True, disabled=["Roll", "Name"], key=f"ec_ed_{sid}_{int(everyone)}",
            column_config={
                "Performed": st.column_config.CheckboxColumn("Performed (Yes/No)"),
                "Date": st.column_config.DateColumn("Date performed"),
                "Marks": st.column_config.NumberColumn("Marks", min_value=0.0, step=0.5),
                "Grade": st.column_config.TextColumn("Grade"),
                "CO": st.column_config.TextColumn("CO mapping"),
                "Type": st.column_config.SelectboxColumn("Regular / Repeat / Makeup",
                                                         options=ATTEMPT_TYPES, required=True),
                "Remarks": st.column_config.TextColumn("Remarks")})
        why = st.text_input("Reason (required when changing a saved record)", key=f"ec_why_{sid}")
        if st.button("Save experiment records", key=f"ec_save_{sid}"):
            same = lambda a, b: _txt(None if pd.isna(a) else a) == _txt(None if pd.isna(b) else b)
            changed = [i for i in edited.index
                       if i not in recs or any(not same(df.at[i, k], edited.at[i, k]) for k in df.columns)]
            amended = [i for i in changed if i in recs]
            if amended and not why.strip():
                st.error("Enter a reason for changing saved records.")
                return
            if not changed:
                st.info("Nothing has changed.")
                return
            with db() as c:
                for i, r in edited.loc[changed].iterrows():
                    d = r["Date"]
                    marks = None if pd.isna(r["Marks"]) else float(r["Marks"])
                    c.execute(
                        "INSERT INTO experiment_completion(dept_id,session_id,experiment_id,course_id,"
                        "student_id,teacher_id,completed_ts,remarks,performed,perf_date,marks,grade,co,"
                        "attempt_type,verified_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(session_id,student_id) DO UPDATE SET teacher_id=excluded.teacher_id, "
                        "completed_ts=excluded.completed_ts, remarks=excluded.remarks, "
                        "performed=excluded.performed, perf_date=excluded.perf_date, marks=excluded.marks, "
                        "grade=excluded.grade, co=excluded.co, attempt_type=excluded.attempt_type, "
                        "verified_by=excluded.verified_by",
                        (s["dept_id"], sid, s["experiment_id"], s["course_id"], int(i), u["id"],
                         iso(now()), _txt(r["Remarks"]), 1 if r["Performed"] else 0,
                         "" if d is None or pd.isna(d) else str(d)[:10], marks, _txt(r["Grade"]),
                         _txt(r["CO"]), r["Type"] if r["Type"] in ATTEMPT_TYPES else "Regular", u["id"]))
            n_perf = int(edited["Performed"].sum())
            audit(u["id"], "experiment_completion",
                  f"session {sid}; saved rolls: {', '.join(edited.loc[changed, 'Roll'])}; "
                  f"{n_perf} of {len(edited)} performed", why)
            if s["status"] == "closed":
                archive_session(sid)   # keep the Backblaze record in step
            st.session_state.flash = ("success", f"Experiment records saved: {n_perf} of {len(edited)} "
                                                 "present students performed it.")
            st.rerun()


KIND_NAME = {"lab": "lab class", "theory": "theory class"}
START_LABEL = {"lab": "Start a lab class", "theory": "Start a theory class"}
LIST_LABEL = {"lab": "Lab classes: running and past", "theory": "Theory classes: running and past"}


def _class_page(kind):
    """One tab per kind of class. Everything a teacher does for that kind is inside it."""
    u = st.session_state.user
    key = f"lab_sub_{kind}"
    pend = st.session_state.pop(f"lab_sub_pending_{kind}", None)
    if pend:
        st.session_state[key] = pend
    opts = [START_LABEL[kind], LIST_LABEL[kind]]
    if st.session_state.get(key) not in opts:
        dept = (st.session_state.get("lab_dept_id") if st.session_state.get("lab_embedded") else u["dept_id"])
        busy = dept and q("SELECT 1 FROM sessions WHERE dept_id=? AND teacher_id=? AND kind=? AND status='open' LIMIT 1",
                          (dept, u["id"], kind))
        st.session_state[key] = opts[1] if busy else opts[0]
    st.header("Lab class" if kind == "lab" else "Theory class")
    choice = st.radio("View", opts, key=key, horizontal=True, label_visibility="collapsed")
    if choice == opts[0]:
        (page_new_session if kind == "lab" else page_new_theory)()
    else:
        page_session(kind)


def page_lab_class():
    _class_page("lab")


def page_theory_class():
    _class_page("theory")


def session_roster(dept, s, cols="id, roll, name"):
    """The students expected in a class: the course's programme + semester (theory) or the batch (lab)."""
    if s.get("kind") == "theory":
        return course_roster(dept, s, cols)
    return q(f"SELECT {cols} FROM students WHERE dept_id=? "
             + ("" if s["batch"] == "All" else "AND LOWER(batch)=LOWER(?) ") + "ORDER BY roll",
             (dept,) if s["batch"] == "All" else (dept, s["batch"]))


def roll_call_panel(s, u, dept):
    """Mark everyone present, then type the absentees. Works for every class, with or without phones."""
    sid = s["id"]
    roster = session_roster(dept, s)
    closed = s["status"] == "closed"
    with st.expander("Roll call: mark everyone present, then enter the absentees",
                     expanded=(s.get("mode") == "roll" and not closed)):
        if not roster:
            st.info("No students are expected in this class yet (check the course's programme and semester, "
                    "or the batch).")
            return
        present = {r["student_id"] for r in q("SELECT student_id FROM attendance WHERE session_id=?", (sid,))}
        st.caption(f"{len(roster)} students are expected. Type the roll numbers of the students who are ABSENT, "
                   "for example `12, 45, 101-110` (a range means every roll from the first to the last in the "
                   "sorted list). Everyone else who is not yet present will be marked present.")
        text = st.text_area("Absent roll numbers", key=f"rc_abs_{sid}")
        absent, bad = parse_roll_list(text, [r["roll"] for r in roster])
        ab_up = {a.upper() for a in absent}
        to_mark = [r for r in roster if r["roll"].upper() not in ab_up and r["id"] not in present]
        scanned_abs = [r for r in roster if r["roll"].upper() in ab_up and r["id"] in present]
        c1, c2, c3 = st.columns(3)
        c1.metric("Will be marked present", len(to_mark))
        c2.metric("Absent", len(absent))
        c3.metric("Already present", len(present))
        if bad:
            st.error("Not understood or not in this class: " + ", ".join(bad))
        drop = False
        if scanned_abs:
            st.warning("These students are in your absent list but already marked themselves present: "
                       + ", ".join(r["roll"] for r in scanned_abs))
            drop = st.checkbox("Remove them from present as well", key=f"rc_drop_{sid}")
        everyone = True
        if not absent and to_mark:
            everyone = st.checkbox("Nobody is absent: mark all of them present", key=f"rc_all_{sid}")
        why = st.text_input("Reason" + (" (required, class is closed)" if closed else " (optional)"),
                            key=f"rc_why_{sid}")
        if st.button("Mark the rest present", key=f"rc_go_{sid}"):
            if bad:
                st.error("Please correct the roll numbers first.")
            elif closed and not why.strip():
                st.error("A reason is required to change a closed class.")
            elif not everyone:
                st.error("Tick the box to confirm that nobody is absent.")
            elif not to_mark and not (drop and scanned_abs):
                st.info("Nothing to change.")
            else:
                with db() as c:
                    for r in to_mark:
                        c.execute("INSERT INTO attendance(session_id,student_id,ts,method) "
                                  "VALUES(?,?,?,'Roll call') ON CONFLICT DO NOTHING", (sid, r["id"], iso(now())))
                    if drop:
                        for r in scanned_abs:
                            c.execute("DELETE FROM attendance WHERE session_id=? AND student_id=?", (sid, r["id"]))
                            c.execute("DELETE FROM experiment_completion WHERE session_id=? AND student_id=?",
                                      (sid, r["id"]))
                absent_txt = ", ".join(sorted(absent, key=_nat)) or "none"
                audit(u["id"], "roll_call", f"session {sid}; marked present: {len(to_mark)}; "
                      f"absent: {absent_txt[:300]}" + ("; removed scanned absentees" if drop and scanned_abs else ""),
                      why)
                if closed:
                    archive_session(sid)
                st.session_state.flash = ("success", f"Roll call saved: {len(to_mark)} marked present, "
                                                     f"{len(absent)} absent.")
                st.rerun()


# Teachers can always remove a class that is still open or has no attendance. A closed class with
# attendance can be removed by a coordinator or administrator; set this to True to let teachers do it too.
TEACHER_CAN_DELETE_CLOSED = False


def _attendance_table(s, dept):
    """One row per expected student (plus anyone present who is no longer expected)."""
    sid = s["id"]
    sts = session_roster(dept, s)
    marks = {r["student_id"]: r for r in q("SELECT student_id, late, method FROM attendance WHERE session_id=?", (sid,))}
    known = {r["id"] for r in sts}
    extra = [i for i in marks if i not in known]
    if extra:
        sts = sts + q("SELECT id, roll, name FROM students WHERE id IN (%s) ORDER BY roll" % ",".join("?" * len(extra)),
                      extra)
    rows = []
    for r in sts:
        m = marks.get(r["id"])
        rows.append({"id": r["id"], "Roll": r["roll"], "Name": r["name"], "Present": bool(m),
                     "Late": bool(m and m["late"]), "How": (m["method"] if m else "")})
    return pd.DataFrame(rows, columns=["id", "Roll", "Name", "Present", "Late", "How"]).set_index("id")


def apply_attendance_edit(s, u, before, after, reason):
    """Save the differences between two attendance tables. Returns (added, removed, late_on, late_off) counts."""
    sid = s["id"]
    add, rem, late_on, late_off = [], [], [], []
    for i in after.index:
        b, a = before.loc[i], after.loc[i]
        if not b["Present"] and a["Present"]:
            add.append(i)
            if a["Late"]:
                late_on.append(i)
        elif b["Present"] and not a["Present"]:
            rem.append(i)
        elif b["Present"] and a["Present"]:
            if not b["Late"] and a["Late"]:
                late_on.append(i)
            elif b["Late"] and not a["Late"]:
                late_off.append(i)
    if not (add or rem or late_on or late_off):
        return 0, 0, 0, 0
    with db() as c:
        for i in add:
            c.execute("INSERT INTO attendance(session_id,student_id,ts,method,late) VALUES(?,?,?,'Manual',?) "
                      "ON CONFLICT DO NOTHING", (sid, int(i), iso(now()), 1 if i in late_on else 0))
        for i in late_on:
            if i not in add:
                c.execute("UPDATE attendance SET late=1 WHERE session_id=? AND student_id=?", (sid, int(i)))
        for i in late_off:
            c.execute("UPDATE attendance SET late=0 WHERE session_id=? AND student_id=?", (sid, int(i)))
        for i in rem:
            c.execute("DELETE FROM attendance WHERE session_id=? AND student_id=?", (sid, int(i)))
            c.execute("DELETE FROM experiment_completion WHERE session_id=? AND student_id=?", (sid, int(i)))
    rolls = before["Roll"].to_dict()
    names = lambda ids: ", ".join(str(rolls[i]) for i in ids) or "none"
    audit(u["id"], "manual_edit", f"session {sid}; added: {names(add)}; removed: {names(rem)}; "
                                  f"marked late: {names(late_on)}; late cleared: {names(late_off)}", reason)
    if s["status"] == "closed":
        archive_session(sid)   # keep the Backblaze record in step
    return len(add), len(rem), len(late_on), len(late_off)


def attendance_editor(s, u, dept):
    """Tick or untick Present and Late for any student, then save with a reason."""
    sid = s["id"]
    closed = s["status"] == "closed"
    with st.expander("Modify or remove attendance entries"):
        before = _attendance_table(s, dept)
        if before.empty:
            st.info("No students are expected in this class yet (check the course's programme and semester, "
                    "or the batch).")
            return
        st.caption("Tick **Present** to add a student, untick it to remove the entry. Tick **Late** to flag a "
                   "late arrival, untick it to clear the flag. Then press Save.")
        shown = before.copy()
        edited = st.data_editor(shown, hide_index=True, key=f"att_edit_{sid}",
                                height=min(440, 38 + 35 * len(shown)), disabled=["Roll", "Name", "How"],
                                column_config={"Present": st.column_config.CheckboxColumn("Present"),
                                               "Late": st.column_config.CheckboxColumn("Late"),
                                               "How": st.column_config.TextColumn("Marked by")})
        edited = edited.copy()
        edited.loc[~edited["Present"], "Late"] = False       # an absent student cannot be late
        changed = edited[["Present", "Late"]].ne(before[["Present", "Late"]]).any(axis=1).sum()
        reason = st.text_input("Reason" + (" (required, the class is closed)" if closed else " (optional)"),
                               key=f"att_why_{sid}")
        st.caption(f"{int(changed)} change(s) waiting to be saved.")
        if st.button("Save attendance changes", key=f"att_save_{sid}"):
            if closed and not reason.strip():
                st.error("A reason is required to change a closed class.")
            elif not changed:
                st.info("Nothing to change.")
            else:
                a, r_, lo, lf = apply_attendance_edit(s, u, before, edited, reason)
                st.session_state.flash = ("success", f"Saved: {a} added, {r_} removed, {lo} marked late, "
                                                     f"{lf} late flags cleared.")
                st.rerun()


def edit_class_panel(s, u, dept):
    """Correct the details of a class: topic or experiment, date, period and (lab) batch."""
    sid = s["id"]
    closed = s["status"] == "closed"
    lab = s.get("kind") != "theory"
    with st.expander("Modify class details"):
        st.caption("Use this to correct a wrong topic, date or period" + (" or batch" if lab else "") + ". "
                   "To change the course, remove the class and start a new one.")
        exp_id, topic = s.get("experiment_id"), s["topic"]
        if lab:
            exps = q("SELECT * FROM experiments WHERE course_id=? ORDER BY number, id", (s["course_id"],))
            emap = {e["id"]: f"{e['number'] or ''} {e['title']}".strip() for e in exps}
            opts = [None] + list(emap)
            exp_id = st.selectbox("Experiment", opts, index=opts.index(exp_id) if exp_id in opts else 0,
                                  format_func=lambda i: "Other (type below)" if i is None else emap[i],
                                  key=f"cls_exp_{sid}")
            topic = emap[exp_id] if exp_id else st.text_input("Experiment / topic title", s["topic"],
                                                              key=f"cls_topic_{sid}")
        else:
            topic = st.text_input("Topic / unit taught", s["topic"], key=f"cls_topic_{sid}")
        cur_date = s.get("slot_date") or s["start_ts"][:10]
        try:
            cur_d = date.fromisoformat(cur_date)
        except ValueError:
            cur_d = date.today()
        c1, c2 = st.columns(2)
        new_d = c1.date_input("Class date", cur_d, max_value=date.today(), key=f"cls_date_{sid}")
        slot = c2.text_input("Time slot / period", s.get("slot") or "", key=f"cls_slot_{sid}",
                             help="For example 09:00 - 11:00")
        batch = s["batch"]
        if lab:
            mine = teacher_batches(u["id"]) if u["role"] == "teacher" else []
            choices = mine if mine else ["All"] + dept_batches(dept)
            if batch not in choices:
                choices = [batch] + choices
            batch = st.selectbox("Batch", choices, index=choices.index(batch), key=f"cls_batch_{sid}")
        reason = st.text_input("Reason" + (" (required, the class is closed)" if closed else " (optional)"),
                               key=f"cls_why_{sid}")
        if st.button("Save class details", key=f"cls_save_{sid}"):
            new = {"topic": (topic or "").strip(), "slot_date": str(new_d), "slot": slot.strip(),
                   "batch": batch, "experiment_id": exp_id}
            old = {"topic": s["topic"], "slot_date": cur_date, "slot": s.get("slot") or "",
                   "batch": s["batch"], "experiment_id": s.get("experiment_id")}
            diff = {k: (old[k], new[k]) for k in new if new[k] != old[k]}
            if not new["topic"]:
                st.error("The topic cannot be empty.")
            elif not new["slot"]:
                st.error("Please enter the time slot or period.")
            elif not diff:
                st.info("Nothing to change.")
            elif closed and not reason.strip():
                st.error("A reason is required to change a closed class.")
            else:
                x("UPDATE sessions SET topic=?, slot_date=?, slot=?, batch=?, experiment_id=? WHERE id=?",
                  (new["topic"], new["slot_date"], new["slot"], new["batch"], new["experiment_id"], sid))
                if "experiment_id" in diff:       # keep saved experiment records in step with the class
                    x("UPDATE experiment_completion SET experiment_id=? WHERE session_id=?",
                      (new["experiment_id"], sid))
                audit(u["id"], "session_edit", f"session {sid}; " + "; ".join(
                    f"{k}: {a} -> {b}" for k, (a, b) in diff.items()), reason)
                if closed:
                    archive_session(sid)
                st.session_state.flash = ("success", "Class details saved.")
                st.rerun()


def delete_class_panel(s, u):
    """Remove a whole class together with its attendance entries and experiment records."""
    sid = s["id"]
    n_att = q("SELECT COUNT(*) n FROM attendance WHERE session_id=?", (sid,))[0]["n"]
    n_exp = q("SELECT COUNT(*) n FROM experiment_completion WHERE session_id=?", (sid,))[0]["n"]
    allowed = (u["role"] in ("admin", "coordinator") or s["status"] == "open" or n_att == 0
               or TEACHER_CAN_DELETE_CLOSED)
    with st.expander("Remove this class"):
        st.warning(f"This permanently removes the class, its {n_att} attendance entries and its {n_exp} experiment "
                   "records. Reports will no longer count it. The removal is kept in the audit log.")
        if not allowed:
            st.info("A closed class that has attendance can be removed only by a coordinator or an administrator. "
                    "Ask one of them, or correct the entries under 'Modify or remove attendance entries'.")
            return
        why = st.text_input("Reason (required)", key=f"del_why_{sid}")
        sure = st.checkbox("I understand that this cannot be undone", key=f"del_ok_{sid}")
        if st.button("Remove this class", type="primary", key=f"del_go_{sid}"):
            if not why.strip():
                st.error("A reason is required to remove a class.")
            elif not sure:
                st.error("Tick the box to confirm.")
            else:
                info = (f"{s.get('code', '')} '{s['topic']}' {s.get('slot_date') or s['start_ts'][:10]} "
                        f"{s.get('slot') or ''}; {s.get('kind', 'lab')} class; {n_att} attendance entries and "
                        f"{n_exp} experiment records removed")
                with db() as c:
                    c.execute("DELETE FROM experiment_completion WHERE session_id=?", (sid,))
                    c.execute("DELETE FROM attendance WHERE session_id=?", (sid,))
                    c.execute("DELETE FROM sessions WHERE id=?", (sid,))
                audit(u["id"], "session_delete", f"session {sid}; {info}", why)
                st.session_state.pop("open_session", None)
                st.session_state.flash = ("success", f"Class #{sid} was removed.")
                st.rerun()


def page_session(kind="lab"):
    u = st.session_state.user
    dept = work_dept()
    if not dept:
        return
    flash = st.session_state.pop("flash", None)
    if flash:
        (st.success if flash[0] == "success" else st.warning)(flash[1])
    sql = ("SELECT s.*, c.code, c.programme, c.semester FROM sessions s JOIN courses c ON c.id=s.course_id "
           "WHERE s.dept_id=? AND s.kind=?")
    args = [dept, kind]
    if u["role"] == "teacher":
        sql += " AND s.teacher_id=?"
        args.append(u["id"])
    rows = q(sql + " ORDER BY s.id DESC LIMIT 40", args)
    if not rows:
        st.info(f"No {KIND_NAME[kind]}es yet. Open '{START_LABEL[kind]}' above to begin.")
        return
    ids = [r["id"] for r in rows]
    default = st.session_state.get("open_session")
    sid = st.selectbox("Class", ids, index=ids.index(default) if default in ids else 0, format_func=lambda i: next(
                           f"#{r['id']} · {r.get('slot_date') or r['start_ts'][:10]} "
                           f"{r.get('slot') or r['start_ts'][11:16]} · {r['code']} · {r['topic']} · "
                           f"{r['batch']} · {r['status']}" for r in rows if r["id"] == i))
    s = next(r for r in rows if r["id"] == sid)

    if s["status"] == "open":
        base = get_setting("base_url", default_url()).rstrip("/")
        mode = s.get("mode") or "qr"
        left, right = st.columns([1, 1.4])
        with left:
            if mode in ("qr", "both"):
                qr_panel(sid, base)
            if mode in ("code", "both"):
                code_panel(sid, base, dept)
            if mode == "roll":
                st.info("Roll-call class: students do not use phones. Open 'Roll call' below and enter the absentees.")
        with right:
            end = parse(s["start_ts"]) + timedelta(minutes=s["window_min"])
            if now() <= end:
                st.success(f"Class open for {max(1, int((end - now()).total_seconds() // 60))} more min")
            else:
                st.warning("The time is over. Extend it, or add students below.")
            if "localhost" in base:
                st.caption("⚠️ The app address is still 'localhost'. Phones cannot open it. "
                           "Set the real address under Administration → App address.")
            c1, c2 = st.columns(2)
            if c1.button("Extend 10 minutes"):
                x("UPDATE sessions SET window_min=window_min+10 WHERE id=?", (sid,))
                audit(u["id"], "session_extend", f"session {sid}; +10 min")
                st.rerun()
            if c2.button("Close & submit attendance", type="primary"):
                x("UPDATE sessions SET status='closed', closed_ts=? WHERE id=?", (iso(now()), sid))
                audit(u["id"], "session_close", f"session {sid}")
                ok, msg = archive_session(sid)
                st.session_state.flash = (
                    ("success", "Attendance submitted and the record was saved to Backblaze.") if ok else
                    ("warning", f"Attendance submitted. The Backblaze copy is pending ({msg}). "
                                "An admin can retry from Administration."))
                st.rerun()
    else:
        if s.get("auto_closed"):
            st.info(f"Closed automatically at {s['closed_ts']} when the scan window ended. "
                    "Changes now need a reason and are logged.")
            why = st.text_input("Reason for reopening", key=f"reopen_why_{sid}")
            if st.button("Reopen for 10 more minutes"):
                if not why.strip():
                    st.error("A reason is required to reopen a session.")
                    st.stop()
                used = int((now() - parse(s["start_ts"])).total_seconds() // 60) + 1
                x("UPDATE sessions SET status='open', closed_ts=NULL, archived_ts=NULL, auto_closed=0, "
                  "window_min=? WHERE id=?", (used + 10, sid))
                audit(u["id"], "session_reopen", f"session {sid}", why)
                st.rerun()
        else:
            st.info(f"Closed at {s['closed_ts']}. Changes now need a reason and are logged.")

    live_list(sid)
    if s.get("kind") != "theory":      # theory classes have no experiment-completion panel
        experiment_panel(s, u)

    roll_call_panel(s, u, dept)

    st.divider()
    st.subheader("Modify or remove")
    attendance_editor(s, u, dept)
    edit_class_panel(s, u, dept)
    delete_class_panel(s, u)

    with st.expander("Edit history (who changed what, and why)"):
        hist = q('SELECT a.ts AS "Time", COALESCE(u.name, \'System\') AS "By", a.action AS "Action", '
                 'a.detail AS "Detail", a.reason AS "Reason" FROM audit_log a LEFT JOIN users u ON u.id=a.user_id '
                 "WHERE a.detail=? OR a.detail LIKE ? ORDER BY a.id", (f"session {sid}", f"session {sid};%"))
        if hist:
            st.dataframe(pd.DataFrame(hist), hide_index=True)
        else:
            st.caption("No logged actions yet.")


def page_students():
    u = st.session_state.user
    dept = work_dept()
    if not dept:
        return
    st.header(f"Students · {dept_name(dept)}")
    rows = q('SELECT roll AS "Roll", name AS "Name", programme AS "Programme", semester AS "Semester", '
             'batch AS "Batch" FROM students WHERE dept_id=? ORDER BY batch, roll', (dept,))
    if rows:
        df = pd.DataFrame(rows)
        b = st.selectbox("Filter by batch", ["All"] + sorted(set(df["Batch"])))
        st.dataframe(df if b == "All" else df[df["Batch"] == b], hide_index=True)
    else:
        st.info("No students yet.")
    if u["role"] == "teacher":
        return
    t_imp, t_add, t_pin = st.tabs(["Import from file", "Add one student", "Reset a PIN"])
    with t_imp:
        st.caption("CSV or Excel with columns: Roll, Name, and optionally Programme, Semester, Batch. "
                   "Existing roll numbers are updated; new students get a PIN.")
        f = st.file_uploader("Student list", type=["csv", "xlsx"])
        if f and st.button("Import", type="primary"):
            try:
                added, upd = import_students(dept, read_table(f))
                st.session_state.new_pins = pd.DataFrame(added)
                audit(u["id"], "students_import", f"{len(added)} added, {upd} updated")
                st.success(f"{len(added)} added, {upd} updated.")
            except Exception as e:
                st.error(str(e))
    with t_add:
        with st.form("addstu", clear_on_submit=True):
            c1, c2 = st.columns(2)
            roll, nm = c1.text_input("Roll number"), c2.text_input("Name")
            prog, sem, bat = c1.text_input("Programme"), c2.text_input("Semester"), c1.text_input("Batch")
            go = st.form_submit_button("Add")
        if go:
            if not roll.strip() or not nm.strip():
                st.error("Roll number and name are required.")
            else:
                try:
                    added, _ = import_students(dept, pd.DataFrame(
                        [{"roll": roll, "name": nm, "programme": prog, "semester": sem, "batch": bat}]))
                    st.session_state.new_pins = pd.DataFrame(added)
                    st.success("Saved.")
                except Exception as e:
                    st.error(str(e))
    with t_pin:
        sts = q("SELECT id, roll, name FROM students WHERE dept_id=? ORDER BY roll", (dept,))
        if sts:
            sid = st.selectbox("Student", [r["id"] for r in sts], format_func=lambda i: next(
                f"{r['roll']} · {r['name']}" for r in sts if r["id"] == i))
            if st.button("Generate new PIN"):
                pin = new_pin()
                x("UPDATE students SET pin_hash=? WHERE id=?", (hash_pw(pin, 4), sid))
                clear_fails("student", sid)
                audit(u["id"], "pin_reset", f"student {sid}")
                st.success(f"New PIN: **{pin}** (shown only now)")
    pins = st.session_state.get("new_pins")
    if pins is not None and len(pins):
        st.warning("PIN sheet: PINs are stored encrypted and cannot be shown again. Download now.")
        st.dataframe(pins, hide_index=True)
        st.download_button("Download PIN sheet (CSV)", pins.to_csv(index=False).encode(),
                           "pin_sheet.csv", "text/csv")


def page_reports():
    dept = work_dept()
    if not dept:
        return
    st.header(f"Reports · {dept_name(dept)}")
    t_att, t_thr, t_ovr, t_exp, t_dept, t_sem = st.tabs(
        ["Lab attendance", "Theory attendance", "Overall (lab + theory)", "Experiment completion",
         "Department summary", "Semester report (NAAC)"])
    with t_att:
        attendance_report(dept)
    with t_thr:
        theory_report(dept)
    with t_ovr:
        overall_report(dept)
    with t_exp:
        experiment_report(dept)
    with t_dept:
        department_summary(dept)
    with t_sem:
        semester_report(dept)


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ATT_COLS = ["Roll", "Name", "Batch", "Sessions held", "Present", "Late arrivals", "Attendance %", "Status"]


def _excel_engine():
    """Return an installed Excel writer engine (openpyxl preferred, xlsxwriter as fallback)."""
    for eng in ("openpyxl", "xlsxwriter"):
        try:
            __import__(eng)
            return eng
        except ImportError:
            continue
    raise RuntimeError("Excel export needs the 'openpyxl' package: add the line  openpyxl  "
                       "to requirements.txt and reboot the app.")


def excel_bytes(sheets):
    """sheets: list of (sheet name, DataFrame)."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine=_excel_engine()) as w:
        for name, df in sheets:
            df.to_excel(w, sheet_name=name[:31], index=False)
    return buf.getvalue()


def _pdf_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for reg, bold in [("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                       "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
                      ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf")]:
        if os.path.exists(reg) and os.path.exists(bold):
            try:
                pdfmetrics.registerFont(TTFont("LabFont", reg))
                pdfmetrics.registerFont(TTFont("LabFont-Bold", bold))
                return "LabFont", "LabFont-Bold"
            except Exception:
                pass
    return "Helvetica", "Helvetica-Bold"


def pdf_bytes(title, meta, sections, signatories=None):
    """A4 landscape PDF: title, meta lines, one table per (heading, DataFrame), optional signatory block."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    f, fb = _pdf_fonts()
    esc = lambda v: xml_escape(_txt(v))
    h1 = ParagraphStyle("h1", fontName=fb, fontSize=15, leading=18, spaceAfter=4)
    h2 = ParagraphStyle("h2", fontName=fb, fontSize=11, leading=14, spaceBefore=10, spaceAfter=4)
    body = ParagraphStyle("body", fontName=f, fontSize=8.5, leading=11)
    cell = ParagraphStyle("cell", fontName=f, fontSize=7.5, leading=9)
    cellb = ParagraphStyle("cellb", parent=cell, fontName=fb)
    buf = io.BytesIO()
    page = landscape(A4)
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=14 * mm, title=title)

    def footer(canv, d):
        canv.saveState()
        canv.setFont(f, 7)
        canv.drawString(12 * mm, 8 * mm, f"Generated {iso(now())}")
        canv.drawRightString(page[0] - 12 * mm, 8 * mm, f"Page {d.page}")
        canv.restoreState()

    story = [Paragraph(esc(title), h1)] + [Paragraph(esc(m), body) for m in meta]
    for heading, df in sections:
        story.append(Paragraph(esc(heading), h2))
        if df is None or df.empty:
            story.append(Paragraph("No data.", body))
            continue
        cols = list(df.columns)
        data = [[Paragraph(esc(c), cellb) for c in cols]]
        for row in df.itertuples(index=False):
            data.append([Paragraph(esc(v), cell) for v in row])
        lens = [max([len(str(c))] + [min(len(_txt(v)), 40) for v in df.iloc[:, j]]) + 2
                for j, c in enumerate(cols)]
        widths = [doc.width * n / sum(lens) for n in lens]
        t = Table(data, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8ECF1")),
                               ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1),
                                [colors.white, colors.HexColor("#F7F8FA")])]))
        story.append(t)
    if signatories:
        sig = Table([[[Paragraph("______________________________", body),
                       Paragraph(esc(nm) or "&nbsp;", ParagraphStyle("sn", parent=body, fontName=fb)),
                       Paragraph(esc(lab), body), Paragraph("Date:", body)]
                      for lab, nm in signatories]], colWidths=[doc.width / len(signatories)] * len(signatories))
        sig.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story.append(KeepTogether([Spacer(1, 22 * mm), sig]))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def pdf_export(key, filename, title, meta, sections, signatories=None):
    """Prepare-then-download PDF (the file is only built when asked for)."""
    sig = hashlib.md5((title + "|".join(meta) + str(signatories)
                       + "|".join(h + d.to_csv(index=False) for h, d in sections)).encode()).hexdigest()
    if st.button("Prepare PDF", key=f"pdfb_{key}"):
        try:
            st.session_state[f"pdf_{key}"] = (sig, pdf_bytes(title, meta, sections, signatories))
        except ImportError:
            st.error("PDF export needs the 'reportlab' package. Add it to requirements.txt.")
    got = st.session_state.get(f"pdf_{key}")
    if got and got[0] == sig:
        cloud_download("Download PDF", got[1], filename, "application/pdf", key=f"pdfd_{key}")


def calc_attendance(dept, course_ids, batch, d_from, d_to, thr, stu=None):
    """Closed sessions in the range for the given courses (None = all) -> (sessions, students, summary)."""
    sql = ("SELECT * FROM sessions WHERE dept_id=? AND status='closed' AND kind='lab' "
           "AND COALESCE(NULLIF(slot_date,''), LEFT(start_ts,10)) BETWEEN ? AND ?")
    args = [dept, str(d_from), str(d_to)]
    if course_ids is not None:
        if not course_ids:
            return [], [], pd.DataFrame(columns=ATT_COLS)
        sql += " AND course_id IN (%s)" % ",".join("?" * len(course_ids))
        args += list(course_ids)
    sess = q(sql + " ORDER BY start_ts", args)
    if batch != "All":
        sess = [x_ for x_ in sess if x_["batch"] in ("All", batch)]
    if stu is None:
        stu = q("SELECT * FROM students WHERE dept_id=? " + ("" if batch == "All" else "AND LOWER(batch)=LOWER(?) ")
                + "ORDER BY batch, roll", (dept,) if batch == "All" else (dept, batch))
    arows = []
    if sess:
        arows = q("SELECT session_id, student_id, late FROM attendance WHERE session_id IN (%s)"
                  % ",".join("?" * len(sess)), [x_["id"] for x_ in sess])
    marks = {(a_["session_id"], a_["student_id"]) for a_ in arows}
    late_marks = {(a_["session_id"], a_["student_id"]) for a_ in arows if a_["late"]}
    rows = []
    for r in stu:
        mine = [x_ for x_ in sess if x_["batch"] == "All" or x_["batch"].lower() == r["batch"].lower()]
        pres = sum((x_["id"], r["id"]) in marks for x_ in mine)
        pct = round(100 * pres / len(mine), 1) if mine else 0.0
        rows.append({"Roll": r["roll"], "Name": r["name"], "Batch": r["batch"],
                     "Sessions held": len(mine), "Present": pres,
                     "Late arrivals": sum((x_["id"], r["id"]) in late_marks for x_ in mine),
                     "Attendance %": pct, "Status": "Below threshold" if mine and pct < thr else "OK"})
    return sess, stu, pd.DataFrame(rows, columns=ATT_COLS)


def _avg_pct(df):
    held = df[df["Sessions held"] > 0]
    return round(float(held["Attendance %"].mean()), 1) if len(held) else 0.0


def batch_summary(sdf):
    rows = [{"Batch": b or "(none)", "Students": len(g), "Avg attendance %": _avg_pct(g),
             "Below threshold": int((g["Status"] == "Below threshold").sum())} for b, g in sdf.groupby("Batch")]
    return pd.DataFrame(rows, columns=["Batch", "Students", "Avg attendance %", "Below threshold"])


def attendance_report(dept):
    courses = q("SELECT * FROM courses WHERE dept_id=? ORDER BY code", (dept,))
    if not courses:
        st.info("No courses yet.")
        return
    cmap = {c["id"]: f"{c['code']} · {c['title']}" for c in courses}
    batches = dept_batches(dept)
    c1, c2, c3, c4 = st.columns(4)
    course_id = c1.selectbox("Course", list(cmap), format_func=cmap.get)
    batch = c2.selectbox("Batch", ["All"] + batches)
    d_from = c3.date_input("From", date.today() - timedelta(days=120))
    d_to = c4.date_input("To", date.today())
    thr = st.number_input("Defaulter threshold (%)", 0, 100, 75)
    st.caption("Only closed (submitted) sessions are counted.")

    sess, stu, sdf = calc_attendance(dept, [course_id], batch, d_from, d_to, thr)
    if not sess or not stu:
        st.info("No closed sessions or students match these filters.")
        return
    dfl = sdf[sdf["Status"] == "Below threshold"]
    m1, m2, m3 = st.columns(3)
    m1.metric("Sessions counted", len(sess))
    m2.metric("Students", len(sdf))
    m3.metric("Below threshold", len(dfl))
    bsum = batch_summary(sdf)
    crows = []
    for c in courses:
        s2, _, d2 = calc_attendance(dept, [c["id"]], batch, d_from, d_to, thr, stu=stu)
        if s2:
            crows.append({"Course": cmap[c["id"]], "Sessions held": len(s2), "Avg attendance %": _avg_pct(d2),
                          "Below threshold": int((d2["Status"] == "Below threshold").sum())})
    csum = pd.DataFrame(crows, columns=["Course", "Sessions held", "Avg attendance %", "Below threshold"])
    t_stu, t_def, t_bat, t_crs = st.tabs(["By student", "Defaulters", "By batch", "By course"])
    with t_stu:
        st.dataframe(sdf, hide_index=True)
    with t_def:
        if len(dfl):
            st.dataframe(dfl, hide_index=True)
        else:
            st.success("No student is below the threshold.")
    with t_bat:
        st.dataframe(bsum, hide_index=True)
    with t_crs:
        st.dataframe(csum, hide_index=True)
    detail = pd.DataFrame(q(
        'SELECT s.id AS "Session", COALESCE(NULLIF(s.slot_date,\'\'), LEFT(s.start_ts,10)) AS "Date", '
        's.slot AS "Slot", s.topic AS "Experiment", s.batch AS "Batch", '
        'st.roll AS "Roll", st.name AS "Name", a.method AS "Method", a.ts AS "Time", '
        "CASE WHEN a.late=1 THEN 'Yes' ELSE '' END AS \"Late\" FROM attendance a "
        "JOIN sessions s ON s.id=a.session_id JOIN students st ON st.id=a.student_id "
        "WHERE s.id IN (%s) ORDER BY s.start_ts, st.roll" % ",".join("?" * len(sess)),
        [x_["id"] for x_ in sess]))
    about = pd.DataFrame({"Item": ["Report", "Department", "Course", "Batch", "From", "To", "Threshold (%)",
                                   "Sessions counted", "Generated"],
                          "Value": ["Lab attendance", dept_name(dept), cmap[course_id], batch, str(d_from),
                                    str(d_to), thr, len(sess), iso(now())]})
    base = f"attendance_{dept_name(dept)}_{d_from}_{d_to}"
    cloud_download("Download Excel report",
                       excel_bytes([("About", about), ("Summary", sdf), ("Defaulters", dfl),
                                    ("By batch", bsum), ("By course", csum), ("Detail", detail)]),
                       base + ".xlsx", XLSX)
    pdf_export("att", base + ".pdf", "Lab Attendance Report",
               [f"Department: {dept_name(dept)}", f"Course: {cmap[course_id]}  ·  Batch: {batch}",
                f"Period: {d_from} to {d_to}  ·  Defaulter threshold: {thr}%  ·  Sessions counted: {len(sess)}"],
               [("Defaulters (below threshold)", dfl), ("By batch", bsum), ("By course", csum),
                ("Student-wise attendance", sdf)])


THEORY_COLS = ["Course", "Roll", "Name", "Programme", "Semester", "Classes held", "Present",
               "Late arrivals", "Attendance %", "Status"]


def calc_theory(dept, course_ids, d_from, d_to, thr):
    """Closed theory classes in the range -> (sessions, one row per course and student of its class)."""
    sql = ("SELECT id, course_id FROM sessions WHERE dept_id=? AND kind='theory' AND status='closed' "
           "AND COALESCE(NULLIF(slot_date,''), LEFT(start_ts,10)) BETWEEN ? AND ?")
    args = [dept, str(d_from), str(d_to)]
    if course_ids is not None:
        if not course_ids:
            return [], pd.DataFrame(columns=THEORY_COLS)
        sql += " AND course_id IN (%s)" % ",".join("?" * len(course_ids))
        args += list(course_ids)
    sess = q(sql, args)
    arows = []
    if sess:
        arows = q("SELECT session_id, student_id, late FROM attendance WHERE session_id IN (%s)"
                  % ",".join("?" * len(sess)), [s_["id"] for s_ in sess])
    marks = {(a_["session_id"], a_["student_id"]): a_["late"] for a_ in arows}
    held = {}
    for s_ in sess:
        held.setdefault(s_["course_id"], []).append(s_["id"])
    courses = {c["id"]: c for c in q("SELECT * FROM courses WHERE dept_id=?", (dept,))}
    rows = []
    for cid, sids in held.items():
        c = courses[cid]
        for r in course_roster(dept, c, "id, roll, name, programme, semester"):
            got = [sid for sid in sids if (sid, r["id"]) in marks]
            pct = round(100 * len(got) / len(sids), 1)
            rows.append({"Course": f"{c['code']} · {c['title']}", "Roll": r["roll"], "Name": r["name"],
                         "Programme": r["programme"], "Semester": r["semester"],
                         "Classes held": len(sids), "Present": len(got),
                         "Late arrivals": sum(1 for sid in got if marks[(sid, r["id"])]),
                         "Attendance %": pct, "Status": "Below threshold" if pct < thr else "OK"})
    return sess, pd.DataFrame(rows, columns=THEORY_COLS)


def theory_course_summary(df, thr):
    rows = [{"Course": c, "Classes held": int(g["Classes held"].iloc[0]), "Students": len(g),
             "Avg attendance %": round(float(g["Attendance %"].mean()), 1),
             "Below threshold": int((g["Status"] == "Below threshold").sum())} for c, g in df.groupby("Course")]
    return pd.DataFrame(rows, columns=["Course", "Classes held", "Students", "Avg attendance %", "Below threshold"])


def theory_student_overall(df, thr):
    cols = ["Roll", "Name", "Theory held", "Theory present", "Attendance %", "Status"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    g = df.groupby(["Roll", "Name"], as_index=False).agg(
        **{"Theory held": ("Classes held", "sum"), "Theory present": ("Present", "sum")})
    g["Attendance %"] = (100 * g["Theory present"] / g["Theory held"]).round(1)
    g["Status"] = ["Below threshold" if p < thr else "OK" for p in g["Attendance %"]]
    return g[cols]


def theory_report(dept):
    courses = q("SELECT * FROM courses WHERE dept_id=? ORDER BY code", (dept,))
    if not courses:
        st.info("No courses yet.")
        return
    cmap = {c["id"]: f"{c['code']} · {c['title']}" for c in courses}
    c1, c2, c3, c4 = st.columns(4)
    choice = c1.selectbox("Course", ["All"] + list(cmap), key="thr_course",
                          format_func=lambda i: "All theory courses" if i == "All" else cmap[i])
    d_from = c2.date_input("From", date.today() - timedelta(days=120), key="thr_from")
    d_to = c3.date_input("To", date.today(), key="thr_to")
    thr = c4.number_input("Defaulter threshold (%)", 0, 100, 75, key="thr_thr")
    st.caption("Only closed (submitted) theory classes are counted. The class is the programme and "
               "semester of each course.")
    sess, df = calc_theory(dept, None if choice == "All" else [choice], d_from, d_to, thr)
    if not sess:
        st.info("No closed theory classes in this range.")
        return
    if df.empty:
        st.info("Classes were held, but no students match the course's programme and semester.")
        return
    dfl = df[df["Status"] == "Below threshold"]
    csum = theory_course_summary(df, thr)
    sover = theory_student_overall(df, thr)
    m1, m2, m3 = st.columns(3)
    m1.metric("Classes counted", len(sess))
    m2.metric("Students", df["Roll"].nunique())
    m3.metric("Below threshold", len(dfl))
    t_crs, t_stu, t_def, t_all = st.tabs(["By course", "By student", "Defaulters", "Student overall"])
    with t_crs:
        st.dataframe(csum, hide_index=True)
    with t_stu:
        st.dataframe(df, hide_index=True)
    with t_def:
        if len(dfl):
            st.dataframe(dfl, hide_index=True)
        else:
            st.success("No student is below the threshold.")
    with t_all:
        st.dataframe(sover, hide_index=True)
    detail = pd.DataFrame(q(
        'SELECT s.id AS "Class", COALESCE(NULLIF(s.slot_date,\'\'), LEFT(s.start_ts,10)) AS "Date", '
        's.slot AS "Period", c.code AS "Course", s.topic AS "Topic", st.roll AS "Roll", st.name AS "Name", '
        'a.method AS "Method", a.ts AS "Time", CASE WHEN a.late=1 THEN \'Yes\' ELSE \'\' END AS "Late" '
        "FROM attendance a JOIN sessions s ON s.id=a.session_id JOIN courses c ON c.id=s.course_id "
        "JOIN students st ON st.id=a.student_id WHERE s.id IN (%s) ORDER BY s.start_ts, st.roll"
        % ",".join("?" * len(sess)), [s_["id"] for s_ in sess]))
    label = "All theory courses" if choice == "All" else cmap[choice]
    about = pd.DataFrame({"Item": ["Report", "Department", "Course", "From", "To", "Threshold (%)",
                                   "Classes counted", "Generated"],
                          "Value": ["Theory attendance", dept_name(dept), label, str(d_from), str(d_to), thr,
                                    len(sess), iso(now())]})
    base = f"theory_attendance_{dept_name(dept)}_{d_from}_{d_to}"
    cloud_download("Download Excel report",
                       excel_bytes([("About", about), ("By course", csum), ("By student", df),
                                    ("Defaulters", dfl), ("Student overall", sover), ("Detail", detail)]),
                       base + ".xlsx", XLSX, key="thr_xlsx")
    pdf_export("theory", base + ".pdf", "Theory Attendance Report",
               [f"Department: {dept_name(dept)}", f"Course: {label}",
                f"Period: {d_from} to {d_to}  ·  Defaulter threshold: {thr}%  ·  Classes counted: {len(sess)}"],
               [("Defaulters (below threshold)", dfl), ("By course", csum), ("Student overall", sover),
                ("Student-wise attendance", df)])


def overall_report(dept):
    c1, c2, c3 = st.columns(3)
    d_from = c1.date_input("From", date.today() - timedelta(days=120), key="ov_from")
    d_to = c2.date_input("To", date.today(), key="ov_to")
    thr = c3.number_input("Defaulter threshold (%)", 0, 100, 75, key="ov_thr")
    st.caption("Lab sessions and theory classes together: total present out of total held.")
    lsess, _, lab = calc_attendance(dept, None, "All", d_from, d_to, thr)
    tsess, th = calc_theory(dept, None, d_from, d_to, thr)
    if not lsess and not tsess:
        st.info("No closed sessions in this range.")
        return
    lab = lab[["Roll", "Name", "Batch", "Sessions held", "Present"]].rename(
        columns={"Sessions held": "Lab held", "Present": "Lab present"})
    tov = theory_student_overall(th, thr)[["Roll", "Theory held", "Theory present"]]
    m = lab.merge(tov, on="Roll", how="left").fillna({"Theory held": 0, "Theory present": 0})
    m["Total held"] = m["Lab held"] + m["Theory held"]
    m["Total present"] = m["Lab present"] + m["Theory present"]
    m["Attendance %"] = [round(100 * p / h, 1) if h else 0.0 for p, h in zip(m["Total present"], m["Total held"])]
    m["Status"] = ["Below threshold" if h and p < thr else "OK" for p, h in zip(m["Attendance %"], m["Total held"])]
    st.dataframe(m, hide_index=True)
    cloud_download("Download Excel", excel_bytes([("Overall", m)]),
                       f"overall_attendance_{dept_name(dept)}_{d_from}_{d_to}.xlsx", XLSX, key="ov_xlsx")


def department_summary(dept):
    name = dept_name(dept)
    c1, c2, c3 = st.columns(3)
    d_from = c1.date_input("From", date.today() - timedelta(days=120), key="ds_from")
    d_to = c2.date_input("To", date.today(), key="ds_to")
    thr = c3.number_input("Defaulter threshold (%)", 0, 100, 75, key="ds_thr")
    df, n_sess = dept_attendance(dept, name, d_from, d_to, thr)
    if df.empty:
        st.info("No students in this department yet.")
        return
    rng = (str(d_from), str(d_to))
    comp = q("SELECT COUNT(*) AS n FROM experiment_completion WHERE dept_id=? AND performed=1 AND "
             "COALESCE(NULLIF(perf_date,''), LEFT(completed_ts,10)) BETWEEN ? AND ?", (dept, *rng))[0]["n"]
    below = df[df["Status"] == "Below threshold"]
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Students", len(df))
    m2.metric("Sessions held", n_sess)
    m3.metric("Avg attendance", f"{_avg_pct(df)}%")
    m4.metric("Below threshold", len(below))
    m5.metric("Experiments performed", comp)
    courses = q("SELECT * FROM courses WHERE dept_id=? ORDER BY code", (dept,))
    allstu = q("SELECT * FROM students WHERE dept_id=? ORDER BY batch, roll", (dept,))
    planned = {r["course_id"]: r["n"] for r in q(
        "SELECT course_id, COUNT(*) AS n FROM experiments GROUP BY course_id")}
    done = {r["course_id"]: r["n"] for r in q(
        "SELECT course_id, COUNT(*) AS n FROM experiment_completion WHERE dept_id=? AND performed=1 AND "
        "COALESCE(NULLIF(perf_date,''), LEFT(completed_ts,10)) BETWEEN ? AND ? GROUP BY course_id",
        (dept, *rng))}
    crows = []
    for c in courses:
        s2, _, d2 = calc_attendance(dept, [c["id"]], "All", d_from, d_to, thr, stu=allstu)
        crows.append({"Course": f"{c['code']} · {c['title']}", "Programme": c.get("programme") or "",
                      "Semester": c.get("semester") or "", "Sessions held": len(s2),
                      "Avg attendance %": _avg_pct(d2) if s2 else 0.0,
                      "Below threshold": int((d2["Status"] == "Below threshold").sum()) if s2 else 0,
                      "Experiments planned": planned.get(c["id"], 0),
                      "Student completions": done.get(c["id"], 0)})
    csum = pd.DataFrame(crows)
    bsum = batch_summary(df)
    st.subheader("By course")
    st.dataframe(csum, hide_index=True)
    st.subheader("By batch")
    st.dataframe(bsum, hide_index=True)
    st.subheader("Defaulters")
    if len(below):
        st.dataframe(below.drop(columns="Department"), hide_index=True)
    else:
        st.success("No student is below the threshold.")
    about = pd.DataFrame({"Item": ["Report", "Department", "From", "To", "Threshold (%)", "Generated"],
                          "Value": ["Department summary", name, str(d_from), str(d_to), thr, iso(now())]})
    base = f"department_summary_{name}_{d_from}_{d_to}"
    cloud_download("Download Excel", excel_bytes([("About", about), ("By course", csum), ("By batch", bsum),
                                                      ("Defaulters", below), ("All students", df)]),
                       base + ".xlsx", XLSX)
    pdf_export("dept", base + ".pdf", f"Department Summary · {name}",
               [f"Period: {d_from} to {d_to}  ·  Threshold: {thr}%",
                f"Students: {len(df)}  ·  Sessions held: {n_sess}  ·  Average attendance: {_avg_pct(df)}%  ·  "
                f"Below threshold: {len(below)}  ·  Experiments performed: {comp}"],
               [("By course", csum), ("By batch", bsum), ("Defaulters", below.drop(columns="Department"))])


def semester_report(dept):
    """NAAC-ready report for one programme and semester, with date range and signatory block."""
    name = dept_name(dept)
    progs = [r["name"] for r in q("SELECT name FROM programmes WHERE dept_id=? ORDER BY name", (dept,))]
    sems = [r["name"] for r in q("SELECT name FROM semesters WHERE dept_id=? ORDER BY LENGTH(name), name",
                                 (dept,))]
    if not progs or not sems:
        st.info("Add programmes and semesters under Setup, and link courses and students to them first.")
        return
    c1, c2, c3 = st.columns(3)
    prog = c1.selectbox("Programme", progs, key="sr_prog")
    sem = c2.selectbox("Semester", sems, key="sr_sem")
    batch = c3.selectbox("Batch", ["All"] + dept_batches(dept), key="sr_batch")
    c4, c5, c6, c7 = st.columns(4)
    d_from = c4.date_input("From", date.today() - timedelta(days=120), key="sr_from")
    d_to = c5.date_input("To", date.today(), key="sr_to")
    thr = c6.number_input("Defaulter threshold (%)", 0, 100, 75, key="sr_thr")
    y = date.today().year if date.today().month >= 6 else date.today().year - 1
    acad = c7.text_input("Academic year", f"{y}-{str(y + 1)[2:]}", key="sr_acad")
    college = st.text_input("Institution name", get_setting("college_name", ""), key="sr_college")
    st.markdown("**Signatory block**")
    labels = [("Lab Coordinator", "sig_coord"), ("Head of Department", "sig_hod"), ("Principal", "sig_principal")]
    sc = st.columns(3)
    sig_names = [col.text_input(lab, get_setting(f"{k}_{dept}", ""), key=f"sr_{k}_{dept}")
                 for col, (lab, k) in zip(sc, labels)]
    if st.button("Remember signatory names", key="sr_save_sig"):
        for (lab, k), nm in zip(labels, sig_names):
            set_setting(f"{k}_{dept}", nm.strip())
        st.success("Saved.")

    cs = q("SELECT * FROM courses WHERE dept_id=? AND LOWER(programme)=LOWER(?) AND LOWER(semester)=LOWER(?) "
           "ORDER BY code", (dept, prog, sem))
    if not cs:
        st.info("No courses are linked to this programme and semester. Set the programme and semester "
                "on courses under Setup → Courses.")
        return
    stu = q("SELECT * FROM students WHERE dept_id=? AND LOWER(programme)=LOWER(?) AND LOWER(semester)=LOWER(?) "
            + ("" if batch == "All" else "AND LOWER(batch)=LOWER(?) ") + "ORDER BY batch, roll",
            (dept, prog, sem) if batch == "All" else (dept, prog, sem, batch))
    if not stu:
        st.info("No students have this programme and semester.")
        return
    cids = [c["id"] for c in cs]
    sess, _, sdf = calc_attendance(dept, cids, batch, d_from, d_to, thr, stu=stu)
    ph = ",".join("?" * len(cids))
    exps = q(f"SELECT id, course_id, number, title FROM experiments WHERE course_id IN ({ph}) "
             "ORDER BY course_id, number, id", cids)
    code_of = {c["id"]: c["code"] for c in cs}
    elabel = {e["id"]: f"{code_of[e['course_id']]} " + (f"E{e['number']}" if e["number"] else e["title"])
              for e in exps}
    sid_set = {r["id"] for r in stu}
    got = {}
    for r in q(f"SELECT student_id, experiment_id FROM experiment_completion WHERE performed=1 AND "
               f"course_id IN ({ph}) AND experiment_id IS NOT NULL AND "
               "COALESCE(NULLIF(perf_date,''), LEFT(completed_ts,10)) BETWEEN ? AND ?",
               cids + [str(d_from), str(d_to)]):
        if r["student_id"] in sid_set:
            got.setdefault(r["student_id"], set()).add(r["experiment_id"])
    by_roll = {r["roll"]: r["id"] for r in stu}
    done_n, pend_n, pend_txt, pct = [], [], [], []
    for roll in sdf["Roll"]:
        mine = got.get(by_roll[roll], set()) & set(elabel)
        pend = [lab for e, lab in elabel.items() if e not in mine]
        done_n.append(len(mine))
        pend_n.append(len(pend))
        pend_txt.append(", ".join(pend))
        pct.append(round(100 * len(mine) / len(elabel), 1) if elabel else 0.0)
    sdf = sdf.assign(**{"Experiments done": done_n, "Experiments planned": len(elabel),
                        "Experiment completion %": pct, "Pending": pend_n, "Pending experiments": pend_txt})
    crows = []
    for c in cs:
        s2 = [x_ for x_ in sess if x_["course_id"] == c["id"]]
        _, _, d2 = calc_attendance(dept, [c["id"]], batch, d_from, d_to, thr, stu=stu)
        ce = [e["id"] for e in exps if e["course_id"] == c["id"]]
        comp = [round(100 * len(got.get(i, set()) & set(ce)) / len(ce), 1) for i in sid_set] if ce else []
        crows.append({"Course code": c["code"], "Course title": c["title"], "Experiments planned": len(ce),
                      "Sessions held": len(s2), "Avg attendance %": _avg_pct(d2) if s2 else 0.0,
                      "Below threshold": int((d2["Status"] == "Below threshold").sum()) if s2 else 0,
                      "Avg experiment completion %": round(sum(comp) / len(comp), 1) if comp else 0.0})
    csum = pd.DataFrame(crows)
    dfl = sdf[sdf["Status"] == "Below threshold"]
    pend_df = sdf[sdf["Pending"] > 0][["Roll", "Name", "Batch", "Pending", "Pending experiments"]]
    recs = pd.DataFrame(q(
        f'SELECT st.roll AS "Roll", st.name AS "Name", c.code AS "Course", s.topic AS "Experiment", '
        "CASE WHEN ec.performed=1 THEN 'Yes' ELSE 'No' END AS \"Performed\", "
        'COALESCE(NULLIF(ec.perf_date,\'\'), LEFT(ec.completed_ts,10)) AS "Date", ec.marks AS "Marks", '
        'ec.grade AS "Grade", ec.co AS "CO", ec.attempt_type AS "Type", ec.remarks AS "Remarks", '
        'v.name AS "Verified by" '
        "FROM experiment_completion ec JOIN students st ON st.id=ec.student_id "
        "JOIN sessions s ON s.id=ec.session_id JOIN courses c ON c.id=ec.course_id "
        "LEFT JOIN users v ON v.id=ec.verified_by "
        f"WHERE ec.course_id IN ({ph}) AND COALESCE(NULLIF(ec.perf_date,''), LEFT(ec.completed_ts,10)) "
        "BETWEEN ? AND ? ORDER BY st.roll, c.code, s.start_ts", cids + [str(d_from), str(d_to)]))
    if len(recs) and batch != "All":
        recs = recs[recs["Roll"].isin(set(sdf["Roll"]))]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Courses", len(cs))
    m2.metric("Students", len(sdf))
    m3.metric("Sessions held", len(sess))
    m4.metric("Below threshold", len(dfl))
    st.subheader("Course-wise summary")
    st.dataframe(csum, hide_index=True)
    st.subheader("Student-wise")
    st.dataframe(sdf, hide_index=True)
    st.subheader("Defaulters")
    st.dataframe(dfl[ATT_COLS], hide_index=True) if len(dfl) else st.success("No student is below the threshold.")
    st.subheader("Pending experiments")
    st.dataframe(pend_df, hide_index=True) if len(pend_df) else st.success("No pending experiments.")

    meta = [college.strip() or "(Institution name not set)",
            f"Department: {name}  ·  Programme: {prog}  ·  Semester: {sem}  ·  Batch: {batch}",
            f"Academic year: {acad}  ·  Period: {d_from} to {d_to}  ·  Defaulter threshold: {thr}%",
            f"Courses covered: {', '.join(c['code'] for c in cs)}  ·  Sessions held: {len(sess)}"]
    sigs = [(lab, nm) for (lab, _), nm in zip(labels, sig_names)]
    about = pd.DataFrame({"Item": ["Report", "Institution", "Department", "Programme", "Semester", "Batch",
                                   "Academic year", "From", "To", "Threshold (%)", "Generated"],
                          "Value": ["Semester lab attendance & experiment report (NAAC)", college, name, prog,
                                    sem, batch, acad, str(d_from), str(d_to), thr, iso(now())]})
    sig_df = pd.DataFrame({"Role": [l for l, _ in sigs], "Name": [n for _, n in sigs],
                           "Signature": "", "Date": ""})
    base = f"semester_report_{name}_{prog}_sem{sem}_{d_from}_{d_to}".replace(" ", "_")
    cloud_download("Download Excel (NAAC report)",
                       excel_bytes([("About", about), ("Course summary", csum), ("Student-wise", sdf),
                                    ("Defaulters", dfl[ATT_COLS]), ("Pending experiments", pend_df),
                                    ("Experiment records", recs), ("Signatories", sig_df)]),
                       base + ".xlsx", XLSX)
    pdf_export("sem", base + ".pdf", "Semester Lab Attendance & Experiment Report", meta,
               [("Course-wise summary", csum), ("Defaulters (below threshold)", dfl[ATT_COLS]),
                ("Pending experiments", pend_df),
                ("Student-wise attendance and experiments", sdf.drop(columns="Pending experiments"))],
               signatories=sigs)


def experiment_report(dept):
    """Experiment completion for one department: per student and per experiment."""
    courses = q("SELECT * FROM courses WHERE dept_id=? ORDER BY code", (dept,))
    if not courses:
        st.info("No courses yet.")
        return
    cmap = {c["id"]: f"{c['code']} · {c['title']}" for c in courses}
    batches = dept_batches(dept)
    c1, c2 = st.columns(2)
    course_id = c1.selectbox("Course", list(cmap), format_func=cmap.get, key="exp_course")
    batch = c2.selectbox("Batch", ["All"] + batches, key="exp_batch")
    exps = q("SELECT * FROM experiments WHERE course_id=? ORDER BY number, id", (course_id,))
    elabel = {e["id"]: f"{e['number'] or ''} {e['title']}".strip() for e in exps}
    stu = q("SELECT * FROM students WHERE dept_id=? " + ("" if batch == "All" else "AND LOWER(batch)=LOWER(?) ")
            + "ORDER BY batch, roll", (dept,) if batch == "All" else (dept, batch))
    if not stu:
        st.info("No students match these filters.")
        return
    done = q("SELECT ec.student_id, ec.experiment_id, s.topic FROM experiment_completion ec "
             "JOIN sessions s ON s.id=ec.session_id WHERE ec.course_id=? AND ec.performed=1", (course_id,))
    got, other_name = {}, {}
    for r in done:   # experiments chosen from the list are keyed by id, typed topics by their text
        key = r["experiment_id"] if r["experiment_id"] else ("t", r["topic"].strip().lower())
        if isinstance(key, tuple):
            other_name[key] = r["topic"].strip()
        got.setdefault(r["student_id"], set()).add(key)
    if not elabel and not got:
        st.info("No experiments have been defined or completed for this course yet.")
        return

    srows, stu_ids = [], {r["id"] for r in stu}
    for r in stu:
        mine = got.get(r["id"], set())
        pending = [lab for e, lab in elabel.items() if e not in mine]
        n_done = len(elabel) - len(pending)
        srows.append({"Roll": r["roll"], "Name": r["name"], "Batch": r["batch"],
                      "Completed": n_done, "Pending": len(pending),
                      "Completion %": round(100 * n_done / len(elabel), 1) if elabel else 0.0,
                      "Other experiments done": sum(isinstance(k, tuple) for k in mine),
                      "Pending experiments": ", ".join(pending)})
    sdf = pd.DataFrame(srows)
    erows = []
    for e, lab in elabel.items():
        n = sum(1 for i in stu_ids if e in got.get(i, set()))
        erows.append({"Experiment": lab, "Completed": n, "Pending": len(stu_ids) - n,
                      "Completion %": round(100 * n / len(stu_ids), 1)})
    for key, name in other_name.items():
        n = sum(1 for i in stu_ids if key in got.get(i, set()))
        if n:
            erows.append({"Experiment": f"{name} (not in the list)", "Completed": n,
                          "Pending": len(stu_ids) - n, "Completion %": round(100 * n / len(stu_ids), 1)})
    edf = pd.DataFrame(erows)

    m1, m2 = st.columns(2)
    m1.metric("Experiments in this course", len(elabel))
    m2.metric("Students who completed all", int((sdf["Pending"] == 0).sum()) if elabel else 0)
    st.subheader("By experiment")
    st.dataframe(edf, hide_index=True)
    st.subheader("By student")
    st.dataframe(sdf, hide_index=True)
    rec_rows = [r for r in q(
        'SELECT ec.student_id AS sid, st.roll AS "Roll", st.name AS "Name", st.batch AS "Batch", '
        's.topic AS "Experiment", CASE WHEN ec.performed=1 THEN \'Yes\' ELSE \'No\' END AS "Performed", '
        'COALESCE(NULLIF(ec.perf_date,\'\'), LEFT(ec.completed_ts,10)) AS "Date", ec.marks AS "Marks", '
        'ec.grade AS "Grade", ec.co AS "CO", ec.attempt_type AS "Type", ec.remarks AS "Remarks", '
        'v.name AS "Verified by" '
        "FROM experiment_completion ec JOIN students st ON st.id=ec.student_id "
        "LEFT JOIN users v ON v.id=ec.verified_by "
        "JOIN sessions s ON s.id=ec.session_id WHERE ec.course_id=? ORDER BY st.roll, s.start_ts",
        (course_id,)) if r["sid"] in stu_ids]
    recs = pd.DataFrame(rec_rows, columns=["sid", "Roll", "Name", "Batch", "Experiment", "Performed", "Date",
                                           "Marks", "Grade", "CO", "Type", "Remarks",
                                           "Verified by"]).drop(columns="sid")
    st.subheader("Detailed records (date, marks/grade, CO, repeat/makeup, remarks)")
    st.dataframe(recs, hide_index=True)
    about = pd.DataFrame({"Item": ["Report", "Department", "Course", "Batch", "Generated"],
                          "Value": ["Experiment completion", dept_name(dept), cmap[course_id], batch, iso(now())]})
    base = f"experiments_{dept_name(dept)}_{date.today()}"
    cloud_download("Download experiment report (Excel)",
                       excel_bytes([("About", about), ("By experiment", edf), ("By student", sdf),
                                    ("Records", recs)]), base + ".xlsx", XLSX)
    pdf_export("exp", base + ".pdf", "Experiment Completion Report",
               [f"Department: {dept_name(dept)}", f"Course: {cmap[course_id]}  ·  Batch: {batch}"],
               [("By experiment", edf), ("By student", sdf.drop(columns="Pending experiments")),
                ("Pending experiments per student",
                 sdf[sdf["Pending"] > 0][["Roll", "Name", "Batch", "Pending", "Pending experiments"]])])


def dept_attendance(dept_id, name, d_from, d_to, thr):
    """Per-student attendance for one department over all its closed sessions in a date range."""
    cols = ["Department", "Roll", "Name", "Batch", "Sessions held", "Present", "Attendance %", "Status"]
    sess = q("SELECT id, batch FROM sessions WHERE dept_id=? AND status='closed' AND kind='lab' "
             "AND COALESCE(NULLIF(slot_date,''), LEFT(start_ts,10)) BETWEEN ? AND ?",
             (dept_id, str(d_from), str(d_to)))
    stu = q("SELECT id, roll, name, batch FROM students WHERE dept_id=? ORDER BY batch, roll", (dept_id,))
    marks = set()
    if sess:
        marks = {(a["session_id"], a["student_id"]) for a in q(
            "SELECT session_id, student_id FROM attendance WHERE session_id IN (%s)"
            % ",".join("?" * len(sess)), [s["id"] for s in sess])}
    rows = []
    for r in stu:
        mine = [s for s in sess if s["batch"] == "All" or s["batch"].lower() == r["batch"].lower()]
        pres = sum((s["id"], r["id"]) in marks for s in mine)
        pct = round(100 * pres / len(mine), 1) if mine else 0.0
        rows.append({"Department": name, "Roll": r["roll"], "Name": r["name"], "Batch": r["batch"],
                     "Sessions held": len(mine), "Present": pres, "Attendance %": pct,
                     "Status": "Below threshold" if mine and pct < thr else "OK"})
    return pd.DataFrame(rows, columns=cols), len(sess)


def page_college():
    """Admin only: attendance and experiment completion across all departments."""
    st.header("All-college report")
    depts = q("SELECT * FROM departments ORDER BY name")
    if not depts:
        st.info("No departments yet.")
        return
    c1, c2, c3 = st.columns(3)
    d_from = c1.date_input("From", date.today() - timedelta(days=120), key="col_from")
    d_to = c2.date_input("To", date.today(), key="col_to")
    thr = c3.number_input("Defaulter threshold (%)", 0, 100, 75, key="col_thr")
    st.caption("Only closed (submitted) sessions are counted. Experiment completions are those saved "
               "within the date range.")
    summary, frames = [], []
    for d in depts:
        df, n_sess = dept_attendance(d["id"], d["name"], d_from, d_to, thr)
        held = df[df["Sessions held"] > 0]
        comp = q("SELECT COUNT(*) AS n, COUNT(DISTINCT session_id) AS sessions FROM experiment_completion "
                 "WHERE dept_id=? AND performed=1 AND LEFT(completed_ts,10) BETWEEN ? AND ?",
                 (d["id"], str(d_from), str(d_to)))[0]
        teachers = q("SELECT COUNT(*) AS n FROM users WHERE dept_id=? AND role='teacher' AND active=1",
                     (d["id"],))[0]["n"]
        summary.append({"Department": d["name"], "Teachers": teachers, "Students": len(df),
                        "Sessions held": n_sess,
                        "Avg attendance %": round(float(held["Attendance %"].mean()), 1) if len(held) else 0.0,
                        "Below threshold": int((df["Status"] == "Below threshold").sum()),
                        "Experiment sessions marked": comp["sessions"],
                        "Student completions": comp["n"]})
        frames.append(df)
    dsum = pd.DataFrame(summary)
    allstu = pd.concat(frames, ignore_index=True)
    held_all = allstu[allstu["Sessions held"] > 0]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Departments", len(dsum))
    m2.metric("Students", int(dsum["Students"].sum()))
    m3.metric("Sessions held", int(dsum["Sessions held"].sum()))
    m4.metric("Avg attendance", f"{round(float(held_all['Attendance %'].mean()), 1) if len(held_all) else 0.0}%")

    exp_rows = q('SELECT d.name AS "Department", c.code AS "Course", s.topic AS "Experiment", '
                 'COUNT(*) AS "Students completed", COUNT(DISTINCT ec.session_id) AS "Sessions" '
                 "FROM experiment_completion ec JOIN sessions s ON s.id=ec.session_id "
                 "JOIN courses c ON c.id=ec.course_id JOIN departments d ON d.id=ec.dept_id "
                 "WHERE ec.performed=1 AND LEFT(ec.completed_ts,10) BETWEEN ? AND ? "
                 "GROUP BY d.name, c.code, s.topic ORDER BY d.name, c.code, s.topic",
                 (str(d_from), str(d_to)))
    edf = pd.DataFrame(exp_rows, columns=["Department", "Course", "Experiment", "Students completed", "Sessions"])

    t_dep, t_stu, t_exp = st.tabs(["Departments", "Students", "Experiments"])
    with t_dep:
        st.dataframe(dsum, hide_index=True)
        g1, g2 = st.columns(2)
        g1.caption("Average attendance % by department")
        g1.bar_chart(dsum.set_index("Department")[["Avg attendance %"]])
        g2.caption("Students below threshold by department")
        g2.bar_chart(dsum.set_index("Department")[["Below threshold"]])
    with t_stu:
        f1, f2 = st.columns(2)
        fd = f1.selectbox("Department", ["All"] + [d["name"] for d in depts], key="col_fdept")
        fs = f2.selectbox("Status", ["All", "Below threshold", "OK"], key="col_fstatus")
        view = allstu
        if fd != "All":
            view = view[view["Department"] == fd]
        if fs != "All":
            view = view[view["Status"] == fs]
        st.dataframe(view, hide_index=True)
    with t_exp:
        if len(edf):
            st.dataframe(edf, hide_index=True)
        else:
            st.info("No experiment completions recorded in this period.")

    about = pd.DataFrame({"Item": ["College report", "From", "To", "Defaulter threshold (%)", "Generated"],
                          "Value": ["All departments", str(d_from), str(d_to), thr, iso(now())]})
    xlsx_data = excel_bytes([("About", about), ("Departments", dsum),
                             ("Students", allstu), ("Experiments", edf)])
    cloud_download("Download all-college report (Excel)", xlsx_data,
                       f"college_report_{d_from}_{d_to}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    pdf_export("college", f"college_report_{d_from}_{d_to}.pdf", "All-College Lab Report",
               [get_setting("college_name", ""), f"Period: {d_from} to {d_to}  ·  Defaulter threshold: {thr}%"],
               [("Department summary", dsum),
                ("Defaulters (below threshold)", allstu[allstu["Status"] == "Below threshold"]),
                ("Experiments", edf)])


def page_setup():
    u = st.session_state.user
    dept = work_dept()
    if not dept:
        return
    st.header(f"Setup · {dept_name(dept)}")
    t_prog, t_course, t_batch, t_staff = st.tabs(
        ["Programmes & semesters", "Courses & experiments", "Batches", "Staff"])
    progs = [r["name"] for r in q("SELECT name FROM programmes WHERE dept_id=? ORDER BY name", (dept,))]
    sems = [r["name"] for r in q("SELECT name FROM semesters WHERE dept_id=? ORDER BY LENGTH(name), name",
                                 (dept,))]
    with t_prog:
        st.caption("Programmes and semesters used for courses and batches. Any found in an uploaded "
                   "student list are added automatically.")
        p1, p2 = st.columns(2)
        with p1:
            st.subheader("Programmes")
            st.write(", ".join(progs) if progs else "None yet.")
            with st.form("addprog", clear_on_submit=True):
                pn = st.text_input("New programme")
                if st.form_submit_button("Add programme") and pn.strip():
                    x("INSERT INTO programmes(dept_id,name) VALUES(?,?) ON CONFLICT DO NOTHING",
                      (dept, pn.strip()))
                    st.rerun()
        with p2:
            st.subheader("Semesters")
            st.write(", ".join(sems) if sems else "None yet.")
            with st.form("addsem", clear_on_submit=True):
                sn = st.text_input("New semester (e.g. 1, 2 or Sem 3)")
                if st.form_submit_button("Add semester") and sn.strip():
                    x("INSERT INTO semesters(dept_id,name) VALUES(?,?) ON CONFLICT DO NOTHING",
                      (dept, sn.strip()))
                    st.rerun()
            if st.button("Add semesters 1 to 8"):
                for n in range(1, 9):
                    x("INSERT INTO semesters(dept_id,name) VALUES(?,?) ON CONFLICT DO NOTHING",
                      (dept, str(n)))
                st.rerun()
    with t_course:
        with st.form("addcourse", clear_on_submit=True):
            c1, c2 = st.columns(2)
            code, title = c1.text_input("Course code"), c2.text_input("Course title")
            cprog = c1.selectbox("Programme (optional)", [""] + progs)
            csem = c2.selectbox("Semester (optional)", [""] + sems)
            if st.form_submit_button("Add course"):
                if code.strip() and title.strip():
                    try:
                        x("INSERT INTO courses(dept_id,code,title,programme,semester) VALUES(?,?,?,?,?)",
                          (dept, code.strip(), title.strip(), cprog, csem))
                        st.rerun()
                    except psycopg2.IntegrityError:
                        st.error("That course code already exists.")
        courses = q("SELECT * FROM courses WHERE dept_id=? ORDER BY code", (dept,))
        if courses:
            st.dataframe(pd.DataFrame([{"Code": c["code"], "Title": c["title"],
                                        "Programme": c.get("programme") or "",
                                        "Semester": c.get("semester") or ""} for c in courses]),
                         hide_index=True)
            cmap = {c["id"]: f"{c['code']} · {c['title']}" for c in courses}
            cid = st.selectbox("Experiments for", list(cmap), format_func=cmap.get)
            exps = q('SELECT number AS "No", title AS "Title", co AS "CO" FROM experiments WHERE course_id=? '
                     "ORDER BY number, id", (cid,))
            if exps:
                st.dataframe(pd.DataFrame(exps), hide_index=True)
            lines = st.text_area("Add experiments (one per line: '3, Title' or just 'Title')")
            if st.button("Add experiments"):
                nxt = len(exps) + 1
                for ln in [l.strip() for l in lines.splitlines() if l.strip()]:
                    m = re.match(r"^(\d+)\s*[,.\-:]\s*(.+)$", ln)
                    num, ttl = (int(m.group(1)), m.group(2)) if m else (nxt, ln)
                    x("INSERT INTO experiments(course_id,number,title) VALUES(?,?,?)", (cid, num, ttl))
                    nxt = num + 1
                st.rerun()
            if exps:
                elist = q("SELECT id, number, title, co FROM experiments WHERE course_id=? "
                          "ORDER BY number, id", (cid,))
                em = {e["id"]: f"{e['number'] or ''} {e['title']}".strip() for e in elist}
                st.markdown("**Course outcome (CO) mapping**")
                ce = st.selectbox("Experiment", list(em), format_func=em.get, key="co_exp")
                cur = next(e["co"] for e in elist if e["id"] == ce) or ""
                co_in = st.text_input("Course outcomes (e.g. CO1, CO3)", cur, key=f"co_in_{ce}")
                if st.button("Save CO mapping"):
                    x("UPDATE experiments SET co=? WHERE id=?", (co_in.strip(), ce))
                    st.rerun()
    with t_batch:
        st.caption("Create batches and put students in them. Teachers are linked to batches in the Staff tab.")
        brows = {r["name"]: r for r in q("SELECT * FROM batches WHERE dept_id=?", (dept,))}
        counts = {r["batch"]: r["n"] for r in q(
            "SELECT batch, COUNT(*) AS n FROM students WHERE dept_id=? GROUP BY batch", (dept,))}
        names = dept_batches(dept)
        if names:
            st.dataframe(pd.DataFrame([{"Batch": n, "Programme": brows.get(n, {}).get("programme") or "",
                                        "Semester": brows.get(n, {}).get("semester") or "",
                                        "Students": counts.get(n, 0)} for n in names]), hide_index=True)
        else:
            st.info("No batches yet.")
        with st.form("addbatch", clear_on_submit=True):
            b1, b2, b3 = st.columns(3)
            bn = b1.text_input("New batch name (e.g. A1)")
            bprog = b2.selectbox("Programme", [""] + progs)
            bsem = b3.selectbox("Semester", [""] + sems)
            if st.form_submit_button("Create batch"):
                if not bn.strip():
                    st.error("Enter a batch name.")
                else:
                    try:
                        x("INSERT INTO batches(dept_id,name,programme,semester) VALUES(?,?,?,?)",
                          (dept, bn.strip(), bprog, bsem))
                        audit(u["id"], "batch_create", bn.strip())
                        st.rerun()
                    except psycopg2.IntegrityError:
                        st.error("That batch already exists.")
        if names:
            st.subheader("Assign students to a batch")
            tgt = st.selectbox("Batch", names, key="assign_batch")
            stus = q("SELECT id, roll, name, batch FROM students WHERE dept_id=? ORDER BY roll", (dept,))
            lab = {r["id"]: f"{r['roll']} · {r['name']}" + (f" (now {r['batch']})" if r["batch"] else "")
                   for r in stus}
            picked = st.multiselect("Students", list(lab), format_func=lab.get, key="assign_students")
            if st.button("Assign to batch") and picked:
                bp, bs = brows.get(tgt, {}).get("programme") or "", brows.get(tgt, {}).get("semester") or ""
                with db() as c:
                    for i in picked:
                        c.execute("UPDATE students SET batch=?, "
                                  "programme=CASE WHEN ?<>'' THEN ? ELSE programme END, "
                                  "semester=CASE WHEN ?<>'' THEN ? ELSE semester END "
                                  "WHERE id=? AND dept_id=?", (tgt, bp, bp, bs, bs, i, dept))
                audit(u["id"], "batch_assign", f"{len(picked)} students -> {tgt}")
                st.success(f"{len(picked)} student(s) assigned to {tgt}.")
    with t_staff:
        if st.session_state.get("lab_embedded"):
            _staff_portal(dept, u)
        else:
            _staff_standalone(dept, u)


def _staff_standalone(dept, u):
    staff = q("SELECT id, name, username, role, active FROM users WHERE dept_id=? AND portal_key IS NULL ORDER BY name", (dept,))
    if staff:
        st.dataframe(pd.DataFrame(staff).drop(columns="id"), hide_index=True)
    roles = ["teacher", "coordinator"] if u["role"] == "admin" else ["teacher"]
    with st.form("adduser", clear_on_submit=True):
        c1, c2 = st.columns(2)
        nm, un = c1.text_input("Full name"), c2.text_input("Username")
        pw = c1.text_input("Temporary password (min 8)", type="password")
        role = c2.selectbox("Role", roles)
        if st.form_submit_button("Add staff"):
            if not nm.strip() or not un.strip() or len(pw) < 8:
                st.error("Name, username and an 8+ character password are required.")
            else:
                try:
                    x("INSERT INTO users(dept_id,name,username,pw_hash,role) VALUES(?,?,?,?,?)",
                      (dept, nm.strip(), un.strip().lower(), hash_pw(pw), role))
                    audit(u["id"], "user_add", un)
                    st.rerun()
                except psycopg2.IntegrityError:
                    st.error("That username is taken.")
    teachers = [s for s in staff if s["role"] == "teacher"]
    if teachers:
        st.subheader("Batches for each teacher")
        st.caption("A teacher can only start sessions for the batches assigned here. "
                   "A teacher with no batch assigned can use every batch in the department.")
        tb = st.selectbox("Teacher", [t["id"] for t in teachers], key="tb_teacher",
                          format_func=lambda i: next(t["name"] for t in teachers if t["id"] == i))
        all_b = dept_batches(dept)
        pick = st.multiselect("Assigned batches", all_b, key=f"tb_{tb}",
                              default=[b for b in teacher_batches(tb) if b in all_b])
        if st.button("Save batches"):
            with db() as c:
                c.execute("DELETE FROM teacher_batches WHERE user_id=?", (tb,))
                for b in pick:
                    c.execute("INSERT INTO teacher_batches(user_id,dept_id,batch) VALUES(?,?,?)",
                              (tb, dept, b))
            audit(u["id"], "teacher_batches", f"user {tb}: {', '.join(pick) or 'none'}")
            st.success("Saved.")
    if staff:
        tid = st.selectbox("Reset password for", [s["id"] for s in staff],
                           format_func=lambda i: next(s["name"] for s in staff if s["id"] == i))
        tmp = st.text_input("New temporary password", type="password", key="tmp_pw")
        if st.button("Reset password"):
            if len(tmp) < 8:
                st.error("Minimum 8 characters.")
            else:
                x("UPDATE users SET pw_hash=?, must_change=1 WHERE id=?", (hash_pw(tmp), tid))
                clear_fails("user", tid)
                audit(u["id"], "password_reset", f"user {tid}")
                st.success("Password reset. The teacher must change it at next login.")



def _staff_portal(dept, u):
    """Staff tab when running inside the portal: accounts come from the portal's faculty login."""
    st.caption("Faculty accounts and passwords are managed in the portal (Admin Console). "
               "Here you only choose each person's lab role and, for teachers, their batches.")
    staff = q("SELECT id, name, portal_key, role, active FROM users "
              "WHERE dept_id=? AND portal_key IS NOT NULL ORDER BY name", (dept,))
    if not staff:
        st.info("No faculty accounts for this department yet.")
        return
    st.dataframe(pd.DataFrame([{"Name": s["name"], "Portal username": s["portal_key"].split(":", 1)[1],
                                "Lab role": s["role"], "Active": bool(s["active"])} for s in staff]),
                 hide_index=True)
    st.caption("Coordinator: sets up courses, batches and sees every session of the department. "
               "Teacher: sees only their own sessions, limited to the batches assigned below (none = all).")
    if u["role"] == "admin":
        who = st.selectbox("Change lab role of", [s["id"] for s in staff], key="lab_role_who",
                           format_func=lambda i: next(s["name"] for s in staff if s["id"] == i))
        cur = next(s["role"] for s in staff if s["id"] == who)
        new = st.selectbox("Lab role", ["coordinator", "teacher"], key=f"lab_role_{who}",
                           index=0 if cur == "coordinator" else 1)
        if st.button("Save role") and new != cur:
            x("UPDATE users SET role=? WHERE id=? AND portal_key IS NOT NULL", (new, who))
            audit(u["id"], "role_change", f"user {who}: {cur} -> {new}")
            st.success("Saved.")
            st.rerun()
    teachers = [s for s in staff if s["role"] == "teacher" and s["active"]]
    if teachers:
        st.subheader("Batches for each teacher")
        tb = st.selectbox("Teacher", [t["id"] for t in teachers], key="tb_teacher",
                          format_func=lambda i: next(t["name"] for t in teachers if t["id"] == i))
        all_b = dept_batches(dept)
        pick = st.multiselect("Assigned batches", all_b, key=f"tb_{tb}",
                              default=[b for b in teacher_batches(tb) if b in all_b])
        if st.button("Save batches"):
            with db() as c:
                c.execute("DELETE FROM teacher_batches WHERE user_id=?", (tb,))
                for b in pick:
                    c.execute("INSERT INTO teacher_batches(user_id,dept_id,batch) VALUES(?,?,?)",
                              (tb, dept, b))
            audit(u["id"], "teacher_batches", f"user {tb}: {', '.join(pick) or 'none'}")
            st.success("Saved.")


def page_audit():
    """Who changed what, when and why. Coordinators see their own department."""
    u = st.session_state.user
    st.header("Audit log")
    c1, c2 = st.columns(2)
    d_from = c1.date_input("From", date.today() - timedelta(days=30), key="al_from")
    d_to = c2.date_input("To", date.today(), key="al_to")
    sql = ('SELECT a.ts AS "When", COALESCE(u.name, \'System\') AS "Who", a.action AS "What", '
           'a.detail AS "Detail", a.reason AS "Why" FROM audit_log a LEFT JOIN users u ON u.id=a.user_id '
           "WHERE LEFT(a.ts,10) BETWEEN ? AND ?")
    args = [str(d_from), str(d_to)]
    if u["role"] != "admin":
        sql += (" AND (u.dept_id=? OR (a.detail LIKE ? AND split_part(split_part(a.detail, ';', 1), ' ', 2) "
                "IN (SELECT CAST(id AS TEXT) FROM sessions WHERE dept_id=?)))")
        args += [u["dept_id"], "session %", u["dept_id"]]
    rows = q(sql + " ORDER BY a.id DESC LIMIT 1000", args)
    if not rows:
        st.info("No entries in this period.")
        return
    df = pd.DataFrame(rows)
    st.dataframe(df, hide_index=True)
    st.download_button("Download CSV", df.to_csv(index=False).encode(), f"audit_{d_from}_{d_to}.csv", "text/csv")


# ------------------------------------------------- start afresh: clear attendance records
CONFIRM_WORD = "DELETE"


def _record_counts(dept_id=None):
    """(lab classes, theory classes, attendance entries, experiment records) for one department or all."""
    w, a = ("", ()) if dept_id is None else (" WHERE dept_id=?", (dept_id,))
    kinds = {r["kind"]: r["n"] for r in q("SELECT kind, COUNT(*) n FROM sessions" + w + " GROUP BY kind", a)}
    att = q("SELECT COUNT(*) n FROM attendance WHERE session_id IN (SELECT id FROM sessions" + w + ")", a)[0]["n"]
    exp = q("SELECT COUNT(*) n FROM experiment_completion" + w, a)[0]["n"]
    return kinds.get("lab", 0), kinds.get("theory", 0), att, exp


def _setup_counts(dept_id=None):
    """(students, courses, experiments, batches) for one department or all."""
    w, a = ("", ()) if dept_id is None else (" WHERE dept_id=?", (dept_id,))
    st_n = q("SELECT COUNT(*) n FROM students" + w, a)[0]["n"]
    co_n = q("SELECT COUNT(*) n FROM courses" + w, a)[0]["n"]
    ex_n = q("SELECT COUNT(*) n FROM experiments WHERE course_id IN (SELECT id FROM courses" + w + ")", a)[0]["n"]
    ba_n = q("SELECT COUNT(*) n FROM batches" + w, a)[0]["n"]
    return st_n, co_n, ex_n, ba_n


def clear_records(dept_id=None, clear_attempts=True, clear_audit=False, clear_setup=False):
    """Delete classes, attendance entries and experiment records. dept_id=None means every department.
    With clear_setup the students (and PINs), courses, experiments and batches go too. Staff, programmes,
    semesters, departments and settings are never touched."""
    if clear_setup:
        clear_attempts = True      # lock-out counters refer to student numbers that will no longer exist
    with db() as c:
        if dept_id is None:
            if clear_setup:
                c.execute("TRUNCATE experiment_completion, attendance, sessions, teacher_batches, experiments, "
                          "batches, students, courses RESTART IDENTITY")
            else:
                c.execute("TRUNCATE experiment_completion, attendance, sessions RESTART IDENTITY")
            if clear_attempts:
                c.execute("DELETE FROM attempts")
            if clear_audit:
                c.execute("DELETE FROM audit_log")
        else:
            c.execute("DELETE FROM experiment_completion WHERE dept_id=?", (dept_id,))
            c.execute("DELETE FROM attendance WHERE session_id IN (SELECT id FROM sessions WHERE dept_id=?)",
                      (dept_id,))
            c.execute("DELETE FROM sessions WHERE dept_id=?", (dept_id,))
            if clear_attempts:
                c.execute("DELETE FROM attempts WHERE kind IN ('student','code') "
                          "AND ref IN (SELECT id FROM students WHERE dept_id=?)", (dept_id,))
            if clear_setup:
                c.execute("DELETE FROM teacher_batches WHERE dept_id=?", (dept_id,))
                c.execute("DELETE FROM experiments WHERE course_id IN (SELECT id FROM courses WHERE dept_id=?)",
                          (dept_id,))
                c.execute("DELETE FROM courses WHERE dept_id=?", (dept_id,))
                c.execute("DELETE FROM batches WHERE dept_id=?", (dept_id,))
                c.execute("DELETE FROM students WHERE dept_id=?", (dept_id,))


def delete_cloud_records(dept_id=None):
    """Delete the per-class files under records/ (all departments, or one). backups/ and reports/ stay."""
    b = _b2()
    if not b:
        return 0
    prefix = "records/" if dept_id is None else f"records/{_slug(dept_name(dept_id))}/"
    keys = []
    for page in b[0].get_paginator("list_objects_v2").paginate(Bucket=b[1], Prefix=prefix):
        keys += [o["Key"] for o in page.get("Contents", [])]
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        try:
            b[0].delete_objects(Bucket=b[1], Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": True})
        except Exception:
            for k in chunk:
                b[0].delete_object(Bucket=b[1], Key=k)
    return len(keys)


def clear_records_panel():
    u = st.session_state.user
    if u["role"] != "admin":
        return
    msg = st.session_state.pop("lab_clear_msg", None)
    n = st.session_state.get("clr_nonce", 0)      # new widget keys after a deletion: nothing stays ticked
    with st.expander("Clear attendance records (start afresh)", expanded=bool(msg)):
        if msg:
            st.success(msg)
        st.warning("This permanently deletes lab and theory classes, their attendance entries and their experiment "
                   "records. Students and their PINs, courses, experiments, batches and staff are kept unless you "
                   "tick the setup option below. It cannot be undone, so save a backup first.")
        deps = q("SELECT id, name FROM departments ORDER BY name")
        opts = [None] + [d["id"] for d in deps]
        names = {d["id"]: d["name"] for d in deps}
        scope = st.selectbox("What to delete", opts, key="clr_scope",
                             format_func=lambda i: "All departments" if i is None else f"Only {names[i]}")
        lab_n, th_n, att_n, exp_n = _record_counts(scope)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Lab classes", lab_n)
        c2.metric("Theory classes", th_n)
        c3.metric("Attendance entries", att_n)
        c4.metric("Experiment records", exp_n)
        stu_n, cou_n, exp_def_n, bat_n = _setup_counts(scope)
        if not (lab_n or th_n or stu_n or cou_n or bat_n):
            st.info("There is nothing to delete here.")
            return
        if not (lab_n or th_n):
            st.info("There are no classes or attendance records left here. What remains is the setup below: "
                    "students, courses, experiments and batches.")
        d1, d2, d3, d4 = st.columns(4)
        d1.metric("Students", stu_n)
        d2.metric("Courses", cou_n)
        d3.metric("Experiments", exp_def_n)
        d4.metric("Batches", bat_n)

        st.markdown("**Step 1. Save a backup**")
        if st.button("Prepare a backup file to download", key="clr_prep"):
            st.session_state.clr_bk = make_backup_zip()
        if st.session_state.get("clr_bk"):
            st.download_button("Download backup (zip)", st.session_state.clr_bk,
                               f"lab_attendance_before_clear_{date.today()}.zip", "application/zip", key="clr_dl")
        has_b2 = bool(_b2())
        auto_b2 = st.checkbox("Also back up to Backblaze automatically before deleting (deletion stops if it fails)",
                              value=True, key="clr_b2") if has_b2 else False
        st.markdown("**Step 2. Choose the details**")
        setup_clr = st.checkbox("Also delete the setup: students (with their PINs), courses, experiments and "
                                "batches (counted above). You will have to import and add them again.",
                                value=False, key="clr_setup")
        att_clr = st.checkbox("Also clear the PIN and class-code lock-out counters", value=True, key="clr_att")
        aud_clr = False
        if scope is None:
            aud_clr = st.checkbox("Also clear the audit log (not recommended: it shows when and why records were reset)",
                                  value=False, key="clr_aud")
        cloud_clr = False
        if has_b2:
            cloud_clr = st.checkbox("Also delete the Backblaze copies of the classes (the records/ folder; "
                                    "backups and saved reports are kept)", value=True, key="clr_cloud",
                                    help="Recommended when you delete everything: class numbers start again at 1 "
                                         "and would overwrite old files.")
        st.markdown("**Step 3. Confirm**")
        saved = st.checkbox("I have saved a backup and I want to delete these records", key=f"clr_saved_{n}")
        why = st.text_input("Reason (required)", key=f"clr_why_{n}", placeholder="For example: start of new academic year")
        word = st.text_input(f"Type {CONFIRM_WORD} to confirm", key=f"clr_word_{n}")
        if st.button("Delete the records permanently", type="primary", key="clr_go"):
            if not (lab_n or th_n) and not setup_clr:
                st.error("There are no classes to delete. Tick 'Also delete the setup' to remove the students, "
                         "courses, experiments and batches.")
            elif not saved:
                st.error("Please save a backup and tick the box first.")
            elif not why.strip():
                st.error("A reason is required.")
            elif word.strip() != CONFIRM_WORD:
                st.error(f"Type {CONFIRM_WORD} (capital letters) to confirm.")
            else:
                if auto_b2:
                    try:
                        backup_to_b2(force=True)
                    except Exception as e:
                        st.error(f"The automatic backup failed, so nothing was deleted: {b2_explain(e)}")
                        return
                clear_records(scope, att_clr, aud_clr, setup_clr)
                gone, cloud_err = 0, ""
                if cloud_clr:
                    try:
                        gone = delete_cloud_records(scope)
                    except Exception as e:
                        cloud_err = b2_explain(e)
                where = "all departments" if scope is None else names[scope]
                audit(u["id"], "records_cleared",
                      f"scope: {where}; {lab_n} lab and {th_n} theory classes, {att_n} attendance entries, "
                      f"{exp_n} experiment records removed"
                      + (f"; setup deleted: {stu_n} students, {cou_n} courses, {exp_def_n} experiments, "
                         f"{bat_n} batches" if setup_clr else "") + f"; cloud files deleted: {gone}", why)
                for k in ("open_session", "clr_bk"):
                    st.session_state.pop(k, None)
                st.session_state.clr_nonce = n + 1
                st.session_state.lab_clear_msg = (
                    f"Done ({where}): {lab_n} lab and {th_n} theory classes, {att_n} attendance entries and "
                    f"{exp_n} experiment records were deleted"
                    + (f"; also {stu_n} students, {cou_n} courses, {exp_def_n} experiments and {bat_n} batches"
                       if setup_clr else "")
                    + (f", and {gone} Backblaze files." if cloud_clr and not cloud_err else ".")
                    + (f" The Backblaze files could not be deleted: {cloud_err}" if cloud_err else ""))
                st.rerun()


def page_admin():
    st.header("Administration")
    st.subheader("Departments")
    deps = q("SELECT name FROM departments ORDER BY name")
    if deps:
        st.write(", ".join(d["name"] for d in deps))
    with st.form("adddept", clear_on_submit=True):
        nm = st.text_input("New department name")
        if st.form_submit_button("Add department") and nm.strip():
            try:
                x("INSERT INTO departments(name) VALUES(?)", (nm.strip(),))
                st.rerun()
            except psycopg2.IntegrityError:
                st.error("Department already exists.")
    st.caption("After adding a department, pick it in the sidebar and use Setup to add its "
               "coordinator, courses and staff.")
    st.subheader("App address (used inside QR codes)")
    url = st.text_input("e.g. http://192.168.1.20:8501", get_setting("base_url", default_url()))
    if st.button("Save address"):
        set_setting("base_url", url.strip())
        st.success("Saved.")
    st.subheader("Institution name (printed on PDF and NAAC reports)")
    cn = st.text_input("College name", get_setting("college_name", ""))
    if st.button("Save college name"):
        set_setting("college_name", cn.strip())
        st.success("Saved.")
    st.subheader("Storage & backups")
    st.write("Live working tables (needed for QR scans and reports): **Supabase PostgreSQL** ✅")
    cfg = b2_config()
    b = _b2()
    if not b:
        st.warning("Cloud storage for attendance data is not configured. Add a [b2_attendance] section "
                   "(endpoint, key_id, app_key, bucket) to the Streamlit secrets.")
    else:
        st.write(f"Attendance records, backups and saved reports: **Backblaze bucket '{b[1]}'** ✅  "
                 f"(secrets section [{cfg['section']}], {cfg['endpoint'].split('//')[-1]})")
        here = f"{b[1]}@{cfg['endpoint']}"
        closed_n = q("SELECT COUNT(*) n FROM sessions WHERE status='closed'")[0]["n"]
        pending = q("SELECT COUNT(*) n FROM sessions WHERE status='closed' AND archived_ts IS NULL")[0]["n"]
        if get_setting("b2_location", "") != here:
            st.warning(f"This is a new storage location. Earlier records ({closed_n} closed sessions) are not "
                       "in this bucket yet. Press **Save ALL closed sessions here** once to move them.")
        else:
            st.caption(f"Closed sessions: {closed_n} · not yet saved: {pending}")
        c1, c2, c3 = st.columns(3)
        if c1.button("Test the connection"):
            ok, msg = b2_selftest()
            (st.success if ok else st.error)(msg)
        if c2.button("Back up now"):
            try:
                st.success(f"Saved: {backup_to_b2(force=True)[1]}")
            except Exception as e:
                st.error(f"Backup failed: {b2_explain(e)}")
        if c3.button("Save pending sessions"):
            ids = [r["id"] for r in q("SELECT id FROM sessions WHERE status='closed' AND archived_ts IS NULL")]
            done = sum(archive_session(i)[0] for i in ids)
            st.success(f"{done} of {len(ids)} saved.")
        if st.button("Save ALL closed sessions here (use after changing the storage bucket)"):
            bar = st.progress(0.0)
            saved, total, errs = archive_all_closed(bar.progress)
            if total == saved:
                set_setting("b2_location", here)
                st.success(f"All {total} closed sessions are saved in '{b[1]}'.")
            else:
                st.error(f"{saved} of {total} saved. " + " | ".join(errs))
        if closed_n == 0 and get_setting("b2_location", "") != here:
            set_setting("b2_location", here)   # nothing to move: this bucket is simply the starting point
        if st.button("Show storage used"):
            try:
                total, per = b2_usage()
                used_gb = total / 1024 ** 3
                st.progress(min(1.0, used_gb / STORAGE_LIMIT_GB))
                st.write(f"**{total / 1024 ** 2:.1f} MB** used of {STORAGE_LIMIT_GB} GB")
                if per:
                    st.dataframe(pd.DataFrame([{"Folder": k + "/", "Files": v[0],
                                                "Size (MB)": round(v[1] / 1024 ** 2, 2)}
                                               for k, v in sorted(per.items())]), hide_index=True)
            except Exception as e:
                st.error(b2_explain(e))
        try:
            recent = b[0].list_objects_v2(Bucket=b[1], Prefix="backups/").get("Contents", [])
            if recent:
                st.caption("Latest backups: " + ", ".join(o["Key"].split("/")[-1] for o in recent[-5:]))
        except Exception:
            pass
        st.caption(f"Folders: records/ (one file per closed session) · backups/ (daily, newest {BACKUP_KEEP} kept) "
                   "· reports/ (copies you save from the Reports pages)")
    if st.button("Prepare a backup file to download"):
        st.session_state.bk = make_backup_zip()
    if st.session_state.get("bk"):
        st.download_button("Download backup (zip)", st.session_state.bk,
                           f"lab_attendance_{date.today()}.zip", "application/zip")
    with st.expander("Restore from a backup (empty database only)"):
        up = st.file_uploader("Backup zip", type=["zip"])
        if up and st.button("Restore"):
            try:
                restore_zip(up.getvalue())
                _reset_lab_session()
                st.success("Restored. Please refresh the page and log in with an account from the backup.")
            except Exception as e:
                st.error(str(e))
    clear_records_panel()


# ------------------------------------------------- use inside the departmental portal
# Role given the first time a portal faculty member opens the lab page. The portal has no
# "coordinator" idea, and every teacher of a department can already manage that department
# there, so the default is "coordinator" (can set up courses/batches). Change to "teacher" to
# start everyone restricted; an administrator can change anyone's role later in Setup -> Staff.
PORTAL_TEACHER_ROLE = "coordinator"
_NO_LOGIN_HASH = None


def _unusable_hash():
    """A bcrypt hash of a random secret nobody knows: portal-linked users never log in here."""
    global _NO_LOGIN_HASH
    if _NO_LOGIN_HASH is None:
        _NO_LOGIN_HASH = hash_pw(secrets.token_urlsafe(32), rounds=4)
    return _NO_LOGIN_HASH


def _reset_lab_session():
    for k in [k for k in st.session_state
              if k.startswith("lab_") or k in ("user", "bk", "open_session", "work_dept")]:
        del st.session_state[k]


def _portal_sync(portal):
    """Make sure the department and the faculty accounts exist here; return the current lab user.

    portal = {"username", "role" ("admin"|"teacher"), "dept" (name), "dept_key" (portal slug),
              "full_name", "roster": [(username, full_name), ...]}
    The role and batches of an existing account are never overwritten (only its name and
    active flag follow the portal).
    """
    dname = portal["dept"].strip()
    x("INSERT INTO departments(name) VALUES(?) ON CONFLICT (name) DO NOTHING", (dname,))
    dept_id = q("SELECT id FROM departments WHERE name=?", (dname,))[0]["id"]
    dkey = portal["dept_key"]
    wanted = {f"{dkey}:{un}": (fn or un) for un, fn in portal.get("roster", [])}
    if portal["role"] == "teacher":
        wanted.setdefault(f"{dkey}:{portal['username']}", portal.get("full_name") or portal["username"])
    have = {r["portal_key"]: r for r in
            q("SELECT id, portal_key, name, active FROM users WHERE dept_id=? AND portal_key IS NOT NULL",
              (dept_id,))}
    for key, nm in wanted.items():
        row = have.get(key)
        if row is None:
            x("INSERT INTO users(dept_id,name,username,pw_hash,role,must_change,portal_key) "
              "VALUES(?,?,?,?,?,0,?) ON CONFLICT DO NOTHING",
              (dept_id, nm, "portal." + key.replace(":", "."), _unusable_hash(), PORTAL_TEACHER_ROLE, key))
        elif row["name"] != nm or not row["active"]:
            x("UPDATE users SET name=?, active=1 WHERE id=?", (nm, row["id"]))
    for key, row in have.items():          # faculty removed in the portal lose lab access
        if key not in wanted and row["active"]:
            x("UPDATE users SET active=0 WHERE id=?", (row["id"],))
    if portal["role"] == "admin":
        key = "*:admin"
        nm = portal.get("full_name") or "Administrator"
        x("INSERT INTO users(dept_id,name,username,pw_hash,role,must_change,portal_key) "
          "VALUES(NULL,?,?,?,'admin',0,?) ON CONFLICT DO NOTHING", (nm, "portal.admin", _unusable_hash(), key))
        x("UPDATE users SET role='admin', active=1, name=? WHERE portal_key=?", (nm, key))
    else:
        key = f"{dkey}:{portal['username']}"
    u = q("SELECT * FROM users WHERE portal_key=?", (key,))[0]
    if u["role"] not in ("admin", "coordinator", "teacher") or (
            portal["role"] != "admin" and u["role"] == "admin"):
        u["role"] = "teacher"              # a portal teacher can never be a lab admin
    return u, dept_id


def _lab_pages(u):
    pages = {"Lab class": page_lab_class, "Theory class": page_theory_class,
             "Students": page_students, "Reports": page_reports}
    if u["role"] in ("admin", "coordinator"):
        pages["Setup"] = page_setup
        pages["Audit log"] = page_audit
    if u["role"] == "admin":
        pages["College report"] = page_college
        pages["Administration"] = page_admin
    return pages


def render_embedded(portal):
    """Teacher/admin pages, for the portal to call after its own login and department choice."""
    init_db()
    auto_close_expired()
    try:
        _daily_backup_check(str(date.today()))
    except Exception:
        pass
    u, dept_id = _portal_sync(portal)
    if not u["active"]:
        st.error("Your lab access has been switched off. Please contact the administrator.")
        return
    st.session_state.user = u
    st.session_state.lab_embedded = True
    st.session_state.lab_dept_id = dept_id
    pages = _lab_pages(u)
    if "lab_goto" in st.session_state:
        st.session_state.lab_nav = st.session_state.pop("lab_goto")
    if st.session_state.get("lab_nav") not in pages:
        st.session_state.lab_nav = next(iter(pages))
    st.radio("Lab menu", list(pages), key="lab_nav", horizontal=True)
    pages[st.session_state.lab_nav]()


def render_student():
    """Student QR page, for the portal to call when the address carries ?s=...&t=..."""
    init_db()
    auto_close_expired()
    p = st.query_params
    try:
        if "lc" in p:
            student_code_page(int(p.get("lc", "")))
        else:
            student_page(int(p.get("s", "")), p.get("t", ""))
    except ValueError:
        st.error("Invalid link.")


# -------------------------------------------------------------------- main
def main():
    init_db()
    auto_close_expired()
    if "s" not in st.query_params and "lc" not in st.query_params:
        _daily_backup_check(str(date.today()))
    p = st.query_params
    if "s" in p or "lc" in p:
        render_student()
        return
    if "user" not in st.session_state:
        login_page()
        return
    u = st.session_state.user
    if u["must_change"]:
        st.title("Welcome")
        change_pw_form(forced=True)
        return
    pages = {"Lab class": page_lab_class, "Theory class": page_theory_class,
             "Students": page_students, "Reports": page_reports}
    if u["role"] in ("admin", "coordinator"):
        pages["Setup"] = page_setup
        pages["Audit log"] = page_audit
    if u["role"] == "admin":
        pages["College report"] = page_college
        pages["Administration"] = page_admin
    pages["Account"] = lambda: (st.header("Account"), change_pw_form())
    if "lab_goto" in st.session_state:
        st.session_state.lab_nav = st.session_state.pop("lab_goto")
    with st.sidebar:
        st.markdown(f"**{u['name']}**  \n{u['role'].title()}"
                    + (f" · {dept_name(u['dept_id'])}" if u["dept_id"] else ""))
        st.radio("Menu", list(pages), key="lab_nav")
        if st.button("Log out"):
            st.session_state.clear()
            st.rerun()
    pages[st.session_state.lab_nav]()


if __name__ == "__main__":
    main()
