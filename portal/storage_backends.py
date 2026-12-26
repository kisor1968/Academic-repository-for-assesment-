"""Departmental portal - storage backends."""
import json
import mimetypes
import os
import re
import requests
import secrets
import streamlit as st
import tempfile
import threading
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from functools import wraps
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo
from portal.config import DATA_DIR, TIMEZONE
from portal.utils import _fmt_size


# ======================================================================
# STORAGE — Persistence layer.
# ======================================================================
@st.cache_resource
def _storage_error_class():
    # Streamlit re-runs this file on every interaction, which would create a NEW exception class each time. Backends are cached
    # across runs and keep raising the first class, so "except StorageError" would stop matching. Caching the class fixes that.
    class StorageError(Exception):
        """Raised when the storage backend cannot be reached or rejects a request."""
    return StorageError


StorageError = _storage_error_class()


@st.cache_resource
def _get_lock():
    # one lock shared by all sessions, surviving Streamlit script reruns
    return threading.RLock()


_LOCK = _get_lock()


def locked(fn):
    """Serialise read-modify-write helpers so concurrent sessions cannot overwrite each other."""
    @wraps(fn)
    def wrapper(*a, **kw):
        with _LOCK:
            return fn(*a, **kw)
    return wrapper


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")


def now():
    """Current time in the college time zone, as a naive datetime (all stored timestamps use this zone)."""
    return datetime.now(ZoneInfo(TIMEZONE)).replace(tzinfo=None)


def now_str():
    return now().strftime("%Y-%m-%d %H:%M:%S")


