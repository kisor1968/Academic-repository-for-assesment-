"""Faculty Profile & Records: publications, seminars/workshops attended, projects, patents, awards,
research guidance, lectures, online courses and committee/extension work, with verification, NAAC-friendly
exports and a printable CV.

A stand-alone module that the departmental portal (question.py) can call. It has its own tables
(all start with fp_) in a PostgreSQL database such as Supabase, and needs only:  streamlit, pandas, psycopg2-binary,
openpyxl, reportlab  (boto3 only if certificates should go to Backblaze B2).

How the portal uses it (see the bottom of this file for the details):

    import faculty_profile as fp
    fp.render_embedded(portal)    # a signed-in teacher / head / administrator
    fp.render_directory(portal)   # the public "Our faculty" page for students (if the department publishes it)
    fp.faculty_counts(dept_key, ay=None)   # verified totals, e.g. for the NAAC Evidence page

Secrets (all optional except the database):
    [faculty_database]  url = "postgresql://..."      (or host/port/dbname/user/password; falls back to [database])
    [b2_faculty]        endpoint, key_id, app_key, bucket   (certificates go to Backblaze; otherwise to the database)

Needs a recent Streamlit (1.40 or newer; optional empty dates in date pickers are used).
Run stand-alone for a trial:  FACULTY_DEMO=1 streamlit run faculty_profile.py
"""
import html as _html
import io
import os
import re
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import psycopg2
import psycopg2.extras
import streamlit as st
from psycopg2.extras import Json, RealDictCursor
from psycopg2.pool import PoolError, ThreadedConnectionPool

IST = timezone(timedelta(hours=5, minutes=30))
MAX_FILE_MB = 5          # per attachment
MAX_FILES = 6            # attachments per record
DB_FILE_MB = 3           # larger files need Backblaze (or the portal's own file storage)
PHOTO_KB = 600
ALLOWED_EXT = ("pdf", "png", "jpg", "jpeg", "doc", "docx", "xls", "xlsx", "txt")
DEFAULT_COLLEGE = "Prabhu Jagatbandhu College"

STATUS = ["draft", "submitted", "verified", "returned"]
STATUS_LABEL = {"draft": "Draft", "submitted": "Submitted", "verified": "Verified", "returned": "Returned"}


def now():
    return datetime.now(IST).replace(microsecond=0, tzinfo=None)


def iso(dt):
    return dt.isoformat(timespec="seconds")


# ------------------------------------------------------------------ database
def secret(section, default=None):
    try:
        return st.secrets[section]
    except Exception:
        return default


def _db_url():
    url = os.environ.get("FACULTY_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if url:
        return url
    cfg = secret("faculty_database") or secret("database")
    if not cfg:
        return None
    if "host" in cfg:
        from psycopg2.extensions import make_dsn
        return make_dsn(host=cfg["host"], port=str(cfg.get("port", 5432)), dbname=cfg.get("dbname", "postgres"),
                        user=cfg["user"], password=str(cfg["password"]), sslmode=cfg.get("sslmode", "require"))
    return cfg["url"]


@st.cache_resource
def _pool(url):
    return ThreadedConnectionPool(1, 10, url, connect_timeout=15, cursor_factory=RealDictCursor)


class _Conn:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, args=()):
        cur = self.raw.cursor()
        cur.execute(sql.replace("?", "%s"), tuple(args))
        return cur


def _getconn(pool):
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
        st.error("The faculty database is not configured. Add [faculty_database] url (or [database] url) "
                 "to the Streamlit secrets.")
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
    except psycopg2.OperationalError:
        return fn()


def q(sql, args=()):
    def go():
        with db() as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]
    return _retry(go)


def x(sql, args=(), want_id=False):
    def go():
        with db() as c:
            cur = c.execute(sql + (" RETURNING id" if want_id else ""), args)
            if want_id:
                row = cur.fetchone()
                return row["id"] if row else None
    return _retry(go)


SCHEMA = """
CREATE TABLE IF NOT EXISTS fp_profile (
  id SERIAL PRIMARY KEY, dept_key TEXT NOT NULL, username TEXT NOT NULL, full_name TEXT NOT NULL DEFAULT '',
  data JSONB NOT NULL DEFAULT '{}', updated_ts TEXT NOT NULL DEFAULT '', UNIQUE(dept_key, username));
CREATE TABLE IF NOT EXISTS fp_record (
  id SERIAL PRIMARY KEY, dept_key TEXT NOT NULL, username TEXT NOT NULL, full_name TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL, data JSONB NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'draft',
  remark TEXT NOT NULL DEFAULT '', ay TEXT NOT NULL DEFAULT '', dup_key TEXT NOT NULL DEFAULT '',
  created_ts TEXT NOT NULL, updated_ts TEXT NOT NULL, verified_by TEXT NOT NULL DEFAULT '',
  verified_ts TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS fp_record_owner ON fp_record(dept_key, username);
CREATE INDEX IF NOT EXISTS fp_record_cat ON fp_record(dept_key, category, ay);
CREATE TABLE IF NOT EXISTS fp_file (
  id SERIAL PRIMARY KEY, dept_key TEXT NOT NULL, username TEXT NOT NULL, owner_kind TEXT NOT NULL DEFAULT 'record',
  record_id INTEGER REFERENCES fp_record(id) ON DELETE CASCADE, name TEXT NOT NULL, mime TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0, store TEXT NOT NULL DEFAULT 'db', ext_key TEXT NOT NULL DEFAULT '',
  data BYTEA, ts TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS fp_file_rec ON fp_file(record_id);
CREATE INDEX IF NOT EXISTS fp_file_owner ON fp_file(dept_key, username, owner_kind);
CREATE TABLE IF NOT EXISTS fp_setting (
  dept_key TEXT NOT NULL, key TEXT NOT NULL, value JSONB NOT NULL DEFAULT 'null', PRIMARY KEY(dept_key, key));
CREATE TABLE IF NOT EXISTS fp_audit (
  id SERIAL PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL DEFAULT '',
  dept_key TEXT NOT NULL DEFAULT '', action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
"""


@st.cache_resource
def _ensure_schema(url):
    with db() as c:
        c.execute(SCHEMA)
    return True


def init_db():
    _ensure_schema(_db_url())


def audit(actor, role, dept_key, action, detail=""):
    x("INSERT INTO fp_audit(ts,actor,role,dept_key,action,detail) VALUES(?,?,?,?,?,?)",
      (iso(now()), actor, role, dept_key, action, detail))


def get_setting(dept_key, key, default=None):
    r = q("SELECT value FROM fp_setting WHERE dept_key=? AND key=?", (dept_key, key))
    return default if not r or r[0]["value"] is None else r[0]["value"]


def set_setting(dept_key, key, value):
    x("INSERT INTO fp_setting(dept_key,key,value) VALUES(?,?,?) "
      "ON CONFLICT (dept_key,key) DO UPDATE SET value=EXCLUDED.value", (dept_key, key, Json(value)))


