"""Departmental portal - admin."""
import json
import pandas as pd
import platform
import streamlit as st
from datetime import datetime
from portal.config import (
    BACKUP_EVERY_HOURS,
    DEPARTMENTS,
    KEEP_BACKUPS,
    SECOND_STORE_FREE_GB,
    SUPABASE_DB_LIMIT_MB,
    SUPABASE_FILE_LIMIT_MB,
)
from portal.i18n import dname, lang, tr, trf
from portal.storage_backends import (
    MIRROR_MODES,
    SETUP_SQL,
    STORE_MODES,
    StorageError,
    backend,
    migrate_files_to_second,
    mirror_sync,
    storage_report,
)
from portal.backups_reviews import create_backup, list_backups, load_backup, restore_backup
from portal.auth import (
    add_teacher,
    audit,
    delete_teacher,
    full_name_form,
    list_teachers,
    read_audit,
    reset_teacher_password,
)
from portal.ui import STRETCH, banner, show_df


# ======================================================================
# VIEWS/ADMIN — Administrator console: teacher credentials per department, audit log.
# ======================================================================
def render_admin(user):
    banner(tr("🛡️ Administrator Console"), tr("Manage departmental faculty credentials"))
    t_accounts, t_audit, t_storage = st.tabs([tr("👥 Faculty Accounts"), tr("🧾 Audit Log"), tr("🗄️ Storage & Backup")])

    with t_accounts:
        dept = st.selectbox(tr("Department"), DEPARTMENTS, key=f"adm_dept_{lang()}", format_func=dname)
        teachers = list_teachers(dept)
        st.markdown(trf("**Faculty accounts in {0}:** {1}", dept, ", ".join(f"`{t}`" for t in teachers) or tr("none yet")))

        st.markdown(tr("#### ➕ Create faculty account"))
        with st.form(f"add_t_{dept}", clear_on_submit=True):
            u = st.text_input(tr("Username"))
            full = st.text_input(tr("Full name (printed on report cards and certificates)"), max_chars=80)
            p = st.text_input(tr("Temporary password"), type="password",
                              help=tr("The teacher must change it at first login."))
            if st.form_submit_button(tr("Create account"), **STRETCH):
                err = add_teacher(dept, u, p, full)
                if err:
                    st.error(tr(err))
                else:
                    st.success(trf("Created `{0}`.", u.strip().lower()))
                if not err:
                    st.rerun()

        if teachers:
            st.markdown(tr("#### 🔄 Reset password / remove"))
            who = st.selectbox(tr("Account"), teachers, key=f"adm_who_{dept}")
            full_name_form(dept, who)
            with st.form(f"reset_{dept}_{who}", clear_on_submit=True):
                newp = st.text_input(tr("New temporary password"), type="password")
                c1, c2 = st.columns(2)
                reset = c1.form_submit_button(tr("Reset password"), **STRETCH)
                remove = c2.form_submit_button(tr("🗑️ Delete account"), **STRETCH)
            if reset:
                err = reset_teacher_password(dept, who, newp)
                if err:
                    st.error(tr(err))
                else:
                    st.success(tr("Password reset; teacher must change it at next login."))
            if remove:
                delete_teacher(dept, who)
                st.rerun()

    with t_audit:
        st.caption(tr("Most recent security events first (logins, failures, lockouts, password changes, finalised evaluations)."))
        lines = read_audit(80)
        st.code("\n".join(lines) if lines else "No events yet.", language="text")

    with t_storage:
        be = backend()
        st.caption(f"Streamlit {st.__version__} · Python {platform.python_version()}")
        if be.persistent:
            st.success(trf("Storage backend: **{0}** — data survives restarts.", be.name))
        else:
            st.warning(tr("Storage backend: **local disk**. On Streamlit Cloud this is erased whenever the app restarts. "
                       "Add SUPABASE_URL and SUPABASE_SERVICE_KEY to Secrets to make data permanent."))
        if st.button(tr("🔌 Test / initialise storage connection"), **STRETCH):
            try:
                ok, msg = be.check()
            except StorageError as e:
                ok, msg = False, str(e)
            (st.success if ok else st.error)(msg)
        with st.expander(tr("One-time Supabase setup SQL (SQL Editor → New query → Run)")):
            st.code(SETUP_SQL, language="sql")
        _storage_tools(be, user)
        _mirror_tools(be, user)
        st.markdown(tr("##### 💾 Backup"))
        st.caption(tr("Exports all records (accounts, questions, submissions, marks, audit log) as one JSON file. "
                   "Uploaded files and report PDFs are not included — keep that file somewhere safe and export regularly."))
        if st.button(tr("Prepare backup file"), **STRETCH):
            st.session_state["backup_blob"] = json.dumps(be.all_docs(), indent=2, ensure_ascii=False).encode("utf-8")
        if "backup_blob" in st.session_state:
            st.download_button(tr("📥 Download backup (JSON)"), st.session_state["backup_blob"],
                               file_name=f"portal_backup_{datetime.now():%Y%m%d_%H%M}.json", mime="application/json", **STRETCH)

        st.markdown("---")
        st.markdown(tr("##### 🛟 Automatic backups & restore"))
        st.caption(trf("A backup is made automatically when someone uses the app and the newest one is older than {0} hours. "
                       "The latest {1} are kept. Backups contain all records (not uploaded files).",
                       BACKUP_EVERY_HOURS, KEEP_BACKUPS))
        try:
            backups = list_backups()
        except StorageError as e:
            backups = []
            st.error(str(e))
        if getattr(be, "second", None) is not None:
            st.caption(tr("A second file storage is connected: new backups are stored there as compressed files, so they no longer fill the database."))
        if backups:
            st.markdown(trf("Latest backup: **{0}** ({1})", backups[0][1].strftime("%Y-%m-%d %H:%M"), backups[0][2]))
        if st.button(tr("💾 Back up now"), **STRETCH):
            create_backup("manual")
            st.success(tr("Backup created."))
            st.rerun()
        if backups:
            by_key = {k: (dt, kind) for k, dt, kind in backups}
            sel = st.selectbox(tr("Select a backup"), list(by_key), key="bk_sel",
                               format_func=lambda k: f"{by_key[k][0]:%Y-%m-%d %H:%M} · {by_key[k][1]}")
            if st.button(tr("Prepare this backup for download"), key="bk_prep", **STRETCH):
                try:
                    st.session_state["bk_blob"] = (sel, json.dumps(load_backup(sel), ensure_ascii=False).encode("utf-8"))
                except StorageError as e:
                    st.error(str(e))
            if st.session_state.get("bk_blob", (None,))[0] == sel:
                st.download_button(tr("📥 Download this backup (JSON)"), st.session_state["bk_blob"][1],
                                   file_name=sel.split("/")[-1] + ".json", mime="application/json", **STRETCH)
            st.warning(tr("Restoring REPLACES all current records (accounts, questions, tests, submissions…) with the backup. "
                          "A safety copy of the current data is made first."))
            word = st.text_input(tr("Type RESTORE to confirm"), key="bk_word")
            if st.button(tr("♻️ Restore this backup"), **STRETCH):
                if word.strip() == "RESTORE":
                    n = restore_backup(sel)
                    audit("backup_restored", user["username"], sel)
                    st.success(trf("Restored {0} records.", n))
                else:
                    st.error(tr("Type RESTORE (capital letters) to confirm."))