def parse_dt(text):
    """'2026-11-14 10:30[:00]' -> datetime (None for empty / invalid)."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(str(text), fmt)
        except ValueError:
            continue
    return None


SETUP_SQL = """create table if not exists public.documents (
  path text primary key,
  data jsonb not null,
  updated_at timestamptz not null default now()
);
create index if not exists documents_path_prefix on public.documents (path text_pattern_ops);
alter table public.documents enable row level security;
-- No policies on purpose: only the secret service_role key (kept in Streamlit Secrets) can read/write."""


def test_status(t, at):
    """'scheduled' (not open yet) / 'open' / 'closed' for a published test at time `at`."""
    o, c = parse_dt(t.get("open_at")), parse_dt(t.get("close_at"))
    if o and at < o:
        return "scheduled"
    if c and at > c:
        return "closed"
    return "open"


def attempt_deadline(t, started):
    """When an attempt that began at `started` must end: start + duration, but never after the closing time."""
    cands = []
    if t.get("duration_min"):
        cands.append(started + timedelta(minutes=int(t["duration_min"])))
    c = parse_dt(t.get("close_at"))
    if c:
        cands.append(c)
    return min(cands) if cands else None


# ====================================================================== local disk backend
class LocalBackend:
    name = "Local disk"
    persistent = False

    def __init__(self, root):
        self.root = Path(root)

    def _doc(self, key):
        p = (self.root / f"{key}.json").resolve()
        p.relative_to(self.root.resolve())          # refuse path escapes
        return p

    def get(self, key, default=None):
        p = self._doc(key)
        if not p.exists() or p.stat().st_size == 0:
            return default
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return default

    def put(self, key, data):
        p = self._doc(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def delete(self, key):
        p = self._doc(key)
        if p.exists():
            p.unlink()

    def keys(self, prefix):
        d = self.root / prefix.rstrip("/")
        if not d.is_dir():
            return []
        return sorted(f"{prefix.rstrip('/')}/{f.stem}" for f in d.glob("*.json"))

    def docs(self, prefix):
        return [(k, self.get(k)) for k in self.keys(prefix)]

    def all_docs(self):
        out = {}
        for f in self.root.rglob("*.json"):
            if "files" in f.relative_to(self.root).parts[:1]:
                continue
            out[str(f.relative_to(self.root).with_suffix("")).replace(os.sep, "/")] = json.loads(f.read_text(encoding="utf-8"))
        return out

    def all_keys(self):
        out = []
        for f in self.root.rglob("*.json"):
            rel = f.relative_to(self.root)
            if rel.parts[0] != "files":
                out.append(str(rel.with_suffix("")).replace(os.sep, "/"))
        return out

    # binary files
    def _file(self, key):
        p = (self.root / "files" / key).resolve()
        p.relative_to((self.root / "files").resolve())
        return p

    def put_file(self, key, data, content_type=None):
        p = self._file(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get_file(self, key):
        p = self._file(key)
        return p.read_bytes() if p.exists() else None

    def delete_file(self, key):
        p = self._file(key)
        if p.exists():
            p.unlink()

    def list_files(self, prefix=""):
        """[(key, size in bytes)] of every stored file."""
        root = (self.root / "files").resolve()
        return [(str(f.relative_to(root)).replace(os.sep, "/"), f.stat().st_size)
                for f in root.rglob("*") if f.is_file() and str(f.relative_to(root)).replace(os.sep, "/").startswith(prefix)] if root.is_dir() else []

    # audit log
    def log(self, line):
        p = self.root / "auth" / "audit.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def read_log(self, limit):
        p = self.root / "auth" / "audit.log"
        return p.read_text(encoding="utf-8").splitlines()[-limit:][::-1] if p.exists() else []

    def check(self):
        return True, f"Using local disk at {self.root}. On Streamlit Cloud this is erased on every restart."


# ====================================================================== Supabase backend
class SupabaseBackend:
    name = "Supabase"
    persistent = True
    TABLE = "documents"
    BUCKET = "portal-files"
    PAGE = 1000

    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"apikey": key})
        if not key.startswith("sb_"):          # legacy JWT keys also go in the Authorization header
            self.s.headers["Authorization"] = f"Bearer {key}"

    def _req(self, method, path, ok=(), **kw):
        try:
            r = self.s.request(method, self.url + path, timeout=25, **kw)
        except requests.RequestException as e:
            raise StorageError(f"Cannot reach Supabase: {e}") from e
        if r.status_code >= 400 and r.status_code not in ok:
            raise StorageError(f"Supabase error {r.status_code}: {r.text[:300]}")
        return r

    # ---- documents
    def get(self, key, default=None):
        rows = self._req("GET", f"/rest/v1/{self.TABLE}", params={"path": f"eq.{key}", "select": "data"}).json()
        return rows[0]["data"] if rows else default

    def put(self, key, data):
        body = json.dumps({"path": key, "data": data, "updated_at": datetime.now(timezone.utc).isoformat()})
        self._req("POST", f"/rest/v1/{self.TABLE}", params={"on_conflict": "path"},
                  headers={"Prefer": "resolution=merge-duplicates,return=minimal",
                           "Content-Type": "application/json"}, data=body.encode("utf-8"))

    def delete(self, key):
        self._req("DELETE", f"/rest/v1/{self.TABLE}", params={"path": f"eq.{key}"})

    def _page(self, params):
        out, offset = [], 0
        while True:
            rows = self._req("GET", f"/rest/v1/{self.TABLE}",
                             params={**params, "order": "path.asc", "limit": str(self.PAGE), "offset": str(offset)}).json()
            out += rows
            if len(rows) < self.PAGE:
                return out
            offset += self.PAGE

    def keys(self, prefix):
        return [r["path"] for r in self._page({"path": f"like.{prefix}*", "select": "path"})]

    def docs(self, prefix):
        return [(r["path"], r["data"]) for r in self._page({"path": f"like.{prefix}*", "select": "path,data"})]

    def all_docs(self):
        return {r["path"]: r["data"] for r in self._page({"select": "path,data"})}

    def all_keys(self):
        return [r["path"] for r in self._page({"select": "path"})]

    # ---- files (private bucket)
    def _obj(self, key):
        return f"/storage/v1/object/{self.BUCKET}/{quote(key, safe='/')}"

    def put_file(self, key, data, content_type=None):
        self._req("POST", self._obj(key), data=data,
                  headers={"x-upsert": "true", "Content-Type": content_type or "application/octet-stream"})

    def get_file(self, key):
        r = self._req("GET", f"/storage/v1/object/authenticated/{self.BUCKET}/{quote(key, safe='/')}", ok=(400, 404))
        if r.status_code == 200:
            return r.content
        if "not found" in r.text.lower() or "not_found" in r.text.lower() or r.status_code == 404:
            return None
        raise StorageError(f"Supabase storage error {r.status_code}: {r.text[:200]}")

    def delete_file(self, key):
        self._req("DELETE", self._obj(key), ok=(400, 404))

    def list_files(self, prefix=""):
        """[(key, size in bytes)] of every file in the bucket (walks the folders)."""
        out, stack = [], [prefix.strip("/")]
        while stack:
            folder = stack.pop()
            offset = 0
            while True:
                rows = self._req("POST", f"/storage/v1/object/list/{self.BUCKET}", json={
                    "prefix": folder, "limit": 1000, "offset": offset,
                    "sortBy": {"column": "name", "order": "asc"}}).json()
                for row in rows:
                    path = f"{folder}/{row.get('name')}" if folder else str(row.get("name"))
                    if row.get("id") is None:
                        stack.append(path)                      # a sub-folder
                    else:
                        out.append((path, int((row.get("metadata") or {}).get("size") or 0)))
                if len(rows) < 1000:
                    break
                offset += 1000
        return out

    def signed_url(self, key, expires=3600):
        """Temporary link to a private file (None if Supabase cannot create one)."""
        r = self._req("POST", f"/storage/v1/object/sign/{self.BUCKET}/{quote(key, safe='/')}", ok=(400, 404),
                      json={"expiresIn": int(expires)})
        if r.status_code != 200:
            return None
        path = r.json().get("signedURL") or r.json().get("signedUrl")
        if not path:
            return None
        if path.startswith("http"):
            return path
        if not path.startswith("/storage/v1"):
            path = "/storage/v1" + (path if path.startswith("/") else "/" + path)
        return self.url + path

    # ---- audit log (one tiny row per event, ordered by key)
    def log(self, line):
        key = f"audit/{datetime.now(timezone.utc):%Y%m%d%H%M%S%f}-{secrets.token_hex(2)}"
        self.put(key, {"line": line})

    def read_log(self, limit):
        rows = self._req("GET", f"/rest/v1/{self.TABLE}", params={
            "path": "like.audit/*", "select": "data", "order": "path.desc", "limit": str(limit)}).json()
        return [r["data"]["line"] for r in rows]

    def check(self):
        try:
            self._req("GET", f"/rest/v1/{self.TABLE}", params={"select": "path", "limit": "1"})
        except StorageError as e:
            return False, (f"Table '{self.TABLE}' is not reachable: {e}\n\n"
                           "Check SUPABASE_URL / SUPABASE_SERVICE_KEY and that you ran the setup SQL.")
        try:
            r = self._req("GET", f"/storage/v1/bucket/{self.BUCKET}", ok=(400, 404))
            if r.status_code != 200:
                self._req("POST", "/storage/v1/bucket", ok=(409,),
                          json={"id": self.BUCKET, "name": self.BUCKET, "public": False})
        except StorageError as e:
            return False, f"Database OK, but the file bucket '{self.BUCKET}' could not be used: {e}"
        return True, "Connected: database table and private file bucket are ready."


def _secret(name):
    try:
        v = st.secrets.get(name)
    except Exception:  # no secrets file configured
        v = None
    return v or os.environ.get(name)


class ObjectStore:
    """An S3-compatible object store (Backblaze B2, Cloudflare R2 or similar): a second, larger place for big files."""

    def __init__(self, name, endpoint, region, access_key, secret_key, bucket):
        self.name, self.endpoint, self.region, self.bucket = name, endpoint, region, bucket
        self._keys = (access_key, secret_key)
        self._client = None

    @property
    def client(self):
        if self._client is None:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as e:
                raise StorageError("The second file storage needs the 'boto3' package: add the line  boto3  to requirements.txt and reboot the app.") from e
            opts = dict(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 3, "mode": "standard"},
                        connect_timeout=10, read_timeout=60)
            try:      # newer boto3 adds checksum headers that some S3-compatible stores (e.g. Backblaze B2) reject
                cfg = Config(request_checksum_calculation="when_required", response_checksum_validation="when_required", **opts)
            except TypeError:
                cfg = Config(**opts)
            self._client = boto3.client("s3", endpoint_url=self.endpoint, aws_access_key_id=self._keys[0],
                                        aws_secret_access_key=self._keys[1], region_name=self.region, config=cfg)
        return self._client

    @staticmethod
    def _missing(e):
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        return code in ("404", "NoSuchKey", "NotFound")

    def _fail(self, e):
        text = str(e)
        raise StorageError(text if text.startswith(self.name) else f"{self.name} error: {text}") from (e if isinstance(e, BaseException) else None)

    _put_mode = "sdk"          # switches to "presigned" for ever once the normal upload has been rejected by this provider
    _get_mode = "sdk"

    def _put_presigned(self, key, data, ctype):
        """Upload through a pre-signed URL with a plain HTTP PUT. Providers such as Backblaze B2 reject the extra headers that
        recent boto3 versions add to put_object (error IncompleteBody); a plain PUT has none of them."""
        import requests
        url = self.client.generate_presigned_url("put_object", Params={"Bucket": self.bucket, "Key": key, "ContentType": ctype},
                                                 ExpiresIn=600, HttpMethod="PUT")
        r = requests.put(url, data=data, headers={"Content-Type": ctype}, timeout=120)
        if r.status_code not in (200, 201, 204):
            raise StorageError(f"{self.name} error: upload answered HTTP {r.status_code}: {r.text[:200]}")

    def put_file(self, key, data, content_type=None):
        ctype = content_type or "application/octet-stream"
        first = None
        if self._put_mode == "sdk":
            try:
                self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=ctype)
                return
            except StorageError:
                raise
            except Exception as e:
                first = e
        try:
            self._put_presigned(key, data, ctype)
            self._put_mode = "presigned"
        except StorageError:
            raise
        except Exception as e2:
            self._fail(e2 if first is None else f"{first}  |  retry with a plain upload also failed: {e2}")

    def _get_presigned(self, key):
        import requests
        url = self.client.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=600)
        r = requests.get(url, timeout=120)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise StorageError(f"{self.name} error: download answered HTTP {r.status_code}: {r.text[:200]}")
        return r.content

    def get_file(self, key):
        first = None
        if self._get_mode == "sdk":
            try:
                return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
            except StorageError:
                raise
            except Exception as e:
                if self._missing(e):
                    return None
                first = e
        try:
            data = self._get_presigned(key)
            self._get_mode = "presigned"
            return data
        except StorageError:
            raise
        except Exception as e2:
            self._fail(e2 if first is None else f"{first}  |  retry with a plain download also failed: {e2}")

    def size(self, key):
        """Size in bytes, or None when the file is not in this store."""
        try:
            return int(self.client.head_object(Bucket=self.bucket, Key=key)["ContentLength"])
        except StorageError:
            raise
        except Exception as e:
            if self._missing(e):
                return None
            self._fail(e)

    def exists(self, key):
        return self.size(key) is not None

    def delete_file(self, key):
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except StorageError:
            raise
        except Exception as e:
            self._fail(e)

    def signed_url(self, key, expires=3600):
        try:
            return self.client.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=int(expires))
        except StorageError:
            raise
        except Exception as e:
            self._fail(e)

    def list_files(self, prefix=""):
        """[(key, size in bytes)] of every object under the prefix."""
        out = []
        try:
            for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
                out += [(o["Key"], int(o["Size"])) for o in page.get("Contents", [])]
        except StorageError:
            raise
        except Exception as e:
            self._fail(e)
        return out

    @staticmethod
    def _code(e):
        return str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))

    def diagnose(self):
        """Step-by-step connection report (never shows the secret key) -> [lines]."""
        kid, secret = self._keys
        out = [f"Provider: {self.name}", f"Endpoint: {self.endpoint}", f"Region used for signing: {self.region}",
               f"Bucket: {self.bucket}", f"Key ID: {kid[:4]}...{kid[-3:]} ({len(kid)} characters)",
               f"Application key (secret): {len(secret)} characters"]
        ep = str(self.endpoint or "")
        m = re.match(r"^https?://s3\.([^./]+)\.backblazeb2\.com", ep)
        if not ep.startswith(("https://", "http://")):
            out.append("PROBLEM: the endpoint must start with https:// (for example https://s3.us-west-004.backblazeb2.com).")
        elif m and m.group(1) != self.region:
            out.append(f"PROBLEM: the endpoint belongs to region '{m.group(1)}' but the signing region is '{self.region}'. Remove B2_REGION or make it match.")
        try:
            client = self.client
        except Exception as e:
            return out + [f"Cannot create the connection: {e}"]
        try:
            client.get_object(Bucket=self.bucket, Key="_academia_check/none.txt")
            out.append("1. Read test: OK")
        except Exception as e:
            code = self._code(e)
            if self._missing(e):
                out.append("1. Read test: OK (the credentials and the bucket were accepted)")
            elif code == "NoSuchBucket":
                out.append("1. Read test FAILED: bucket not found. Check B2_BUCKET, and that the endpoint region is the region of this bucket.")
            elif code == "InvalidAccessKeyId":
                out.append("1. Read test FAILED: the key ID is not known. Use the keyID (not the key name) as B2_KEY_ID.")
            elif code in ("SignatureDoesNotMatch", "AccessDenied", "403", "Forbidden"):
                out.append(f"1. Read test FAILED ({code}): the credentials were rejected. Usual causes: the application key (secret) was copied "
                           "wrongly, the key belongs to another bucket, or the endpoint is from a different region than the bucket. "
                           "Create a new application key for this bucket and copy both values again.")
            else:
                out.append(f"1. Read test FAILED: {e}")
        probe = "_academia_check/ping.txt"
        try:
            client.put_object(Bucket=self.bucket, Key=probe, Body=b"ok", ContentType="text/plain")
            client.delete_object(Bucket=self.bucket, Key=probe)
            out.append("2. Normal upload: OK")
        except Exception as e:
            out.append(f"2. Normal upload FAILED: {e}")
        try:
            self._put_presigned(probe, b"ok", "text/plain")
            client.delete_object(Bucket=self.bucket, Key=probe)
            out.append("3. Plain upload (pre-signed): OK")
        except Exception as e:
            out.append(f"3. Plain upload FAILED: {e}")
        return out

    def check(self):
        probe = "_academia_check/ping.txt"
        try:
            self.put_file(probe, b"ok", "text/plain")
            ok = self.get_file(probe) == b"ok"
            self.delete_file(probe)
        except Exception as e:
            return False, f"{self.name} could not be used: {e}"
        how = " (plain upload method)" if self._put_mode == "presigned" else ""
        return (True, f"Connected: {self.name} bucket '{self.bucket}' accepts uploads and downloads{how}.") if ok else \
               (False, f"{self.name} bucket '{self.bucket}' did not return the test file.")


def second_store_from_secrets(get=None):
    """Build the second file storage from Streamlit secrets: Backblaze B2 first, then Cloudflare R2, then any S3-compatible store."""
    def g(name):
        v = (get or _secret)(name)
        return str(v).strip() if v else ""
    kid, app, bucket = g("B2_KEY_ID"), g("B2_APPLICATION_KEY"), g("B2_BUCKET")
    endpoint = g("B2_ENDPOINT") or (f"https://s3.{g('B2_REGION')}.backblazeb2.com" if g("B2_REGION") else "")
    if kid and app and bucket and endpoint:
        region = g("B2_REGION") or re.sub(r"^https?://s3\.([^./]+)\.backblazeb2\.com.*$", r"\1", endpoint)
        return ObjectStore("Backblaze B2", endpoint, region, kid, app, bucket)
    acct, ak, sk = g("R2_ACCOUNT_ID"), g("R2_ACCESS_KEY_ID"), g("R2_SECRET_ACCESS_KEY")
    if acct and ak and sk:
        return ObjectStore("Cloudflare R2", g("R2_ENDPOINT") or f"https://{acct}.r2.cloudflarestorage.com", "auto", ak, sk,
                           g("R2_BUCKET") or "academia-files")
    ep, ak, sk, bucket = g("S3_ENDPOINT"), g("S3_ACCESS_KEY_ID"), g("S3_SECRET_ACCESS_KEY"), g("S3_BUCKET")
    if ep and ak and sk and bucket:
        return ObjectStore(g("S3_PROVIDER_NAME") or "S3-compatible storage", ep, g("S3_REGION") or "us-east-1", ak, sk, bucket)
    return None


class GoogleDriveStore:
    """Google Drive used as an OFF-SITE COPY. Every object is one Drive file inside a single folder that the portal creates itself
    (name = the object's key). Access is by OAuth refresh token with the narrow 'drive.file' permission, so the portal can only see
    the folder and files it created: nothing else in the Drive. (Service accounts cannot be used: they have no storage quota on a
    normal Drive.)"""
    name = "Google Drive"

    def __init__(self, client_id, client_secret, refresh_token, folder_name="ACADEMIA-offsite-copy",
                 api="https://www.googleapis.com/drive/v3", upload="https://www.googleapis.com/upload/drive/v3",
                 token_url="https://oauth2.googleapis.com/token"):
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.folder_name, self.bucket = folder_name, folder_name
        self.api, self.upload, self.token_url = api.rstrip("/"), upload.rstrip("/"), token_url
        self._tok, self._tok_exp, self._folder = None, 0.0, None

    # ---- sign-in
    def _access_token(self, force=False):
        if not force and self._tok and time.time() < self._tok_exp - 60:
            return self._tok
        import requests
        try:
            r = requests.post(self.token_url, data={"client_id": self.client_id, "client_secret": self.client_secret,
                                                    "refresh_token": self.refresh_token, "grant_type": "refresh_token"}, timeout=30)
        except Exception as e:
            raise StorageError(f"Google Drive: cannot reach Google ({e})") from e
        if r.status_code != 200:
            try:
                err = r.json()
                code, desc = err.get("error", ""), err.get("error_description", "")
            except Exception:
                code, desc = "", r.text[:150]
            hint = ""
            if code == "invalid_grant":
                hint = (" The authorisation was revoked or has expired. If the OAuth consent screen is still in 'Testing', publish it "
                        "('In production') and create a new refresh token.")
            elif code in ("invalid_client", "unauthorized_client"):
                hint = " Check GDRIVE_CLIENT_ID and GDRIVE_CLIENT_SECRET."
            raise StorageError(f"Google Drive sign-in failed ({code}: {desc}).{hint}")
        d = r.json()
        self._tok, self._tok_exp = d["access_token"], time.time() + int(d.get("expires_in", 3600))
        return self._tok

    @staticmethod
    def _explain(r):
        try:
            e = r.json().get("error", {})
            msg = e.get("message", "") if isinstance(e, dict) else str(e)
            reason = (e.get("errors") or [{}])[0].get("reason", "") if isinstance(e, dict) else ""
        except Exception:
            msg, reason = r.text[:200], ""
        hint = ""
        if reason == "storageQuotaExceeded":
            hint = " The Google account's storage is full."
        elif reason in ("accessNotConfigured", "SERVICE_DISABLED") or "has not been used" in msg:
            hint = " Switch on the Google Drive API in the Google Cloud project."
        elif reason in ("insufficientPermissions", "forbidden") or r.status_code == 403:
            hint = " Check that the authorisation includes the drive.file permission."
        return f"Google Drive error {r.status_code}: {msg}{hint}"

    def _call(self, method, url, ok=(200,), **kw):
        import requests
        base = kw.pop("headers", None) or {}
        refreshed = False
        for attempt in range(4):
            headers = {**base, "Authorization": f"Bearer {self._access_token()}"}
            try:
                r = requests.request(method, url, headers=headers, timeout=120, **kw)
            except Exception as e:
                if attempt == 3:
                    raise StorageError(f"Google Drive: request failed ({e})") from e
                time.sleep(1 + attempt)
                continue
            if r.status_code in ok:
                return r
            if r.status_code == 401 and not refreshed:
                self._access_token(force=True)
                refreshed = True
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise StorageError(self._explain(r))
        raise StorageError("Google Drive: too many retries")

    # ---- folder and files
    @staticmethod
    def _q(text):
        return str(text).replace("\\", "\\\\").replace("'", "\\'")

    def _root(self):
        if self._folder:
            return self._folder
        q = f"name = '{self._q(self.folder_name)}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        found = self._call("GET", f"{self.api}/files", params={"q": q, "fields": "files(id,name)", "pageSize": 10, "spaces": "drive"}).json().get("files", [])
        if found:
            self._folder = found[0]["id"]
        else:
            self._folder = self._call("POST", f"{self.api}/files", params={"fields": "id"},
                                      json={"name": self.folder_name, "mimeType": "application/vnd.google-apps.folder"}).json()["id"]
        return self._folder

    def _find(self, key):
        q = f"name = '{self._q(key)}' and '{self._root()}' in parents and trashed = false"
        found = self._call("GET", f"{self.api}/files", params={"q": q, "fields": "files(id,name,size)", "pageSize": 2, "spaces": "drive"}).json().get("files", [])
        return found[0] if found else None

    def put_file(self, key, data, content_type=None):
        ctype = content_type or "application/octet-stream"
        existing = self._find(key)
        if len(data) <= 4 * 1024 * 1024:
            if existing:
                self._call("PATCH", f"{self.upload}/files/{existing['id']}", params={"uploadType": "media", "fields": "id"},
                           data=data, headers={"Content-Type": ctype})
            else:
                boundary = "acad" + secrets.token_hex(8)
                meta = json.dumps({"name": key, "parents": [self._root()]})
                body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                        f"--{boundary}\r\nContent-Type: {ctype}\r\n\r\n").encode("utf-8") + data + f"\r\n--{boundary}--".encode("utf-8")
                self._call("POST", f"{self.upload}/files", params={"uploadType": "multipart", "fields": "id,size"},
                           data=body, headers={"Content-Type": f"multipart/related; boundary={boundary}"})
            return
        # bigger files: resumable upload (start a session, then send the bytes in one request)
        start_hdr = {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": ctype, "X-Upload-Content-Length": str(len(data))}
        if existing:
            r = self._call("PATCH", f"{self.upload}/files/{existing['id']}", params={"uploadType": "resumable", "fields": "id"}, json={}, headers=start_hdr)
        else:
            r = self._call("POST", f"{self.upload}/files", params={"uploadType": "resumable", "fields": "id"},
                           json={"name": key, "parents": [self._root()]}, headers=start_hdr)
        session = r.headers.get("Location")
        if not session:
            raise StorageError("Google Drive: no upload session was returned")
        self._call("PUT", session, ok=(200, 201), data=data, headers={"Content-Type": ctype})

    def get_file(self, key):
        f = self._find(key)
        if not f:
            return None
        return self._call("GET", f"{self.api}/files/{f['id']}", params={"alt": "media"}).content

    def size(self, key):
        f = self._find(key)
        return int(f.get("size") or 0) if f else None

    def exists(self, key):
        return self._find(key) is not None

    def delete_file(self, key):
        f = self._find(key)
        if f:
            self._call("DELETE", f"{self.api}/files/{f['id']}", ok=(200, 204, 404))

    def list_files(self, prefix=""):
        out, token = [], None
        while True:
            params = {"q": f"'{self._root()}' in parents and trashed = false", "fields": "nextPageToken,files(id,name,size)", "pageSize": 1000, "spaces": "drive"}
            if token:
                params["pageToken"] = token
            d = self._call("GET", f"{self.api}/files", params=params).json()
            out += [(f["name"], int(f.get("size") or 0)) for f in d.get("files", []) if f["name"].startswith(prefix)]
            token = d.get("nextPageToken")
            if not token:
                return out

    def quota(self):
        """{'usage': bytes, 'limit': bytes or None, 'email': str} of the Google account (empty dict if Google does not say)."""
        try:
            d = self._call("GET", f"{self.api}/about", params={"fields": "storageQuota,user(emailAddress)"}).json()
        except StorageError:
            return {}
        q = d.get("storageQuota", {})
        return {"usage": int(q.get("usage") or 0), "limit": int(q["limit"]) if q.get("limit") else None, "email": (d.get("user") or {}).get("emailAddress", "")}

    def check(self):
        probe = "_academia_check/ping.txt"
        try:
            self.put_file(probe, b"ok", "text/plain")
            ok = self.get_file(probe) == b"ok"
            self.delete_file(probe)
        except Exception as e:
            return False, f"Google Drive could not be used: {e}"
        if not ok:
            return False, "Google Drive did not return the test file."
        msg = f"Connected: Google Drive folder '{self.folder_name}' accepts uploads and downloads."
        q = self.quota()
        if q:
            lim = f" of {_fmt_size(q['limit'])}" if q.get("limit") else ""
            msg += f" Account {q.get('email', '')}: {_fmt_size(q['usage'])} used{lim}."
        return True, msg

    def diagnose(self):
        cid = str(self.client_id)
        out = [f"Client ID: {cid[:8]}...{cid[-6:]} ({len(cid)} characters)", f"Client secret: {len(str(self.client_secret))} characters",
               f"Refresh token: {len(str(self.refresh_token))} characters", f"Folder: {self.folder_name}"]
        try:
            self._access_token(force=True)
            out.append("1. Sign-in with the refresh token: OK")
        except Exception as e:
            return out + [f"1. Sign-in FAILED: {e}"]
        try:
            out.append(f"2. Folder: OK (id {self._root()[:10]}...)")
        except Exception as e:
            return out + [f"2. Folder FAILED: {e}"]
        probe = "_academia_check/ping.txt"
        try:
            self.put_file(probe, b"ok", "text/plain")
            out.append("3. Upload: OK")
            out.append("4. Download: OK" if self.get_file(probe) == b"ok" else "4. Download FAILED: different content")
            self.delete_file(probe)
        except Exception as e:
            out.append(f"3/4. Upload or download FAILED: {e}")
        q = self.quota()
        if q:
            out.append(f"5. Account {q.get('email', '')}: {_fmt_size(q['usage'])} used" + (f" of {_fmt_size(q['limit'])}" if q.get("limit") else ""))
        return out


def drive_store_from_secrets(get=None):
    def g(name):
        v = (get or _secret)(name)
        return str(v).strip() if v else ""
    cid, csec, tok = g("GDRIVE_CLIENT_ID"), g("GDRIVE_CLIENT_SECRET"), g("GDRIVE_REFRESH_TOKEN")
    if cid and csec and tok:
        return GoogleDriveStore(cid, csec, tok, g("GDRIVE_FOLDER_NAME") or "ACADEMIA-offsite-copy")
    return None


STORAGE_SETTINGS_KEY = "settings/storage"
SECOND_DEFAULT_THRESHOLD_KB = 1024
STORE_MODES = ("large", "all", "off")
MIRROR_MODES = ("off", "backups", "evidence", "all")
LARGE_FOLDER = "ACADEMIA-large-files"                    # main home of large files (Google Drive)
LARGE_COPY_FOLDER = "ACADEMIA-large-files-backup"        # second copy of the same files
LARGE_DEFAULT_MB = 10


class TieredBackend:
    """Records (JSON) and the audit log always live in the primary backend (Supabase / local disk).
    FILES are routed: big files (or all new files, or none) go to the second file storage (Backblaze B2 / Cloudflare R2) according to
    the admin's settings. An optional MIRROR (Google Drive) keeps an OFF-SITE COPY of backups and, if chosen, of Evidence Locker files
    or of every file. Reads look in the primary store, then the second store, and only as a last resort in the mirror; an overwritten
    file is removed from the other stores so only one live copy exists. Nothing here may ever stop the portal from working:
    problems with the second store or the mirror are absorbed (and noted for the admin)."""

    def __init__(self, primary, second=None, mirror=None, vault=None, vault_copy=None, large_bytes=LARGE_DEFAULT_MB * 1024 * 1024):
        self.primary, self.second, self.mirror = primary, second, mirror
        self.vault, self.vault_copy, self.large_bytes = vault, vault_copy, large_bytes
        self._pol, self.mirror_errors = None, []

    def __getattr__(self, name):
        if name in ("primary", "second", "mirror", "vault", "vault_copy", "large_bytes", "_pol", "mirror_errors"):
            raise AttributeError(name)
        return getattr(self.primary, name)

    @property
    def name(self):
        return " + ".join([self.primary.name] + [x.name for x in (self.second, self.mirror) if x is not None])

    # ---- storage settings (kept in the primary database, cached for 30 s)
    def policy(self):
        if self._pol and time.time() - self._pol[0] < 30:
            return self._pol[1]
        try:
            d = self.primary.get(STORAGE_SETTINGS_KEY, {}) or {}
        except Exception:
            d = {}
        pol = {"mode": d.get("mode") if d.get("mode") in STORE_MODES else "large",
               "threshold_kb": max(1, int(d.get("threshold_kb") or SECOND_DEFAULT_THRESHOLD_KB)),
               "mirror_mode": d.get("mirror_mode") if d.get("mirror_mode") in MIRROR_MODES else "backups"}
        self._pol = (time.time(), pol)
        return pol

    def set_policy(self, mode, threshold_kb, mirror_mode=None):
        cur = self.policy()
        self.primary.put(STORAGE_SETTINGS_KEY, {"mode": mode if mode in STORE_MODES else "large", "threshold_kb": int(threshold_kb),
                                                "mirror_mode": mirror_mode if mirror_mode in MIRROR_MODES else cur["mirror_mode"]})
        self._pol = None

    def _use_second(self, size):
        if self.second is None:
            return False
        pol = self.policy()
        return pol["mode"] == "all" or (pol["mode"] == "large" and size >= pol["threshold_kb"] * 1024)

    def mirror_wanted(self, key):
        """Should this file also be copied to the off-site mirror?"""
        if self.mirror is None:
            return False
        mode = self.policy()["mirror_mode"]
        if mode == "off":
            return False
        return key.startswith("backups/") or mode == "all" or (mode == "evidence" and "/evidence/" in key)

    def _mirror_note(self, action, key, err):
        self.mirror_errors = ([f"{now_str()}  {action}  {key}: {err}"] + self.mirror_errors)[:10]

    @staticmethod
    def _quiet(fn, *a):
        try:
            fn(*a)
        except Exception:
            pass

    # ---- files
    def put_file(self, key, data, content_type=None):
        if self.vault is not None and len(data) >= self.large_bytes and not key.startswith("backups/"):
            try:
                self.vault.put_file(key, data, content_type)
            except Exception as e:
                self._mirror_note("large file", key, e)             # Drive unavailable: fall back to the usual stores
            else:
                try:
                    self.vault_copy.put_file(key, data, content_type)
                except Exception as e:
                    self._quiet(self.vault_copy.delete_file, key)   # never leave an outdated copy
                    self._mirror_note("large file copy", key, e)
                for store in (self.primary, self.second, self.mirror):
                    if store is not None:
                        self._quiet(store.delete_file, key)
                return
        placed = False
        if self._use_second(len(data)):
            try:
                self.second.put_file(key, data, content_type)
                placed = True
                self._quiet(self.primary.delete_file, key)
            except Exception:
                placed = False                                      # second store unreachable: never lose an upload
        if not placed:
            self.primary.put_file(key, data, content_type)
            if self.second is not None:
                self._quiet(self.second.delete_file, key)
        if self.mirror_wanted(key):
            try:
                self.mirror.put_file(key, data, content_type)
            except Exception as e:
                self._mirror_note("copy", key, e)
        for store in (self.vault, self.vault_copy):                 # drop an older large version of this file
            if store is not None:
                self._quiet(store.delete_file, key)

    def get_file(self, key):
        err = None
        try:
            data = self.primary.get_file(key)
        except Exception as e:
            data, err = None, e
        if data is None and self.second is not None:
            try:
                data = self.second.get_file(key)
            except Exception as e:
                err = e
        if data is None and self.mirror is not None:
            try:
                data = self.mirror.get_file(key)                    # last resort: the off-site copy
            except Exception:
                data = None
        for store in (self.vault, self.vault_copy):                 # large files, then their second copy
            if data is None and store is not None:
                try:
                    data = store.get_file(key)
                except Exception as e:
                    err = e
        if data is None and err is not None:
            raise err
        return data

    def delete_file(self, key):
        self._quiet(self.primary.delete_file, key)
        for store in (self.second, self.mirror, self.vault, self.vault_copy):
            if store is not None:
                self._quiet(store.delete_file, key)

    def signed_url(self, key, expires=3600):
        make = getattr(self.primary, "signed_url", None)
        url = None
        if make:
            try:
                url = make(key, expires)
            except Exception:
                url = None
        if url:
            return url
        if self.second is None:
            return None
        try:
            return self.second.signed_url(key, expires) if self.second.exists(key) else None
        except Exception:
            return None

    def check(self):
        ok, msgs = True, []
        for store in (self.primary, self.second, self.mirror, self.vault, self.vault_copy):
            if store is not None:
                o, m = store.check()
                ok, msgs = ok and o, msgs + [m]
        return ok, "\n\n".join(msgs)


def migrate_files_to_second(be, min_bytes, limit=25):
    """Copy big files from the primary store to the second storage, verify the copy by size, then delete the original.
    -> (files moved, bytes moved, error messages, files still waiting)"""
    moved, moved_bytes, errors = 0, 0, []
    cand = sorted([(k, sz) for k, sz in be.primary.list_files() if sz >= min_bytes], key=lambda x: -x[1])
    for key, size in cand[:limit]:
        try:
            data = be.primary.get_file(key)
            if data is None:
                continue
            be.second.put_file(key, data, mimetypes.guess_type(key)[0] or "application/octet-stream")
            if be.second.size(key) != len(data):
                raise StorageError("the copy has a different size, original kept")
            be.primary.delete_file(key)
            moved += 1
            moved_bytes += len(data)
        except Exception as e:
            errors.append(f"{key}: {e}")
    return moved, moved_bytes, errors, max(0, len(cand) - moved)


def mirror_sync(be, limit=20):
    """Copy the files that the off-site mirror should hold but does not yet (smallest first).
    -> (files copied, bytes copied, error messages, files still waiting)"""
    fixed, fixed_bytes, fix_errors, fix_waiting = 0, 0, [], 0
    if getattr(be, "vault", None) is not None:                      # repair missing second copies of large files
        kept = dict(be.vault_copy.list_files())
        missing = [(k, sz) for k, sz in be.vault.list_files() if not k.startswith("_") and kept.get(k) != sz]
        for key, _ in missing[:limit]:
            try:
                data = be.vault.get_file(key)
                if data is None:
                    continue
                be.vault_copy.put_file(key, data, mimetypes.guess_type(key)[0] or "application/octet-stream")
                fixed += 1
                fixed_bytes += len(data)
            except Exception as e:
                fix_errors.append(f"{key}: {e}")
        fix_waiting = max(0, len(missing) - fixed)
    have = dict(be.mirror.list_files())
    cand = {k: sz for k, sz in be.primary.list_files()}
    if be.second is not None:
        cand.update({k: sz for k, sz in be.second.list_files()})
    todo = sorted([(k, sz) for k, sz in cand.items() if be.mirror_wanted(k) and have.get(k) != sz], key=lambda x: x[1])
    copied, nbytes, errors = 0, 0, []
    for key, _ in todo[:limit]:
        try:
            data = be.get_file(key)
            if data is None:
                continue
            be.mirror.put_file(key, data, mimetypes.guess_type(key)[0] or "application/octet-stream")
            copied += 1
            nbytes += len(data)
        except Exception as e:
            errors.append(f"{key}: {e}")
    return copied + fixed, nbytes + fixed_bytes, fix_errors + errors, max(0, len(todo) - copied) + fix_waiting


def storage_report(be):
    """-> (database bytes by group, [(store name, key, size)]). Database size is estimated from the JSON of every record."""
    prim = getattr(be, "primary", be)
    second = getattr(be, "second", None)
    db = {}
    for k, v in be.all_docs().items():
        parts = k.split("/")
        grp = f"departments/{parts[1]}" if parts[0] == "departments" and len(parts) > 2 else parts[0]
        db[grp] = db.get(grp, 0) + len(json.dumps(v, ensure_ascii=False).encode("utf-8"))
    files = [(prim.name, k, sz) for k, sz in prim.list_files()]
    if second is not None:
        files += [(second.name, k, sz) for k, sz in second.list_files()]
    for attr, label in (("vault", "Google Drive (large files)"), ("vault_copy", "Google Drive (large-file backup)")):
        store = getattr(be, attr, None)
        if store is not None:
            files += [(label, k, sz) for k, sz in store.list_files()]
    return db, files


@st.cache_resource
def _make_backend():
    url, key = _secret("SUPABASE_URL"), _secret("SUPABASE_SERVICE_KEY")
    primary = SupabaseBackend(str(url), str(key)) if url and key else LocalBackend(DATA_DIR)
    second, mirror = second_store_from_secrets(), drive_store_from_secrets()
    vault = vault_copy = None
    if mirror is not None:
        creds = (mirror.client_id, mirror.client_secret, mirror.refresh_token)
        vault, vault_copy = GoogleDriveStore(*creds, LARGE_FOLDER), GoogleDriveStore(*creds, LARGE_COPY_FOLDER)
    large = int(float(_secret("GDRIVE_LARGE_MB") or LARGE_DEFAULT_MB) * 1024 * 1024)
    if second is None and mirror is None:
        return primary
    return TieredBackend(primary, second, mirror, vault, vault_copy, large)


def backend():
    return _make_backend()


def doc_get(key, default=None):
    return backend().get(key, default)


def doc_put(key, data):
    backend().put(key, data)