# ------------------------------------------------------------------ record types
# field = (key, label, type, options, required)   type: text long date int float select multi url
LEVELS = ["International", "National", "State", "University", "College / local"]
CATS = {
    "publication": dict(
        label="Publications", one="Publication", when="pub_date", title="title", dupf=["title"], fields=[
            ("type", "Type", "select", ["Journal article", "Conference paper", "Book", "Book chapter", "Edited book",
                                        "Review article", "Other"], True),
            ("title", "Title", "text", None, True),
            ("authors", "Authors (in order, separated by ;)", "text", None, True),
            ("my_position", "Your position among the authors", "select",
             ["First author", "Corresponding author", "Co-author", "Sole author"], False),
            ("venue", "Journal / book / conference / publisher", "text", None, True),
            ("pub_date", "Date of publication", "date", None, True),
            ("volume", "Volume, issue and pages", "text", None, False),
            ("issn_isbn", "ISSN / ISBN", "text", None, False),
            ("doi", "DOI", "text", None, False),
            ("url", "Link (URL)", "url", None, False),
            ("indexing", "Indexing", "multi", ["Scopus", "Web of Science", "UGC-CARE", "PubMed", "Peer-reviewed",
                                               "Other"], False),
            ("college_affil", "College named in the affiliation", "select", ["Yes", "No"], False),
            ("remarks", "Remarks", "long", None, False)]),
    "seminar": dict(
        label="Seminars, conferences & workshops", one="Seminar / workshop", when="from_date", title="title",
        dupf=["title"], fields=[
            ("kind", "Kind", "select", ["Seminar", "Symposium", "Conference", "Workshop",
                                        "Faculty development programme", "Refresher / orientation course", "Training",
                                        "Webinar", "Other"], True),
            ("title", "Title of the programme", "text", None, True),
            ("organiser", "Organised by", "text", None, True),
            ("venue", "Venue", "text", None, False),
            ("mode", "Mode", "select", ["Offline", "Online", "Hybrid"], False),
            ("level", "Level", "select", LEVELS, True),
            ("from_date", "From", "date", None, True),
            ("to_date", "To", "date", None, False),
            ("role", "Your role", "select", ["Participant", "Paper presenter", "Poster presenter",
                                             "Resource person / invited speaker", "Chairperson",
                                             "Organiser / convener", "Other"], True),
            ("paper_title", "Title of the paper / talk (if you presented)", "text", None, False),
            ("remarks", "Remarks", "long", None, False)]),
    "project": dict(
        label="Projects & grants", one="Project / grant", when="start_date", title="title", dupf=["title"], fields=[
            ("title", "Title", "text", None, True),
            ("type", "Type", "select", ["Major research project", "Minor research project", "Consultancy",
                                        "Collaborative project", "Other"], True),
            ("agency", "Funding agency / organisation", "text", None, True),
            ("role", "Your role", "select", ["Principal investigator", "Co-investigator", "Consultant", "Other"], True),
            ("amount", "Amount sanctioned (Rs.)", "float", None, False),
            ("start_date", "Start date", "date", None, True),
            ("end_date", "End date", "date", None, False),
            ("state", "Status", "select", ["Ongoing", "Completed"], False),
            ("remarks", "Remarks", "long", None, False)]),
    "patent": dict(
        label="Patents", one="Patent", when="filing_date", title="title", dupf=["title"], fields=[
            ("title", "Title", "text", None, True),
            ("inventors", "Inventors (separated by ;)", "text", None, True),
            ("app_no", "Application / patent number", "text", None, False),
            ("state", "Status", "select", ["Filed", "Published", "Granted"], True),
            ("country", "Country / office", "text", None, False),
            ("filing_date", "Filing date", "date", None, True),
            ("remarks", "Remarks", "long", None, False)]),
    "award": dict(
        label="Awards & honours", one="Award", when="award_date", title="title", dupf=["title"], fields=[
            ("title", "Name of the award / honour", "text", None, True),
            ("body", "Awarded by", "text", None, True),
            ("level", "Level", "select", LEVELS, False),
            ("award_date", "Date", "date", None, True),
            ("remarks", "Remarks", "long", None, False)]),
    "guidance": dict(
        label="Research guidance", one="Research guidance", when="reg_date", title="topic",
        dupf=["student", "topic"], fields=[
            ("student", "Name of the scholar / student", "text", None, True),
            ("degree", "Degree", "select", ["PhD", "MPhil", "PG dissertation / project", "Other"], True),
            ("topic", "Topic", "text", None, True),
            ("role", "Your role", "select", ["Supervisor", "Co-supervisor"], True),
            ("university", "University / institution", "text", None, False),
            ("reg_date", "Date of registration", "date", None, True),
            ("state", "Status", "select", ["Ongoing", "Thesis submitted", "Awarded"], False),
            ("remarks", "Remarks", "long", None, False)]),
    "lecture": dict(
        label="Invited lectures", one="Invited lecture", when="lec_date", title="title", dupf=["title", "event"],
        fields=[
            ("kind", "Kind", "select", ["Invited lecture", "Keynote address", "Session chair",
                                        "Expert / panel member"], True),
            ("title", "Title of the lecture", "text", None, True),
            ("event", "Event", "text", None, True),
            ("organiser", "Organised by", "text", None, False),
            ("level", "Level", "select", LEVELS, False),
            ("lec_date", "Date", "date", None, True),
            ("remarks", "Remarks", "long", None, False)]),
    "course": dict(
        label="Online courses", one="Online course", when="from_date", title="title", dupf=["title"], fields=[
            ("title", "Course title", "text", None, True),
            ("platform", "Platform", "select", ["SWAYAM", "NPTEL", "Coursera", "edX", "Other"], True),
            ("from_date", "From", "date", None, True),
            ("to_date", "To", "date", None, False),
            ("hours", "Duration (hours)", "int", None, False),
            ("grade", "Grade / score", "text", None, False),
            ("cert_no", "Certificate number", "text", None, False),
            ("remarks", "Remarks", "long", None, False)]),
    "service": dict(
        label="Committees, memberships & extension", one="Committee / membership / extension", when="from_date",
        title="title", dupf=["title"], fields=[
            ("kind", "Kind", "select", ["Committee / board", "Professional membership", "Editorial / reviewer role",
                                        "Extension activity (NSS / NCC / other)", "Administrative responsibility"], True),
            ("title", "Name of the committee / body / activity", "text", None, True),
            ("role", "Your role", "text", None, False),
            ("from_date", "From", "date", None, True),
            ("to_date", "To", "date", None, False),
            ("remarks", "Details", "long", None, False)]),
}
CAT_ORDER = list(CATS)
PROFILE_DESIGNATIONS = ["Principal", "Professor", "Associate Professor", "Assistant Professor",
                        "State Aided College Teacher (SACT)", "Teacher-in-Charge", "Guest Lecturer",
                        "Part-time Teacher", "Other"]
EMPLOYMENT = ["Permanent", "State Aided College Teacher", "Guest / part-time", "Contractual"]

BN = {
    "Faculty Profile": "শিক্ষক প্রোফাইল", "Our faculty": "আমাদের শিক্ষকবৃন্দ",
    "My profile": "আমার প্রোফাইল", "My records": "আমার তথ্যসমূহ", "Add a record": "নতুন তথ্য যোগ করুন",
    "Import": "আমদানি", "My CV": "আমার সিভি", "To verify": "যাচাইয়ের জন্য",
    "Department records": "বিভাগীয় তথ্য", "Settings": "সেটিংস", "Audit log": "অডিট লগ",
    "Draft": "খসড়া", "Submitted": "জমা দেওয়া হয়েছে", "Verified": "যাচাইকৃত", "Returned": "ফেরত",
    "Publications": "প্রকাশনা", "Seminars, conferences & workshops": "সেমিনার, সম্মেলন ও কর্মশালা",
    "Projects & grants": "প্রকল্প ও অনুদান", "Patents": "পেটেন্ট", "Awards & honours": "পুরস্কার ও সম্মাননা",
    "Research guidance": "গবেষণা তত্ত্বাবধান", "Invited lectures": "আমন্ত্রিত বক্তৃতা",
    "Online courses": "অনলাইন কোর্স", "Committees, memberships & extension": "কমিটি, সদস্যপদ ও সম্প্রসারণ কার্যক্রম",
    "Save": "সংরক্ষণ করুন", "Delete": "মুছুন", "All": "সব", "Download": "ডাউনলোড",
}


def _portal():
    return st.session_state.get("fp_portal") or {}


def T(s):
    """Translate a label: the portal's own tr() if it gave one, else the small built-in Bengali list."""
    p = _portal()
    tr = p.get("tr")
    if callable(tr):
        try:
            return tr(s)
        except Exception:
            return s
    lang = str(p.get("lang") or "").lower()
    if lang.startswith(("bn", "ben", "বাং")):
        return BN.get(s, s)
    return s


def cat_label(c):
    return T(CATS[c]["label"])


def status_label(s):
    return T(STATUS_LABEL.get(s, s))


# ------------------------------------------------------------------ small helpers
def ay_of(d):
    """Academic year July-June: 2026-03-01 -> '2025-26'."""
    if not d:
        return ""
    y = d.year if d.month >= 7 else d.year - 1
    return f"{y}-{str(y + 1)[-2:]}"


def to_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def norm_doi(s):
    s = (s or "").strip().lower()
    return re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", s).strip()


def dup_key(cat, d):
    if cat == "publication" and d.get("doi"):
        return "doi:" + norm_doi(d["doi"])
    base = " ".join(_norm(d.get(k)) for k in CATS[cat]["dupf"])
    return f"{base}|{d.get(CATS[cat]['when'], '')}"


def clean_data(cat, raw):
    """Turn form values into a JSON-safe dict (dates as ISO text, lists as lists, blanks removed)."""
    out = {}
    for key, _label, typ, _opts, _req in CATS[cat]["fields"]:
        v = raw.get(key)
        if typ == "date":
            dv = to_date(v)
            if dv:
                out[key] = dv.isoformat()
        elif typ == "multi":
            vals = [str(i).strip() for i in (v or []) if str(i).strip()]
            if vals:
                out[key] = vals
        elif typ in ("int", "float"):
            if v not in (None, ""):
                try:
                    out[key] = int(float(v)) if typ == "int" else float(v)
                except (TypeError, ValueError):
                    out[key] = v
        else:
            s = str(v or "").strip()
            if s:
                out[key] = norm_doi(s) if key == "doi" else s
    return out


def validate(cat, d):
    """List of problems (empty list = fine)."""
    errs = []
    for key, label, typ, _opts, req in CATS[cat]["fields"]:
        if req and d.get(key) in (None, "", []):
            errs.append(f"'{label}' is required.")
        if typ == "url" and d.get(key) and not str(d[key]).lower().startswith(("http://", "https://")):
            errs.append(f"'{label}' must start with http:// or https://")
        if typ in ("int", "float") and d.get(key) not in (None, "") and not isinstance(d[key], (int, float)):
            errs.append(f"'{label}' must be a number.")
    a = d.get("from_date") or d.get("start_date")
    b = d.get("to_date") or d.get("end_date")
    if a and b and b < a:
        errs.append("The end date is before the start date.")
    return errs