B2_SECRETS_EXAMPLE = """B2_KEY_ID = "your-application-key-id"
B2_APPLICATION_KEY = "your-application-key"
B2_BUCKET = "academia-files"
B2_ENDPOINT = "https://s3.us-west-004.backblazeb2.com"
"""
R2_SECRETS_EXAMPLE = """R2_ACCOUNT_ID = "your-cloudflare-account-id"
R2_ACCESS_KEY_ID = "your-r2-access-key-id"
R2_SECRET_ACCESS_KEY = "your-r2-secret-access-key"
R2_BUCKET = "academia-files"
"""
B2_SETUP_STEPS = [
    "Create a free Backblaze account (the first 10 GB is free).",
    "In the Backblaze console create a **private** bucket (for example `academia-files`). The bucket page shows its **Endpoint**, such as `s3.us-west-004.backblazeb2.com`.",
    "Create an **application key** limited to that bucket with read and write access. Copy the **keyID** and the **applicationKey** at once: the key is shown only one time.",
    "In Streamlit **Secrets** add the four lines shown below, writing your endpoint with `https://` in front (never put them in GitHub).",
    "Add the line `boto3` to `requirements.txt`, then reboot the app and press **Test second storage**.",
]
R2_SETUP_STEPS = [
    "In the Cloudflare dashboard open **R2 Object Storage** and create a bucket (for example `academia-files`). Keep it **private**. Cloudflare asks for a payment method when R2 is activated.",
    "Create an **API token** with **Object Read & Write** permission limited to that bucket. Note the **Access Key ID**, the **Secret Access Key** and your **Account ID**.",
    "In Streamlit **Secrets** add the four lines shown below (never put them in GitHub).",
    "Add the line `boto3` to `requirements.txt`, then reboot the app and press **Test second storage**.",
]
STORE_MODE_LABELS = {
    "large": "Big files only (recommended): small files stay in Supabase",
    "all": "Every new file goes to the second storage",
    "off": "Keep using Supabase only (the second storage stays connected but unused)",
}


