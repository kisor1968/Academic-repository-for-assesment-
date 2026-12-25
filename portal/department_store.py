"""Departmental portal - department store."""
import hashlib
import json
import mimetypes
import re
import secrets
from datetime import timedelta
from pathlib import Path
from portal.config import BASE_DIR, DEFAULT_LIBRARY_SETTINGS, PIN_ITERATIONS
from portal.grading import natural_key, norm_roll, normalize_question
from portal.storage_backends import _LOCK, backend, now, now_str, parse_dt, slugify


# ====================================================================== department store
DEPT_CODES = {"physical-education": "PED"}   # would otherwise clash with Physics


class DeptStore:
    """Questions, submissions, uploads and report cards of ONE department."""

    def __init__(self, dept):
        self.dept = dept
        self.slug = slugify(dept)
        self.b = backend()
        self._qkey = f"departments/{self.slug}/questions"
        self._sprefix = f"departments/{self.slug}/submissions/"
        self._fprefix = f"departments/{self.slug}/"
        self._mprefix = f"departments/{self.slug}/materials/"
        self._eprefix = f"departments/{self.slug}/evidence/"
        self._miprefix = f"departments/{self.slug}/material_indexes/"
        self._mgprefix = f"departments/{self.slug}/material_guides/"
        self._tprefix = f"departments/{self.slug}/tests/"
        self._aprefix = f"departments/{self.slug}/attempts/"
        self._rkey = f"departments/{self.slug}/roster"

    # ---------------- questions ----------------
    def raw_questions(self):
        raw = self.b.get(self._qkey, None)
        if raw is None:
            raw = []
            legacy = BASE_DIR / "question.json"      # one-time import of the old Physics bank
            if self.slug == "physics" and legacy.exists():
                try:
                    raw = json.loads(legacy.read_text(encoding="utf-8"))
                    self.b.put(self._qkey, raw)
                except (OSError, json.JSONDecodeError):
                    raw = []
        return raw

    def questions(self):
        qs = [normalize_question(q) for q in self.raw_questions()]
        return sorted(qs, key=lambda q: natural_key(q["number"]))

    def save_questions(self, questions):
        self.b.put(self._qkey, questions)

    def number_exists(self, number, exclude_id=None):
        return any(
            q["number"].strip().lower() == str(number).strip().lower() and q["id"] != exclude_id
            for q in self.questions()
        )

    def free_number(self, preferred=None):
        taken = {q["number"].strip().lower() for q in self.questions()}
        if preferred and str(preferred).lower() not in taken:
            return str(preferred)
        n = 1
        while str(n) in taken:
            n += 1
        return str(n)

    def add_question(self, q):
        with _LOCK:
            qs = self.raw_questions()
            q = dict(q)
            q["id"] = max([x.get("id", 0) for x in qs], default=0) + 1
            qs.append(q)
            self.save_questions(qs)
            return q["id"]

    # ---------------- submissions (one document each) ----------------
    def submissions(self):
        subs = [d for _, d in self.b.docs(self._sprefix)]
        return sorted(subs, key=lambda s: natural_key(s["submission_id"]))

    def get_submission(self, sub_id):
        return self.b.get(self._sprefix + sub_id, None)

    def add_submission(self, sub):
        with _LOCK:
            seq = max([int(k.rsplit("-", 1)[-1]) for k in self.b.keys(self._sprefix)], default=0) + 1
            sid = f"{DEPT_CODES.get(self.slug, self.slug[:3].upper())}-{seq:04d}"
            sub = dict(sub)
            sub["submission_id"] = sid
            self.b.put(self._sprefix + sid, sub)
            return sid

    def update_submission(self, sub_id, updates):
        with _LOCK:
            sub = self.get_submission(sub_id)
            if sub is None:
                return None
            sub.update(updates)
            self.b.put(self._sprefix + sub_id, sub)
            return sub

    def delete_submission(self, sub_id):
        with _LOCK:
            sub = self.get_submission(sub_id)
            if sub is None:
                return
            for ans in sub.get("answers", {}).values():
                for f in ans.get("files", {}).values():
                    if self._safe_rel(f.get("path", "")):
                        self.b.delete_file(self._fprefix + f["path"])
            self.b.delete_file(f"{self._fprefix}reports/{sub_id}.pdf")
            if sub.get("test_id"):                      # clear the attempt too, so the student can take the test again
                self.b.delete(self._akey(sub["test_id"], sub["roll_no"]))
            self.b.delete(self._sprefix + sub_id)

    # ---------------- uploads & report cards ----------------
    @staticmethod
    def _safe_rel(rel):
        return bool(rel) and rel.startswith("uploads/") and ".." not in rel and "\\" not in rel

    def save_upload(self, sub_id, qid, slot, filename, data):
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)[-80:]
        rel = f"uploads/{sub_id}_Q{qid}_{slot}_{secrets.token_hex(3)}_{safe}"
        ctype = mimetypes.guess_type(safe)[0] or "application/octet-stream"
        self.b.put_file(self._fprefix + rel, data, ctype)
        return rel

    def read_upload(self, rel):
        """Bytes of a stored upload, or None (also None for any path outside this department's uploads)."""
        return self.b.get_file(self._fprefix + rel) if self._safe_rel(rel) else None

    def save_report(self, sub_id, pdf_bytes):
        self.b.put_file(f"{self._fprefix}reports/{sub_id}.pdf", pdf_bytes, "application/pdf")

    def load_report(self, sub_id):
        return self.b.get_file(f"{self._fprefix}reports/{sub_id}.pdf")

    # ---------------- study materials: documents + files, one folder tree per department ----------------
    def materials(self):
        items = [d for _, d in self.b.docs(self._mprefix)]
        return sorted(items, key=lambda m: m["uploaded_at"], reverse=True)

    def get_material(self, mid):
        return self.b.get(self._mprefix + mid, None)

    def add_material(self, meta, filename, data):
        """Save one file under departments/<dept>/materials/<category>/ and register it. Returns its id."""
        with _LOCK:
            seq = max([int(k.rsplit("-", 1)[-1]) for k in self.b.keys(self._mprefix)], default=0) + 1
            mid = f"MAT-{seq:04d}"
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)[-90:]
            rel = f"materials/{meta['category']}/{mid}_{safe}"
            self.b.put_file(self._fprefix + rel, data, mimetypes.guess_type(safe)[0] or "application/octet-stream")
            doc = {**meta, "id": mid, "filename": Path(filename).name, "path": rel,
                   "size": len(data), "uploaded_at": now_str()}
            self.b.put(self._mprefix + mid, doc)
            return mid

    def add_material_link(self, meta, url, user_name=""):
        """Register an external (Google Drive etc.) link only — no file bytes in Supabase Storage."""
        url = (url or "").strip()
        if not url.startswith("http://") and not url.startswith("https://"):
            raise ValueError("invalid url")
        with _LOCK:
            seq = max([int(k.rsplit("-", 1)[-1]) for k in self.b.keys(self._mprefix)], default=0) + 1
            mid = f"MAT-{seq:04d}"
            doc = {
                **meta,
                "id": mid,
                "filename": "",
                "path": "",
                "external_url": url,
                "storage": "external",
                "size": 0,
                "uploaded_at": now_str(),
                "uploaded_by": user_name or meta.get("uploaded_by") or "",
            }
            self.b.put(self._mprefix + mid, doc)
            return mid

    def update_material(self, mid, updates):
        with _LOCK:
            m = self.get_material(mid)
            if m is None:
                return None
            m.update({k: v for k, v in updates.items() if k in ("title", "subject", "semester", "description")})
            self.b.put(self._mprefix + mid, m)
            return m

    def delete_material(self, mid):
        with _LOCK:
            m = self.get_material(mid)
            if m is None:
                return
            if m.get("path", "").startswith("materials/") and ".." not in m["path"]:
                self.b.delete_file(self._fprefix + m["path"])
            self.b.delete(self._mprefix + mid)
            self.delete_material_index(mid)
            self.delete_material_guides(mid)

    def read_material(self, mid):
        """File bytes of a material (None if missing or the stored path is unsafe)."""
        m = self.get_material(mid)
        if not m or not m.get("path", "").startswith("materials/") or ".." in m["path"]:
            return None
        return self.b.get_file(self._fprefix + m["path"])

    def material_link(self, mid, expires=3600):
        """Temporary link that opens the stored file in a new browser tab (None on local disk or on any problem)."""
        m = self.get_material(mid)
        if not m or not m.get("path", "").startswith("materials/") or ".." in m["path"]:
            return None
        make = getattr(self.b, "signed_url", None)
        try:
            return make(self._fprefix + m["path"], expires) if make else None
        except Exception:
            return None

    # ---------------- Evidence Locker: documents behind the department's accreditation claims ----------------
    @staticmethod
    def _safe_evd(rel):
        return bool(rel) and rel.startswith("evidence/") and ".." not in rel and "\\" not in rel

    def evidence_items(self):
        return sorted([d for _, d in self.b.docs(self._eprefix)], key=lambda e: e.get("uploaded_at", ""), reverse=True)

    def get_evidence(self, eid):
        return self.b.get(self._eprefix + eid, None)

    def _evidence_put(self, eid, filename, data):
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)[-90:]
        rel = f"evidence/{eid}/{secrets.token_hex(3)}_{safe}"
        self.b.put_file(self._fprefix + rel, data, mimetypes.guess_type(safe)[0] or "application/octet-stream")
        return {"name": Path(filename).name, "path": rel, "size": len(data)}

    def add_evidence(self, meta, files, user_name=""):
        """meta: title, year, doc_type, tags, activity_date, description, link.  files: [(filename, bytes)].  Returns the new id."""
        with _LOCK:
            seq = max([int(k.rsplit("-", 1)[-1]) for k in self.b.keys(self._eprefix)], default=0) + 1
            eid = f"EVD-{seq:04d}"
            stored = []
            try:
                for name, data in files:
                    stored.append(self._evidence_put(eid, name, data))
            except Exception:
                for f in stored:                       # do not leave half an upload behind
                    try:
                        self.b.delete_file(self._fprefix + f["path"])
                    except Exception:
                        pass
                raise
            self.b.put(self._eprefix + eid, {**meta, "id": eid, "files": stored, "uploaded_by": user_name, "uploaded_at": now_str()})
            return eid

    def update_evidence(self, eid, updates, new_files=(), remove_paths=()):
        with _LOCK:
            e = self.get_evidence(eid)
            if e is None:
                return None
            for k in ("title", "tags", "year", "doc_type", "activity_date", "description", "link", "ocr_text"):
                if k in updates:
                    e[k] = updates[k]
            for p in remove_paths:
                for f in list(e.get("files", [])):
                    if f["path"] == p and self._safe_evd(p):
                        self.b.delete_file(self._fprefix + p)
                        e["files"].remove(f)
            for name, data in new_files:
                e.setdefault("files", []).append(self._evidence_put(eid, name, data))
            self.b.put(self._eprefix + eid, e)
            return e

    def delete_evidence(self, eid):
        with _LOCK:
            e = self.get_evidence(eid)
            if e is None:
                return
            for f in e.get("files", []):
                if self._safe_evd(f.get("path")):
                    self.b.delete_file(self._fprefix + f["path"])
            self.b.delete(self._eprefix + eid)

    def read_evidence_file(self, rel):
        return self.b.get_file(self._fprefix + rel) if self._safe_evd(rel) else None

    def evidence_file_link(self, rel, expires=3600):
        """Temporary link to open one stored file (None on local disk or on any problem)."""
        make = getattr(self.b, "signed_url", None)
        if not make or not self._safe_evd(rel):
            return None
        try:
            return make(self._fprefix + rel, expires)
        except Exception:
            return None

    # ---------------- material search indexes & cached AI study guides ----------------
    def material_index(self, mid):
        return self.b.get(self._miprefix + mid, None)

    def all_material_indexes(self):
        out = {}
        for k, doc in self.b.docs(self._miprefix):
            mid = k.rsplit("/", 1)[-1]
            if doc:
                out[mid] = doc
        return out

    def save_material_index(self, mid, index_doc):
        self.b.put(self._miprefix + mid, index_doc)

    def delete_material_index(self, mid):
        self.b.delete(self._miprefix + mid)

    def study_guide(self, mid, guide_key):
        return self.b.get(f"{self._mgprefix}{mid}__{guide_key}", None)

    def save_study_guide(self, mid, guide_key, guide_doc):
        self.b.put(f"{self._mgprefix}{mid}__{guide_key}", guide_doc)

    def delete_material_guides(self, mid):
        prefix = f"{self._mgprefix}{mid}__"
        for k in self.b.keys(self._mgprefix):
            if k.startswith(prefix):
                self.b.delete(k)

    # ---------------- tests (named assessments with a window, timer and question selection) ----------------
    def tests(self):
        return sorted([d for _, d in self.b.docs(self._tprefix)], key=lambda t: t["created_at"], reverse=True)

    def get_test(self, tid):
        return self.b.get(self._tprefix + tid, None)

    def add_test(self, meta):
        with _LOCK:
            seq = max([int(k.rsplit("-", 1)[-1]) for k in self.b.keys(self._tprefix)], default=0) + 1
            tid = f"T-{seq:04d}"
            self.b.put(self._tprefix + tid, {**meta, "id": tid, "created_at": now_str()})
            return tid

    def update_test(self, tid, meta):
        with _LOCK:
            t = self.get_test(tid)
            if t is None:
                return None
            t.update(meta)
            self.b.put(self._tprefix + tid, t)
            return t

    def delete_test(self, tid):
        self.b.delete(self._tprefix + tid)

    # ---------------- class roster (students who may log in with roll number + PIN) ----------------
    norm_roll = staticmethod(norm_roll)

    def roster(self):
        return self.b.get(self._rkey, {}) or {}

    def has_roster(self):
        return bool(self.roster())

    def import_students(self, rows, reset_existing=False):
        """rows: [{roll, name, semester}]. New students get a random 6-digit PIN (returned ONCE, stored hashed)."""
        with _LOCK:
            r, creds, updated = self.roster(), [], 0
            for row in rows:
                key, name = norm_roll(row["roll"]), row["name"].strip()
                if not key or not name:
                    continue
                if key in r and not reset_existing:
                    r[key].update(name=name, semester=row.get("semester", ""))
                    updated += 1
                    continue
                pin = f"{secrets.randbelow(10 ** 6):06d}"
                r[key] = {"roll": row["roll"].strip(), "name": name, "semester": row.get("semester", ""),
                          "pin": _pin_hash(pin), "created": now_str()}
                creds.append({"roll": r[key]["roll"], "name": name, "pin": pin})
            self.b.put(self._rkey, r)
            return creds, updated

    def reset_student_pin(self, key):
        with _LOCK:
            r = self.roster()
            if key not in r:
                return None
            pin = f"{secrets.randbelow(10 ** 6):06d}"
            r[key]["pin"] = _pin_hash(pin)
            self.b.put(self._rkey, r)
            return pin

    def delete_student(self, key):
        with _LOCK:
            r = self.roster()
            r.pop(key, None)
            self.b.put(self._rkey, r)

    def clear_roster(self):
        self.b.delete(self._rkey)


    # ---------------- departmental library ----------------
    def _lib_key(self, name):
        return f"departments/{self.slug}/library/{name}"

    def library_settings(self):
        s = dict(DEFAULT_LIBRARY_SETTINGS)
        stored = self.b.get(self._lib_key("settings"), {}) or {}
        s.update(stored)
        clash = self.slug in DEPT_CODES and s.get("accession_prefix") in ("PHY-", "PHYSIC-")
        if not s.get("accession_prefix") or clash:
            s["accession_prefix"] = DEPT_CODES.get(self.slug, self.slug.upper()[:6]) + "-"
        return s

    def save_library_settings(self, settings):
        self.b.put(self._lib_key("settings"), settings)

    def library_catalogue(self):
        return self.b.get(self._lib_key("catalogue"), []) or []

    def save_library_catalogue(self, books):
        self.b.put(self._lib_key("catalogue"), books)

    def library_issues(self):
        return self.b.get(self._lib_key("issues"), []) or []

    def save_library_issues(self, issues):
        self.b.put(self._lib_key("issues"), issues)

    def next_accession_no(self):
        settings = self.library_settings()
        prefix = settings["accession_prefix"]
        books = self.library_catalogue()
        nums = []
        for b in books:
            acc = str(b.get("accession_no") or "")
            if acc.upper().startswith(prefix.upper()):
                tail = acc[len(prefix):]
                if tail.isdigit():
                    nums.append(int(tail))
        n = (max(nums) + 1) if nums else 1
        return f"{prefix}{n:04d}"

    def add_book(self, book, user_name=""):
        with _LOCK:
            books = self.library_catalogue()
            acc = (book.get("accession_no") or "").strip()
            if not acc:
                acc = self.next_accession_no()
            if any(str(b.get("accession_no", "")).upper() == acc.upper() for b in books):
                return None, "Accession number already exists."
            copies = max(1, int(book.get("copies_total") or 1))
            rec = {
                "id": max([b.get("id", 0) for b in books], default=0) + 1,
                "accession_no": acc,
                "title": (book.get("title") or "").strip(),
                "author": (book.get("author") or "").strip(),
                "publisher": (book.get("publisher") or "").strip(),
                "year": str(book.get("year") or "").strip(),
                "isbn": (book.get("isbn") or "").strip(),
                "category": book.get("category") or "General",
                "copies_total": copies,
                "copies_available": copies,
                "location": (book.get("location") or "").strip(),
                "linked_material_id": (book.get("linked_material_id") or "").strip(),
                "status": "available",
                "added_at": now_str(),
                "added_by": user_name or "",
            }
            if not rec["title"]:
                return None, "Title is required."
            books.append(rec)
            self.save_library_catalogue(books)
            return rec, None

    def update_book(self, book_id, updates):
        with _LOCK:
            books = self.library_catalogue()
            for i, b in enumerate(books):
                if b.get("id") == book_id:
                    old_total = int(b.get("copies_total") or 1)
                    old_avail = int(b.get("copies_available") or 0)
                    on_loan = old_total - old_avail
                    new_total = int(updates.get("copies_total", old_total) or old_total)
                    new_total = max(on_loan, new_total)
                    b = dict(b)
                    for k in ("title", "author", "publisher", "year", "isbn", "category", "location", "status", "linked_material_id"):
                        if k in updates:
                            b[k] = updates[k]
                    b["copies_total"] = new_total
                    b["copies_available"] = new_total - on_loan
                    books[i] = b
                    self.save_library_catalogue(books)
                    return b
            return None

    def withdraw_book(self, book_id):
        return self.update_book(book_id, {"status": "withdrawn"})

    def issue_book(self, book_id, member_type, member_id, member_name, issued_by="", notes="", due_days=None):
        with _LOCK:
            settings = self.library_settings()
            books = self.library_catalogue()
            issues = self.library_issues()
            book = next((b for b in books if b.get("id") == book_id), None)
            if not book:
                return None, "Book not found."
            if book.get("status") == "withdrawn":
                return None, "Book is withdrawn."
            if int(book.get("copies_available") or 0) < 1:
                return None, "No available copies of this book."
            mid = str(member_id).strip()
            active = [i for i in issues if i.get("status") == "issued"
                      and str(i.get("member_id", "")).strip().upper() == mid.upper()
                      and i.get("member_type") == member_type]
            if len(active) >= int(settings.get("max_books_per_member") or 3):
                return None, "Member already has the maximum number of books on loan."
            days = int(due_days if due_days is not None else settings.get("loan_days") or 14)
            due = now() + timedelta(days=days)
            issue = {
                "id": secrets.token_hex(8),
                "book_id": book_id,
                "accession_no": book.get("accession_no"),
                "title": book.get("title"),
                "member_type": member_type,
                "member_id": mid,
                "member_name": (member_name or "").strip(),
                "issued_at": now_str(),
                "due_at": due.strftime("%Y-%m-%d %H:%M:%S"),
                "returned_at": None,
                "renewals": 0,
                "fine_amount": 0.0,
                "fine_paid": 0.0,
                "status": "issued",
                "issued_by": issued_by or "",
                "notes": (notes or "").strip(),
            }
            for i, b in enumerate(books):
                if b.get("id") == book_id:
                    b = dict(b)
                    b["copies_available"] = max(0, int(b.get("copies_available") or 0) - 1)
                    books[i] = b
                    break
            issues.append(issue)
            self.save_library_catalogue(books)
            self.save_library_issues(issues)
            return issue, None

    def _fine_for_issue(self, issue, settings=None):
        settings = settings or self.library_settings()
        if issue.get("status") != "issued":
            return float(issue.get("fine_amount") or 0)
        due = parse_dt(issue.get("due_at"))
        if not due:
            return 0.0
        days = max(0, (now().date() - due.date()).days)
        return round(days * float(settings.get("fine_per_day") or 0), 2)

    def return_book(self, issue_id, mark_lost=False):
        with _LOCK:
            settings = self.library_settings()
            books = self.library_catalogue()
            issues = self.library_issues()
            issue = next((i for i in issues if i.get("id") == issue_id), None)
            if not issue or issue.get("status") != "issued":
                return None, "Issue record not found or already closed."
            issue = dict(issue)
            fine = self._fine_for_issue(issue, settings)
            if mark_lost:
                issue["status"] = "lost"
                issue["returned_at"] = now_str()
                issue["fine_amount"] = max(fine, float(settings.get("fine_per_day") or 0) * 30)
            else:
                issue["status"] = "returned"
                issue["returned_at"] = now_str()
                issue["fine_amount"] = fine
                for i, b in enumerate(books):
                    if b.get("id") == issue.get("book_id"):
                        b = dict(b)
                        b["copies_available"] = min(
                            int(b.get("copies_total") or 1),
                            int(b.get("copies_available") or 0) + 1,
                        )
                        books[i] = b
                        break
            for i, x in enumerate(issues):
                if x.get("id") == issue_id:
                    issues[i] = issue
                    break
            self.save_library_catalogue(books)
            self.save_library_issues(issues)
            return issue, None

    def renew_book(self, issue_id):
        with _LOCK:
            settings = self.library_settings()
            issues = self.library_issues()
            issue = next((i for i in issues if i.get("id") == issue_id), None)
            if not issue or issue.get("status") != "issued":
                return None, "Issue record not found or already closed."
            if int(issue.get("renewals") or 0) >= int(settings.get("renewal_limit") or 0):
                return None, "Renewal limit reached."
            issue = dict(issue)
            due = parse_dt(issue.get("due_at")) or now()
            base = max(due, now())
            new_due = base + timedelta(days=int(settings.get("loan_days") or 14))
            issue["due_at"] = new_due.strftime("%Y-%m-%d %H:%M:%S")
            issue["renewals"] = int(issue.get("renewals") or 0) + 1
            for i, x in enumerate(issues):
                if x.get("id") == issue_id:
                    issues[i] = issue
                    break
            self.save_library_issues(issues)
            return issue, None

    def pay_fine(self, issue_id, amount):
        with _LOCK:
            issues = self.library_issues()
            issue = next((i for i in issues if i.get("id") == issue_id), None)
            if not issue:
                return None, "Issue record not found."
            issue = dict(issue)
            paid = float(issue.get("fine_paid") or 0) + max(0.0, float(amount))
            issue["fine_paid"] = round(paid, 2)
            if issue.get("status") == "issued":
                issue["fine_amount"] = self._fine_for_issue(issue)
            for i, x in enumerate(issues):
                if x.get("id") == issue_id:
                    issues[i] = issue
                    break
            self.save_library_issues(issues)
            return issue, None

    def member_active_loans(self, member_type, member_id):
        mid = str(member_id).strip().upper()
        return [
            i for i in self.library_issues()
            if i.get("status") == "issued"
            and i.get("member_type") == member_type
            and str(i.get("member_id", "")).strip().upper() == mid
        ]


    # ---------------- library scanned documents (old paper registers) ----------------
    def _lib_doc_prefix(self):
        return f"departments/{self.slug}/library/docs/"

    def library_documents(self):
        items = [d for _, d in self.b.docs(self._lib_doc_prefix())]
        return sorted(items, key=lambda m: m.get("uploaded_at") or "", reverse=True)

    def get_library_document(self, did):
        return self.b.get(self._lib_doc_prefix() + did, None)

    def add_library_document(self, meta, filename, data, user_name=""):
        """Store a scanned register / photo under departments/<dept>/library/files/ and register metadata."""
        with _LOCK:
            keys = self.b.keys(self._lib_doc_prefix())
            seq = 1
            for k in keys:
                tail = k.rsplit("/", 1)[-1]
                if tail.startswith("DOC-"):
                    try:
                        seq = max(seq, int(tail.split("-", 1)[1]) + 1)
                    except ValueError:
                        pass
            did = f"DOC-{seq:04d}"
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)[-90:]
            rel = f"library/files/{did}_{safe}"
            self.b.put_file(self._fprefix + rel, data, mimetypes.guess_type(safe)[0] or "application/octet-stream")
            doc = {
                **meta,
                "id": did,
                "filename": Path(filename).name,
                "path": rel,
                "size": len(data),
                "uploaded_at": now_str(),
                "uploaded_by": user_name or "",
            }
            self.b.put(self._lib_doc_prefix() + did, doc)
            return did

    def add_library_document_link(self, meta, url, user_name=""):
        """Register external Drive link for a scanned register — no file in Supabase Storage."""
        url = (url or "").strip()
        if not url.startswith("http://") and not url.startswith("https://"):
            raise ValueError("invalid url")
        with _LOCK:
            keys = self.b.keys(self._lib_doc_prefix())
            seq = 1
            for k in keys:
                tail = k.rsplit("/", 1)[-1]
                if tail.startswith("DOC-"):
                    try:
                        seq = max(seq, int(tail.split("-", 1)[1]) + 1)
                    except ValueError:
                        pass
            did = f"DOC-{seq:04d}"
            doc = {
                **meta,
                "id": did,
                "filename": "",
                "path": "",
                "external_url": url,
                "storage": "external",
                "size": 0,
                "uploaded_at": now_str(),
                "uploaded_by": user_name or "",
            }
            self.b.put(self._lib_doc_prefix() + did, doc)
            return did

    def delete_library_document(self, did):
        with _LOCK:
            m = self.get_library_document(did)
            if m is None:
                return
            if m.get("path", "").startswith("library/files/") and ".." not in m["path"]:
                self.b.delete_file(self._fprefix + m["path"])
            self.b.delete(self._lib_doc_prefix() + did)

    def read_library_document(self, did):
        m = self.get_library_document(did)
        if not m or not m.get("path", "").startswith("library/files/") or ".." in m["path"]:
            return None
        return self.b.get_file(self._fprefix + m["path"])

    def library_document_link(self, did, expires=3600):
        m = self.get_library_document(did)
        if not m or not m.get("path", "").startswith("library/files/") or ".." in m["path"]:
            return None
        make = getattr(self.b, "signed_url", None)
        try:
            return make(self._fprefix + m["path"], expires) if make else None
        except Exception:
            return None

    # ---------------- attempts (start time of a timed test, so a refresh cannot restart the clock) ----------------
    # ---------------- structured feedback survey (anonymous) + action taken ----------------
    def feedback_responses(self):
        """[(key, response)] newest first."""
        return sorted(self.b.docs(f"departments/{self.slug}/feedback/"), key=lambda kv: kv[0], reverse=True)

    def add_feedback(self, resp):
        key = f"departments/{self.slug}/feedback/{now():%Y%m%d%H%M%S%f}-{secrets.token_hex(2)}"
        with _LOCK:
            self.b.put(key, resp)
        return key

    def delete_feedback(self, key):
        if key.startswith(f"departments/{self.slug}/feedback/"):
            self.b.delete(key)

    def feedback_actions(self):
        return self.b.get(f"departments/{self.slug}/feedback_actions", []) or []

    def save_feedback_actions(self, notes):
        self.b.put(f"departments/{self.slug}/feedback_actions", notes)

    def _akey(self, tid, roll):
        return f"{self._aprefix}{tid}__{slugify(roll)}"

    def get_attempt(self, tid, roll):
        return self.b.get(self._akey(tid, roll), None)

    def start_attempt(self, tid, roll):
        with _LOCK:
            a = self.get_attempt(tid, roll)
            if a is None:
                a = {"test_id": tid, "roll": roll, "started_at": now_str()}
                self.b.put(self._akey(tid, roll), a)
            return a

    def submission_for(self, tid, roll):
        n = norm_roll(roll)
        return next((s for s in self.submissions() if s.get("test_id") == tid and norm_roll(s["roll_no"]) == n), None)


def _pin_hash(pin):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, PIN_ITERATIONS)
    return {"salt": salt.hex(), "hash": digest.hex(), "iterations": PIN_ITERATIONS}
