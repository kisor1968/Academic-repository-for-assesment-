"""Departmental portal - grading."""
import re
from portal.config import DEFAULT_MARKS, GRADE_SCALE, PASS_PERCENT


# ======================================================================
# GRADING — Question normalisation and mark / grade calculations (pure functions, no Streamlit).
# ======================================================================
def natural_key(value):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(value))]


def normalize_question(q):
    q = dict(q)
    q.setdefault("type", "mcq")
    q["number"] = str(q.get("number") or q.get("id"))
    q["identifier"] = str(q.get("identifier") or "")
    q["max_marks"] = float(q.get("max_marks") or DEFAULT_MARKS.get(q["type"], 1.0))
    q.setdefault("options", [])
    q.setdefault("answer", "")
    q["co"] = str(q.get("co") or "")
    return q


def grade_for(percent):
    for lo, grade, desc in GRADE_SCALE:
        if percent >= lo:
            return grade, desc
    return "F", "Fail"


def totals(sub):
    paper = sub.get("paper", [])
    marks = sub.get("marks", {})
    max_total = sum(float(q["max_marks"]) for q in paper)
    got = 0.0
    for q in paper:
        got += min(float(marks.get(str(q["id"]), 0) or 0), float(q["max_marks"]))
    got = max(0.0, got)
    pct = got / max_total * 100 if max_total else 0.0
    grade, desc = grade_for(pct)
    return {
        "obtained": round(got, 2), "max": round(max_total, 2), "percent": round(pct, 2),
        "grade": grade, "grade_desc": desc, "passed": pct >= PASS_PERCENT,
    }


def norm_roll(roll):
    """Roll numbers are compared ignoring spaces and case."""
    return re.sub(r"\s+", "", str(roll)).upper()


# ---- Course Outcomes (CO): tagging and attainment ---------------------------------------------
_CO_RX = re.compile(r"\bCO\s*-?\s*(\d{1,2})\b", re.I)
CO_DEFAULT_CUTS = (50.0, 60.0, 70.0)      # % of students meeting the target for level 1 / 2 / 3


def _co_from_text(raw):
    tags = []
    raw = re.sub(r"\bCO\s*-?\s*(\d)", r"CO\1", str(raw or ""), flags=re.I)      # "CO 2" / "co-2" -> "CO2"
    for part in re.split(r"[,;/&\s]+", raw.strip()):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(?:CO)?-?(\d{1,2})", part, re.I)
        tags.append(f"CO{int(m.group(1))}" if m else part.upper())
    return tags


def co_tags(q, bank=None):
    """Course-outcome tags of a question: its CO field, else 'CO3'-style text in its identifier,
    else (for papers made before CO tagging existed) the same question in the current bank."""
    tags = _co_from_text(q.get("co")) or [f"CO{int(n)}" for n in _CO_RX.findall(str(q.get("identifier") or ""))]
    if not tags and bank:
        b = bank.get(q.get("id"))
        if b is not None and b is not q:
            tags = _co_from_text(b.get("co")) or [f"CO{int(n)}" for n in _CO_RX.findall(str(b.get("identifier") or ""))]
    return list(dict.fromkeys(tags))


def compute_co_attainment(subs, bank_questions=(), threshold=50.0, cuts=CO_DEFAULT_CUTS):
    """CO attainment from finalised submissions.
    A student MEETS the target for a CO when they score >= `threshold` % of the marks of the questions tagged
    with that CO. The CO level is 3 / 2 / 1 / 0 from the share of students who meet the target (cuts).
    Returns (rows, tagged_question_instances, all_question_instances)."""
    bank = {q.get("id"): q for q in bank_questions}
    c1, c2, c3 = sorted(float(c) for c in cuts)
    per, tagged, total = {}, 0, 0
    for sub in subs:
        if sub.get("status") != "finalized":
            continue
        marks = sub.get("marks", {})
        roll = norm_roll(sub.get("roll_no", ""))
        for q in sub.get("paper", []):
            total += 1
            tags = co_tags(q, bank)
            mx = float(q.get("max_marks") or 0)
            if not tags or mx <= 0:
                continue
            tagged += 1
            got = max(0.0, min(float(marks.get(str(q.get("id")), 0) or 0), mx))
            for t in tags:
                d = per.setdefault(t, {"qs": set(), "stud": {}})
                d["qs"].add(f"Q{q.get('number')}")
                g = d["stud"].setdefault(roll, [0.0, 0.0])
                g[0] += got
                g[1] += mx
    rows = []
    for t in sorted(per, key=natural_key):
        d = per[t]
        pcts = [g[0] / g[1] * 100 for g in d["stud"].values() if g[1] > 0]
        n = len(pcts)
        if not n:
            continue
        meeting = sum(p >= threshold for p in pcts)
        share = meeting / n * 100
        level = 3 if share >= c3 else 2 if share >= c2 else 1 if share >= c1 else 0
        rows.append({"CO": t, "Questions": ", ".join(sorted(d["qs"], key=natural_key)), "Students": n,
                     "Avg %": round(sum(pcts) / n, 1), "Students meeting target": meeting,
                     "% meeting target": round(share, 1), "Attainment level": level})
    return rows, tagged, total