def fmt_date(v):
    d = to_date(v)
    return d.strftime("%d %b %Y") if d else ""


def _span(d, a, b):
    x1, x2 = fmt_date(d.get(a)), fmt_date(d.get(b))
    return f"{x1} to {x2}" if x1 and x2 and x1 != x2 else (x1 or x2)


def fmt(cat, d):
    """One readable line for a record (used in lists, the CV and the directory)."""
    g = lambda k: str(d.get(k) or "").strip()
    j = lambda parts: ". ".join(p for p in parts if p)
    if cat == "publication":
        yr = fmt_date(d.get("pub_date"))[-4:]
        ids = " ".join(p for p in (f"ISSN/ISBN {g('issn_isbn')}" if g("issn_isbn") else "",
                                   f"DOI: {g('doi')}" if g("doi") else "") if p)
        idx = ", ".join(d.get("indexing") or [])
        return j([g("authors"), f"{g('title')}", f"{g('venue')}" + (f", {g('volume')}" if g("volume") else "")
                  + (f", {yr}" if yr else ""), ids, f"Indexed: {idx}" if idx else ""])
    if cat == "seminar":
        role = g("role")
        talk = f"Presented: {g('paper_title')}" if g("paper_title") else ""
        return j([f"{g('title')} ({g('kind')}, {g('level')})", f"{g('organiser')}" + (f", {g('venue')}" if g("venue") else ""),
                  _span(d, "from_date", "to_date"), f"Role: {role}", talk])
    if cat == "project":
        amt = f"Rs. {d['amount']:,.0f}" if isinstance(d.get("amount"), (int, float)) else ""
        return j([g("title"), f"{g('type')} funded by {g('agency')}", f"Role: {g('role')}", amt,
                  _span(d, "start_date", "end_date"), g("state")])
    if cat == "patent":
        return j([g("title"), f"Inventors: {g('inventors')}", f"{g('state')}" + (f", {g('app_no')}" if g("app_no") else ""),
                  g("country"), fmt_date(d.get("filing_date"))])
    if cat == "award":
        return j([g("title"), g("body"), g("level"), fmt_date(d.get("award_date"))])
    if cat == "guidance":
        return j([f"{g('student')}: {g('topic')}", f"{g('degree')} ({g('role')})", g("university"),
                  fmt_date(d.get("reg_date")), g("state")])
    if cat == "lecture":
        return j([f"{g('title')} ({g('kind')})", g("event"), g("organiser"), g("level"), fmt_date(d.get("lec_date"))])
    if cat == "course":
        return j([g("title"), g("platform"), _span(d, "from_date", "to_date"),
                  f"{d['hours']} hours" if d.get("hours") else "", g("grade")])
    if cat == "service":
        return j([f"{g('title')} ({g('kind')})", g("role"), _span(d, "from_date", "to_date")])
    return ""


def record_title(cat, d):
    return str(d.get(CATS[cat]["title"]) or "(untitled)")


def record_date(cat, d):
    return to_date(d.get(CATS[cat]["when"]))


# ------------------------------------------------------------------ people and permissions
def _ctx(portal):
    dk = portal["dept_key"]
    heads = get_setting(dk, "heads", []) or []
    role = "admin" if portal.get("role") == "admin" else "teacher"
    return {"dept_key": dk, "dept": portal.get("dept") or dk, "username": portal["username"], "role": role,
            "is_admin": role == "admin", "is_head": portal["username"] in heads or bool(portal.get("is_head")),
            "name": portal.get("full_name") or portal["username"],
            "college": get_setting(dk, "college", None) or portal.get("college") or DEFAULT_COLLEGE,
            "roster": {u: (n or u) for u, n in (portal.get("roster") or [])}}


def can_verify(ctx):
    return ctx["is_admin"] or ctx["is_head"]


def person_name(ctx, username, fallback=""):
    return ctx["roster"].get(username) or fallback or username


# ------------------------------------------------------------------ attachments
def _b2():
    cfg = secret("b2_faculty")
    if not cfg:
        return None
    import boto3
    from botocore.config import Config
    opts = dict(signature_version="s3v4", s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=10, read_timeout=60)
    try:
        conf = Config(request_checksum_calculation="when_required", response_checksum_validation="when_required", **opts)
    except TypeError:
        conf = Config(**opts)
    client = boto3.client("s3", endpoint_url=cfg["endpoint"], aws_access_key_id=cfg["key_id"],
                          aws_secret_access_key=cfg["app_key"], region_name=cfg.get("region") or None, config=conf)
    return client, cfg["bucket"]


def _safe(name):
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name or "file")
    return name[-80:] or "file"