def _storage_tools(be, user):
    st.markdown("---")
    st.markdown(tr("##### ☁️ Second file storage (Backblaze B2 or Cloudflare R2)"))
    second = getattr(be, "second", None)
    if second is None:
        st.info(tr("No second file storage is connected. Backblaze B2 or Cloudflare R2 (10 GB free each) can hold big files, so the Supabase Free limits are not hit as departments add materials."))
        with st.expander(tr("How to connect a second file storage")):
            tb2, tr2 = st.tabs(["Backblaze B2", "Cloudflare R2"])
            with tb2:
                for i, step in enumerate(B2_SETUP_STEPS, 1):
                    st.markdown(f"{i}. {tr(step)}")
                st.code(B2_SECRETS_EXAMPLE, language="toml")
            with tr2:
                for i, step in enumerate(R2_SETUP_STEPS, 1):
                    st.markdown(f"{i}. {tr(step)}")
                st.code(R2_SECRETS_EXAMPLE, language="toml")
    else:
        st.success(trf("{1} is connected (bucket **{0}**). Records always stay in Supabase; files are routed by the settings below.", second.bucket, second.name))
        if st.button(tr("🔌 Test second storage"), key="r2_test", **STRETCH):
            ok, msg = second.check()
            (st.success if ok else st.error)(msg)
            if not ok:
                st.caption(tr("Press Diagnose connection to see which step fails."))
        if st.button(tr("🔍 Diagnose connection"), key="r2_diag", **STRETCH):
            st.code("\n".join(second.diagnose()), language=None)
        pol = be.policy()
        mode = st.radio(tr("Where should NEW files be stored?"), list(STORE_MODES), index=STORE_MODES.index(pol["mode"]),
                        format_func=lambda m: tr(STORE_MODE_LABELS[m]), key="r2_mode")
        thr = st.number_input(tr("Send files of at least this size (KB) to the second storage"), min_value=64, max_value=51200,
                              value=int(pol["threshold_kb"]), step=64, key="r2_thr", disabled=(mode != "large"))
        if st.button(tr("💾 Save storage settings"), key="r2_save", **STRETCH):
            be.set_policy(mode, int(thr))
            audit("storage_policy", user["username"], f"{mode} {int(thr)} KB")
            st.success(tr("Storage settings saved."))
    st.markdown(tr("##### 📊 Storage usage"))
    st.caption(tr("The database figure is an estimate from the size of all records; the Supabase dashboard shows the exact value."))
    if st.button(tr("📊 Show storage usage"), key="use_btn", **STRETCH):
        try:
            with st.spinner(tr("Measuring…")):
                st.session_state["use_rep"] = storage_report(be)
        except StorageError as e:
            st.error(str(e))
    rep = st.session_state.get("use_rep")
    if rep:
        _show_usage(*rep, second_name=second.name if second is not None else None)
    if second is not None:
        st.markdown(tr("##### 📦 Move existing large files to the second storage"))
        st.caption(tr("Copies files already stored in Supabase to the second storage, checks that the copy has the same size, then removes the Supabase original. Make a backup first and run it in small batches."))
        c1, c2 = st.columns(2)
        min_kb = c1.number_input(tr("Move files of at least (KB)"), min_value=64, max_value=51200, value=1024, step=64, key="mig_kb")
        batch = c2.number_input(tr("Files per batch"), min_value=1, max_value=100, value=25, step=1, key="mig_batch")
        if st.button(tr("🚚 Move next batch"), key="mig_go", **STRETCH):
            try:
                with st.spinner(tr("Moving files…")):
                    moved, nbytes, errs, left = migrate_files_to_second(be, int(min_kb) * 1024, int(batch))
                audit("files_moved_to_second_storage", user["username"], f"{moved} files, {nbytes} bytes")
                st.success(trf("Moved {0} files ({1:.1f} MB). {2} more files still qualify.", moved, nbytes / 1048576, left))
                for msg in errs[:5]:
                    st.error(msg)
            except StorageError as e:
                st.error(str(e))


DRIVE_SECRETS_EXAMPLE = """GDRIVE_CLIENT_ID = "your-client-id.apps.googleusercontent.com"
GDRIVE_CLIENT_SECRET = "your-client-secret"
GDRIVE_REFRESH_TOKEN = "your-refresh-token"
"""
DRIVE_SETUP_STEPS = [
    "In the Google Cloud Console create a project and switch on the **Google Drive API**.",
    "Set up the **OAuth consent screen** (user type External), add the scope `.../auth/drive.file` and your Google account as a test user. Then set the publishing status to **In production**: if it stays in Testing, Google ends the authorisation after 7 days. The 'unverified app' warning is normal for your own use.",
    "Create an **OAuth client ID** of type **Desktop app** and copy the **Client ID** and the **Client secret**.",
    "On your own computer run `python get_drive_token.py` (supplied with the portal), paste the Client ID and Client secret, sign in with the Google account whose Drive space you want to use, and copy the **refresh token** it prints.",
    "In Streamlit **Secrets** add the three lines shown below, then reboot the app and press **Test Google Drive**.",
]
MIRROR_MODE_LABELS = {
    "off": "Copy nothing to Google Drive",
    "backups": "Backups only (recommended)",
    "evidence": "Backups and Evidence Locker files",
    "all": "Every file: backups, materials, answer uploads and evidence",
}


