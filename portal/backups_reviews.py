"""Departmental portal - backups reviews."""
import gzip
import json
import re
import secrets
import streamlit as st
from datetime import datetime
from datetime import timedelta
from portal.config import BACKUP_EVERY_HOURS, KEEP_BACKUPS
from portal.storage_backends import StorageError, _LOCK, backend, locked, now, now_str


# ====================================================================== automatic backups
BACKUP_PREFIX = "backups/"


def _backup_info(key):
    m = re.match(r"backups/(\d{8})-(\d{6})-(.+)$", key)
    if not m:
        return None
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"), m.group(3)


def list_backups():
    """[(key, created datetime, kind)] newest first."""
    out = []
    for k in backend().keys(BACKUP_PREFIX):
        info = _backup_info(k)
        if info:
            out.append((k, info[0], info[1]))
    return sorted(out, key=lambda x: x[1], reverse=True)


def load_backup(key):
    """The full snapshot {"created", "kind", "count", "docs"} wherever it is kept (database row, second storage or Google Drive copy)."""
    b = backend()
    snap = b.get(key, None)
    if snap and snap.get("external"):
        stores = [getattr(b, "second", None), getattr(b, "mirror", None)]
        if snap.get("store") == "mirror":
            stores.reverse()
        raw = None
        for st_ in stores:
            if st_ is None:
                continue
            try:
                raw = st_.get_file(snap["external"])
            except Exception:
                raw = None
            if raw is not None:
                break
        if raw is None:
            raise StorageError("This backup file is stored outside the database (second storage or Google Drive), which is not reachable or no longer holds it.")
        snap = json.loads(gzip.decompress(raw).decode("utf-8"))
    return snap


def _delete_backup(key):
    b = backend()
    snap = b.get(key, None) or {}
    if snap.get("external"):
        for st_ in (getattr(b, "second", None), getattr(b, "mirror", None)):
            if st_ is not None:
                try:
                    st_.delete_file(snap["external"])
                except Exception:
                    pass
    b.delete(key)


@locked
def create_backup(kind="auto"):
    """With a second file storage and/or a Google Drive copy connected, the snapshot is stored there as a compressed file and the
    database keeps only a tiny pointer row, so backups no longer multiply the database size. Otherwise it stays in the database."""
    b = backend()
    docs = {k: v for k, v in b.all_docs().items() if not k.startswith(BACKUP_PREFIX)}
    key = f"{BACKUP_PREFIX}{now():%Y%m%d-%H%M%S}-{kind}"
    snap = {"created": now_str(), "kind": kind, "count": len(docs), "docs": docs}
    second, mirror = getattr(b, "second", None), getattr(b, "mirror", None)
    ext, packed, where = f"backups/{key.split('/')[-1]}.json.gz", [], None

    def gz():
        if not packed:
            packed.append(gzip.compress(json.dumps(snap, ensure_ascii=False).encode("utf-8")))
        return packed[0]
    if second is not None:
        try:
            second.put_file(ext, gz(), "application/gzip")
            where = "second"
        except Exception:
            where = None                        # second storage not reachable: use another place
    if mirror is not None and b.policy().get("mirror_mode", "backups") != "off":
        try:
            mirror.put_file(ext, gz(), "application/gzip")
            where = where or "mirror"
        except Exception as e:
            b._mirror_note("backup copy", ext, e)
    if where:
        b.put(key, {"created": snap["created"], "kind": kind, "count": len(docs), "external": ext, "store": where})
    else:
        b.put(key, snap)
    for old_key, _, _ in list_backups()[KEEP_BACKUPS:]:
        _delete_backup(old_key)
    return key


@locked
def restore_backup(key):
    """Replace ALL records with the ones in the backup (a safety copy is taken first). Returns record count."""
    b = backend()
    snap = load_backup(key)
    if not snap or "docs" not in snap:
        raise StorageError("Backup not found or unreadable.")
    create_backup("pre-restore")
    docs = snap["docs"]
    for k in b.all_keys():
        if not k.startswith(BACKUP_PREFIX) and k not in docs:
            b.delete(k)
    for k, v in docs.items():
        b.put(k, v)
    return len(docs)


def maybe_auto_backup():
    """Called once per browser session: makes a backup when the newest one is older than BACKUP_EVERY_HOURS."""
    if st.session_state.get("_backup_checked"):
        return None
    st.session_state["_backup_checked"] = True
    with _LOCK:
        existing = list_backups()
        if existing and now() - existing[0][1] < timedelta(hours=BACKUP_EVERY_HOURS):
            return None
        return create_backup("auto")


# ====================================================================== user reviews (public feedback, shared by all departments)
REVIEW_PREFIX = "reviews/"


def _clean_text(text, limit):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(text)).strip()[:limit]


@locked
def add_review(name, role, dept, rating, comment):
    key = f"{REVIEW_PREFIX}{now():%Y%m%d%H%M%S%f}-{secrets.token_hex(2)}"
    backend().put(key, {"name": _clean_text(name, 60), "role": role, "dept": dept or "",
                        "rating": max(1, min(5, int(rating))), "comment": _clean_text(comment, 600), "created": now_str()})
    return key


def list_reviews(limit=200):
    """[(key, review)] newest first."""
    docs = sorted(backend().docs(REVIEW_PREFIX), key=lambda kv: kv[0], reverse=True)
    return docs[:limit]


def delete_review(key):
    if key.startswith(REVIEW_PREFIX):
        backend().delete(key)
