"""Departmental portal - ui."""
import inspect
import streamlit as st
import streamlit.components.v1 as components
import time
from portal.config import COPYRIGHT_YEAR, DEVELOPER_NAME, DEVELOPER_ROLE
from portal.translations_bn import BN
from portal.i18n import lang, tr, trf
from portal.storage_backends import backend, locked, now
from portal.theme import EXTRA_CSS, NEON_CSS, THREE_HERO

ss = st.session_state


# ======================================================================
# UI — Shared UI helpers: theme injection, hero banner, section banners, width kwargs.
# ======================================================================
# Streamlit renamed use_container_width -> width="stretch"; support both.
STRETCH = (
    {"width": "stretch"}
    if "width" in inspect.signature(st.button).parameters
    else {"use_container_width": True}
)


def apply_theme():
    # NEON_CSS already contains the cubes; EXTRA_CSS adds v2 widgets.
    st.markdown(NEON_CSS, unsafe_allow_html=True)
    st.markdown(EXTRA_CSS, unsafe_allow_html=True)
    if lang() == "bn":  # letter-spacing breaks Bengali conjuncts
        st.markdown("<style>h1,h2,h3,h4,h5,.stTabs [data-baseweb='tab']{letter-spacing:0 !important;}</style>", unsafe_allow_html=True)


def render_html(html, height):
    """Embed a small HTML/JS snippet. Uses st.iframe on new Streamlit, components.html on older versions."""
    if hasattr(st, "iframe"):
        st.iframe(html, height=height)
    else:
        components.html(html, height=height)


def render_hero(height=320):
    """Three.js banner."""
    html = ("<style>html,body{margin:0;height:100%;background:transparent;overflow:hidden}</style>"
            + THREE_HERO.replace("MOVE YOUR MOUSE · EXPLORE THE BRIDGE", tr("MOVE YOUR MOUSE · EXPLORE THE BRIDGE"))
            .replace("letter-spacing:4px", "letter-spacing:0" if lang() == "bn" else "letter-spacing:4px"))
    render_html(html, height)


