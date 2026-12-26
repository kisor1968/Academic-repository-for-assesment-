import json
import requests
import streamlit as st

API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "Academia Portal Backups"

def _headers():
    s = st.secrets["gdrive"]
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": s["client_id"],
        "client_secret": s["client_secret"],
        "refresh_token": s["refresh_token"],
        "grant_type": "refresh_token",
    }, timeout=30)
    r.raise_for_status()
    return {"Authorization": "Bearer " + r.json()["access_token"]}

def _folder_id(h):
    q = (f"name='{FOLDER}' and trashed=false and "
         "mimeType='application/vnd.google-apps.folder'")
    r = requests.get(API, headers=h, params={"q": q}, timeout=30)
    r.raise_for_status()
    found = r.json()["files"]
    if found:
        return found[0]["id"]
    r = requests.post(API, headers=h, timeout=30, json={
        "name": FOLDER, "mimeType": "application/vnd.google-apps.folder"})
    r.raise_for_status()
    return r.json()["id"]

def upload_to_drive(filename, data: bytes):
    h = _headers()
    meta = {"name": filename, "parents": [_folder_id(h)]}
    start = requests.post(
        UPLOAD + "?uploadType=resumable",
        headers={**h, "Content-Type": "application/json; charset=UTF-8"},
        data=json.dumps(meta), timeout=30)
    start.raise_for_status()
    done = requests.put(start.headers["Location"], data=data, timeout=600)
    done.raise_for_status()
    return done.json()["id"]