def put_file(ctx, rid, name, data, mime, owner_kind="record"):
    """Store one attachment. Returns the new file id. Raises ValueError with a readable message."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED_EXT:
        raise ValueError(f"'{name}': this file type is not allowed ({', '.join(ALLOWED_EXT)}).")
    size = len(data)
    limit = PHOTO_KB * 1024 if owner_kind == "photo" else MAX_FILE_MB * 1024 * 1024
    if size > limit:
        raise ValueError(f"'{name}' is larger than {PHOTO_KB} KB." if owner_kind == "photo"
                         else f"'{name}' is larger than {MAX_FILE_MB} MB.")
    p = _portal()
    key = f"faculty/{ctx['dept_key']}/{ctx['username']}/{owner_kind}/{rid or 0}/{int(time.time())}_{_safe(name)}"
    store, blob = "db", data
    if owner_kind != "photo":
        if callable(p.get("file_put")):
            p["file_put"](key, data, mime)
            store, blob = "hook", None
        else:
            b = _b2()
            if b:
                b[0].put_object(Bucket=b[1], Key=key, Body=data, ContentType=mime or "application/octet-stream")
                store, blob = "b2", None
            elif size > DB_FILE_MB * 1024 * 1024:
                raise ValueError(f"'{name}' is larger than {DB_FILE_MB} MB. Connect Backblaze (b2_faculty) or the "
                                 "portal's file storage for bigger files.")
    return x("INSERT INTO fp_file(dept_key,username,owner_kind,record_id,name,mime,size,store,ext_key,data,ts) "
             "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
             (ctx["dept_key"], ctx["username"], owner_kind, rid, name, mime or "", size, store,
              key if store != "db" else "", psycopg2.Binary(blob) if blob is not None else None, iso(now())),
             want_id=True)


def get_file(fid):
    r = q("SELECT * FROM fp_file WHERE id=?", (fid,))
    if not r:
        return None, None
    r = r[0]
    if r["store"] == "db":
        return r, bytes(r["data"] or b"")
    if r["store"] == "hook":
        return r, _portal()["file_get"](r["ext_key"])
    b = _b2()
    return r, b[0].get_object(Bucket=b[1], Key=r["ext_key"])["Body"].read()


def _drop_external(rows):
    for r in rows:
        try:
            if r["store"] == "b2":
                b = _b2()
                b[0].delete_object(Bucket=b[1], Key=r["ext_key"])
            elif r["store"] == "hook" and callable(_portal().get("file_delete")):
                _portal()["file_delete"](r["ext_key"])
        except Exception:
            pass     # a leftover file is harmless; the record itself is gone


def files_of(rid):
    return q("SELECT id, name, mime, size, store FROM fp_file WHERE record_id=? AND owner_kind='record' ORDER BY id", (rid,))


def remove_file(ctx, fid):
    rows = q("SELECT * FROM fp_file WHERE id=?", (fid,))
    if rows:
        _drop_external(rows)
        x("DELETE FROM fp_file WHERE id=?", (fid,))


def add_files(ctx, rid, uploaded):
    """Save uploaded files for a record. Returns a list of problems."""
    errs = []
    have = len(files_of(rid))
    for f in uploaded or []:
        if have >= MAX_FILES:
            errs.append(f"Only {MAX_FILES} attachments are allowed per record.")
            break
        try:
            put_file(ctx, rid, f.name, f.getvalue(), f.type)
            have += 1
        except ValueError as e:
            errs.append(str(e))
        except Exception as e:
            errs.append(f"'{f.name}' could not be saved: {e}")
    return errs


# ------------------------------------------------------------------ records
def get_record(rid):
    r = q("SELECT * FROM fp_record WHERE id=?", (rid,))
    return r[0] if r else None


def list_records(dept_key, username=None, cat=None, ay=None, status=None):
    sql, args = "SELECT * FROM fp_record WHERE dept_key=?", [dept_key]
    for col, val in (("username", username), ("category", cat), ("ay", ay), ("status", status)):
        if val:
            sql += f" AND {col}=?"
            args.append(val)
    rows = q(sql + " ORDER BY id DESC", args)
    for r in rows:
        r["date"] = record_date(r["category"], r["data"])
    return rows


def save_record(ctx, cat, d, rid=None, submit=False):
    """Create or update a record. Returns (ok, message, id)."""
    errs = validate(cat, d)
    if errs:
        return False, " ".join(errs), rid
    when = to_date(d.get(CATS[cat]["when"]))
    dk = dup_key(cat, d)
    other = q("SELECT id FROM fp_record WHERE dept_key=? AND username=? AND category=? AND dup_key=? AND id<>?",
              (ctx["dept_key"], ctx["username"], cat, dk, rid or 0))
    if other:
        return False, f"This looks like a duplicate of your record #{other[0]['id']}.", rid
    ts = iso(now())
    if rid is None:
        new = "submitted" if submit else "draft"
        rid = x("INSERT INTO fp_record(dept_key,username,full_name,category,data,status,ay,dup_key,created_ts,updated_ts) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ctx["dept_key"], ctx["username"], ctx["name"], cat, Json(d), new, ay_of(when), dk, ts, ts),
                want_id=True)
        audit(ctx["username"], ctx["role"], ctx["dept_key"], "record_add", f"#{rid} {cat}: {record_title(cat, d)}")
        return True, f"Saved as {STATUS_LABEL[new].lower()} (record #{rid}).", rid
    old = get_record(rid)
    if not old or old["username"] != ctx["username"]:
        return False, "You can edit only your own records.", rid
    new = "submitted" if (submit or old["status"] in ("submitted", "verified")) else "draft"
    x("UPDATE fp_record SET data=?, status=?, ay=?, dup_key=?, updated_ts=?, remark=?, verified_by='', verified_ts='' WHERE id=?",
      (Json(d), new, ay_of(when), dk, ts, old["remark"] if new == "draft" else "", rid))
    audit(ctx["username"], ctx["role"], ctx["dept_key"], "record_edit",
          f"#{rid} {cat}: {old['status']} -> {new}")
    return True, f"Changes saved (status: {STATUS_LABEL[new].lower()}).", rid


def submit_records(ctx, ids):
    n = 0
    for rid in ids:
        r = get_record(rid)
        if r and r["username"] == ctx["username"] and r["status"] in ("draft", "returned"):
            x("UPDATE fp_record SET status='submitted', updated_ts=? WHERE id=?", (iso(now()), rid))
            n += 1
    if n:
        audit(ctx["username"], ctx["role"], ctx["dept_key"], "record_submit", f"{n} record(s): {list(ids)[:30]}")
    return n


def set_status(ctx, ids, new, remark=""):
    """Verify or return submitted records (heads and administrators; not your own unless administrator)."""
    if not can_verify(ctx) or new not in ("verified", "returned"):
        return 0, "You cannot verify records."
    if new == "returned" and not remark.strip():
        return 0, "Please write a remark so the teacher knows what to correct."
    n = skipped = 0
    for rid in ids:
        r = get_record(rid)
        if not r or r["dept_key"] != ctx["dept_key"] or r["status"] != "submitted":
            continue
        if r["username"] == ctx["username"] and not ctx["is_admin"]:
            skipped += 1
            continue
        x("UPDATE fp_record SET status=?, remark=?, verified_by=?, verified_ts=?, updated_ts=? WHERE id=?",
          (new, remark.strip() if new == "returned" else "", ctx["username"], iso(now()), iso(now()), rid))
        n += 1
    if n:
        audit(ctx["username"], ctx["role"], ctx["dept_key"], "record_" + new,
              f"{n} record(s): {list(ids)[:30]}" + (f"; {remark.strip()}" if remark.strip() else ""))
    msg = f"{n} record(s) {new}." + (f" {skipped} of your own were skipped (someone else must verify them)." if skipped else "")
    return n, msg


def delete_record(ctx, rid):
    r = get_record(rid)
    if not r or r["dept_key"] != ctx["dept_key"]:
        return False, "Record not found."
    own = r["username"] == ctx["username"]
    if not (ctx["is_admin"] or (own and r["status"] != "verified")):
        return False, ("A verified record can be removed only by the administrator." if own
                       else "You can remove only your own records.")
    _drop_external(q("SELECT * FROM fp_file WHERE record_id=?", (rid,)))
    x("DELETE FROM fp_record WHERE id=?", (rid,))
    audit(ctx["username"], ctx["role"], ctx["dept_key"], "record_delete",
          f"#{rid} {r['category']} of {r['username']}: {record_title(r['category'], r['data'])} ({r['status']})")
    return True, f"Record #{rid} was removed."


# ------------------------------------------------------------------ profile
PROFILE_FIELDS = ["designation", "employment", "joining_date", "highest_qualification", "qualifications",
                  "specialisation", "experience_years", "orcid", "scopus", "scholar", "email", "phone", "bio",
                  "show_contact", "listed"]


def get_profile(dept_key, username):
    r = q("SELECT * FROM fp_profile WHERE dept_key=? AND username=?", (dept_key, username))
    return r[0] if r else {"data": {}, "full_name": ""}


def save_profile(ctx, d):
    x("INSERT INTO fp_profile(dept_key,username,full_name,data,updated_ts) VALUES(?,?,?,?,?) "
      "ON CONFLICT (dept_key,username) DO UPDATE SET full_name=EXCLUDED.full_name, data=EXCLUDED.data, "
      "updated_ts=EXCLUDED.updated_ts",
      (ctx["dept_key"], ctx["username"], ctx["name"], Json(d), iso(now())))
    audit(ctx["username"], ctx["role"], ctx["dept_key"], "profile_save", "")


def get_photo(dept_key, username):
    r = q("SELECT id, data FROM fp_file WHERE dept_key=? AND username=? AND owner_kind='photo' ORDER BY id DESC LIMIT 1",
          (dept_key, username))
    return bytes(r[0]["data"]) if r and r[0]["data"] is not None else None


# ------------------------------------------------------------------ widgets for the record forms
def _widget(prefix, key, label, typ, opts, req, val):
    lab = label + (" *" if req else "")
    k = f"{prefix}_{key}"
    if typ in ("text", "url"):
        return st.text_input(lab, str(val or ""), key=k)
    if typ == "long":
        return st.text_area(lab, str(val or ""), key=k, height=90)
    if typ == "date":
        return st.date_input(lab, to_date(val), min_value=date(1950, 1, 1), max_value=date(2100, 12, 31), key=k,
                             format="DD/MM/YYYY")
    if typ == "int":
        return st.number_input(lab, min_value=0, step=1, value=int(val) if isinstance(val, (int, float)) else None, key=k)
    if typ == "float":
        return st.number_input(lab, min_value=0.0, step=1000.0,
                               value=float(val) if isinstance(val, (int, float)) else None, key=k)
    if typ == "select":
        choices = [""] + list(opts)
        idx = choices.index(val) if val in choices else 0
        return st.selectbox(lab, choices, index=idx, key=k, format_func=lambda v: v or "- choose -")
    if typ == "multi":
        return st.multiselect(lab, opts, default=[v for v in (val or []) if v in opts], key=k)
    return None


def record_form(ctx, cat, rec=None):
    """The add/edit form. Returns nothing; saves and reruns on submit."""
    rid = rec["id"] if rec else None
    prefix = f"fp_{cat}_{rid or 'new'}"
    old = rec["data"] if rec else {}
    status = rec["status"] if rec else "new"
    fields = CATS[cat]["fields"]
    with st.form(prefix + "_form", clear_on_submit=rec is None):
        raw = {}
        short = [f for f in fields if f[2] != "long"]
        longs = [f for f in fields if f[2] == "long"]
        cols = st.columns(2)
        for i, (k, label, typ, opts, req) in enumerate(short):
            with cols[i % 2]:
                raw[k] = _widget(prefix, k, label, typ, opts, req, old.get(k))
        for k, label, typ, opts, req in longs:
            raw[k] = _widget(prefix, k, label, typ, opts, req, old.get(k))
        up = st.file_uploader(f"Attachments (certificate, first page, sanction letter...). Up to {MAX_FILES} files, "
                              f"{MAX_FILE_MB} MB each.", accept_multiple_files=True, key=prefix + "_files")
        if rec is None or status in ("draft", "returned"):
            b1, b2 = st.columns(2)
            save_draft = b1.form_submit_button("Save as draft")
            save_sub = b2.form_submit_button("Save & submit for verification", type="primary")
        else:
            save_draft = False
            save_sub = st.form_submit_button("Save changes (they will need verification again)", type="primary")
    if save_draft or save_sub:
        ok, msg, new_id = save_record(ctx, cat, clean_data(cat, raw), rid, submit=bool(save_sub))
        if not ok:
            st.error(msg)
            return
        errs = add_files(ctx, new_id, up)
        if errs:
            msg += " But: " + " ".join(errs)
        st.session_state.fp_flash = ("success" if not errs else "warning", msg)
        st.rerun()


def _flash():
    f = st.session_state.pop("fp_flash", None)
    if f:
        getattr(st, f[0])(f[1])


def _record_card(ctx, r, allow_edit=True):
    """Details of one record with attachments and the owner's actions."""
    cat, d = r["category"], r["data"]
    st.markdown(f"**{record_title(cat, d)}**  \n{cat_label(cat)} · {status_label(r['status'])} · "
                f"AY {r['ay'] or '-'}")
    st.write(fmt(cat, d))
    if d.get("remarks"):
        st.caption(d["remarks"])
    if r["status"] == "returned" and r["remark"]:
        st.warning(f"Returned for correction: {r['remark']}")
    if r["status"] == "verified":
        st.caption(f"Verified by {person_name(ctx, r['verified_by'])} on {fmt_date(r['verified_ts'])}.")
    for f in files_of(r["id"]):
        try:
            _, data = get_file(f["id"])
            c1, c2 = st.columns([4, 1])
            c1.download_button(f"{f['name']} ({f['size'] // 1024 or 1} KB)", data, f["name"], f["mime"] or None,
                               key=f"fp_dl_{r['id']}_{f['id']}")
            if allow_edit and (r["username"] == ctx["username"] or ctx["is_admin"]) and r["status"] != "verified":
                if c2.button("Remove file", key=f"fp_rf_{f['id']}"):
                    remove_file(ctx, f["id"])
                    st.rerun()
        except Exception as e:
            st.caption(f"{f['name']}: could not be read ({e})")