def banner(title, subtitle=""):
    st.markdown(
        f"""
        <div style="padding:18px 22px;border-radius:20px;margin-bottom:10px;
             background:linear-gradient(120deg,rgba(255,46,151,.35),rgba(123,47,247,.35),rgba(0,229,255,.3));
             border:1px solid rgba(255,255,255,.25);box-shadow:0 14px 40px rgba(123,47,247,.45);
             transform:perspective(900px) rotateX(4deg);">
          <div style="font-family:Orbitron,sans-serif;font-size:1.5rem;font-weight:800;color:#fff;
               text-shadow:0 0 18px #ff2e97;">{title}</div>
          <div style="color:#d6f6ff;margin-top:4px;">{subtitle}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


# ---- page names (used for navigation + RBAC) ----
P_HOME = "🏠 Home"
P_TAKE = "📝 Take Assessment"
P_CARD = "🎓 My Report Card"
P_LOGIN = "🔐 Faculty Login"
P_MATERIALS = "📚 Study Materials"
P_UPLOAD = "📤 Upload Materials"
P_CREATOR = "✍️ Question Creator"
P_EVAL = "👨‍🏫 Evaluation"
P_ANALYTICS = "📊 Analytics"
P_ADMIN = "🛡️ Admin Console"
P_ACCOUNT = "⚙️ Account"

TEACHER_PAGES = {P_CREATOR, P_UPLOAD, P_EVAL, P_ANALYTICS}   # teacher/admin only
ADMIN_PAGES = {P_ADMIN}                             # admin only


def goto(page):
    """Request navigation on the next run (safe to call after the sidebar radio exists)."""
    st.session_state["_goto"] = page


def show_df(df, container=None):
    """Table with translated column headers (and PASS/FAIL, question-type values)."""
    d = df.rename(columns=lambda c: tr(c))
    for col in d.columns:
        if d[col].dtype == object:
            d[col] = d[col].map(lambda v: tr(v) if v in ("PASS", "FAIL", "MCQ", "SHORT", "LONG", "CODE") else v)
    # Marks are displayed to one decimal place; stored/calculated values remain unchanged.
    marks_columns = [c for c in d.columns if str(c).strip().lower() in
                     {"marks", "max", "obtained", "marks awarded", "পূর্ণমান", "নম্বর", "প্রাপ্ত নম্বর"}]
    number_config = {c: st.column_config.NumberColumn(format="%.1f") for c in marks_columns}
    (container or st).dataframe(d, hide_index=True, column_config=number_config or None)

P_TESTS = "🧪 Tests"
P_ROSTER = "👥 Students"
TEACHER_PAGES |= {P_TESTS, P_ROSTER}

P_FAQ = "❓ FAQ"
P_REVIEWS = "⭐ Reviews & Feedback"

P_LIBRARY = "📖 Department Library"
P_SURVEY = "📋 Feedback Survey"
P_NAAC = "📑 NAAC Evidence"
P_LOCKER = "🗄️ Evidence Locker"
P_LAB = "📋 Attendance"
TEACHER_PAGES.add(P_NAAC)
TEACHER_PAGES.add(P_LOCKER)
TEACHER_PAGES.add(P_LAB)
P_FACULTY = "👤 Faculty Profile"
TEACHER_PAGES.add(P_FACULTY)
P_ERP = "🏫 College ERP"
TEACHER_PAGES.add(P_ERP)
P_NOTICES = "📌 Notice Board"
for _en, _bn in {
    "📌 Notice Board": "📌 নোটিশ বোর্ড",
    "Announcements, exam dates and deadlines": "ঘোষণা, পরীক্ষার তারিখ ও শেষ সময়সীমা",
    "➕ Post a notice": "➕ নোটিশ দিন",
    "Title": "শিরোনাম",
    "Notice": "নোটিশ",
    "Show until (optional)": "কবে পর্যন্ত দেখাবে (ঐচ্ছিক)",
    "Pin to the top": "সবার উপরে রাখুন",
    "Post notice": "নোটিশ প্রকাশ করুন",
    "Enter both a title and the notice.": "শিরোনাম ও নোটিশ দুটিই লিখুন।",
    "Notice posted.": "নোটিশ প্রকাশিত হয়েছে।",
    "No notices at present.": "এখন কোনো নোটিশ নেই।",
    "Posted": "প্রকাশিত",
    "Show until": "দেখানো হবে",
    "Expired": "মেয়াদ শেষ",
    "Confirm deletion": "মুছে ফেলা নিশ্চিত করুন",
    "🗑️ Delete": "🗑️ মুছুন",
}.items():
    BN.setdefault(_en, _bn)
BN.update({
    "🏫 College ERP": "🏫 কলেজ ইআরপি",
    "UG/PG enrolment and CBCS/NEP results": "ইউজি/পিজি ভর্তি এবং CBCS/NEP ফলাফল",
    "College ERP is not available: {0}": "কলেজ ইআরপি পাওয়া যাচ্ছে না: {0}",
})
BN.update({
    "👤 Faculty Profile": "👤 শিক্ষক প্রোফাইল",
    "Publications, seminars attended, projects and more": "প্রকাশনা, সেমিনারে অংশগ্রহণ, প্রকল্প ও আরও অনেক কিছু",
    "Faculty Profile is not available: {0}": "শিক্ষক প্রোফাইল পাওয়া যাচ্ছে না: {0}",
    "Add faculty_profile.py next to this file and psycopg2-binary, openpyxl and reportlab to requirements.txt.":
        "এই ফাইলের পাশে faculty_profile.py রাখুন এবং requirements.txt-এ psycopg2-binary, openpyxl ও reportlab যোগ করুন।",
})


VISITOR_KEY = "stats/visitors"


@locked
def _visitor_hit():
    """Add one visit to the stored counter (total + per day, last 60 days kept) and return the record."""
    b = backend()
    d = b.get(VISITOR_KEY, None) or {}
    today = now().strftime("%Y-%m-%d")
    days = dict(d.get("days") or {})
    days[today] = int(days.get(today, 0)) + 1
    d = {"total": int(d.get("total", 0)) + 1, "since": d.get("since") or today, "days": dict(sorted(days.items())[-60:])}
    b.put(VISITOR_KEY, d)
    return d


def visitor_stats():
    """(total visits, visits today) or None. A visit is counted once for every new browser session; the numbers are kept in the
    database. Between counts the values are cached for 5 minutes so that ordinary clicks cause no extra database requests."""
    try:
        cached = ss.get("_visitors")
        if cached is None:
            d = _visitor_hit()                                      # first run of this browser session = one visit
        elif time.time() - cached[0] > 300:
            d = backend().get(VISITOR_KEY, None) or {}
        else:
            return cached[1], cached[2]
        today = int((d.get("days") or {}).get(now().strftime("%Y-%m-%d"), 0))
        ss["_visitors"] = (time.time(), int(d.get("total", 0)), today)
        return ss["_visitors"][1], today
    except Exception:
        return None                                                 # the counter must never break a page


_VISITOR_CSS = """<style>
@import url('https://fonts.googleapis.com/css2?family=Playfair+Display:wght@900&family=Source+Sans+3:wght@600;700&display=swap');
.visitor-card{max-width:340px;margin:14px auto 8px;padding:10px 10px 9px;text-align:center;border-radius:16px;
background:linear-gradient(135deg,#0d1636 0%,#142457 50%,#1d3575 100%);border:1px solid #35519c;
box-shadow:0 8px 20px rgba(0,0,0,.28);font-family:'Source Sans 3','Source Sans Pro',sans-serif}
.visitor-title{color:#bfe6ff;font-size:11px;font-weight:700;letter-spacing:2px;line-height:1.2}
.visitor-digits{display:flex;justify-content:center;gap:4px;margin:7px 0 6px;direction:ltr}
.visitor-digit{width:26px;height:36px;line-height:33px;border-radius:6px;color:#f7c93e;
font-family:'Playfair Display',Georgia,serif;font-size:21px;font-weight:900;
background:linear-gradient(180deg,#223a7a 0%,#1d326b 49%,#0b1433 50%,#14234f 100%);
border-top:1px solid #4766b8;box-shadow:inset 0 -3px 0 #060b20,0 2px 4px rgba(0,0,0,.3)}
.visitor-thanks{color:#e6ecff;font-size:12px;font-weight:600;line-height:1.35}
</style>"""


def _visitor_card(total):
    """The total number of visits as a green card with one tile per digit (at least six)."""
    digits = "".join(f"<span class='visitor-digit'>{d}</span>" for d in f"{total:06d}")
    return (f"{_VISITOR_CSS}<div class='visitor-card'><div class='visitor-title'>👁️ {tr('VISITORS')}</div>"
            f"<div class='visitor-digits' role='img' aria-label='{total}'>{digits}</div>"
            f"<div class='visitor-thanks'>{tr('Thank you for visiting Academia!')}</div></div>")


def render_footer():
    """The visitor counter card and the copyright line, shown at the bottom of every page."""
    stats = visitor_stats()
    if stats:
        st.markdown(_visitor_card(stats[0]), unsafe_allow_html=True)
    st.markdown(
        "<div class='site-footer'>"
        + trf("© {0} {1}. All rights reserved.", COPYRIGHT_YEAR, DEVELOPER_NAME, DEVELOPER_ROLE, )
        + "</div>",
        unsafe_allow_html=True,
    )