def _mirror_tools(be, user):
    st.markdown("---")
    st.markdown(tr("##### 🛡️ Off-site copy (Google Drive)"))
    mirror = getattr(be, "mirror", None)
    if mirror is None:
        st.info(tr("No off-site copy is connected. Google Drive can keep a second copy of your backups (and, if you choose, of Evidence Locker files or every file), so a problem at Supabase or the second storage cannot lose your data."))
        with st.expander(tr("How to connect Google Drive")):
            for i, step in enumerate(DRIVE_SETUP_STEPS, 1):
                st.markdown(f"{i}. {tr(step)}")
            st.code(DRIVE_SECRETS_EXAMPLE, language="toml")
        return
    st.success(trf("{0} is connected (folder **{1}**). It keeps an extra copy and is read only when a file is missing everywhere else.", mirror.name, mirror.folder_name))
    c1, c2 = st.columns(2)
    if c1.button(tr("🔌 Test Google Drive"), key="gd_test", **STRETCH):
        ok, msg = mirror.check()
        (st.success if ok else st.error)(msg)
    if c2.button(tr("🔍 Diagnose Google Drive"), key="gd_diag", **STRETCH):
        st.code("\n".join(mirror.diagnose()), language=None)
    pol = be.policy()
    mode = st.radio(tr("What should be copied to Google Drive?"), list(MIRROR_MODES), index=MIRROR_MODES.index(pol["mirror_mode"]),
                    format_func=lambda m: tr(MIRROR_MODE_LABELS[m]), key="gd_mode")
    if st.button(tr("💾 Save off-site copy settings"), key="gd_save", **STRETCH):
        be.set_policy(pol["mode"], pol["threshold_kb"], mode)
        audit("mirror_policy", user["username"], mode)
        st.success(tr("Off-site copy settings saved."))
    if mode != "off" and st.button(tr("🔄 Copy missing files to Google Drive now"), key="gd_sync", **STRETCH):
        try:
            with st.spinner(tr("Copying…")):
                copied, nbytes, errs, left = mirror_sync(be, 20)
            audit("mirror_sync", user["username"], f"{copied} files, {nbytes} bytes")
            st.success(trf("Copied {0} files ({1:.1f} MB). {2} more files are waiting.", copied, nbytes / 1048576, left))
            for msg in errs[:5]:
                st.error(msg)
        except StorageError as e:
            st.error(str(e))
    if be.mirror_errors:
        with st.expander(tr("Recent problems copying to Google Drive")):
            for line in be.mirror_errors:
                st.caption(line)


def _show_usage(db, files, second_name=None):
    mb = 1024 * 1024
    db_mb = sum(db.values()) / mb
    sec_mb = sum(sz for store, _, sz in files if store == second_name) / mb if second_name else 0
    prim_mb = sum(sz for store, _, sz in files if store != second_name) / mb
    rows = [(tr("Database records (estimate)"), db_mb, SUPABASE_DB_LIMIT_MB), (tr("Files in the primary store"), prim_mb, SUPABASE_FILE_LIMIT_MB)]
    if second_name:
        rows.append((tr("Files in the second storage"), sec_mb, SECOND_STORE_FREE_GB * 1024))
    for label, used, limit in rows:
        frac = used / limit if limit else 0
        st.markdown(f"**{label}:** {used:,.1f} MB of {limit:,.0f} MB ({frac * 100:.0f}%)")
        st.progress(min(1.0, frac))
        if frac >= 0.7:
            st.warning(trf("{0} is above 70% of its limit.", label))
    agg = {}
    for store, key, size in files:
        parts = key.split("/")
        dept = parts[1] if parts[0] == "departments" and len(parts) > 3 else "-"
        kind = parts[2] if parts[0] == "departments" and len(parts) > 3 else parts[0]
        d = agg.setdefault((store, dept, kind), [0, 0])
        d[0] += 1
        d[1] += size
    if agg:
        df = pd.DataFrame([[st_, dp, kd, n, round(sz / mb, 2)] for (st_, dp, kd), (n, sz) in sorted(agg.items(), key=lambda kv: -kv[1][1])],
                          columns=["Store", "Department", "Folder", "Files", "MB"])
        show_df(df)
    with st.expander(tr("Largest 15 files")):
        big = sorted(files, key=lambda f: -f[2])[:15]
        show_df(pd.DataFrame([[a, b, round(c / mb, 2)] for a, b, c in big], columns=["Store", "File", "MB"]))