# ------------------------------------------------------------------ teacher pages
def page_my_records(ctx):
    _flash()
    rows = list_records(ctx["dept_key"], ctx["username"])
    if not rows:
        st.info("You have no records yet. Open 'Add a record' to begin, or 'Import' to bring in an Excel list.")
        return
    c1, c2, c3 = st.columns(3)
    ays = sorted({r["ay"] for r in rows if r["ay"]}, reverse=True)
    ay = c1.selectbox("Academic year", [""] + ays, format_func=lambda v: v or T("All"), key="fp_my_ay")
    cat = c2.selectbox("Type", [""] + CAT_ORDER, format_func=lambda v: cat_label(v) if v else T("All"), key="fp_my_cat")
    stt = c3.selectbox("Status", [""] + STATUS, format_func=lambda v: status_label(v) if v else T("All"), key="fp_my_st")
    view = [r for r in rows if (not ay or r["ay"] == ay) and (not cat or r["category"] == cat)
            and (not stt or r["status"] == stt)]
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in STATUS}
    m = st.columns(4)
    for col, s in zip(m, STATUS):
        col.metric(status_label(s), counts[s])
    todo = [r["id"] for r in rows if r["status"] in ("draft", "returned")]
    if todo and st.button(f"Submit all my drafts and returned records ({len(todo)}) for verification", key="fp_sub_all"):
        n = submit_records(ctx, todo)
        st.session_state.fp_flash = ("success", f"{n} record(s) submitted for verification.")
        st.rerun()
    if not view:
        st.info("No records match these filters.")
        return
    st.dataframe(pd.DataFrame([{"No.": r["id"], "Type": cat_label(r["category"]),
                                "Record": record_title(r["category"], r["data"]),
                                "Date": fmt_date(r["date"]), "Academic year": r["ay"],
                                "Status": status_label(r["status"]), "Remark": r["remark"]} for r in view]),
                 hide_index=True)
    pick = st.selectbox("Open a record", [r["id"] for r in view], key="fp_my_pick", format_func=lambda i: next(
        f"#{r['id']} · {record_title(r['category'], r['data'])[:70]}" for r in view if r["id"] == i))
    r = next(r for r in view if r["id"] == pick)
    _record_card(ctx, r)
    if r["status"] in ("draft", "returned"):
        if st.button("Submit this record for verification", key=f"fp_sub_{pick}"):
            submit_records(ctx, [pick])
            st.session_state.fp_flash = ("success", "Submitted for verification.")
            st.rerun()
    with st.expander("Edit this record"):
        record_form(ctx, r["category"], r)
    with st.expander("Remove this record"):
        if r["status"] == "verified" and not ctx["is_admin"]:
            st.info("A verified record can be removed only by the administrator.")
        else:
            ok = st.checkbox("I want to remove this record", key=f"fp_delok_{pick}")
            if st.button("Remove", key=f"fp_del_{pick}", type="primary") and ok:
                done, msg = delete_record(ctx, pick)
                st.session_state.fp_flash = ("success" if done else "error", msg)
                st.rerun()


def page_add(ctx):
    _flash()
    cat = st.selectbox("What do you want to add?", CAT_ORDER, format_func=lambda c: CATS[c]["one"] + "  -  " + cat_label(c),
                       key="fp_add_cat")
    st.caption("Fields marked * are required. Save as a draft to finish later, or submit it for verification.")
    record_form(ctx, cat)


def page_profile(ctx):
    _flash()
    prof = get_profile(ctx["dept_key"], ctx["username"])
    d = prof.get("data") or {}
    photo = get_photo(ctx["dept_key"], ctx["username"])
    c0, c1 = st.columns([1, 4])
    with c0:
        if photo:
            st.image(photo, width=120)
    with c1:
        st.markdown(f"### {ctx['name']}")
        st.caption(f"{ctx['dept']} · {ctx['college']}")
    with st.form("fp_profile_form"):
        a, b = st.columns(2)
        des = a.selectbox("Designation", [""] + PROFILE_DESIGNATIONS, key="fp_p_des",
                          index=([""] + PROFILE_DESIGNATIONS).index(d.get("designation", "")) if d.get("designation", "")
                          in PROFILE_DESIGNATIONS else 0, format_func=lambda v: v or "- choose -")
        emp = b.selectbox("Type of appointment", [""] + EMPLOYMENT, key="fp_p_emp",
                          index=([""] + EMPLOYMENT).index(d.get("employment", "")) if d.get("employment", "")
                          in EMPLOYMENT else 0, format_func=lambda v: v or "- choose -")
        join = a.date_input("Date of joining the college", to_date(d.get("joining_date")), min_value=date(1950, 1, 1),
                            max_value=date(2100, 12, 31), format="DD/MM/YYYY", key="fp_p_join")
        exp = b.number_input("Teaching experience (years)", min_value=0.0, step=0.5,
                             value=float(d["experience_years"]) if isinstance(d.get("experience_years"), (int, float)) else None,
                             key="fp_p_exp")
        hq = a.text_input("Highest qualification", d.get("highest_qualification", ""), key="fp_p_hq")
        spec = b.text_input("Specialisation / research interests", d.get("specialisation", ""), key="fp_p_spec")
        quals = st.text_area("Qualifications (one per line: degree, subject, university, year)",
                             d.get("qualifications", ""), height=90, key="fp_p_quals")
        o1, o2, o3 = st.columns(3)
        orcid = o1.text_input("ORCID iD", d.get("orcid", ""), key="fp_p_orcid")
        scopus = o2.text_input("Scopus author ID", d.get("scopus", ""), key="fp_p_scopus")
        scholar = o3.text_input("Google Scholar link", d.get("scholar", ""), key="fp_p_scholar")
        e1, e2 = st.columns(2)
        email = e1.text_input("Email (private unless you choose to show it)", d.get("email", ""), key="fp_p_email")
        phone = e2.text_input("Phone (private unless you choose to show it)", d.get("phone", ""), key="fp_p_phone")
        bio = st.text_area("A short note about yourself", d.get("bio", ""), height=80, key="fp_p_bio")
        listed = st.checkbox("Show me in the public faculty directory (if the department publishes one)",
                             value=bool(d.get("listed")), key="fp_p_listed")
        show_c = st.checkbox("Also show my email and phone there", value=bool(d.get("show_contact")), key="fp_p_showc")
        pic = st.file_uploader(f"Photo (PNG or JPG, up to {PHOTO_KB} KB)", type=["png", "jpg", "jpeg"], key="fp_p_pic")
        go = st.form_submit_button("Save profile", type="primary")
    if go:
        data = {"designation": des, "employment": emp, "joining_date": join.isoformat() if join else "",
                "highest_qualification": hq.strip(), "qualifications": quals.strip(), "specialisation": spec.strip(),
                "experience_years": exp if exp is not None else "", "orcid": orcid.strip(), "scopus": scopus.strip(),
                "scholar": scholar.strip(), "email": email.strip(), "phone": phone.strip(), "bio": bio.strip(),
                "listed": bool(listed), "show_contact": bool(show_c)}
        save_profile(ctx, data)
        msg, kind = "Profile saved.", "success"
        if pic is not None:
            try:
                x("DELETE FROM fp_file WHERE dept_key=? AND username=? AND owner_kind='photo'",
                  (ctx["dept_key"], ctx["username"]))
                put_file(ctx, None, pic.name, pic.getvalue(), pic.type, owner_kind="photo")
            except ValueError as e:
                msg, kind = f"Profile saved, but the photo was not: {e}", "warning"
        st.session_state.fp_flash = (kind, msg)
        st.rerun()


# ------------------------------------------------------------------ import from Excel / CSV
def template_csv(cat):
    return (",".join(f[1] for f in CATS[cat]["fields"]) + "\n").encode("utf-8-sig")


def _parse_cell(typ, v):
    if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == "":
        return None
    if typ == "date":
        try:
            iso_style = isinstance(v, str) and re.match(r"^\d{4}-\d{1,2}-\d{1,2}", v.strip())
            return pd.to_datetime(v, dayfirst=not iso_style).date()
        except Exception:
            return str(v)
    if typ == "multi":
        return [p.strip() for p in str(v).split(";") if p.strip()]
    return v


def import_rows(ctx, cat, df):
    """Add each row as a draft. Returns a list of (row number, outcome)."""
    labels = {f[1].strip().lower(): f for f in CATS[cat]["fields"]}
    cols = {c: labels[c.strip().lower()] for c in df.columns if str(c).strip().lower() in labels}
    out = []
    for i, row in df.iterrows():
        raw = {f[0]: _parse_cell(f[2], row[c]) for c, f in cols.items()}
        d = clean_data(cat, raw)
        if not d:
            continue
        ok, msg, _ = save_record(ctx, cat, d)
        out.append((i + 2, "added as draft" if ok else msg))
    return out


def page_import(ctx):
    _flash()
    st.caption("Bring in past records from an Excel or CSV file. Download the template, fill one record per row, "
               "upload it, and every row is added as a draft that you can check and submit. Dates can be written "
               "as 25/12/2024. Separate several values (such as Indexing) with a semicolon.")
    cat = st.selectbox("Type of records", CAT_ORDER, format_func=cat_label, key="fp_imp_cat")
    st.download_button("Download the template (CSV)", template_csv(cat), f"template_{cat}.csv", "text/csv", key="fp_imp_tpl")
    f = st.file_uploader("Your filled file", type=["csv", "xlsx"], key="fp_imp_file")
    if f and st.button("Import", type="primary", key="fp_imp_go"):
        try:
            df = pd.read_csv(f, dtype=object) if f.name.lower().endswith(".csv") else pd.read_excel(f, dtype=object)
        except Exception as e:
            st.error(f"The file could not be read: {e}")
            return
        known = {x_[1].strip().lower() for x_ in CATS[cat]["fields"]}
        if not [c for c in df.columns if str(c).strip().lower() in known]:
            st.error("No column matches the template. Please use the template's first row as the headings.")
            return
        res = import_rows(ctx, cat, df)
        ok = sum(1 for _, m in res if m == "added as draft")
        audit(ctx["username"], ctx["role"], ctx["dept_key"], "record_import", f"{cat}: {ok} of {len(res)} rows")
        st.success(f"{ok} of {len(res)} rows were added as drafts.")
        if len(res) != ok:
            st.dataframe(pd.DataFrame([{"Row": r, "Result": m} for r, m in res if m != "added as draft"]), hide_index=True)


# ------------------------------------------------------------------ CV (PDF and printable HTML)
CV_INCLUDE = {"Verified records only": ("verified",),
              "Verified and submitted records": ("verified", "submitted"),
              "Everything, including drafts": tuple(STATUS)}


def build_cv(ctx, username, name, statuses, ay_from="", ay_to="", with_contact=False):
    prof = get_profile(ctx["dept_key"], username)
    d = prof.get("data") or {}
    rows = [r for r in list_records(ctx["dept_key"], username) if r["status"] in statuses
            and (not ay_from or (r["ay"] and r["ay"] >= ay_from)) and (not ay_to or (r["ay"] and r["ay"] <= ay_to))]
    sections = []
    for cat in CAT_ORDER:
        items = sorted([r for r in rows if r["category"] == cat], key=lambda r: r["date"] or date.min, reverse=True)
        if items:
            sections.append((cat, [fmt(cat, r["data"]) for r in items]))
    facts = [("Department", ctx["dept"]), ("Designation", d.get("designation")), ("Appointment", d.get("employment")),
             ("Joined the college", fmt_date(d.get("joining_date"))), ("Highest qualification", d.get("highest_qualification")),
             ("Specialisation", d.get("specialisation")),
             ("Teaching experience", f"{d['experience_years']} years" if d.get("experience_years") not in (None, "") else ""),
             ("ORCID iD", d.get("orcid")), ("Scopus author ID", d.get("scopus")), ("Google Scholar", d.get("scholar"))]
    if with_contact:
        facts += [("Email", d.get("email")), ("Phone", d.get("phone"))]
    scope = ("all academic years" if not (ay_from or ay_to) else f"academic years {ay_from or '...'} to {ay_to or '...'}")
    return {"college": ctx["college"], "name": name, "facts": [(a, b) for a, b in facts if b],
            "quals": d.get("qualifications", ""), "bio": d.get("bio", ""), "sections": sections,
            "photo": get_photo(ctx["dept_key"], username),
            "note": f"Includes: {', '.join(STATUS_LABEL[s].lower() for s in statuses if s in STATUS)} records for {scope}. "
                    f"Generated on {date.today().strftime('%d %b %Y')}."}


def cv_html(cv):
    e = _html.escape
    out = ["<!DOCTYPE html><html><head><meta charset='utf-8'><title>CV - %s</title><style>"
           "body{font-family:'Noto Sans Bengali','Segoe UI',Arial,sans-serif;max-width:820px;margin:24px auto;color:#1f1a3d;"
           "line-height:1.45}h1{margin:0}h2{border-bottom:2px solid #6c2bd9;color:#6c2bd9;padding-bottom:3px;margin-top:26px;"
           "font-size:17px}table td{padding:2px 14px 2px 0;vertical-align:top}ol li{margin-bottom:6px}"
           ".s{color:#666;font-size:12px}@media print{body{margin:0}}</style></head><body>" % e(cv["name"])]
    out.append(f"<div class='s'>{e(cv['college'])}</div><h1>{e(cv['name'])}</h1>")
    if cv["photo"]:
        import base64
        out.append("<img alt='' style='float:right;width:110px;border-radius:6px' src='data:image/jpeg;base64,%s'>"
                   % base64.b64encode(cv["photo"]).decode())
    out.append("<table>" + "".join(f"<tr><td><b>{e(a)}</b></td><td>{e(str(b))}</td></tr>" for a, b in cv["facts"]) + "</table>")
    if cv["quals"]:
        out.append("<h2>Qualifications</h2><p>%s</p>" % e(cv["quals"]).replace("\n", "<br>"))
    if cv["bio"]:
        out.append("<h2>About</h2><p>%s</p>" % e(cv["bio"]))
    for cat, items in cv["sections"]:
        out.append(f"<h2>{e(CATS[cat]['label'])} ({len(items)})</h2><ol>" + "".join(f"<li>{e(i)}</li>" for i in items) + "</ol>")
    out.append(f"<p class='s'>{e(cv['note'])}</p></body></html>")
    return "".join(out).encode("utf-8")


_FONTS = {}


def _fonts():
    """DejaVu from matplotlib or the system if present (for the Rs. sign and accents), else Helvetica."""
    if _FONTS:
        return _FONTS["r"], _FONTS["b"]
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    cands = []
    try:
        import matplotlib
        base = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
        cands.append((os.path.join(base, "DejaVuSans.ttf"), os.path.join(base, "DejaVuSans-Bold.ttf")))
    except Exception:
        pass
    cands.append(("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"))
    for r, b in cands:
        if os.path.exists(r) and os.path.exists(b):
            pdfmetrics.registerFont(TTFont("FPSans", r))
            pdfmetrics.registerFont(TTFont("FPSans-B", b))
            pdfmetrics.registerFontFamily("FPSans", normal="FPSans", bold="FPSans-B", italic="FPSans", boldItalic="FPSans-B")
            _FONTS.update(r="FPSans", b="FPSans-B")
            return "FPSans", "FPSans-B"
    _FONTS.update(r="Helvetica", b="Helvetica-Bold")
    return "Helvetica", "Helvetica-Bold"


def cv_pdf(cv):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import HRFlowable, Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    reg, bold = _fonts()
    e = _html.escape
    ink, purple, grey = colors.HexColor("#1F1A3D"), colors.HexColor("#6C2BD9"), colors.HexColor("#666666")
    body = ParagraphStyle("b", fontName=reg, fontSize=9, leading=12.5, textColor=ink)
    small = ParagraphStyle("s", parent=body, fontSize=8, textColor=grey)
    h1 = ParagraphStyle("h1", parent=body, fontName=bold, fontSize=18, leading=22)
    h2 = ParagraphStyle("h2", parent=body, fontName=bold, fontSize=11, leading=14, textColor=purple, spaceBefore=10)
    item = ParagraphStyle("i", parent=body, leftIndent=16, firstLineIndent=-16, spaceAfter=3)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=16 * mm, title=f"CV - {cv['name']}", author=cv["college"])
    story = []
    head = [[Paragraph(e(cv["college"]), small)], [Paragraph(e(cv["name"]), h1)]]
    head_tbl = Table(head, colWidths=[doc.width], hAlign="LEFT")
    head_tbl.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    if cv["photo"]:
        try:
            iw, ih = ImageReader(io.BytesIO(cv["photo"])).getSize()
            w = 26 * mm
            head_tbl = Table(head, colWidths=[doc.width - w - 4 * mm], hAlign="LEFT")
            head_tbl.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
            top = Table([[head_tbl, Image(io.BytesIO(cv["photo"]), width=w, height=w * ih / iw)]],
                        colWidths=[doc.width - w - 4 * mm, w + 4 * mm], hAlign="LEFT")
            top.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
            story.append(top)
        except Exception:
            story.append(head_tbl)
    else:
        story.append(head_tbl)
    story.append(Spacer(1, 4))
    if cv["facts"]:
        t = Table([[Paragraph("<b>%s</b>" % e(a), body), Paragraph(e(str(b)), body)] for a, b in cv["facts"]],
                  colWidths=[44 * mm, doc.width - 44 * mm], hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 1.5),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        story.append(t)
    if cv["quals"]:
        story += [Paragraph("Qualifications", h2), HRFlowable(width="100%", thickness=0.8, color=purple),
                  Paragraph(e(cv["quals"]).replace("\n", "<br/>"), body)]
    if cv["bio"]:
        story += [Paragraph("About", h2), HRFlowable(width="100%", thickness=0.8, color=purple), Paragraph(e(cv["bio"]), body)]
    for cat, items in cv["sections"]:
        story += [Paragraph(f"{e(CATS[cat]['label'])} ({len(items)})", h2),
                  HRFlowable(width="100%", thickness=0.8, color=purple), Spacer(1, 3)]
        story += [Paragraph(f"{i}.&nbsp;&nbsp;{e(txt)}", item) for i, txt in enumerate(items, 1)]
    story += [Spacer(1, 10), Paragraph(e(cv["note"]), small)]
    doc.build(story)
    return buf.getvalue()


def page_cv(ctx, username=None, name=None, key="fp_cv"):
    username, name = username or ctx["username"], name or ctx["name"]
    st.caption("Make a curriculum vitae from the records in this system. For NAAC and promotion files, "
               "'Verified records only' is the safest choice.")
    inc = st.radio("Include", list(CV_INCLUDE), horizontal=True, key=f"{key}_inc")
    ays = sorted({r["ay"] for r in list_records(ctx["dept_key"], username) if r["ay"]})
    c1, c2, c3 = st.columns(3)
    a = c1.selectbox("From academic year", [""] + ays, format_func=lambda v: v or "Beginning", key=f"{key}_a")
    b = c2.selectbox("To academic year", [""] + ays, format_func=lambda v: v or "Latest", key=f"{key}_b")
    contact = c3.checkbox("Include my email and phone", key=f"{key}_c", value=False)
    if st.button("Prepare the CV", type="primary", key=f"{key}_go"):
        cv = build_cv(ctx, username, name, CV_INCLUDE[inc], a, b, contact)
        st.session_state[key] = {"pdf": cv_pdf(cv), "html": cv_html(cv),
                                 "n": sum(len(i) for _, i in cv["sections"]), "name": name}
    out = st.session_state.get(key)
    if out and out["name"] == name:
        st.success(f"The CV has {out['n']} entries.")
        d1, d2 = st.columns(2)
        d1.download_button("Download PDF", out["pdf"], f"CV_{_safe(name)}.pdf", "application/pdf", key=f"{key}_pdf")
        d2.download_button("Download printable page (HTML, shows Bengali correctly)", out["html"],
                           f"CV_{_safe(name)}.html", "text/html", key=f"{key}_html")
        st.caption("For Bengali names or notes, open the HTML file and choose Print, then Save as PDF.")


# ------------------------------------------------------------------ verification
def _rows_table(ctx, rows):
    return pd.DataFrame([{"No.": r["id"], "Teacher": person_name(ctx, r["username"], r["full_name"]),
                          "Type": cat_label(r["category"]), "Record": record_title(r["category"], r["data"])[:90],
                          "Date": fmt_date(r["date"]), "Academic year": r["ay"], "Files": len(files_of(r["id"]))}
                         for r in rows])


def page_verify(ctx):
    _flash()
    if not can_verify(ctx):
        st.info("Only the administrator or a head of department can verify records.")
        return
    rows = list_records(ctx["dept_key"], status="submitted")
    if not rows:
        st.success("Nothing is waiting for verification.")
        return
    st.caption(f"{len(rows)} record(s) are waiting. Check the details and the attached proof, then verify or return them.")
    tbl = _rows_table(ctx, rows)
    tbl.insert(0, "Select", False)
    edited = st.data_editor(tbl, hide_index=True, key="fp_ver_tbl", disabled=[c for c in tbl.columns if c != "Select"],
                            column_config={"Select": st.column_config.CheckboxColumn("Select")})
    ids = [int(i) for i in edited.loc[edited["Select"], "No."]]
    b1, b2 = st.columns([1, 3])
    if b1.button(f"Verify selected ({len(ids)})", key="fp_ver_all", disabled=not ids, type="primary"):
        n, msg = set_status(ctx, ids, "verified")
        st.session_state.fp_flash = ("success" if n else "warning", msg)
        st.rerun()
    rem = b2.text_input("Remark (needed to return records)", key="fp_ver_rem")
    if st.button(f"Return selected ({len(ids)}) for correction", key="fp_ver_ret", disabled=not ids):
        n, msg = set_status(ctx, ids, "returned", rem)
        if n:
            st.session_state.fp_flash = ("success", msg)
            st.rerun()
        st.error(msg)
    st.divider()
    pick = st.selectbox("Review one record", [r["id"] for r in rows], key="fp_ver_pick", format_func=lambda i: next(
        f"#{r['id']} · {person_name(ctx, r['username'], r['full_name'])} · {record_title(r['category'], r['data'])[:60]}"
        for r in rows if r["id"] == i))
    r = next(r for r in rows if r["id"] == pick)
    _record_card(ctx, r, allow_edit=False)
    v1, v2 = st.columns([1, 3])
    if v1.button("Verify this record", key=f"fp_v1_{pick}", type="primary"):
        n, msg = set_status(ctx, [pick], "verified")
        st.session_state.fp_flash = ("success" if n else "warning", msg)
        st.rerun()
    why = v2.text_input("Remark for the teacher", key=f"fp_r1_{pick}")
    if st.button("Return this record", key=f"fp_ret1_{pick}"):
        n, msg = set_status(ctx, [pick], "returned", why)
        if n:
            st.session_state.fp_flash = ("success", msg)
            st.rerun()
        st.error(msg)


# ------------------------------------------------------------------ department view and exports
SHEET = {"publication": "Publications", "seminar": "Seminars-Workshops", "project": "Projects-Grants",
         "patent": "Patents", "award": "Awards", "guidance": "Research guidance", "lecture": "Invited lectures",
         "course": "Online courses", "service": "Committees-Extension"}


def _cell(v):
    if isinstance(v, list):
        return "; ".join(str(i) for i in v)
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return fmt_date(v)
    return v


def summary_table(ctx, rows):
    """Teachers down, record types across."""
    data = {}
    for r in rows:
        data.setdefault(person_name(ctx, r["username"], r["full_name"]), {}).setdefault(cat_label(r["category"]), 0)
        data[person_name(ctx, r["username"], r["full_name"])][cat_label(r["category"])] += 1
    df = pd.DataFrame(data).T.fillna(0).astype(int) if data else pd.DataFrame()
    if not df.empty:
        df.index.name = "Teacher"
        df = df[[cat_label(c) for c in CAT_ORDER if cat_label(c) in df.columns]]
        df["Total"] = df.sum(axis=1)
        df.loc["Department total"] = df.sum()
    return df


def build_excel(ctx, rows):
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as w:
        summ = summary_table(ctx, rows)
        (summ if not summ.empty else pd.DataFrame({"Note": ["No records"]})).to_excel(w, sheet_name="Summary")
        for cat in CAT_ORDER:
            items = [r for r in rows if r["category"] == cat]
            if not items:
                continue
            labels = [(f[0], f[1]) for f in CATS[cat]["fields"]]
            df = pd.DataFrame([{"Teacher": person_name(ctx, r["username"], r["full_name"]), "Academic year": r["ay"],
                                "Status": STATUS_LABEL[r["status"]],
                                **{lab: _cell(r["data"].get(k)) for k, lab in labels},
                                "Verified by": person_name(ctx, r["verified_by"]) if r["verified_by"] else "",
                                "Proof files": len(files_of(r["id"]))} for r in items])
            df.to_excel(w, sheet_name=SHEET[cat][:31], index=False)
    return bio.getvalue()


def page_department(ctx):
    if not can_verify(ctx):
        st.info("Only the administrator or a head of department can see the whole department.")
        return
    rows = list_records(ctx["dept_key"])
    if not rows:
        st.info("No records have been entered in this department yet.")
        return
    c1, c2, c3, c4 = st.columns(4)
    ays = sorted({r["ay"] for r in rows if r["ay"]}, reverse=True)
    ay = c1.selectbox("Academic year", [""] + ays, format_func=lambda v: v or T("All"), key="fp_d_ay")
    users = sorted({r["username"] for r in rows})
    who = c2.selectbox("Teacher", [""] + users, format_func=lambda u: person_name(ctx, u) if u else T("All"), key="fp_d_who")
    cat = c3.selectbox("Type", [""] + CAT_ORDER, format_func=lambda v: cat_label(v) if v else T("All"), key="fp_d_cat")
    only_v = c4.checkbox("Count verified records only", value=True, key="fp_d_ver")
    view = [r for r in rows if (not ay or r["ay"] == ay) and (not who or r["username"] == who)
            and (not cat or r["category"] == cat) and (not only_v or r["status"] == "verified")]
    st.metric("Records", len(view))
    summ = summary_table(ctx, view)
    if summ.empty:
        st.info("No records match these filters.")
        return
    st.subheader("Summary")
    st.dataframe(summ)
    st.subheader("Records")
    st.dataframe(pd.DataFrame([{"No.": r["id"], "Teacher": person_name(ctx, r["username"], r["full_name"]),
                                "Type": cat_label(r["category"]), "Record": fmt(r["category"], r["data"])[:160],
                                "Academic year": r["ay"], "Status": status_label(r["status"])} for r in view]),
                 hide_index=True)
    st.download_button("Download Excel (summary + one sheet per type)", build_excel(ctx, view),
                       f"faculty_records_{_safe(ctx['dept'])}_{ay or 'all'}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="fp_d_xl")
    with st.expander("Make a CV for one teacher"):
        pick = st.selectbox("Teacher", users, format_func=lambda u: person_name(ctx, u), key="fp_d_cvwho")
        page_cv(ctx, pick, person_name(ctx, pick), key="fp_dcv")


# ------------------------------------------------------------------ settings and audit
def page_settings(ctx):
    _flash()
    if not ctx["is_admin"]:
        st.info("Only the administrator can change these settings.")
        return
    dk = ctx["dept_key"]
    users = sorted(ctx["roster"])
    st.caption("Settings for this department.")
    heads = st.multiselect("Heads of department (they can verify records, but not their own)", users,
                           default=[u for u in (get_setting(dk, "heads", []) or []) if u in users],
                           format_func=lambda u: person_name(ctx, u), key="fp_s_heads")
    public = st.checkbox("Publish the faculty directory for students (only teachers who tick 'Show me in the directory' appear)",
                         value=bool(get_setting(dk, "directory_public", False)), key="fp_s_pub")
    college = st.text_input("College name printed on CVs", get_setting(dk, "college", None) or ctx["college"], key="fp_s_col")
    if st.button("Save settings", type="primary", key="fp_s_save"):
        set_setting(dk, "heads", heads)
        set_setting(dk, "directory_public", public)
        set_setting(dk, "college", college.strip() or DEFAULT_COLLEGE)
        audit(ctx["username"], ctx["role"], dk, "settings", f"heads={heads}; directory={public}")
        st.session_state.fp_flash = ("success", "Settings saved.")
        st.rerun()


def page_audit(ctx):
    if not ctx["is_admin"]:
        st.info("Only the administrator can see the audit log.")
        return
    rows = q("SELECT ts, actor, role, action, detail FROM fp_audit WHERE dept_key=? ORDER BY id DESC LIMIT 500",
             (ctx["dept_key"],))
    if not rows:
        st.info("Nothing has been logged yet.")
        return
    df = pd.DataFrame(rows)
    act = st.selectbox("Action", [""] + sorted(df["action"].unique()), format_func=lambda v: v or T("All"), key="fp_a_act")
    if act:
        df = df[df["action"] == act]
    st.dataframe(df, hide_index=True)
    st.download_button("Download CSV", df.to_csv(index=False).encode("utf-8-sig"), "faculty_audit.csv", "text/csv", key="fp_a_csv")


# ------------------------------------------------------------------ counts for other pages (e.g. NAAC Evidence)
def faculty_table(dept_key, ay=None, verified_only=True):
    """DataFrame: one row per teacher, one column per record type (counts). Handy for the NAAC Evidence page."""
    init_db()
    rows = list_records(dept_key, ay=ay or None, status="verified" if verified_only else None)
    ctx = {"roster": {}}
    return summary_table(ctx, rows)


def faculty_counts(dept_key, ay=None, verified_only=True):
    """{record type label: count} for the department (verified records by default)."""
    init_db()
    rows = list_records(dept_key, ay=ay or None, status="verified" if verified_only else None)
    return {CATS[c]["label"]: sum(1 for r in rows if r["category"] == c) for c in CAT_ORDER}


# ------------------------------------------------------------------ public directory
def render_directory(portal):
    """'Our faculty' page for students and visitors. Shows only teachers who opted in, and only verified records."""
    init_db()
    st.session_state["fp_portal"] = portal
    dk = portal["dept_key"]
    st.header(T("Our faculty"))
    if not get_setting(dk, "directory_public", False):
        st.info("This department has not published its faculty directory yet.")
        return
    profs = [p for p in q("SELECT * FROM fp_profile WHERE dept_key=? ORDER BY full_name", (dk,)) if (p["data"] or {}).get("listed")]
    if not profs:
        st.info("No faculty profiles have been listed yet.")
        return
    for p in profs:
        d = p["data"] or {}
        with st.container(border=True):
            c0, c1 = st.columns([1, 5])
            photo = get_photo(dk, p["username"])
            if photo:
                c0.image(photo, width=90)
            c1.markdown(f"**{p['full_name'] or p['username']}**  \n{d.get('designation', '')}"
                        + (f" · {d['highest_qualification']}" if d.get("highest_qualification") else ""))
            if d.get("specialisation"):
                c1.caption(f"Specialisation: {d['specialisation']}")
            if d.get("bio"):
                c1.write(d["bio"])
            if d.get("show_contact"):
                c1.caption(" · ".join(v for v in (d.get("email"), d.get("phone")) if v))
            recs = [r for r in list_records(dk, p["username"], status="verified")]
            pubs = [r for r in recs if r["category"] == "publication"]
            sem = [r for r in recs if r["category"] == "seminar"]
            c1.caption(f"Verified: {len(pubs)} publication(s) · {len(sem)} seminar/workshop(s) attended")
            if pubs:
                with c1.expander(f"Publications ({len(pubs)})"):
                    for i, r in enumerate(sorted(pubs, key=lambda r: r["date"] or date.min, reverse=True), 1):
                        st.markdown(f"{i}. {fmt('publication', r['data'])}")


# ------------------------------------------------------------------ the page the portal calls
def render_embedded(portal):
    """portal = {"username", "role": "admin"|"teacher", "dept": name, "dept_key": slug, "full_name",
                 "roster": [(username, full_name), ...],
                 optional: "is_head": bool, "college": str, "lang": "en"|"bn", "tr": callable(label)->label,
                 "file_put": f(key, bytes, mime), "file_get": f(key)->bytes, "file_delete": f(key)}"""
    init_db()
    st.session_state["fp_portal"] = portal
    ctx = _ctx(portal)
    pages = {"My records": page_my_records, "Add a record": page_add, "My profile": page_profile,
             "Import": page_import, "My CV": page_cv}
    if can_verify(ctx):
        pages["To verify"] = page_verify
        pages["Department records"] = page_department
    if ctx["is_admin"]:
        pages["Settings"] = page_settings
        pages["Audit log"] = page_audit
    waiting = len(list_records(ctx["dept_key"], status="submitted")) if can_verify(ctx) else 0
    st.header(T("Faculty Profile"))
    names = list(pages)
    if st.session_state.get("fp_nav") not in names:
        st.session_state["fp_nav"] = names[0]
    choice = st.radio("Faculty menu", names, key="fp_nav", horizontal=True, label_visibility="collapsed",
                      format_func=lambda n: T(n) + (f" ({waiting})" if n == "To verify" and waiting else ""))
    pages[choice](ctx)


# ------------------------------------------------------------------ stand-alone trial
def main():
    st.set_page_config(page_title="Faculty Profile", page_icon="👤", layout="wide")
    st.title("👤 Faculty Profile & Records")
    if not (os.environ.get("FACULTY_DEMO") or (secret("faculty_demo") or {}).get("enabled")):
        st.info("This module is meant to be opened from the departmental portal. To try it on its own, start it with "
                "FACULTY_DEMO=1, or add [faculty_demo] enabled = true to the Streamlit secrets. Demo mode has no passwords, "
                "so never switch it on for a public site.")
        return
    st.warning("DEMO MODE: anyone who opens this page can choose any role. Use it only for testing.")
    c1, c2, c3, c4 = st.columns(4)
    dept = c1.text_input("Department", "Physics")
    user = c2.text_input("Username", "demo.teacher")
    name = c3.text_input("Full name", "Demo Teacher")
    role = c4.selectbox("Role", ["teacher", "admin"])
    head = st.checkbox("This teacher is a head of department", value=False)
    init_db()
    slug = re.sub(r"[^a-z0-9]+", "-", dept.lower()).strip("-") or "dept"
    known = {r["username"]: r["full_name"] for r in q("SELECT DISTINCT username, full_name FROM fp_record WHERE dept_key=?", (slug,))}
    known[user] = name
    st.divider()
    render_embedded({"username": user, "role": role, "dept": dept, "dept_key": slug, "full_name": name,
                     "roster": list(known.items()), "is_head": head})


if __name__ == "__main__":
    main()
